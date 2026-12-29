"""A check that looked at nothing must not exit 0.

`pack check` printed `gate: n/a` and exited 0 when the run could not be read,
and `verify` exited 0 on a folder with no document in it. A gate that was read
and said DEEPEN keeps exit 0: that is research still in progress.
"""

import json
import tempfile
import unittest
from pathlib import Path

from tests.pack_support import PackCase, add_atom
from tests.skill_support import BuiltExamples
from tests.test_ontology_support import run_cli


def cli(*args):
    return run_cli(["knowledge-builder", *map(str, args)])


class TestPackCheckNeedsAGate(PackCase):
    def setUp(self):
        super().setUp()
        code, out, err = cli("pack", "init", "--root", self.root, "--topic", "Demo", "--run", "demo-1")
        self.assertEqual(code, 0, out + err)
        add_atom(self.root, "a1", "p1", "First fact holds.", run="demo-1")
        self.state = self.root / "_evidence/demo-1/state.json"
        code, out, err = cli("index", "--root", self.root)
        self.assertEqual(code, 0, out + err)

    def check(self, *extra):
        return cli("pack", "check", "--root", self.root, *extra)

    def assert_not_evaluated(self, needle, *extra):
        code, out, err = self.check(*extra)
        self.assertEqual(code, 1, out + err)
        self.assertIn("failures: 0", out)
        self.assertIn("index: fresh", out)
        gate = next(line for line in out.splitlines() if line.startswith("gate: "))
        self.assertTrue(gate.startswith("gate: n/a - "), gate)
        self.assertIn(needle, gate)

    def test_a_run_that_only_needs_more_research_keeps_exit_0(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        self.assertIn("gate: DEEPEN", out)

    def test_missing_or_broken_state_fails(self):
        whole = self.state.read_text(encoding="utf-8")
        self.state.write_text(whole[: len(whole) // 2], encoding="utf-8")
        self.assert_not_evaluated("unreadable ledger")
        self.state.unlink()
        self.assert_not_evaluated("run is not initialized: demo-1")

    def test_missing_or_broken_pack_json_fails(self):
        (self.root / "pack.json").write_text("{", encoding="utf-8")
        self.assert_not_evaluated("no run")
        (self.root / "pack.json").unlink()
        self.assert_not_evaluated("no run")

    def test_run_id_in_pack_json_that_names_no_run_fails_without_a_traceback(self):
        for run in (123, True, ["demo-1"], "a\u0000b", ".", "demo-1/sources"):
            with self.subTest(run=run):
                (self.root / "pack.json").write_text(json.dumps({"topic": "Demo", "run": run}), encoding="utf-8")
                self.assert_not_evaluated("not evaluated")
                code, out, err = cli("pack", "status", "--root", self.root, "--json")
                self.assertEqual(code, 0, out + err)
                self.assertIsNone(json.loads(out)["unpromoted_atoms"])

    def test_unknown_run_fails_and_creates_nothing(self):
        before = sorted(p.relative_to(self.root.parent).as_posix() for p in self.root.parent.rglob("*"))
        for name in ("demo-2", "../escaped", "../../escaped"):
            with self.subTest(run=name):
                self.assert_not_evaluated(name, "--run", name)
                code, out, err = cli("pack", "status", "--root", self.root, "--run", name)
                self.assertEqual(code, 0, out + err)
                after = sorted(p.relative_to(self.root.parent).as_posix() for p in self.root.parent.rglob("*"))
                self.assertEqual(after, before)


class TestValidateNeedsAGate(BuiltExamples):
    def test_state_the_gate_cannot_use_is_not_ok(self):
        import sys
        from tests.skill_support import REPO

        sys.path.insert(0, str(REPO / "src"))
        from knowledge_builder.research.review_check import decision_state_digest

        root = self.mutate("tiny-document-pack")
        run = json.loads((root / "pack.json").read_text(encoding="utf-8"))["run"]
        path = root / "_evidence" / run / "state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        del state["minimum_independent_sources"]
        path.write_text(json.dumps(state), encoding="utf-8")
        self.assertIn("state.json decision inputs changed after review", self.only_line(root, "review"))
        review_path = root / "_evidence" / run / "review.json"
        review = json.loads(review_path.read_text(encoding="utf-8"))
        review["state_sha256"] = decision_state_digest(state)
        review_path.write_text(json.dumps(review), encoding="utf-8")
        self.assertIn("minimum_independent_sources", self.only_line(root, "review"))


class TestVerifyNeedsADocument(unittest.TestCase):
    def test_folder_without_a_document_fails_and_says_what_was_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "README.md").write_text("# Read me\n", encoding="utf-8")
            (root / "_evidence").mkdir()
            (root / "_evidence" / "notes.md").write_text("# Notes\n", encoding="utf-8")
            for flags in ((), ("--claims",)):
                code, out, err = cli("verify", root, *flags)
                self.assertEqual(code, 1, out + err)
                self.assertIn("files: 0", out)
                self.assertIn("no document to check", out)
                self.assertIn("README.md", out)

    def test_folder_named_like_the_ontology_file_does_not_make_a_pack(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "ontology.yaml").mkdir()
            code, out, err = cli("verify", tmp)
            self.assertEqual(code, 1, out + err)
            self.assertIn("no document to check", out)

    def test_freshly_scaffolded_pack_stays_clean(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pack"
            code, out, err = cli("pack", "init", "--root", root, "--topic", "Demo", "--run", "demo-1")
            self.assertEqual(code, 0, out + err)
            code, out, err = cli("verify", root, "--claims")
            self.assertEqual(code, 0, out + err)


if __name__ == "__main__":
    unittest.main()
