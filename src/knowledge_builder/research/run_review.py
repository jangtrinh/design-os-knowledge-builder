"""Re-fetch every logged capture an atom cites and record which quotes are still on the page.

The command writes review.json. It does not write sources and it does not
spend a call. A page that cannot be fetched is recorded as unreachable.
The verdict is stored; it is not the exit code.
"""

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from knowledge_builder.containment import ContainmentError, atomic_write, require_inside
from knowledge_builder.research.capture_log import canonical_path, load_captures
from knowledge_builder.research.live_sources import live_source_findings
from knowledge_builder.research.review_check import (
    claims_digest,
    decision_state_digest,
    digest_file,
    sources_digest,
)

_VENDOR_PATTERNS = (
    ("anthropic", re.compile(r"(?:^|[^a-z0-9])(?:claude|anthropic)")),
    ("google", re.compile(r"(?:^|[^a-z0-9])(?:gemini|google|antigravity)")),
    ("openai", re.compile(r"(?:^|[^a-z0-9])(?:gpt|codex|openai|(?:o1|o3|o4)(?:$|[^a-z0-9]))")),
    ("xai", re.compile(r"(?:^|[^a-z0-9])(?:grok|xai)")),
    ("meta", re.compile(r"(?:^|[^a-z0-9])(?:llama|meta(?:$|[^a-z0-9]))")),
)


def _vendor_family(runtime):
    lowered = runtime.strip().lower()
    for family, pattern in _VENDOR_PATTERNS:
        if pattern.search(lowered):
            return family
    return None


def register_review(commands):
    parser = commands.add_parser(
        "review",
        help="Re-fetch logged captures and bind review.json to the ledger",
    )
    parser.add_argument("--root", required=True, help="External knowledge repository root")
    parser.add_argument("--id", required=True, help="Run id")
    parser.add_argument("--reviewer", required=True, help="Runtime that performed the review")
    parser.add_argument("--verdict", required=True, choices=("pass", "fail"), help="pass or fail")
    parser.add_argument("--note", default="", help="Optional note stored with the review")
    parser.add_argument(
        "--confirm-version-na",
        action="store_true",
        help="Confirm that version applicability not_applicable is honest",
    )
    parser.add_argument(
        "--confirm-execution-na",
        action="store_true",
        help="Confirm that execution applicability not_applicable is honest",
    )
    parser.add_argument(
        "--confirm-source",
        action="append",
        default=[],
        help="Confirm a blocked or PDF from-file capture path inside _evidence/<id>/ (repeatable)",
    )
    parser.set_defaults(func=cmd_run_review)


def _normalize_confirmed_sources(root, run_id, raw_paths, fail):
    prefix = f"_evidence/{run_id}/"
    run_dir = Path(root) / "_evidence" / run_id
    confirmed = []
    for raw in raw_paths or ():
        if not isinstance(raw, str) or not raw.strip():
            fail("--confirm-source must be a non-empty path inside _evidence/<id>/")
        rel = canonical_path(raw)
        if not rel.startswith(prefix) or ".." in rel.split("/"):
            fail(f"--confirm-source must be inside {prefix}: {raw}")
        target = Path(root) / rel
        if os.path.islink(target) or not target.is_file():
            fail(f"--confirm-source does not name a regular file inside {prefix}: {raw}")
        try:
            require_inside(target, run_dir)
        except ContainmentError as exc:
            fail(f"--confirm-source escapes {prefix}: {exc}")
        if rel not in confirmed:
            confirmed.append(rel)
    return sorted(confirmed)


def cmd_run_review(args):
    from knowledge_builder.research.capture_log import CaptureLogError
    from knowledge_builder.research.run_driver import _fail
    from knowledge_builder.research.run_state import load_run_state

    reviewer = args.reviewer.strip() if isinstance(args.reviewer, str) else ""
    if reviewer == "":
        _fail("reviewer runtime must be non-empty")
    ledger, state = load_run_state(args.root, args.id)
    researcher = state.get("researcher_runtime")
    if isinstance(researcher, str) and researcher.strip():
        if reviewer.casefold() == researcher.strip().casefold():
            _fail("reviewer runtime equals the researcher runtime")
        researcher_family = _vendor_family(researcher)
        reviewer_family = _vendor_family(reviewer)
        if researcher_family and researcher_family == reviewer_family:
            print(
                f"warning: reviewer_runtime and researcher_runtime appear to share vendor family '{researcher_family}'",
                file=sys.stderr,
            )
    confirmed = _normalize_confirmed_sources(args.root, args.id, args.confirm_source, _fail)
    try:
        atoms = ledger.load_atoms()
        rows = load_captures(args.root, args.id)
    except (CaptureLogError, ContainmentError, OSError, UnicodeError, ValueError) as exc:
        _fail(f"unreadable ledger: {exc}")
    sources = live_source_findings(args.root, args.id, rows, atoms)
    run = Path(args.root) / "_evidence" / args.id
    ledger_sha = digest_file(run / "evidence.jsonl")
    captures_sha = digest_file(run / "captures.jsonl")
    state_sha = decision_state_digest(state)
    if ledger_sha is None or captures_sha is None or state_sha is None:
        _fail("unreadable ledger: refusing a symlinked evidence file")
    document = {
        "reviewer_runtime": reviewer,
        "verdict": args.verdict,
        "note": args.note if isinstance(args.note, str) else "",
        "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "ledger_sha256": ledger_sha,
        "captures_sha256": captures_sha,
        "claims_sha256": claims_digest(args.root),
        "sources_sha256": sources_digest(args.root),
        "state_sha256": state_sha,
        "confirm_version_na": args.confirm_version_na is True,
        "confirm_execution_na": args.confirm_execution_na is True,
        "confirmed_sources": confirmed,
        "sources": sources,
    }
    payload = (json.dumps(document, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        atomic_write(run, "review.json", payload)
    except (ContainmentError, OSError) as exc:
        _fail(str(exc))
    print(
        f"decision inputs: version_matched={state.get('is_target_version_matched')} "
        f"version_applicability={state.get('version_applicability')} "
        f"execution_applicability={state.get('execution_applicability')} "
        f"probe_remaining={state.get('has_viable_probe_remaining')} "
        f"is_blocked={state.get('is_blocked')}"
    )
    for row in sources:
        print(f"{row['path']} {row['status']} quotes {row['quotes_found']}/{row['quotes_total']}")
