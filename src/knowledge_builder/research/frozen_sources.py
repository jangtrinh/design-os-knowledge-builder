"""Frozen sources the ledger cites whose bytes are gone or no longer match.

Every reader drops an atom like that, so a quote cannot be checked against the
page it came from. The gate and `verify --claims` name the file instead. A
capture that no atom cites backs nothing, so it is never listed here.
"""

import hashlib
import json
import os
from pathlib import Path

from knowledge_builder.containment import ContainmentError, read_text_nofollow, require_inside
from knowledge_builder.research.capture_log import canonical_path

MISSING, CHANGED = "missing", "changed"


def broken_sources(root, run_id, cited):
    """[(path, problem, [atom ids])] for `cited` = (atom id, source uri, sha256) rows of one run.

    One entry per file. A path outside this run's sources/ is not a frozen source and is left to the callers
    that already refuse it.
    """
    prefix = f"_evidence/{run_id}/sources/"
    found = {}
    digests = {}
    for atom_id, uri, sha256 in cited:
        if not isinstance(uri, str) or not isinstance(sha256, str):
            continue
        rel = canonical_path(uri)
        if not rel.startswith(prefix) or ".." in rel.split("/"):
            continue
        if rel not in digests:
            digests[rel] = _digest(root, run_id, rel)
        if digests[rel] is not None and digests[rel] == sha256.lower():
            continue
        problem = MISSING if digests[rel] is None else CHANGED
        found.setdefault(rel, (problem, []))[1].append(str(atom_id))
    return [(rel, problem, atoms) for rel, (problem, atoms) in sorted(found.items())]


def broken_source_lines(root):
    """(ledger path, message) for every run under root, for `verify --claims`."""
    evidence = Path(root) / "_evidence"
    if evidence.is_symlink() or not evidence.is_dir():
        return []
    lines = []
    for run in sorted(evidence.iterdir(), key=lambda item: item.name):
        if run.is_symlink() or not run.is_dir():
            continue
        for rel, problem, atoms in broken_sources(root, run.name, _ledger_rows(run / "evidence.jsonl")):
            what = "is missing" if problem == MISSING else "does not match the sha256 in the ledger"
            lines.append((f"_evidence/{run.name}/evidence.jsonl", f"frozen source {rel} {what}, cited by {_names(atoms)}"))
    return lines


def _names(atoms, limit=3):
    shown = ", ".join(atoms[:limit])
    return shown if len(atoms) <= limit else f"{shown} and {len(atoms) - limit} more"


def _ledger_rows(path):
    """Citation rows of one ledger. An unreadable ledger or row is reported by the gate, not here."""
    if path.is_symlink() or not path.is_file():
        return []
    rows = []
    try:
        text = read_text_nofollow(path)
    except (ContainmentError, OSError, UnicodeError):
        return []
    for line in text.splitlines():
        try:
            row = json.loads(line) if line.strip() else None
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append((row.get("id"), row.get("source_uri"), row.get("source_digest")))
    return rows


def _digest(root, run_id, rel):
    """Lower-case sha256 of a regular file kept inside this run's sources/, else None."""
    sources = Path(root) / "_evidence" / run_id / "sources"
    if os.path.islink(sources):
        return None
    try:
        real = require_inside(Path(root) / rel, sources)
    except ContainmentError:
        return None
    if not real.is_file():
        return None
    hashed = hashlib.sha256()
    try:
        with real.open("rb") as handle:
            for chunk in iter(lambda: handle.read(65536), b""):
                hashed.update(chunk)
    except OSError:
        return None
    return hashed.hexdigest()
