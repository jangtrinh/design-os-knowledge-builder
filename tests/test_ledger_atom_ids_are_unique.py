"""`run record` refuses an atom id the run already has.

Two atoms with one id were both stored. Readers that index by id kept the last
one, and saturation counted both, so running a recording script twice moved the
delta the stopping gate reads.
"""

import json
import tempfile
import threading
import unittest
from pathlib import Path

from knowledge_builder.research.ledger import AtomicResearchLedger, EvidenceAtom


def atom(ident, quote="a quote that is long enough to be checked later on"):
    return EvidenceAtom(
        id=ident, run_id="r", claim_type="FACT", statement="S.", source_uri="_evidence/r/sources/a.txt",
        source_digest="0" * 64, captured_at="2026-10-13T05:00:00+00:00", confidence="HIGH",
        metadata={"round": 1}, quote=quote,
    )


class TestAtomIdsAreUnique(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name) / "_evidence"
        self.ledger = AtomicResearchLedger("r", base_dir=self.base)

    def ids(self):
        return [item.id for item in self.ledger.load_atoms()]

    def test_second_atom_with_the_same_id_is_refused_and_not_stored(self):
        self.ledger.record_atom(atom("a1"))
        for quote in ("a quote that is long enough to be checked later on", "other words that are also long enough here"):
            with self.assertRaisesRegex(ValueError, "'a1' is already recorded"):
                self.ledger.record_atom(atom("a1", quote))
        self.ledger.record_atom(atom("a2"))
        self.assertEqual(self.ids(), ["a1", "a2"])

    def test_writers_racing_for_one_id_store_it_once(self):
        refused = []

        def write():
            try:
                AtomicResearchLedger("r", base_dir=self.base).record_atom(atom("same"))
            except ValueError as exc:
                refused.append(exc)

        threads = [threading.Thread(target=write) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual((self.ids(), len(refused)), (["same"], 7))

    def test_a_ledger_that_already_holds_a_repeated_id_still_loads_and_grows(self):
        self.ledger.record_atom(atom("a1"))
        line = self.ledger.evidence_path.read_text(encoding="utf-8")
        self.ledger.evidence_path.write_text(line * 2, encoding="utf-8")
        self.ledger.record_atom(atom("a2"))
        self.assertEqual(self.ids(), ["a1", "a1", "a2"])

    def test_command_names_the_id_and_exits_1(self):
        from io import StringIO
        from unittest.mock import patch

        from tests.test_ontology_support import run_cli

        root = str(self.base.parent)
        code, out, err = run_cli(["knowledge-builder", "run", "init", "--root", root, "--id", "cli", "--budget", "5"])
        self.assertEqual(code, 0, out + err)
        row = json.dumps({**json.loads(atom("a1").to_jsonl()), "run_id": "cli"})
        codes = []
        for _ in range(2):
            with patch("sys.stdin", StringIO(row)):
                code, out, err = run_cli(["knowledge-builder", "run", "record", "--root", root, "--id", "cli"])
            codes.append(code)
        self.assertEqual(codes, [0, 1])
        self.assertIn("'a1' is already recorded", err)


if __name__ == "__main__":
    unittest.main()
