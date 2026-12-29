"""Independence for the stopping gate in a pack: distinct publishers of the Sources the verified atoms map to."""

import hashlib

from knowledge_builder.ontology.cited_paths import resolve_inside
from knowledge_builder.ontology.claim_checks import CLAIM_INTERFACE
from knowledge_builder.ontology.objects import load_graph
from knowledge_builder.ontology.schema import OntologyError, load_ontology
from knowledge_builder.ontology.source_checks import SOURCE_INTERFACE, counts_as_independent
from knowledge_builder.quote_rules import capture_body

_ZERO_WIDTH = str.maketrans("", "", "\u200b\u200c\u200d\ufeff")


def normalize_publisher(name):
    """Strip zero-width characters, collapse whitespace, strip trailing dots, and casefold."""
    cleaned = name.translate(_ZERO_WIDTH).strip().rstrip(".")
    return " ".join(cleaned.split()).casefold()


def _capture_body_sha(root, rel):
    path = resolve_inside(root, rel)
    if path is None or not path.is_file():
        return None
    try:
        body = capture_body(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError):
        return None
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _load_pack(root):
    try:
        ontology = load_ontology(root)
    except OntologyError:
        return None, None
    if ontology is None or not any(ontology.implements(t, SOURCE_INTERFACE) for t in ontology.object_types):
        return None, None
    return ontology, load_graph(root)


def publisher_count(root, run_id, atom_ids):
    """Distinct normalized publishers behind `atom_ids` (deduplicated by capture body sha256).

    None outside a pack (no ontology.yaml, a broken one, or no object type implementing frozen-source).
    An atom no claim records has no Source and adds nothing.
    """
    ontology, graph = _load_pack(root)
    if ontology is None:
        return None
    wanted = set(atom_ids)
    publishers = set()
    body_owner = {}
    for claim in graph.all:
        if not (claim.data and claim.object_type and ontology.implements(claim.object_type, CLAIM_INTERFACE)):
            continue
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
            body_sha = _capture_body_sha(root, entry.get("evidence_uri"))
            if body_sha is not None:
                if body_sha in body_owner and body_owner[body_sha] != norm:
                    continue
                body_owner.setdefault(body_sha, norm)
            publishers.add(norm)
    return len(publishers)


def per_claim_publisher_counts(root, run_id, atom_ids):
    """{claim_id: distinct normalized publisher count} for active claims in a pack, or None outside a pack."""
    ontology, graph = _load_pack(root)
    if ontology is None:
        return None
    wanted = set(atom_ids)
    counts = {}
    for claim in graph.all:
        if not (claim.data and claim.object_type and ontology.implements(claim.object_type, CLAIM_INTERFACE)):
            continue
        if claim.data.get("status") == "deprecated":
            continue
        publishers = set()
        body_owner = {}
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
            body_sha = _capture_body_sha(root, entry.get("evidence_uri"))
            if body_sha is not None:
                if body_sha in body_owner and body_owner[body_sha] != norm:
                    continue
                body_owner.setdefault(body_sha, norm)
            publishers.add(norm)
        counts[claim.id] = len(publishers)
    return counts
