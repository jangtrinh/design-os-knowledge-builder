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
    return len(counted) + _min_hitting_set_size(pending)


def _greedy_cover_size(groups):
    uncovered = list(groups)
    chosen = 0
    while uncovered:
        best = min(
            {name for group in uncovered for name in group},
            key=lambda name: (-sum(name in group for group in uncovered), name),
        )
        chosen += 1
        uncovered = [group for group in uncovered if best not in group]
    return chosen


def _domination_presolve(groups):
    unique = {frozenset(group) for group in groups if group}
    kept = []
    for group in sorted(unique, key=lambda s: (len(s), sorted(s))):
        if any(existing <= group for existing in kept):
            continue
        kept.append(group)
    return kept


def _packing_lower_bound(uncovered):
    used = set()
    count = 0
    for group in sorted(uncovered, key=lambda s: (len(s), sorted(s))):
        if not (group & used):
            used.update(group)
            count += 1
    return count


def _min_hitting_set_size(pending):
    reduced = _domination_presolve(pending)
    if not reduced:
        return 0
    best = _greedy_cover_size(reduced)
    all_pubs = set().union(*reduced)
    if len(reduced) > 20 or len(all_pubs) > 40:
        return best

    def solve(uncovered, chosen):
        nonlocal best
        if not uncovered:
            if chosen < best:
                best = chosen
            return
        if chosen + _packing_lower_bound(uncovered) >= best:
            return
        target = min(uncovered, key=lambda s: (len(s), sorted(s)))
        candidates = sorted(
            target,
            key=lambda name: (-sum(name in s for s in uncovered), name),
        )
        for cand in candidates:
            if chosen + 1 >= best:
                break
            solve([s for s in uncovered if cand not in s], chosen + 1)

    solve(reduced, 0)
    return best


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
