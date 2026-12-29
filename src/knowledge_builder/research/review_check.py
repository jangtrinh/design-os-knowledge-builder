"""Whether review.json still matches this run.

A review counts when a different runtime recorded it and its three hashes
still match the ledger, the capture log, and the claim files. A file that
only says it passed is not a review. The gate names a stale file or a quote
the re-fetch did not find.
"""

import hashlib
import json
import os
from pathlib import Path

from knowledge_builder.containment import ContainmentError, read_text_nofollow, require_inside
from knowledge_builder.research.capture_log import canonical_path
from knowledge_builder.research.review_find import must_find_atoms

__all__ = [
    "DECISION_STATE_KEYS",
    "assess",
    "claims_digest",
    "decision_state_digest",
    "digest_file",
    "load_review",
    "must_find_atoms",
    "sources_digest",
    "stale_reason",
]

_HEX = frozenset("0123456789abcdef")
DECISION_STATE_KEYS = (
    "required_claim_ids",
    "minimum_independent_sources",
    "is_target_version_matched",
    "version_applicability",
    "version_reason",
    "execution_applicability",
    "execution_reason",
    "has_viable_probe_remaining",
    "is_blocked",
    "block_reason",
)


def digest_file(path):
    """sha256 of a regular file. A missing file hashes empty bytes. A symlink is refused."""
    path = Path(path)
    if os.path.islink(path):
        return None
    if not path.exists():
        return hashlib.sha256(b"").hexdigest()
    if not path.is_file():
        return None
    hashed = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hashed.update(chunk)
    return hashed.hexdigest()


def claims_digest(root):
    """sha256 of claim files under an ontology pack, or None when there is no ontology.yaml."""
    root = Path(root)
    ontology = root / "ontology.yaml"
    if os.path.islink(ontology) or not ontology.is_file():
        return None
    hashed = hashlib.sha256()
    claims = root / "claims"
    files = []
    if claims.is_dir() and not os.path.islink(claims):
        for path in claims.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            files.append((path.relative_to(claims).as_posix(), path))
    for rel, path in sorted(files):
        hashed.update(rel.encode("utf-8"))
        hashed.update(b"\0")
        hashed.update(path.read_bytes())
        hashed.update(b"\0")
    return hashed.hexdigest()


def sources_digest(root):
    """sha256 of ontology.yaml and source object files, or None when there is no ontology.yaml."""
    root = Path(root)
    ontology = root / "ontology.yaml"
    if os.path.islink(ontology) or not ontology.is_file():
        return None
    hashed = hashlib.sha256()
    hashed.update(b"ontology.yaml\0")
    hashed.update(ontology.read_bytes())
    hashed.update(b"\0")
    sources = root / "sources"
    files = []
    if sources.is_dir() and not os.path.islink(sources):
        for path in sources.rglob("*"):
            if path.is_symlink() or not path.is_file():
                continue
            files.append((path.relative_to(sources).as_posix(), path))
    for rel, path in sorted(files):
        hashed.update(rel.encode("utf-8"))
        hashed.update(b"\0")
        hashed.update(path.read_bytes())
        hashed.update(b"\0")
    return hashed.hexdigest()


def decision_state_digest(state):
    """Canonical JSON sha256 over the gate-decision keys in state.json."""
    if not isinstance(state, dict):
        return None
    subset = {key: state.get(key) for key in DECISION_STATE_KEYS}
    payload = json.dumps(subset, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _hex64(value):
    return isinstance(value, str) and len(value) == 64 and all(ch in _HEX for ch in value.lower())


def _recognized(review):
    if not isinstance(review, dict):
        return False
    reviewer = review.get("reviewer_runtime")
    if not isinstance(reviewer, str) or not reviewer.strip():
        return False
    if review.get("verdict") not in ("pass", "fail"):
        return False
    if not isinstance(review.get("note"), str):
        return False
    reviewed_at = review.get("reviewed_at")
    if not isinstance(reviewed_at, str) or not reviewed_at.strip():
        return False
    if not _hex64(review.get("ledger_sha256")) or not _hex64(review.get("captures_sha256")):
        return False
    if "claims_sha256" not in review:
        return False
    claims = review.get("claims_sha256")
    if claims is not None and not _hex64(claims):
        return False
    if type(review.get("confirm_version_na")) is not bool or type(review.get("confirm_execution_na")) is not bool:
        return False
    if "sources_sha256" in review:
        sources_hash = review.get("sources_sha256")
        if sources_hash is not None and not _hex64(sources_hash):
            return False
    if "state_sha256" in review and not _hex64(review.get("state_sha256")):
        return False
    if "confirmed_sources" in review:
        confirmed = review.get("confirmed_sources")
        if not isinstance(confirmed, list) or any(not isinstance(item, str) for item in confirmed):
            return False
    return isinstance(review.get("sources"), list)


def load_review(run_dir):
    """The review object when the file has the bound fields, else None."""
    path = Path(run_dir) / "review.json"
    if os.path.islink(path) or not path.is_file():
        return None
    try:
        require_inside(path, run_dir)
        review = json.loads(read_text_nofollow(path))
    except (ContainmentError, OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not _recognized(review):
        return None
    return review


def _separated(review, state):
    researcher = state.get("researcher_runtime") if isinstance(state, dict) else None
    reviewer = review.get("reviewer_runtime")
    if not isinstance(researcher, str) or not researcher.strip():
        return False
    if not isinstance(reviewer, str) or not reviewer.strip():
        return False
    return reviewer.strip().casefold() != researcher.strip().casefold()


def _same(recorded, current):
    if current is None or not isinstance(recorded, str):
        return False
    return recorded.lower() == current.lower()


def _load_state(run):
    state_path = run / "state.json"
    if os.path.islink(state_path) or not state_path.is_file():
        return None
    try:
        data = json.loads(read_text_nofollow(state_path))
    except (ContainmentError, OSError, UnicodeError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def stale_reason(review, root, run_id, state=None):
    run = Path(root) / "_evidence" / run_id
    if not _same(review.get("ledger_sha256"), digest_file(run / "evidence.jsonl")):
        return "review is stale: evidence.jsonl changed after review"
    if not _same(review.get("captures_sha256"), digest_file(run / "captures.jsonl")):
        return "review is stale: captures.jsonl changed after review"
    current = claims_digest(root)
    recorded = review.get("claims_sha256")
    if current is None:
        if recorded is not None:
            return "review is stale: claims changed after review"
    elif not _same(recorded, current):
        return "review is stale: claims changed after review"
    if "sources_sha256" in review:
        current_sources = sources_digest(root)
        recorded_sources = review.get("sources_sha256")
        if current_sources is None:
            if recorded_sources is not None:
                return "review is stale: sources or ontology.yaml changed after review"
        elif not _same(recorded_sources, current_sources):
            return "review is stale: sources or ontology.yaml changed after review"
    if "state_sha256" in review:
        loaded_state = _load_state(run) if state is None else state
        if not _same(review.get("state_sha256"), decision_state_digest(loaded_state)):
            return "review is stale: state.json decision inputs changed after review"
    return None


def _quotes_found(entry):
    missing = entry.get("missing_atoms") if isinstance(entry, dict) else None
    return (
        isinstance(entry, dict)
        and entry.get("status") == "ok"
        and entry.get("quotes_found") == entry.get("quotes_total")
        and isinstance(missing, list)
        and not missing
    )


def _by_path(entries):
    found = {}
    for entry in entries or []:
        if isinstance(entry, dict) and isinstance(entry.get("path"), str):
            found.setdefault(canonical_path(entry["path"]), entry)
    return found


def _missing_line(atom_id, quotes):
    line = f"quote not found on live page for {atom_id}"
    quote = quotes.get(atom_id) if isinstance(quotes, dict) else None
    if isinstance(quote, str) and quote.strip():
        return f"{line}: {' '.join(quote.split())}"
    return line


def _valid_confirmed_paths(root, run_id, review, from_file_paths=None):
    prefix = f"_evidence/{run_id}/"
    run_dir = Path(root) / "_evidence" / run_id
    confirmed = set()
    for raw in review.get("confirmed_sources") or []:
        if not isinstance(raw, str) or not raw.strip():
            continue
        rel = canonical_path(raw)
        if not rel.startswith(prefix) or ".." in rel.split("/"):
            continue
        if from_file_paths is not None and rel not in from_file_paths:
            continue
        target = Path(root) / rel
        if os.path.islink(target) or not target.is_file():
            continue
        try:
            require_inside(target, run_dir)
        except ContainmentError:
            continue
        confirmed.add(rel)
    return frozenset(confirmed)


def assess(root, run_id, state, must_find, sources=None, quotes=None, from_file_paths=None):
    """passed, failure text, confirm flags, and paths whose quotes were all found.

    must_find maps an atom id to its capture path. Executed captures are omitted
    by the caller. Confirm flags and found paths need a current review. The
    pass verdict is separate from those flags. sources, when given, replaces
    the sources list stored in the review.
    """
    view = {
        "passed": False,
        "failure": None,
        "stale": False,
        "recognized": False,
        "confirm_version_na": False,
        "confirm_execution_na": False,
        "found_paths": frozenset(),
        "confirmed_sources": frozenset(),
    }
    review = load_review(Path(root) / "_evidence" / run_id)
    if review is None or not _separated(review, state):
        return view
    view["recognized"] = True
    stale = stale_reason(review, root, run_id, state=state)
    if stale:
        view["failure"] = stale
        view["stale"] = True
        return view
    view["confirm_version_na"] = review.get("confirm_version_na") is True
    view["confirm_execution_na"] = review.get("confirm_execution_na") is True
    listed = review.get("sources") if sources is None else sources
    if not isinstance(listed, list):
        listed = []
    confirmed = _valid_confirmed_paths(root, run_id, review, from_file_paths=from_file_paths)
    view["confirmed_sources"] = confirmed
    by_path = _by_path(listed)
    found = {
        canonical_path(entry["path"])
        for entry in listed
        if isinstance(entry, dict) and isinstance(entry.get("path"), str) and _quotes_found(entry)
    }
    for rel in confirmed:
        entry = by_path.get(rel)
        if entry is None or entry.get("status") in ("blocked", "unreachable"):
            found.add(rel)
    view["found_paths"] = frozenset(found)
    if review.get("verdict") != "pass":
        return view
    missing = []
    for atom_id, path in must_find.items():
        canon = canonical_path(path)
        entry = by_path.get(canon)
        names = entry.get("missing_atoms") if isinstance(entry, dict) else None
        if not isinstance(names, list):
            names = []
        ok_live = isinstance(entry, dict) and entry.get("status") == "ok" and atom_id not in names
        ok_confirmed = canon in confirmed and (entry is None or entry.get("status") in ("blocked", "unreachable"))
        if not (ok_live or ok_confirmed):
            missing.append(atom_id)
    if missing:
        view["failure"] = "; ".join(_missing_line(atom_id, quotes) for atom_id in missing)
        return view
    view["passed"] = True
    return view
