"""set-source: re-attribute the publisher and/or kind of a frozen-source object. Plans edits only.

Native action (the criteria need the object's own type enum), run through the same pipeline as every other action.
"""

from knowledge_builder.ontology.action_edits import EditError, set_key
from knowledge_builder.ontology.action_plan import ActionError, Stage
from knowledge_builder.ontology.claim_state import host_of
from knowledge_builder.ontology.hosting_hosts import is_hosting_host
from knowledge_builder.ontology.source_checks import SOURCE_INTERFACE

PARAMS = {"source", "publisher", "kind"}
EDITED = ("kind", "publisher")
_ZERO_WIDTH = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")


def plan_batch(root, ontology, graph, items, *, collect_errors=False):
    """(stage, [(params, stage file texts after that item)]). Items see each other's staged results."""
    stage, steps, errors = Stage(root, graph), [], []
    for number, raw in enumerate(items, start=1):
        saved_files = dict(stage.files) if collect_errors else None
        try:
            params = _params(raw)
            _set(ontology, graph, stage, params)
        except (ActionError, EditError) as exc:
            if saved_files is not None:
                stage.files = saved_files
            msg = f"item {number}: {exc}" if len(items) > 1 else str(exc)
            if not collect_errors:
                raise ActionError(msg) from exc
            errors.append(msg)
            continue
        steps.append((params, dict(stage.files)))
    if errors:
        raise ActionError("\n".join(errors))
    return stage, steps


def _params(raw):
    for key, value in raw.items():
        if key not in PARAMS:
            raise ActionError(f"unknown parameter '{key}'; declared: {', '.join(sorted(PARAMS))}")
        if not isinstance(value, str):
            raise ActionError(f"parameter '{key}' takes one value")
    if not raw.get("source"):
        raise ActionError("missing parameter 'source'")
    if not any(key in raw for key in EDITED):
        raise ActionError("set-source needs a publisher or a kind to change: --param publisher=<name> and/or --param kind=<kind>")
    return dict(raw)


def _set(ontology, graph, stage, params):
    obj = graph.get(params["source"])
    if obj is None:
        raise ActionError(f"parameter 'source': unknown object '{params['source']}'")
    if not (obj.data and obj.object_type and ontology.implements(obj.object_type, SOURCE_INTERFACE)):
        raise ActionError(f"parameter 'source': '{obj.id}' is not a {SOURCE_INTERFACE} object")
    if "kind" in params:
        allowed = (ontology.declared_properties(obj.object_type).get("kind") or {}).get("values")
        if not params["kind"] or (allowed and params["kind"] not in allowed):
            raise ActionError(f"parameter 'kind': {params['kind']!r} is not one of {'|'.join(allowed or ['a declared kind'])}")
        if str(obj.data.get("url") or "").startswith("local:") and params["kind"].strip() != "first-party":
            raise ActionError(f"parameter 'kind': source '{obj.id}' has a local: url and must stay 'first-party'")
    if "publisher" in params:
        _check_publisher(params["publisher"])
    for key in EDITED:
        if key in params:
            value = params[key].strip()
            stage.files[obj.rel] = set_key(stage.read(obj.rel), key, value)


def _check_publisher(name):
    cleaned = name.translate(_ZERO_WIDTH).strip().rstrip(".")
    if not cleaned:
        raise ActionError("parameter 'publisher' must not be blank")
    candidates = [host_of("//" + cleaned.lower())]
    if "://" in cleaned:
        candidates.append(host_of(cleaned))
    if any(is_hosting_host(cand) for cand in candidates):
        raise ActionError(
            f"publisher '{name.strip()}' hosts or mirrors other publishers' work, so it cannot be the publisher: "
            "name who wrote the page"
        )
