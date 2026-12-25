"""A frozen source the ledger cites must keep its bytes, whether or not a claim quotes it.

The gate drops an atom whose file is gone or edited. Dropping it without a
word left `gate` at STOP_SUFFICIENT and `pack check` at exit 0. A capture no
atom cites backs nothing, so removing one stays allowed.
"""

import hashlib
import json
import unittest

from knowledge_builder.ontology.actions import run_action
from knowledge_builder.research.ledger_gate import ledger_evaluation_input
from knowledge_builder.research.stopping_gate import TerminationState, evaluate_stopping_gate
from knowledge_builder.verify import verify_root
from tests.capture_support import append_capture, run_review
from tests.pack_support import PackCase, add_atom, freeze
from tests.test_ontology_support import RootCase, make_stop_run, run_cli

SPARE = "_evidence/run-1/sources/spare.txt"
SPARE_QUOTE = "a spare sentence that only one ledger atom quotes here."


def _spare_atom(root):
    """One attested capture, cited by a ledger atom that no required claim names."""
    data = (SPARE_QUOTE + "\n").encode()
    (root / SPARE).write_bytes(data)
    digest = hashlib.sha256(data).hexdigest()
    append_capture(root, SPARE, digest, origin="fetched", url="https://spare.example/a", run="run-1")
    atom = {
        "id": "spare", "run_id": "run-1", "claim_type": "FACT", "statement": "Spare.", "source_uri": SPARE,
        "source_digest": digest, "captured_at": "2026-10-13T05:00:00+00:00", "confidence": "HIGH",
        "verified_by_code": False, "metadata": {"claim": "not-required"}, "quote": SPARE_QUOTE,
    }
    with (root / "_evidence/run-1/evidence.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(atom) + "\n")


class TestGateSeesBrokenFrozenSources(RootCase):
    def setUp(self):
        super().setUp()
        make_stop_run(self.root)
        _spare_atom(self.root)
        run_review(self.root)

    def gate(self):
        return run_cli(["knowledge-builder", "gate", "--root", str(self.root), "--run-id", "run-1"])

    def test_untouched_run_still_stops(self):
        code, out, err = self.gate()
        self.assertEqual(code, 0, out + err)
        self.assertIn("STOP_SUFFICIENT", out)

    def test_edited_source_no_required_claim_cites_blocks_the_certificate(self):
        path = self.root / SPARE
        path.write_bytes(path.read_bytes().replace(b"spare", b"spore"))
        code, out, err = self.gate()
        self.assertNotEqual(code, 0, out + err)
        self.assertNotIn("STOP_SUFFICIENT", out)
        self.assertIn("Hard Gates Passed: False", out)
        self.assertIn(f"{SPARE} (changed)", out)

    def test_deleted_source_no_required_claim_cites_blocks_the_certificate(self):
        (self.root / SPARE).unlink()
        code, out, err = self.gate()
        self.assertNotEqual(code, 0, out + err)
        self.assertNotIn("STOP_SUFFICIENT", out)
        self.assertIn(f"{SPARE} (missing)", out)

    def test_source_frozen_again_under_the_same_name_does_not_back_the_old_atom(self):
        data = b"different words were frozen under the same file name later on.\n"
        (self.root / SPARE).write_bytes(data)
        append_capture(self.root, SPARE, hashlib.sha256(data).hexdigest(), origin="fetched", url="https://spare.example/a", run="run-1")
        decision = evaluate_stopping_gate(ledger_evaluation_input(self.root, "run-1"))
        self.assertNotEqual(decision.state, TerminationState.STOP_SUFFICIENT)
        self.assertFalse(decision.hard_gates_passed)
        self.assertIn("Cited frozen sources are missing or changed (1)", decision.reason)

    def test_ledger_digest_that_never_matched_is_named_too(self):
        ledger = self.root / "_evidence/run-1/evidence.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        row = json.loads(lines[-1])
        row["source_digest"] = "0" * 64
        ledger.write_text("\n".join([*lines[:-1], json.dumps(row)]) + "\n", encoding="utf-8")
        self.assertEqual(ledger_evaluation_input(self.root, "run-1").broken_sources, (f"{SPARE} (changed)",))

    def test_symlinked_source_is_missing_even_when_its_bytes_match(self):
        path = self.root / SPARE
        outside = self.root.parent / f"{self.root.name}-outside.txt"
        outside.write_bytes(path.read_bytes())
        self.addCleanup(outside.unlink)
        path.unlink()
        path.symlink_to(outside)
        self.assertEqual(ledger_evaluation_input(self.root, "run-1").broken_sources, (f"{SPARE} (missing)",))


class TestPackCheckSeesBrokenFrozenSources(PackCase):
    def setUp(self):
        super().setUp()
        self.init_pack()
        add_atom(self.root, "a1", "used", "First fact holds.", run="demo-1")
        add_atom(self.root, "a2", "ledger-only", "Second fact holds.", run="demo-1")
        freeze(self.root, "nobody-cites", "A page that no atom quotes.", run="demo-1")
        run_action(self.root, "promote-claim", {"atom": "a1", "kind": "official", "id": "claim-one"})

    def init_pack(self):
        code, out, err = run_cli([
            "knowledge-builder", "pack", "init", "--root", str(self.root), "--topic", "Demo", "--run", "demo-1",
        ])
        self.assertEqual(code, 0, out + err)

    def check(self):
        return run_cli(["knowledge-builder", "pack", "check", "--root", str(self.root)])

    def source(self, stem):
        return self.root / f"_evidence/demo-1/sources/{stem}.txt"

    def test_edited_and_deleted_ledger_only_sources_fail_once_each(self):
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)
        for change in (lambda path: path.write_text("edited\n", encoding="utf-8"), lambda path: path.unlink()):
            change(self.source("ledger-only"))
            code, out, err = self.check()
            self.assertEqual(code, 1, out + err)
            named = [line for line in out.splitlines() if line.startswith("[ERROR]") and "ledger-only.txt" in line]
            self.assertEqual(len(named), 1, out)
            self.assertIn("a2", named[0])

    def test_removing_a_capture_no_atom_cites_is_allowed(self):
        self.source("nobody-cites").unlink()
        code, out, err = self.check()
        self.assertEqual(code, 0, out + err)

    def test_structural_verify_and_actions_are_not_blocked(self):
        add_atom(self.root, "a3", "third", "Third fact holds.", run="demo-1")
        self.source("ledger-only").unlink()
        self.assertEqual(verify_root(self.root)[2], [])
        run_action(self.root, "promote-claim", {"atom": "a3", "kind": "official", "id": "claim-three"})
        self.assertTrue((self.root / "claims/claim-three.md").is_file())


if __name__ == "__main__":
    unittest.main()
