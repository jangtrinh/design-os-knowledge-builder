"""Object sets: read-only filters over index.json. Refuses a stale index."""

import hashlib
import json
from pathlib import Path

from knowledge_builder.containment import ContainmentError, read_bytes_inside
from knowledge_builder.index import DEFAULT_EXCLUDE, _markdown_files
from knowledge_builder.ontology.index_enrich import compare_enriched, schema_fingerprint
from knowledge_builder.ontology.schema import OntologyError, load_ontology


class QueryError(ValueError):
    """The query cannot run: stale or missing index, unknown field, bad filter."""


def load_fresh_index(root):
    root = Path(root).resolve()
    try:
        entries = json.loads((root / "index.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise QueryError(f"index.json is missing or unreadable ({exc}): run index") from exc
    if not isinstance(entries, list) or any(not isinstance(item, dict) for item in entries):
        raise QueryError("index.json must be a JSON array of objects: run index")
    stale = _stale_paths(root, entries)
    capture_stale = []
    if not stale:
        try:
            entries, stale, capture_stale = compare_enriched(root, entries)
        except OntologyError as exc:
            raise QueryError(f"index.json is stale for ontology.yaml ({exc}): run index") from exc
    messages = []
    if stale:
        messages.append(f"index.json is stale for {_shown(stale)}: run index")
    if capture_stale:
        messages.append(
            f"index.json is stale for {_shown(capture_stale)}: frozen capture is missing or its sha256 differs"
        )
    if messages:
        raise QueryError("; ".join(messages))
    return entries


def _shown(items):
    shown = ", ".join(items[:5])
    if len(items) > 5:
        shown += f" and {len(items) - 5} more"
    return shown


def _stale_paths(root, entries):
    files, errors = _markdown_files(root, [DEFAULT_EXCLUDE])
    if errors:
        raise QueryError(f"index.json cannot be trusted, discovery failed for {'; '.join(errors[:5])}: run index")
    fingerprint = schema_fingerprint(root)
    if any(entry.get("ontology_sha256") != fingerprint for entry in entries):
        return ["ontology.yaml"]
    on_disk = {path.relative_to(root).as_posix(): path for path in files}
    indexed = {}
    for entry in entries:
        path_val = entry.get("path")
        sha_val = entry.get("sha256")
        if not isinstance(path_val, str) or not isinstance(sha_val, str):
            raise QueryError("index.json entry is missing string path or sha256: run index")
        indexed[path_val] = sha_val
    stale = set(on_disk) ^ set(indexed)
    for rel in set(on_disk) & set(indexed):
        try:
            digest = hashlib.sha256(read_bytes_inside(on_disk[rel], root)).hexdigest()
        except (ContainmentError, OSError):
            stale.add(rel)
            continue
        if digest != indexed[rel]:
            stale.add(rel)
    return sorted(stale)


def run_query(root, *, object_type=None, status=None, linked_to=None, link_type=None,
              implements=None, where=(), fields=None):
    entries = load_fresh_index(root)
    all_keys = set().union(*(entry.keys() for entry in entries)) if entries else set()
    ontology = load_ontology(Path(root)) if (implements or object_type) else None
    if linked_to and linked_to not in {e["id"] for e in entries}:
        raise QueryError(f"unknown object '{linked_to}'")
    if object_type and object_type not in (set(ontology.object_types) if ontology else {e.get("object_type") for e in entries}):
        raise QueryError(f"unknown object type '{object_type}'")
    if implements:
        if ontology is None:
            raise QueryError("--implements needs ontology.yaml")
        if implements not in ontology.interfaces:
            raise QueryError(f"unknown interface '{implements}'")
        types = set(ontology.implementing(implements))
        entries = [e for e in entries if e.get("object_type") in types]
    if object_type:
        entries = [e for e in entries if e.get("object_type") == object_type]
    if status:
        entries = [e for e in entries if e.get("status") == status]
    if linked_to:
        entries = [e for e in entries if _linked(e, linked_to, link_type)]
    for clause in where:
        key, sep, value = clause.partition("=")
        if not sep or not key:
            raise QueryError(f"--where needs key=value, got {clause!r}")
        entries = [e for e in entries if _matches(e.get(key), value)]
    entries.sort(key=lambda e: e["id"])
    return _project(entries, fields, known=all_keys)


def _linked(entry, ident, link_type):
    pairs = [(l["link_type"], l["target_id"]) for l in entry.get("links_out", [])]
    pairs += [(l["link_type"], l["source_id"]) for l in entry.get("links_in", [])]
    return any(other == ident and (link_type is None or kind == link_type) for kind, other in pairs)


def _matches(actual, wanted):
    if isinstance(actual, list):
        return wanted in [str(item) for item in actual]
    return actual is not None and str(actual) == wanted


def _project(entries, fields, known=None):
    if not fields:
        return entries
    names = [name.strip() for name in fields.split(",") if name.strip()]
    if known is None:
        known = set().union(*(entry.keys() for entry in entries)) if entries else set(names)
    for name in names:
        if name not in known:
            raise QueryError(f"unknown field {name!r}; index has {sorted(known)}")
    return [{name: entry.get(name) for name in names} for entry in entries]
