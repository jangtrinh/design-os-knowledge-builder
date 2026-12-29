"""C-A8: pack init / status / check."""

import json
import unittest
from pathlib import Path

from knowledge_builder.ontology.actions import run_action
from tests.pack_support import PackCase, add_atom, write_document
from tests.test_ontology_support import run_cli


def pack(*args):
    return run_cli(["knowledge-builder", "pack", *args])


class PackInitCase(PackCase):
    def init(self, *extra):
        return pack("init", "--root", str(self.root), "--topic", "Demo Topic", "--run", "demo-1", *extra)

    def add_atoms(self):
        add_atom(self.root, "a1", "p1", "First fact holds.", url="https://one.example/a", run="demo-1", extra={"round": 1, "novel": True})
        add_atom(self.root, "a2", "p2", "Second fact holds.", url="https://two.example/b", run="demo-1", extra={"round": 1, "novel": True})
        add_atom(self.root, "a3", "p3", "Third fact holds.", url="https://three.example/c", run="demo-1", extra={"round": 2, "novel": True})


class TestInit(PackInitCase):
    def test_scaffolds_the_root(self):
        code, out, err = self.init("--require", "c-one", "--require", "c-two", "--budget", "40")
        self.assertEqual(code, 0, out + err)
        for rel in ("ontology.yaml", "pack.json", ".gitignore", "claims", "sources", "_templates/claim.md.tmpl", "_templates/concept.md.tmpl",
                    "_evidence/demo-1/state.json", "_evidence/demo-1/evidence.jsonl", "_evidence/demo-1/sources"):
            self.assertTrue((self.root / rel).exists(), rel)
        self.assertEqual(
            self.read(".gitignore").splitlines(),
            ["_actions/.lock", "_actions/.root.lock", "_evidence/*/evidence.jsonl.lock"],
        )
        state = json.loads(self.read("_evidence/demo-1/state.json"))
        self.assertEqual((state["required_claim_ids"], state["budget_total"]), (["c-one", "c-two"], 40))
        self.assertEqual(json.loads(self.read("pack.json")), {"topic": "Demo Topic", "run": "demo-1"})
        self.assertEqual(self.verify(), [])

    def test_starter_yaml_is_copied_byte_for_byte(self):
        self.init()
        starter = Path(__file__).resolve().parent.parent / "src" / "knowledge_builder" / "templates" / "ontology.starter.yaml"
        self.assertEqual(self.read("ontology.yaml"), starter.read_text())

    def test_refuses_a_non_empty_root_and_changes_nothing(self):
        self.root.mkdir()
        (self.root / "keep.txt").write_text("mine")
        code, out, err = self.init()
        self.assertEqual(code, 1)
        self.assertIn("not empty", err)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["keep.txt"])

    def test_accepts_an_existing_empty_root_and_derives_the_default_run(self):
        self.root.mkdir()
        code, out, err = pack("init", "--root", str(self.root), "--topic", "Demo Topic")
        self.assertEqual(code, 0, out + err)
        run = json.loads(self.read("pack.json"))["run"]
        self.assertRegex(run, r"^demo-topic-\d{6}$")
        self.assertTrue((self.root / "_evidence" / run / "state.json").is_file())

    def test_bad_run_id_leaves_an_empty_root_behind(self):
        code, out, err = pack("init", "--root", str(self.root), "--topic", "T", "--run", "a/b")
        self.assertEqual(code, 1)
        self.assertEqual(list(self.root.iterdir()) if self.root.exists() else [], [])


class TestDocumentTemplates(PackInitCase):
    def test_every_document_type_can_be_created_from_its_packaged_template(self):
        self.init()
        self.add_atoms()
        for kind in ("concept", "guide", "comparison", "decision-record"):
            code, out, err = run_cli([
                "knowledge-builder", "action", "create-object", "--root", str(self.root), "--param", f"id=doc-{kind}",
                "--param", f"object_type={kind}", "--param", "domain=demo", "--param", "title=T", "--param", "description=D",
                "--param", "when=w", "--param", "source=_evidence/demo-1/sources/p1.txt",
            ])
            self.assertEqual(code, 0, out + err)
        self.assertEqual(self.verify(claims=False), [])


class TestStatusAndCheck(PackInitCase):
    def setUp(self):
        super().setUp()
        self.init()
        self.add_atoms()
        run_action(self.root, "promote-claim", {"atom": "a1", "kind": "official", "id": "claim-one"})
        run_action(self.root, "promote-claim", {"atom": "a2", "kind": "vendor", "id": "claim-two"})
        write_document(self.root, "doc-1", ["claim-one"], ["First fact holds.", "<!-- ease:claim id=claim-one -->", "", "Derived: plain synthesis."],
                       "_evidence/demo-1/sources/p1.txt", self.sha("p1"))

    def sha(self, stem):
        import hashlib
        return hashlib.sha256((self.root / f"_evidence/demo-1/sources/{stem}.txt").read_bytes()).hexdigest()

    def status(self):
        code, out, err = pack("status", "--root", str(self.root), "--json")
        self.assertEqual(code, 0, out + err)
        return json.loads(out)

    def test_status_json_counts(self):
        report = self.status()
        self.assertEqual(report["run"], "demo-1")
        self.assertEqual(report["objects"]["by_type"], {"claim": 2, "concept": 1, "source": 2})
        self.assertEqual(report["objects"]["by_status"]["active"], 2)
        self.assertEqual(report["objects"]["by_type_status"]["claim"], {"active": 2})
        self.assertEqual(report["unpromoted_atoms"], 1)
        self.assertEqual(report["uncited_claims"], 1)
        self.assertEqual(report["documents_without_claims"], 0)
        self.assertEqual(report["derived_blocks"], 1)
        self.assertEqual(report["verify"]["failures"], 0)
        self.assertEqual(report["claims"]["count"], 2)

    def test_a_document_without_claims_is_counted_and_fails_the_claims_check(self):
        write_document(self.root, "doc-2", [], ["Derived: nothing cited."], "_evidence/demo-1/sources/p1.txt", self.sha("p1"), object_type="guide")
        report = self.status()
        self.assertEqual((report["documents_without_claims"], report["derived_blocks"]), (1, 2))
        self.assertEqual(report["verify"]["failures"], 1)
        code, out, _err = pack("check", "--root", str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("doc-2.md: no claim was checked", out)

    def test_status_gate_and_saturation(self):
        report = self.status()
        self.assertIn(report["gate"]["decision"], {"DEEPEN", "ABSTAIN_BLOCKED", "PAUSE_BUDGET", "STOP_SUFFICIENT"})
        self.assertTrue(report["gate"]["reason"])
        rounds = report["saturation"]["rounds"]
        self.assertEqual([r["round"] for r in rounds], [1, 2])
        self.assertEqual(rounds[1]["novel"], 0)  # a3 is novel but nothing cites its quote
        self.assertEqual(rounds[0]["novel"], 1)  # only a1's quote is cited by a document

    def test_status_text_is_one_screen(self):
        code, out, err = pack("status", "--root", str(self.root))
        self.assertEqual(code, 0, out + err)
        self.assertLess(len(out.splitlines()), 40)
        for needle in ("claim", "unpromoted atoms: 1", "gate:", "saturation"):
            self.assertIn(needle, out)

    def test_check_exit_0_when_verify_passes_and_prints_the_gate(self):
        code, out, err = run_cli(["knowledge-builder", "index", "--root", str(self.root)])
        self.assertEqual(code, 0, out + err)
        code, out, err = pack("check", "--root", str(self.root))
        self.assertEqual(code, 0, out + err)
        self.assertIn("failures: 0", out)
        self.assertIn("gate:", out)

    def test_check_exit_1_on_stale_index(self):
        code, out, err = run_cli(["knowledge-builder", "index", "--root", str(self.root)])
        self.assertEqual(code, 0, out + err)
        with (self.root / "doc-1.md").open("a", encoding="utf-8") as handle:
            handle.write("\n")
        code, out, err = pack("check", "--root", str(self.root))
        self.assertEqual(code, 1, out + err)
        self.assertIn("index: not fresh", out)

    def test_check_exit_1_on_stale_review(self):
        from knowledge_builder.research.review_check import claims_digest, digest_file
        code, out, err = run_cli(["knowledge-builder", "index", "--root", str(self.root)])
        self.assertEqual(code, 0, out + err)
        run_dir = self.root / "_evidence" / "demo-1"
        state = json.loads((run_dir / "state.json").read_text(encoding="utf-8"))
        state["researcher_runtime"] = "researcher-a"
        (run_dir / "state.json").write_text(json.dumps(state), encoding="utf-8")
        (run_dir / "review.json").write_text(json.dumps({
            "reviewer_runtime": "reviewer-b",
            "verdict": "pass",
            "note": "",
            "reviewed_at": "2026-10-13T00:00:00+00:00",
            "ledger_sha256": "0" * 64,
            "captures_sha256": digest_file(run_dir / "captures.jsonl"),
            "claims_sha256": claims_digest(self.root),
            "confirm_version_na": False,
            "confirm_execution_na": False,
            "sources": [],
        }), encoding="utf-8")
        code, out, err = pack("check", "--root", str(self.root))
        self.assertEqual(code, 1, out + err)
        self.assertIn("review is stale", out)

    def test_status_discovers_extra_runs(self):
        code, out, err = run_cli(["knowledge-builder", "run", "init", "--root", str(self.root), "--id", "run-2", "--budget", "10"])
        self.assertEqual(code, 0, out + err)
        add_atom(self.root, "b1", "bp1", "Extra run first fact holds.", url="https://extra-one.example/a", run="run-2")
        add_atom(self.root, "b2", "bp2", "Extra run second fact holds.", url="https://extra-two.example/b", run="run-2")
        run_action(self.root, "promote-claim", {"atom": "b1", "run": "run-2", "kind": "official", "id": "claim-extra"})
        # Symlinked run directory must be ignored
        sym_target = self.root.parent / "sym-run"
        sym_target.mkdir()
        (sym_target / "evidence.jsonl").write_text("", encoding="utf-8")
        (self.root / "_evidence" / "run-sym").symlink_to(sym_target)
        report = self.status()
        self.assertEqual(report["unpromoted_atoms"], 1)
        self.assertEqual(report["extra_runs"], [{"run": "run-2", "atoms": 2, "unpromoted_atoms": 1}])
        code, out, err = pack("status", "--root", str(self.root))
        self.assertEqual(code, 0, out + err)
        self.assertIn("extra runs: run-2 (1 unpromoted)", out)

        # Referenced extra run with symlinked evidence.jsonl reports None counts
        ext_ledger = self.root.parent / "ext-evidence.jsonl"
        ext_ledger.write_bytes((self.root / "_evidence" / "run-2" / "evidence.jsonl").read_bytes())
        (self.root / "_evidence" / "run-2" / "evidence.jsonl").unlink()
        (self.root / "_evidence" / "run-2" / "evidence.jsonl").symlink_to(ext_ledger)
        from knowledge_builder.pack.status_report import extra_runs_report
        self.assertEqual(
            extra_runs_report(self.root, "demo-1", {("run-2", "b1")}),
            [{"run": "run-2", "atoms": None, "unpromoted_atoms": None}],
        )

    def test_check_exit_1_on_a_verify_failure_and_prints_it(self):
        from tests.capture_support import fit_quote
        self.replace("claims/claim-one.md", f'quote: "{fit_quote("First fact holds.")}"', 'quote: "tampered text is absent from this frozen capture."')
        code, out, err = pack("check", "--root", str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("claims/claim-one.md", out)

    def test_deprecated_claim_lists_the_documents_that_still_cite_it(self):
        self.replace("claims/claim-one.md", 'status: "active"', 'status: "deprecated"\nsuperseded_by: "claim-two"')
        report = self.status()
        self.assertEqual(report["deprecated_claims_cited"], [{"claim": "claim-one", "superseded_by": "claim-two", "documents": ["doc-1"]}])
        code, out, err = pack("check", "--root", str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("claim-one", out)
        self.assertIn("re-link or re-word", out)
        self.assertIn("doc-1", out)

    def test_independence_counts_by_file_and_by_publisher(self):
        add_atom(self.root, "a4", "p4", "First fact holds again.", url="https://one.example/other", run="demo-1")
        run_action(self.root, "promote-claim", {"atom": "a4", "into": "claim-one", "kind": "official"})
        add_atom(self.root, "a5", "p5", "First fact holds, third view.", url="https://elsewhere.example/z", run="demo-1")
        run_action(self.root, "promote-claim", {"atom": "a5", "into": "claim-two", "kind": "official"})
        claims = self.status()["claims"]
        self.assertEqual((claims["with_2_sources_by_file"], claims["with_2_publishers"]), (2, 1))

    def test_duplicate_statements_are_reported(self):
        add_atom(self.root, "d1", "pd", "Dup.", url="https://d.example/z", run="demo-1", statement="First fact holds.")
        add_atom(self.root, "d2", "pe", "Dup2.", url="https://e.example/z", run="demo-1", statement="first   fact HOLDS.")
        run_action(self.root, "promote-claim", {"atom": "d1", "kind": "official", "id": "dup-one"})
        run_action(self.root, "promote-claim", {"atom": "d2", "kind": "official", "id": "dup-two"})
        self.assertEqual(self.status()["claims"]["duplicate_statements"], [["dup-one", "dup-two"]])

    def test_status_of_a_legacy_root_is_refused(self):
        (self.root / "ontology.yaml").unlink()
        code, out, err = pack("status", "--root", str(self.root))
        self.assertEqual(code, 1)
        self.assertIn("ontology.yaml", err)

    def test_status_needs_no_run_when_the_pack_has_none(self):
        (self.root / "pack.json").unlink()
        code, out, err = pack("status", "--root", str(self.root), "--json")
        self.assertEqual(code, 0, out + err)
        report = json.loads(out)
        self.assertIsNone(report["run"])
        self.assertIsNone(report["unpromoted_atoms"])

    def test_concept_pack_without_require_or_code_reaches_stop_sufficient_honestly(self):
        add_atom(self.root, "fm1", "pfm", "Failure mode holds.", claim_type="FAILURE_MODE",
                 url="https://two.example/fm", run="demo-1", extra={"round": 1, "novel": True})
        run_action(self.root, "promote-claim", {"atom": "fm1", "kind": "vendor", "id": "claim-fm"})
        write_document(
            self.root, "doc-1", ["claim-one", "claim-two", "claim-fm"],
            ["First fact holds.", "<!-- ease:claim id=claim-one -->", "",
             "Second fact holds.", "<!-- ease:claim id=claim-two -->", "",
             "Failure mode holds.", "<!-- ease:claim id=claim-fm -->"],
            "_evidence/demo-1/sources/p1.txt", self.sha("p1"),
        )
        for key, value in (
            ("version_applicability", "not_applicable"),
            ("version_reason", "concept pack: no target library"),
            ("execution_applicability", "not_applicable"),
            ("execution_reason", "concept pack: no executable code"),
            ("has_viable_probe_remaining", "false"),
        ):
            code, out, err = run_cli([
                "knowledge-builder", "run", "state", "set", "--root", str(self.root),
                "--id", "demo-1", "--key", key, "--value", value,
            ])
            self.assertEqual(code, 0, out + err)
        state_path = self.root / "_evidence/demo-1/state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(state["required_claim_ids"], [])
        state["consecutive_low_delta_rounds"] = 3
        state["last_weighted_delta"] = 0.0
        state["researcher_runtime"] = "researcher-a"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        from tests.capture_support import append_saturation_rounds, run_review
        append_saturation_rounds(self.root, "demo-1", start_round=2)
        run_review(
            self.root, run="demo-1", confirm_version_na=True, confirm_execution_na=True,
        )
        report = self.status()
        self.assertEqual(report["gate"]["decision"], "STOP_SUFFICIENT", report["gate"])

    def test_tampered_claim_matching_atom_id_or_other_file_substring_fails_gate(self):
        """Red-team H2: claim_id == atom.id cannot bypass claim verification, and quote must match atom.quote."""
        run_action(self.root, "promote-claim", {"atom": "a3", "kind": "official", "id": "a3"})
        # Replace quote in claims/a3.md with a different valid substring of p3.txt ("Source-URL:")
        from tests.capture_support import fit_quote
        self.replace(
            "claims/a3.md",
            f'quote: "{fit_quote("Third fact holds.")}"',
            'quote: "Source-URL: https://three.example/c is only a header line here."',
        )
        code, out, _err = pack("check", "--root", str(self.root))
        self.assertEqual(code, 1, out)
        self.assertIn("claims/a3.md", out)
        report = self.status()
        self.assertEqual(report["gate"]["decision"], "DEEPEN")
        self.assertIn("Missing verified claims", report["gate"]["reason"])

    def test_whitespace_padded_reviewer_runtime_is_rejected_by_gate(self):
        """Red-team H4: reviewer_runtime with trailing whitespace equals researcher_runtime."""
        add_atom(self.root, "fm1", "pfm", "Failure mode holds.", claim_type="FAILURE_MODE",
                 url="https://two.example/fm", run="demo-1", extra={"round": 1, "novel": True})
        run_action(self.root, "promote-claim", {"atom": "fm1", "kind": "vendor", "id": "claim-fm"})
        for key, value in (
            ("version_applicability", "not_applicable"),
            ("version_reason", "concept pack: no target library"),
            ("execution_applicability", "not_applicable"),
            ("execution_reason", "concept pack: no executable code"),
            ("has_viable_probe_remaining", "false"),
        ):
            run_cli([
                "knowledge-builder", "run", "state", "set", "--root", str(self.root),
                "--id", "demo-1", "--key", key, "--value", value,
            ])
        state_path = self.root / "_evidence/demo-1/state.json"
        state = json.loads(state_path.read_text(encoding="utf-8"))
        state["consecutive_low_delta_rounds"] = 3
        state["last_weighted_delta"] = 0.0
        state["researcher_runtime"] = "researcher-a"
        state_path.write_text(json.dumps(state), encoding="utf-8")
        (self.root / "_evidence/demo-1/review.json").write_text(
            json.dumps({"passed": True, "reviewer_runtime": "researcher-a   "}), encoding="utf-8"
        )
        report = self.status()
        self.assertEqual(report["gate"]["decision"], "DEEPEN")
        self.assertIn("Independent review has not passed", report["gate"]["reason"])

    def test_batch_deprecate_updates_staged_graph_and_backup_preserves_dangling_symlink(self):
        """Red-team H5: batch actions update staged graph between items; backup refuses symlinks without unlinking."""
        from knowledge_builder.ontology.actions import ActionError, run_batch

        with self.assertRaises(ActionError) as ctx:
            run_batch(self.root, "deprecate", [
                {"target": "claim-one", "replacement": "claim-two"},
                {"target": "claim-one", "replacement": "claim-two"},
            ])
        self.assertIn("item 2", str(ctx.exception))
        # Dangling symlink at index.json must be refused and NOT unlinked by rollback
        idx = self.root / "index.json"
        idx.unlink()
        idx.symlink_to(self.root / "nonexistent-target")
        with self.assertRaises(ActionError):
            run_action(self.root, "deprecate", {"target": "claim-one", "replacement": "claim-two"})
        self.assertTrue(idx.is_symlink(), "rollback must not unlink a pre-existing symlink")


if __name__ == "__main__":
    unittest.main()
