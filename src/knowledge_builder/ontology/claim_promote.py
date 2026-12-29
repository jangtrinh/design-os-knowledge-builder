"""promote-claim: ledger atom -> claims/<id>.md (+ sources/<id>.md, supported-by link). Plans edits only.

Native action: the edits are not expressible with the declarative verbs, but it runs through the same
pipeline (root lock, staged write, verify, rollback, index, log) as every other action.
"""

import json
from hashlib import sha256

from knowledge_builder.ontology.action_edits import EditError, add_link, set_key
from knowledge_builder.ontology.action_plan import ActionError, Stage, kebab_error
from knowledge_builder.ontology.claim_atoms import Atoms, header_field, verified_file
from knowledge_builder.ontology.claim_render import capture_rows, evidence_rows, render, template_for
from knowledge_builder.ontology.claim_state import PackState, host_of, slug
from knowledge_builder.ontology.schema import KEBAB
from knowledge_builder.ontology.source_checks import FIRST_PARTY, LOCAL_PUBLISHER
from knowledge_builder.ontology.hosting_hosts import is_hosting_host
from knowledge_builder.ontology.list_edits import append_map_item

PARAMS = {"atom", "run", "into", "id", "kind", "publisher", "contradicted_kind", "title", "source_id"}


def _title(text, limit=140):
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    cut = collapsed[:limit]
    if collapsed[limit] != " " and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") or collapsed[:limit].strip()


def _snapshot(state, stage):
    return (
        dict(stage.files),
        set(state.taken),
        dict(state.claims),
        dict(state.sources),
        dict(state.promoted),
        {k: (dict(v.data), list(v.data.get("captures") or [])) for k, v in state.sources.items()},
        {
            k: (dict(v.data), list(v.data.get("atom_ids") or []), list(v.data.get("evidence") or []), list(v.data.get("link_types") or []))
            for k, v in state.claims.items()
        },
    )


def _restore(state, stage, snap):
    files, taken, claims, sources, promoted, src_data, clm_data = snap
    stage.files = files
    state.taken = taken
    state.claims = claims
    state.sources = sources
    state.promoted = promoted
    for key, (data, captures) in src_data.items():
        data["captures"] = captures
        state.sources[key].data = data
    for key, (data, atom_ids, evidence, link_types) in clm_data.items():
        data["atom_ids"] = atom_ids
        data["evidence"] = evidence
        data["link_types"] = link_types
        state.claims[key].data = data


def plan_batch(root, ontology, graph, items, *, collect_errors=False):
    """(stage, [(params, stage file texts after that item)]). Items see each other's staged results."""
    state, atoms, stage, steps, errors = PackState(ontology, graph), Atoms(root), Stage(root, graph), [], []
    for number, raw in enumerate(items, start=1):
        snap = _snapshot(state, stage) if collect_errors else None
        params = None
        try:
            params = _params(raw)
            _promote(root, state, atoms, stage, params)
        except (ActionError, EditError, ValueError) as exc:
            if snap is not None:
                _restore(state, stage, snap)
            if isinstance(exc, ActionError):
                msg = str(exc)
            else:
                msg = f"promote-claim {params['atom']}: {exc}"
            if not collect_errors:
                raise exc if isinstance(exc, ActionError) else ActionError(msg) from exc
            errors.append(f"item {number}: {msg}" if len(items) > 1 else msg)
            continue
        steps.append((params, dict(stage.files)))
    if errors:
        raise ActionError("\n".join(errors))
    return stage, steps


def _params(raw):
    for key, value in raw.items():
        if key not in PARAMS:
            raise ActionError(f"unknown parameter '{key}'; declared: {', '.join(sorted(PARAMS))}")
        if not isinstance(value, str) or not value.strip():
            raise ActionError(f"parameter '{key}' must be a non-empty string")
    if "atom" not in raw:
        raise ActionError("missing parameter 'atom'")
    if "into" in raw and "id" in raw:
        raise ActionError("parameters 'into' and 'id' exclude each other: --into extends a claim, id names a new one")
    if "into" in raw and "title" in raw:
        raise ActionError("parameters 'into' and 'title' exclude each other: title names a new claim")
    return dict(raw)


def _promote(root, state, atoms, stage, params):
    run, atom = atoms.find(params["atom"], params.get("run"))
    _refuse_promoted(state, run, atom)
    if "into" in params:
        _into(root, state, stage, run, atom, params)
    else:
        _new(root, state, atoms, stage, run, atom, params)


def _refuse_promoted(state, run, atom):
    holder = state.promoted.get((run, atom.id))
    if holder:
        raise ActionError(f"atom '{atom.id}' is already promoted to claim '{holder}'")


def _new(root, state, atoms, stage, run, atom, params):
    links = []
    if atom.claim_type == "CONTRADICTION":
        other = (atom.metadata or {}).get("contradicts")
        if not isinstance(other, str) or not other:
            raise ActionError(f"atom '{atom.id}' is a CONTRADICTION without metadata.contradicts: record which atom it contradicts")
        other_run, other_atom = atoms.find(other, run)
        target = state.promoted.get((other_run, other_atom.id))
        if target is None:
            kind = params.get("contradicted_kind") or params.get("kind")
            target = _create_claim(root, state, stage, other_run, other_atom, None, kind, None)
        links.append(("contradicts", target))
    _create_claim(
        root, state, stage, run, atom, params.get("id"), params.get("kind"), params.get("publisher"),
        links, title=params.get("title"), source_id=params.get("source_id"),
    )


def _create_claim(root, state, stage, run, atom, wanted_id, kind, publisher, links=(), title=None, source_id=None):
    real = verified_file(root, run, atom)
    source_id = _source_for(state, stage, run, atom, real, kind, publisher, source_id=source_id)
    ident = state.new_id(wanted_id, atom.statement)
    rel = state.rel(state.claim_type, ident)
    entry = _entry(run, atom, source_id)
    rendered_title = " ".join(title.split()) if title is not None else _title(atom.statement)
    text = render(
        template_for(root, "claim"),
        {"id": ident, "title": rendered_title, "statement": atom.statement,
         "claim_type": atom.claim_type, "confidence": atom.confidence},
        {"atom_ids": json.dumps([atom.id]), "evidence": evidence_rows(entry), "statement": atom.statement},
    )
    for link_type, target in [("supported-by", source_id), *links]:
        text = add_link(text, link_type, target)
    stage.files[rel] = text
    state.add_claim(ident, rel, {
        "claim_type": atom.claim_type, "status": "active", "atom_ids": [atom.id], "evidence": [entry],
        "link_types": [{"link_type": t, "target_id": i} for t, i in [("supported-by", source_id), *links]],
    })
    state.promoted[(run, atom.id)] = ident
    return ident


def _into(root, state, stage, run, atom, params):
    claim = state.claims.get(params["into"])
    if claim is None:
        raise ActionError(f"parameter 'into': unknown claim '{params['into']}'")
    data = claim.data
    if data.get("status") == "deprecated":
        raise ActionError(f"claim '{params['into']}' is deprecated: add the atom to its replacement")
    if data.get("claim_type") != atom.claim_type:
        raise ActionError(f"atom '{atom.id}' has claim_type {atom.claim_type}, claim '{params['into']}' is {data.get('claim_type')}")
    real = verified_file(root, run, atom)
    source_id = _source_for(state, stage, run, atom, real, params.get("kind"), params.get("publisher"), source_id=params.get("source_id"))
    entry = _entry(run, atom, source_id)
    text = append_map_item(stage.read(claim.rel), "evidence", entry)
    atom_ids = [*(data.get("atom_ids") or []), atom.id]
    text = set_key(text, "atom_ids", atom_ids)
    link_types = list(data.get("link_types") or [])
    if not any(l.get("link_type") == "supported-by" and l.get("target_id") == source_id for l in link_types):
        text = add_link(text, "supported-by", source_id)
        link_types.append({"link_type": "supported-by", "target_id": source_id})
        data["link_types"] = link_types
    stage.files[claim.rel] = text
    data["atom_ids"], data["evidence"] = atom_ids, [*(data.get("evidence") or []), entry]
    state.promoted[(run, atom.id)] = params["into"]


def _entry(run, atom, source_id):
    return {"atom": atom.id, "run": run, "source": source_id, "evidence_uri": atom.source_uri, "quote": atom.quote}


def _source_for(state, stage, run, atom, real, kind, publisher, source_id=None):
    """Id of the Source for this atom's page: reuse one with the same url, else create it."""
    if source_id is not None and KEBAB.fullmatch(source_id) is None:
        raise ActionError(kebab_error("source_id", source_id))
    url = _source_url(atom, real)
    if url is None and kind == FIRST_PARTY:
        url = f"local:{atom.source_uri}"  # the Source's url is required; a local file is named by its path
    if url is None:
        raise ActionError(
            f"atom '{atom.id}': no metadata.url and no Source-URL: header in the frozen file, so no Source can be named "
            f"(a local execution output or authored example takes --param kind={FIRST_PARTY})"
        )
    capture = {"evidence_uri": atom.source_uri, "sha256": atom.source_digest, "fetched": header_field(real, "Fetched") or atom.captured_at}
    existing = state.source_for_url(url)
    if existing is None:
        return _create_source(state, stage, url, capture, kind, publisher, source_id=source_id)
    if source_id is not None and source_id != existing:
        raise ActionError(
            f"parameter 'source_id': url {url} already belongs to source '{existing}', not '{source_id}'"
        )
    source = state.sources[existing]
    captures = source.data.get("captures") or []
    for held in captures:
        if held.get("evidence_uri") == capture["evidence_uri"]:
            if held.get("sha256") != capture["sha256"]:
                raise ActionError(f"source '{existing}' already holds {held['evidence_uri']} with a different sha256")
            return existing
    stage.files[source.rel] = append_map_item(stage.read(source.rel), "captures", capture)
    source.data["captures"] = [*captures, capture]
    return existing


def _source_url(atom, real):
    """Frozen Source-URL wins. metadata.url fills in only when the capture has no header."""
    header = _stripped(header_field(real, "Source-URL"))
    meta = _stripped((atom.metadata or {}).get("url"))
    if header and meta and header != meta:
        raise ActionError(
            f"atom '{atom.id}': metadata.url '{meta}' contradicts the frozen Source-URL: '{header}'"
        )
    return header or meta


def _stripped(value):
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _create_source(state, stage, url, capture, kind, publisher, source_id=None):
    allowed = (state.ontology.declared_properties(state.source_type).get("kind") or {}).get("values")
    if not kind or (allowed and kind not in allowed):
        raise ActionError(f"a new Source for {url} needs --param kind=<{'|'.join(allowed or ['kind'])}>, got {kind!r}")
    if kind == FIRST_PARTY:
        publisher = publisher or LOCAL_PUBLISHER
    else:
        host = host_of(url)
        if not publisher and is_hosting_host(host):
            raise ActionError(
                f"{host} hosts or mirrors other publishers' work, so it cannot name the publisher of {url}: "
                "pass --param publisher=<who published it>"
            )
        publisher = publisher or host
    if not publisher:
        raise ActionError(f"cannot derive a publisher from {url}: pass --param publisher=<name>")
    path = url.split("://", 1)[-1].split("?", 1)[0]
    if "?" in url:
        digest = sha256(url.encode("utf-8")).hexdigest()[:8]
        fallback = f"{slug(path, 51) or 'item'}-{digest}"
    else:
        fallback = path
    ident = state.new_id(source_id, fallback, param="source_id")
    rel = state.rel(state.source_type, ident)
    stage.files[rel] = render(
        template_for(stage.root, "source"),
        {"id": ident, "title": path.rstrip("/"), "url": url, "kind": kind, "publisher": publisher},
        {"captures": capture_rows(capture)},
    )
    state.add_source(ident, rel, {"url": url, "captures": [capture]})
    return ident
