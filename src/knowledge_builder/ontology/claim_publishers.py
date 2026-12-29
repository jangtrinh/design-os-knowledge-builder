"""Independence for the stopping gate in a pack: distinct publishers of the Sources the verified atoms map to."""

from pathlib import Path

from knowledge_builder.ontology.cited_paths import resolve_inside
from knowledge_builder.ontology.claim_checks import CLAIM_INTERFACE
from knowledge_builder.ontology.near_dup import cluster_keys
from knowledge_builder.ontology.objects import load_graph
from knowledge_builder.ontology.schema import OntologyError, load_ontology
from knowledge_builder.ontology.source_checks import SOURCE_INTERFACE, counts_as_independent
from knowledge_builder.quote_rules import capture_body

_ZERO_WIDTH = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")


def normalize_publisher(name):
    """Strip zero-width characters, collapse whitespace, strip trailing dots, and casefold."""
    cleaned = name.translate(_ZERO_WIDTH).strip().rstrip(".")
    return " ".join(cleaned.split()).casefold()


def _load_pack(root):
    try:
        ontology = load_ontology(root)
    except OntologyError:
        return None, None
    if ontology is None or not any(ontology.implements(t, SOURCE_INTERFACE) for t in ontology.object_types):
        return None, None
    return ontology, load_graph(root)


def _claim_entries(graph, claim, run_id, wanted):
    entries = []
    for entry in claim.data.get("evidence") or []:
        if not (isinstance(entry, dict) and entry.get("run") == run_id and entry.get("atom") in wanted):
            continue
        source = graph.get(entry.get("source"))
        name = source.data.get("publisher") if source and source.data else None
        if not (isinstance(name, str) and name.strip() and counts_as_independent(source.data)):
            continue
        norm = normalize_publisher(name)
        if not norm:
            continue
        uri = entry.get("evidence_uri")
        clean_uri = uri.strip() if isinstance(uri, str) and uri.strip() else None
        entries.append((clean_uri, norm))
    return entries


def _independent(root, entries, body_cache):
    """Count distinct publishers with order-independent, fail-closed min-cover clustering."""
    root_resolved = Path(root).expanduser().resolve()
    bodies = {}
    normalized_entries = []
    for raw_uri, norm in entries:
        if raw_uri is None:
            normalized_entries.append((None, norm))
            continue
        path = resolve_inside(root_resolved, raw_uri)
        if path is None:
            normalized_entries.append((None, norm))
            continue
        canon = path.relative_to(root_resolved).as_posix()
        if canon not in body_cache:
            if not path.is_file():
                body_cache[canon] = None
            else:
                try:
                    body_cache[canon] = capture_body(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError):
                    body_cache[canon] = None
        if body_cache[canon] is None:
            normalized_entries.append((None, norm))
        else:
            bodies[canon] = body_cache[canon]
            normalized_entries.append((canon, norm))
    clusters = cluster_keys(bodies)
    counted = set()
    groups = {}
    for canon_uri, norm in normalized_entries:
        if canon_uri is not None and canon_uri in clusters:
            groups.setdefault(clusters[canon_uri], set()).add(norm)
        else:
            counted.add(norm)
    pending = []
    for names in groups.values():
        if len(names) == 1:
            counted.update(names)
        else:
            pending.append(names)
    pending = [g for g in pending if not (g & counted)]
    while pending:
        best = min(
            {name for g in pending for name in g},
            key=lambda name: (-sum(name in g for g in pending), name),
        )
        counted.add(best)
        pending = [g for g in pending if best not in g]
    return len(counted)


def publisher_count(root, run_id, atom_ids):
    """Distinct normalized publishers behind `atom_ids` (deduplicated by exact/near-duplicate capture body).

    None outside a pack (no ontology.yaml, a broken one, or no object type implementing frozen-source).
    An atom no claim records has no Source and adds nothing.
    """
    ontology, graph = _load_pack(root)
    if ontology is None:
        return None
    wanted = set(atom_ids)
    entries = []
    for claim in graph.all:
        if not (claim.data and claim.object_type and ontology.implements(claim.object_type, CLAIM_INTERFACE)):
            continue
        entries.extend(_claim_entries(graph, claim, run_id, wanted))
    return _independent(root, entries, {})


def per_claim_publisher_counts(root, run_id, atom_ids):
    """{claim_id: distinct normalized publisher count} for active claims in a pack, or None outside a pack."""
    ontology, graph = _load_pack(root)
    if ontology is None:
        return None
    wanted = set(atom_ids)
    body_cache = {}
    counts = {}
    for claim in graph.all:
        if not (claim.data and claim.object_type and ontology.implements(claim.object_type, CLAIM_INTERFACE)):
            continue
        if claim.data.get("status") == "deprecated":
            continue
        counts[claim.id] = _independent(root, _claim_entries(graph, claim, run_id, wanted), body_cache)
    return counts
