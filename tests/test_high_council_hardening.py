"""Regression suite for the 5 High Council hardening rulings (Round 1 + Round 2)."""

import hashlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from knowledge_builder.ontology.claim_promote import _into
from knowledge_builder.ontology.claim_publishers import publisher_count
from knowledge_builder.ontology.claim_state import host_of, normal_url
from knowledge_builder.ontology.functions import Context, evidence_age_days
from knowledge_builder.ontology.hosting_hosts import HOSTING_HOSTS, is_hosting_host
from knowledge_builder.ontology.query import QueryError, load_fresh_index, run_query
from knowledge_builder.ontology.schema_yaml import parse_schema_yaml
from knowledge_builder.ontology.source_set import _check_publisher, _set
from knowledge_builder.ontology.action_plan import ActionError, Stage
from knowledge_builder.processors import net_guard, web, web_freeze
from knowledge_builder.processors.page_decoding import _text_codec, decode_page
from knowledge_builder.quote_rules import quote_failure
from knowledge_builder.research.ledger import EvidenceAtom
from knowledge_builder.research.ledger_gate import LedgerGateError, ledger_evaluation_input
from knowledge_builder.research.live_sources import live_source_findings
from knowledge_builder.research.review_check import (
    _separated,
    claims_digest,
    decision_state_digest,
    digest_file,
    sources_digest,
    stale_reason,
)
from knowledge_builder.research.saturation import measure_rounds
from knowledge_builder.research.stopping_gate import TerminationState, evaluate_stopping_gate
from tests.capture_support import FETCHED, append_capture, append_saturation_rounds, run_review
from tests.pack_support import PackCase, add_atom, scaffold_root, write_claim, write_document, write_source
from tests.test_ontology_support import run_cli

Q1 = "First distinct observation holds across the measured sample."
Q2 = "Second distinct observation holds across the measured sample."
Q3 = "Third distinct observation holds across the measured sample."
Q4 = "Fourth distinct observation holds across the measured sample."
Q5 = "Fifth distinct observation holds across the measured sample."
SKILL_DIR = Path(__file__).resolve().parents[1] / "skills" / "es-knowledge-forge"


def _mk_atom(aid, rnd, quote, *, source_uri="_evidence/r1/sources/a.txt", digest="a" * 64, kind="FACT", meta=None):
    return EvidenceAtom(
        id=aid,
        run_id="r1",
        claim_type=kind,
        statement=f"stmt {aid}",
        source_uri=source_uri,
        source_digest=digest,
        captured_at=FETCHED,
        confidence="HIGH",
        verified_by_code=False,
        metadata={"round": rnd, **(meta or {})},
        quote=quote,
    )


def _sha(data):
    return hashlib.sha256(data).hexdigest()


class TestSaturationAndPureRecompute(unittest.TestCase):
    def test_l01_spoofed_state_saturation_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "_evidence" / "r1"
            (run / "sources").mkdir(parents=True)
            data = f"{Q1}\n".encode()
            rel = "_evidence/r1/sources/a.txt"
            (root / rel).write_bytes(data)
            digest = _sha(data)
            append_capture(root, rel, digest, origin="fetched", url="https://a.example/page", run="r1")
            atom = _mk_atom("a1", 1, Q1, source_uri=rel, digest=digest, meta={"claim": "c1"})
            (run / "evidence.jsonl").write_text(atom.to_jsonl() + "\n", encoding="utf-8")
            state = {
                "run_id": "r1",
                "round": 4,
                "remaining_budget_calls": 5,
                "required_claim_ids": ["c1"],
                "minimum_independent_sources": 1,
                "consecutive_low_delta_rounds": 99,
                "last_weighted_delta": 0.0,
                "has_viable_probe_remaining": False,
                "is_target_version_matched": True,
                "researcher_runtime": "researcher-a",
            }
            (run / "state.json").write_text(json.dumps(state), encoding="utf-8")
            ev = ledger_evaluation_input(root, "r1")
            self.assertEqual(ev.consecutive_low_delta_rounds, 0)
            self.assertIsNone(ev.last_weighted_delta)
            decision = evaluate_stopping_gate(ev)
            self.assertEqual(decision.state, TerminationState.DEEPEN)
            self.assertFalse(decision.saturation_passed)

    def test_l02_repeated_single_quote_round_resets_streak(self):
        atoms = [
            _mk_atom(f"b{i}", 1, q) for i, q in enumerate((Q1, Q2, Q3, Q4, Q5), 1)
        ] + [
            _mk_atom(f"r2-{i}", 2, Q1) for i in range(1, 6)
        ]
        _rows, trailing, _last = measure_rounds(atoms)
        self.assertEqual(trailing, 0)

    def test_r2_d02_large_baseline_cannot_dilute_all_novel_round(self):
        baseline = [_mk_atom(f"b{i}", 1, f"Baseline sentence number {i} across the measured sample.") for i in range(250)]
        round2 = [_mk_atom(f"n{i}", 2, f"Brand new sentence number {i} across the measured sample.") for i in range(5)]
        rows, trailing, last = measure_rounds(baseline + round2)
        self.assertAlmostEqual(last, 5 / 250)
        self.assertEqual(rows[1][4], 5 / 250)
        self.assertEqual(trailing, 0)

    def test_r2_g_f12_invalid_round_metadata_rejected_at_gate(self):
        for bad_meta in ({"round": "2"}, {"round": 0}, {"round": True}, {"round": 1.5}):
            with self.subTest(meta=bad_meta), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                run = root / "_evidence" / "r1"
                run.mkdir(parents=True)
                atom = _mk_atom("a1", 1, Q1, meta=bad_meta)
                (run / "evidence.jsonl").write_text(atom.to_jsonl() + "\n", encoding="utf-8")
                (run / "state.json").write_text(json.dumps({
                    "run_id": "r1",
                    "required_claim_ids": ["c1"],
                    "minimum_independent_sources": 1,
                }), encoding="utf-8")
                with self.assertRaises(LedgerGateError):
                    ledger_evaluation_input(root, "r1")


class TestReviewBindingAndExecutionProof(unittest.TestCase):
    def test_l06_reviewer_separation_is_casefolded(self):
        self.assertFalse(_separated({"reviewer_runtime": "Researcher-A"}, {"researcher_runtime": "researcher-a"}))
        self.assertTrue(_separated({"reviewer_runtime": "Reviewer-B"}, {"researcher_runtime": "researcher-a"}))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, _out, err = run_cli(["knowledge-builder", "run", "init", "--root", str(root), "--id", "r1", "--budget", "3", "--researcher", "Researcher-A"])
            self.assertEqual(code, 0, err)
            code, _out, err = run_cli(["knowledge-builder", "run", "review", "--root", str(root), "--id", "r1", "--reviewer", "researcher-a", "--verdict", "pass"])
            self.assertEqual(code, 1)
            self.assertIn("equals the researcher runtime", err)

    def test_l04_decision_state_and_sources_digests_bind_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scaffold_root(root)
            run = root / "_evidence" / "r1"
            (run / "sources").mkdir(parents=True, exist_ok=True)
            (run / "evidence.jsonl").write_text("", encoding="utf-8")
            (run / "captures.jsonl").write_text("", encoding="utf-8")
            state = {
                "run_id": "r1",
                "required_claim_ids": ["c1"],
                "minimum_independent_sources": 2,
                "is_target_version_matched": False,
                "version_applicability": "applicable",
                "version_reason": None,
                "execution_applicability": "applicable",
                "execution_reason": None,
                "has_viable_probe_remaining": True,
                "is_blocked": False,
                "block_reason": None,
                "researcher_runtime": "researcher-a",
            }
            (run / "state.json").write_text(json.dumps(state), encoding="utf-8")
            review = {
                "reviewer_runtime": "reviewer-b",
                "verdict": "pass",
                "note": "",
                "reviewed_at": FETCHED,
                "ledger_sha256": digest_file(run / "evidence.jsonl"),
                "captures_sha256": digest_file(run / "captures.jsonl"),
                "claims_sha256": claims_digest(root),
                "sources_sha256": sources_digest(root),
                "state_sha256": decision_state_digest(state),
                "confirm_version_na": False,
                "confirm_execution_na": False,
                "sources": [],
            }
            self.assertIsNone(stale_reason(review, root, "r1", state=state))
            changed = dict(state, is_target_version_matched=True)
            (run / "state.json").write_text(json.dumps(changed), encoding="utf-8")
            self.assertIn("state.json decision inputs changed", stale_reason(review, root, "r1"))
            (run / "state.json").write_text(json.dumps(state), encoding="utf-8")
            (root / "ontology.yaml").write_text((root / "ontology.yaml").read_text(encoding="utf-8") + "\n", encoding="utf-8")
            self.assertIn("sources or ontology.yaml changed", stale_reason(review, root, "r1"))

    def test_l03_execution_proof_rejects_missing_or_command_quote(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "_evidence" / "r1"
            (run / "sources").mkdir(parents=True)
            cmd = ["echo", "echo echoing the exact command output line right now"]
            cmd_str = "echo 'echo echoing the exact command output line right now'"
            rel = "_evidence/r1/sources/e.txt"
            body = f"Command: {cmd_str}\nExit: 0\n\necho echoing the exact command output line right now\n{Q1}\n".encode()
            (root / rel).write_bytes(body)
            digest = _sha(body)
            append_capture(root, rel, digest, origin="executed", command=cmd, exit_code=0, run="r1")
            state = {"run_id": "r1", "required_claim_ids": ["c1"], "minimum_independent_sources": 1, "researcher_runtime": "r-a"}
            (run / "state.json").write_text(json.dumps(state), encoding="utf-8")

            # Quote missing -> rejected
            atom_no_quote = _mk_atom("e1", 1, None, source_uri=rel, digest=digest, meta={"command": cmd_str})
            (run / "evidence.jsonl").write_text(atom_no_quote.to_jsonl() + "\n", encoding="utf-8")
            self.assertFalse(ledger_evaluation_input(root, "r1").has_execution_proof)

            # Quote contained in logged command -> rejected
            atom_echo = _mk_atom("e2", 1, "echo echoing the exact command output line right now", source_uri=rel, digest=digest, meta={"command": cmd_str})
            (run / "evidence.jsonl").write_text(atom_echo.to_jsonl() + "\n", encoding="utf-8")
            self.assertFalse(ledger_evaluation_input(root, "r1").has_execution_proof)

            # Non-command output quote -> accepted
            atom_ok = _mk_atom("e3", 1, Q1, source_uri=rel, digest=digest, meta={"command": cmd_str})
            (run / "evidence.jsonl").write_text(atom_ok.to_jsonl() + "\n", encoding="utf-8")
            self.assertTrue(ledger_evaluation_input(root, "r1").has_execution_proof)

    def test_l_d1_same_body_same_host_two_stems_count_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "_evidence" / "r1"
            (run / "sources").mkdir(parents=True)
            data = f"Source-URL: https://example.org/p\nFetched: {FETCHED}\n\n{Q1}\n".encode()
            for stem in ("one", "two"):
                rel = f"_evidence/r1/sources/{stem}.txt"
                (root / rel).write_bytes(data)
                append_capture(root, rel, _sha(data), origin="fetched", url="https://example.org/p", run="r1")
            atoms = [
                _mk_atom("a1", 1, Q1, source_uri="_evidence/r1/sources/one.txt", digest=_sha(data)),
                _mk_atom("a2", 1, Q1, source_uri="_evidence/r1/sources/two.txt", digest=_sha(data)),
            ]
            (run / "evidence.jsonl").write_text("".join(a.to_jsonl() + "\n" for a in atoms), encoding="utf-8")
            (run / "state.json").write_text(json.dumps({"run_id": "r1", "required_claim_ids": ["c1"], "minimum_independent_sources": 2}), encoding="utf-8")
            self.assertEqual(ledger_evaluation_input(root, "r1").independent_sources_count, 1)


class TestNetGuardDecodingAndQuoteRules(unittest.TestCase):
    def test_r2_d04_ssrf_blocks_private_loopback_mapped_and_file_scheme(self):
        for addr in (
            ("127.0.0.1", 80),
            ("10.0.0.1", 80),
            ("169.254.169.254", 80),
            ("100.64.0.1", 80),
            ("::ffff:127.0.0.1", 80),
            ("::1", 80),
        ):
            with self.subTest(addr=addr), patch("knowledge_builder.processors.net_guard.socket.getaddrinfo", return_value=[(0, 0, 0, "", addr)]):
                with self.assertRaises(ValueError):
                    net_guard.validate_public_url("http://evil.example/page")
        with self.assertRaises(ValueError):
            web.process_web("file:///etc/passwd")
        handler = web_freeze._HttpOnlyRedirect()
        with patch("knowledge_builder.processors.net_guard.socket.getaddrinfo", return_value=[(0, 0, 0, "", ("127.0.0.1", 80))]):
            with self.assertRaises(web_freeze.FreezeError):
                handler.redirect_request(None, None, 302, "Found", {}, "http://rebind.example/secret")

    def test_r2_d07_plain_text_from_file_preserves_generics(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, _out, err = run_cli(["knowledge-builder", "run", "init", "--root", str(root), "--id", "r1", "--budget", "3"])
            self.assertEqual(code, 0, err)
            txt = root / "paper.txt"
            content = "Generic signatures like Vec<String> and Result<T, E> must survive verbatim. " * 4
            txt.write_text(content, encoding="utf-8")
            rel, _sha_val, _chars = web_freeze.freeze_web_source("https://example.org/paper.pdf", root, "r1", "paper", from_file=txt)
            saved = (root / rel).read_text(encoding="utf-8")
            self.assertIn("Vec<String>", saved)
            self.assertIn("Result<T, E>", saved)

    def test_r2_d08_and_r2_g_f8_decoding_hardening(self):
        for bad in ("unicode_escape", "raw_unicode_escape", "punycode", "idna", "hz"):
            with self.subTest(codec=bad):
                self.assertIsNone(_text_codec(bad))
        self.assertEqual(_text_codec("mac_roman"), "mac-roman")
        with self.assertRaises(ValueError) as caught:
            decode_page(b"\xef\xbb\xbf%PDF-1.7\nbinary")
        self.assertIn("pdftotext", str(caught.exception))
        spoof = b"<html><body><p>Hello world \x00 utf8 text here</p></body></html>"
        self.assertIn("Hello world", decode_page(spoof, "text/html; charset=utf-16"))

    def test_quote_word_boundary_and_negation_prefix(self):
        self.assertIsNotNone(quote_failure("The unsafe option breaks in production every single day.", "safe option breaks in production every single day"))
        self.assertIsNotNone(quote_failure("This feature does not hold true across the measured range.", "hold true across the measured range"))
        self.assertIsNotNone(quote_failure("Nó không chạy đúng trên mọi hệ thống thực tế.", "chạy đúng trên mọi hệ thống thực tế"))
        self.assertIsNone(quote_failure("This feature does not hold true here. This feature will hold true across the measured range.", "hold true across the measured range"))


class TestLiveSourcesAndConfirmSource(unittest.TestCase):
    def test_r2_g_f9_duplicate_rows_use_last_row(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "_evidence/r1/sources/a.txt"
            path = root / rel
            path.parent.mkdir(parents=True)
            data = f"{Q1}\n".encode()
            path.write_bytes(data)
            digest = _sha(data)
            rows = [
                {"path": rel, "sha256": digest, "origin": "fetched", "url": "https://old.example/a"},
                {"path": rel, "sha256": digest, "origin": "fetched", "url": "https://new.example/a"},
            ]
            atoms = [_mk_atom("a1", 1, Q1, source_uri=rel, digest=digest)]
            seen = []

            def fake_fetch(url):
                seen.append(url)
                return f"<html><body><p>{Q1}</p></body></html>"

            with patch("knowledge_builder.research.live_sources.fetch_html", fake_fetch):
                findings = live_source_findings(root, "r1", rows, atoms)
            self.assertEqual(seen, ["https://new.example/a"])
            self.assertEqual(findings[0]["url"], "https://new.example/a")

    def test_r2_d06_blocked_from_file_requires_confirm_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            run = root / "_evidence" / "r1"
            (run / "sources").mkdir(parents=True)
            rel = "_evidence/r1/sources/a.txt"
            data = f"Source-URL: https://blocked.example/paper.pdf\nFetched: {FETCHED}\n\n{Q1}\n".encode()
            (root / rel).write_bytes(data)
            digest = _sha(data)
            append_capture(root, rel, digest, origin="from-file", url="https://blocked.example/paper.pdf", run="r1")
            atom = _mk_atom("a1", 1, Q1, source_uri=rel, digest=digest, meta={"claim": "c1"})
            (run / "evidence.jsonl").write_text(atom.to_jsonl() + "\n", encoding="utf-8")
            append_saturation_rounds(root, "r1")
            state = {
                "run_id": "r1", "round": 4, "remaining_budget_calls": 4,
                "required_claim_ids": ["c1"], "minimum_independent_sources": 1,
                "is_target_version_matched": True, "execution_applicability": "not_applicable",
                "execution_reason": "paper only", "has_viable_probe_remaining": False,
                "researcher_runtime": "researcher-a",
            }
            (run / "state.json").write_text(json.dumps(state), encoding="utf-8")

            def blocked_fetch(url):
                raise web_freeze.FreezeError(f"could not fetch {url}: HTTP Error 403: Forbidden (site blocks automated fetch)")

            with patch("knowledge_builder.research.live_sources.fetch_html", blocked_fetch):
                code, _out, err = run_cli(["knowledge-builder", "run", "review", "--root", str(root), "--id", "r1", "--reviewer", "reviewer-b", "--verdict", "pass", "--confirm-execution-na"])
            self.assertEqual(code, 0, err)
            written = json.loads((run / "review.json").read_text(encoding="utf-8"))
            self.assertEqual(written["sources"][0]["status"], "blocked")
            ev_unconfirmed = ledger_evaluation_input(root, "r1")
            self.assertFalse(ev_unconfirmed.independent_review_passed)
            self.assertEqual(ev_unconfirmed.independent_sources_count, 0)

            with patch("knowledge_builder.research.live_sources.fetch_html", blocked_fetch):
                code, _out, err = run_cli([
                    "knowledge-builder", "run", "review", "--root", str(root), "--id", "r1",
                    "--reviewer", "reviewer-b", "--verdict", "pass", "--confirm-execution-na",
                    "--confirm-source", rel,
                ])
            self.assertEqual(code, 0, err)
            ev_confirmed = ledger_evaluation_input(root, "r1")
            self.assertTrue(ev_confirmed.independent_review_passed)
            self.assertEqual(ev_confirmed.independent_sources_count, 1)

            # A live 200 "ok" response without the quote is NOT rescued by --confirm-source
            with patch("knowledge_builder.research.live_sources.fetch_html", return_value="<html><body><p>different page words without the cited quote.</p></body></html>"):
                ev_contradicted = ledger_evaluation_input(root, "r1", recheck=True)
            self.assertFalse(ev_contradicted.independent_review_passed)


class TestOntologyAndCoreBugFixes(PackCase):
    def test_l08_and_r2_g_f10_hosting_and_url_normalization(self):
        for host in ("medium.com", "substack.com", "zenodo.org", "biorxiv.org", "medrxiv.org", "reddit.com", "wikipedia.org", "gitlab.com", "bitbucket.org", "pastebin.com"):
            self.assertIn(host, HOSTING_HOSTS)
            self.assertTrue(is_hosting_host(host))
            self.assertTrue(is_hosting_host(f"Sub.{host.upper()}."))
        self.assertEqual(host_of("HTTPS://WWW.GitHub.COM./o/r"), "github.com")
        self.assertEqual(normal_url("HTTPS://Example.COM./a/"), "https://example.com/a")

    def test_r2_d05_source_set_and_publisher_dedup(self):
        with self.assertRaises(ActionError):
            _check_publisher("git\u200bhub.com.")
        with self.assertRaises(ActionError):
            _check_publisher("https://github.com/org/repo")
        scaffold_root(self.root)
        a1 = add_atom(self.root, "a1", "p1", Q1, url="https://one.example/a", run="r1")
        rel2 = "_evidence/r1/sources/p2.txt"
        (self.root / rel2).write_bytes((self.root / a1["source_uri"]).read_bytes())
        d2 = _sha((self.root / rel2).read_bytes())
        append_capture(self.root, rel2, d2, origin="fetched", url="https://two.example/b", run="r1")
        write_source(self.root, "s1", a1["source_uri"], a1["source_digest"], publisher="Acme\u200b.")
        write_source(self.root, "s2", rel2, d2, publisher="Other Org")
        write_claim(self.root, "c1", "s1", a1["source_uri"], Q1, atom="a1", run="r1")
        write_claim(self.root, "c2", "s2", rel2, Q1, atom="a2", run="r1")
        self.assertEqual(publisher_count(self.root, "r1", ["a1", "a2"]), 1)

        # local: source cannot change kind away from first-party
        local_src = SimpleNamespace(id="loc", rel="sources/loc.md", object_type="source", data={"url": "local:_evidence/r1/sources/out.txt", "kind": "first-party"})
        graph = SimpleNamespace(get=lambda ident: local_src if ident == "loc" else None)
        onto = SimpleNamespace(
            implements=lambda t, iface: True,
            declared_properties=lambda t: {"kind": {"values": ["official", "first-party"]}},
        )
        with self.assertRaises(ActionError):
            _set(onto, graph, Stage(self.root, graph), {"source": "loc", "kind": "official"})

    def test_r2_d10_core_bug_fixes(self):
        # 1. query rejects malformed index.json and unknown --fields on 0 matches
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "index.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(QueryError):
            load_fresh_index(self.root)
        scaffold_root(self.root)
        code, _out, err = run_cli(["knowledge-builder", "index", "--root", str(self.root)])
        self.assertEqual(code, 0, err)
        with self.assertRaises(QueryError):
            run_query(self.root, status="nonexistent-status", fields="no_such_field")

        # 2. schema_yaml strips inline comments and handles -   key: val
        parsed = parse_schema_yaml(
            'title: "hash # kept" # trailing comment\n'
            'url: https://example.org/#frag # comment\n'
            'items:\n'
            '  -   name: alpha # item comment\n'
            '      count: 1\n'
        )
        self.assertEqual(parsed["title"], "hash # kept")
        self.assertEqual(parsed["url"], "https://example.org/#frag")
        self.assertEqual(parsed["items"], [{"name": "alpha", "count": "1"}])

        # 3. functions.evidence_age_days returns None for missing file or future timestamp
        future_claim = SimpleNamespace(
            id="cf",
            data={"evidence": [{"source": "sf"}]},
            links_out=lambda: [("supported-by", "sf")],
        )
        future_file = self.root / "present.txt"
        future_file.write_text("present\n", encoding="utf-8")
        future_src = SimpleNamespace(
            id="sf",
            data={"captures": [{"evidence_uri": "present.txt", "fetched": "2099-01-01T00:00:00Z"}]},
            links_out=lambda: [],
        )
        missing_src = SimpleNamespace(
            id="sm",
            data={"captures": [{"evidence_uri": "missing.txt", "fetched": "2026-01-01T00:00:00Z"}]},
            links_out=lambda: [],
        )
        g_future = SimpleNamespace(
            get=lambda i: {"cf": future_claim, "sf": future_src}.get(i),
            all=[future_claim, future_src],
        )
        g_missing = SimpleNamespace(
            get=lambda i: {"sm": missing_src}.get(i),
            all=[missing_src],
        )
        self.assertIsNone(evidence_age_days(Context(self.root, g_future), "cf"))
        self.assertIsNone(evidence_age_days(Context(self.root, g_missing), "sm"))

        # 4. claim_promote._into handles None atom_ids / link_types / evidence
        a1 = add_atom(self.root, "a1", "p1", Q1, url="https://one.example/a", run="r1")
        write_source(self.root, "s1", a1["source_uri"], a1["source_digest"], publisher="one.example")
        write_claim(self.root, "c1", "s1", a1["source_uri"], Q1, atom="a1", run="r1")
        claim_path = self.root / "claims" / "c1.md"
        claim_text = claim_path.read_text(encoding="utf-8")
        claim_path.write_text(claim_text.replace('  - link_type: "supported-by"\n    target_id: "s1"\n', ""), encoding="utf-8")
        claim_obj = SimpleNamespace(rel="claims/c1.md", data={"status": "active", "claim_type": "FACT", "atom_ids": None, "link_types": None, "evidence": None})
        state = SimpleNamespace(
            claims={"c1": claim_obj},
            sources={"s1": SimpleNamespace(rel="sources/s1.md", data={"url": "https://one.example/a", "captures": [{"evidence_uri": a1["source_uri"], "sha256": a1["source_digest"]}]})},
            source_for_url=lambda _u: "s1",
            promoted={},
        )
        atom_obj = _mk_atom("a2", 1, Q1, source_uri=a1["source_uri"], digest=a1["source_digest"])
        stage = Stage(self.root, SimpleNamespace(get=lambda _i: None))
        _into(self.root, state, stage, "r1", atom_obj, {"into": "c1"})
        self.assertEqual(claim_obj.data["atom_ids"], ["a2"])
        self.assertEqual(len(claim_obj.data["evidence"]), 1)
        self.assertEqual(claim_obj.data["link_types"], [{"link_type": "supported-by", "target_id": "s1"}])

    def test_validate_rejects_bare_review_and_unpromoted_contradiction(self):
        sys.path.insert(0, str(SKILL_DIR))
        import validate as val_mod

        scaffold_root(self.root)
        run = self.root / "_evidence" / "r1"
        (run / "sources").mkdir(parents=True, exist_ok=True)
        (run / "state.json").write_text(json.dumps({"run_id": "r1", "researcher_runtime": "researcher-a"}), encoding="utf-8")
        (run / "review.json").write_text(json.dumps({"passed": True, "reviewer_runtime": "reviewer-b"}), encoding="utf-8")
        self.assertTrue(val_mod.review_failures(self.root, "r1"))

        contra = _mk_atom("cx1", 1, Q1, kind="CONTRADICTION")
        (run / "evidence.jsonl").write_text(contra.to_jsonl() + "\n", encoding="utf-8")
        self.assertTrue(any("cx1" in line for line in val_mod.contradiction_failures(self.root, "r1")))
        (run / "state.json").write_text(json.dumps({
            "run_id": "r1",
            "researcher_runtime": "researcher-a",
            "resolutions": [{"atom": "cx1", "reason": "scope differs"}],
        }), encoding="utf-8")
        self.assertEqual(val_mod.contradiction_failures(self.root, "r1"), [])


if __name__ == "__main__":
    unittest.main()
