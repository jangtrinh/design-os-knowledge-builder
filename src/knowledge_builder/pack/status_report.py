"""pack status: one report dict for a pack root. Reads only; the CLI renders it as text or JSON."""

from pathlib import Path
import stat

from knowledge_builder.containment import ContainmentError
from knowledge_builder.ontology.action_log import rejected_count
from knowledge_builder.ontology.cited_paths import resolve_inside
from knowledge_builder.ontology.near_dup import near_duplicate_pairs
from knowledge_builder.ontology.objects import load_graph
from knowledge_builder.ontology.schema import OntologyError, load_ontology
from knowledge_builder.pack import graph_counts
from knowledge_builder.pack.init_pack import PackError, read_pack
from knowledge_builder.pack.publisher_kinds import publisher_kind_conflicts
from knowledge_builder.quote_rules import capture_body
from knowledge_builder.research.ledger import AtomicResearchLedger
from knowledge_builder.research.ledger_gate import LedgerGateError, _run_dir, ledger_evaluation_input
from knowledge_builder.research.saturation import backfill_count, cited_quotes, measure_rounds, uncited_novel_by_round
from knowledge_builder.research.stopping_gate import evaluate_stopping_gate
from knowledge_builder.verify import verify_root


def load_pack(root):
    root = Path(root).expanduser().resolve()
    try:
        ontology = load_ontology(root)
    except OntologyError as exc:
        raise PackError(str(exc)) from exc
    if ontology is None:
        raise PackError(f"{root} has no ontology.yaml: not an ontology-first pack (run `pack init` on a new root)")
    return root, ontology, load_graph(root)


def gate_report(root, run, *, recheck=False):
    if not run:
        return {"decision": None, "reason": "no run: pass --run or add pack.json", "hard_gates_passed": None, "saturation_passed": None, "review_stale": False}, []
    try:
        evaluation = ledger_evaluation_input(root, run, recheck=recheck)
        decision = evaluate_stopping_gate(evaluation)
    except (LedgerGateError, ContainmentError, OSError, ValueError) as exc:
        return {"decision": None, "reason": f"not evaluated: {exc}", "hard_gates_passed": None, "saturation_passed": None, "review_stale": False}, []
    lines = list(getattr(evaluation, "recheck_lines", ()) or ())
    return {"decision": decision.state.value, "reason": decision.reason,
            "hard_gates_passed": decision.hard_gates_passed, "saturation_passed": decision.saturation_passed,
            "review_stale": bool(getattr(evaluation, "review_stale", False))}, lines


def ledger_report(root, run, promoted):
    """(unpromoted atom count or None, saturation dict or None).

    The ledger class creates the run directory, so an unknown run stops here: a report writes nothing.
    """
    if not run:
        return None, None
    try:
        if not _run_dir(root, run).is_dir():
            return None, None
        atoms = AtomicResearchLedger(run, base_dir=root / "_evidence").load_atoms()
    except (LedgerGateError, ContainmentError, OSError, ValueError, TypeError):
        return None, None
    cited = cited_quotes(root)
    rows, trailing, last = measure_rounds(atoms, cited)
    uncited_by_round = uncited_novel_by_round(atoms, cited)
    saturation = {
        "rounds": [{"round": r, "atoms": n, "novel": novel, "before": before, "delta": delta} for r, n, novel, before, delta in rows],
        "consecutive_low_delta_rounds": trailing,
        "last_weighted_delta": last,
        "material": True,
        "backfill_atoms": backfill_count(atoms),
        "uncited_novel_atoms": sum(uncited for uncited, _total in uncited_by_round.values()),
    }
    return len([a for a in atoms if (run, a.id) not in promoted]), saturation


def extra_runs_report(root, primary_run, promoted):
    """Non-symlink run directories under _evidence/ (other than primary_run) with evidence.jsonl or claim references."""
    evidence = Path(root) / "_evidence"
    if evidence.is_symlink() or not evidence.is_dir():
        return []
    referenced = {r for r, _a in promoted if isinstance(r, str) and r}
    found = []
    for child in sorted(evidence.iterdir(), key=lambda p: p.name):
        if child.name == primary_run or child.is_symlink() or not child.is_dir():
            continue
        ledger_file = child / "evidence.jsonl"
        ledger_symlink = ledger_file.is_symlink()
        has_ledger = ledger_file.is_file() and not ledger_symlink
        if not has_ledger and child.name not in referenced:
            continue
        if ledger_symlink:
            found.append({"run": child.name, "atoms": None, "unpromoted_atoms": None})
            continue
        if not has_ledger:
            found.append({"run": child.name, "atoms": 0, "unpromoted_atoms": 0})
            continue
        try:
            atoms = AtomicResearchLedger(child.name, base_dir=evidence).load_atoms()
        except (ContainmentError, OSError, ValueError, TypeError):
            found.append({"run": child.name, "atoms": None, "unpromoted_atoms": None})
            continue
        unpromoted = sum(1 for a in atoms if (child.name, a.id) not in promoted)
        found.append({"run": child.name, "atoms": len(atoms), "unpromoted_atoms": unpromoted})
    return found


def near_duplicate_captures(root, ontology, graph, run):
    """Pairs of claim-referenced or run-source captures that are exact or near duplicates."""
    root_resolved = Path(root).expanduser().resolve()
    uris = {
        e.get("evidence_uri").strip()
        for claim in graph_counts.of_interface(ontology, graph, "evidence-claim")
        for e in claim.data.get("evidence") or []
        if isinstance(e, dict) and isinstance(e.get("evidence_uri"), str) and e.get("evidence_uri").strip()
    }
    if isinstance(run, str) and run not in {"", ".", ".."} and "/" not in run and "\\" not in run:
        evidence = root_resolved / "_evidence"
        run_dir = evidence / run
        sources_dir = run_dir / "sources"
        if (
            not evidence.is_symlink() and evidence.is_dir()
            and not run_dir.is_symlink() and run_dir.is_dir()
            and not sources_dir.is_symlink() and sources_dir.is_dir()
        ):
            for entry in sorted(sources_dir.iterdir(), key=lambda p: p.name):
                if entry.suffix.lower() != ".txt" or entry.is_symlink():
                    continue
                if stat.S_ISREG(entry.lstat().st_mode):
                    uris.add(entry.relative_to(root_resolved).as_posix())
    bodies = {}
    for uri in sorted(uris):
        if uri.lower().startswith("file:") or uri.startswith(("/", "\\")) or Path(uri).is_absolute():
            continue
        raw_path = root_resolved / uri
        if raw_path.is_symlink():
            continue
        path = resolve_inside(root_resolved, uri)
        if path is None or path.is_symlink() or not path.is_file():
            continue
        canon = path.relative_to(root_resolved).as_posix()
        if canon in bodies:
            continue
        try:
            bodies[canon] = capture_body(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError):
            continue
    return [{"a": a, "b": b, "containment": round(score, 2)} for a, b, score in near_duplicate_pairs(bodies)]


def build_status(root, run=None, *, recheck=False):
    root, ontology, graph = load_pack(root)
    meta = read_pack(root)
    run = run or meta.get("run")
    _files, _anchors, failures, derived = verify_root(root, claims=True)
    promoted = {
        (e.get("run"), e.get("atom"))
        for claim in graph_counts.of_interface(ontology, graph, "evidence-claim")
        for e in claim.data.get("evidence") or [] if isinstance(e, dict)
    }
    unpromoted, saturation = ledger_report(root, run, promoted)
    gate, recheck_lines = gate_report(root, run, recheck=recheck)
    report = {
        "root": str(root),
        "topic": meta.get("topic"),
        "run": run,
        "objects": graph_counts.object_counts(graph),
        "claims": graph_counts.claim_figures(root, ontology, graph),
        **graph_counts.coverage(ontology, graph),
        "unpromoted_atoms": unpromoted,
        "extra_runs": extra_runs_report(root, run, promoted),
        "rejected_actions": rejected_count(root),
        "derived_blocks": derived,
        "deprecated_claims_cited": graph_counts.deprecated_cited(ontology, graph),
        "publisher_kind_conflicts": publisher_kind_conflicts(ontology, graph),
        "near_duplicate_captures": near_duplicate_captures(root, ontology, graph, run),
        "verify": {"failures": len(failures)},
        "gate": gate,
        "saturation": saturation,
    }
    if recheck_lines:
        report["recheck_lines"] = recheck_lines
    return report
