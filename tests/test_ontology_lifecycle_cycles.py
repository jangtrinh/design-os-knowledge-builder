"""OR-3: superseded_by self-loop and cycle detection in lifecycle_failures."""

import unittest

from knowledge_builder.ontology.lifecycle_checks import lifecycle_failures
from knowledge_builder.ontology.objects import load_graph
from tests.pack_support import PackCase, scaffold_root


def _write_claim_lifecycle(root, ident, status, superseded_by=None):
    sup_line = f'superseded_by: "{superseded_by}"\n' if superseded_by is not None else ""
    text = f'''---
id: "{ident}"
title: "Claim {ident}"
object_type: "claim"
statement: "Statement {ident}."
claim_type: "FACT"
confidence: "HIGH"
status: "{status}"
{sup_line}atom_ids: []
evidence: []
---

## Statement

Statement {ident}.
'''
    (root / "claims" / f"{ident}.md").write_text(text, encoding="utf-8")


class TestLifecycleSupersededByCycles(PackCase):
    def setUp(self):
        super().setUp()
        scaffold_root(self.root)

    def _failures(self):
        return lifecycle_failures(None, load_graph(self.root))

    def test_self_loop_fails(self):
        _write_claim_lifecycle(self.root, "c1", "deprecated", "c1")
        failures = self._failures()
        self.assertEqual(len(failures), 1, failures)
        self.assertIn("cannot reference itself", failures[0])

    def test_two_cycle_fails_on_both_nodes(self):
        _write_claim_lifecycle(self.root, "c1", "deprecated", "c2")
        _write_claim_lifecycle(self.root, "c2", "deprecated", "c1")
        failures = self._failures()
        self.assertEqual(len(failures), 2, failures)
        self.assertTrue(all("superseded_by cycle detected" in msg for msg in failures), failures)

    def test_three_cycle_fails_on_all_three_nodes(self):
        _write_claim_lifecycle(self.root, "c1", "deprecated", "c2")
        _write_claim_lifecycle(self.root, "c2", "deprecated", "c3")
        _write_claim_lifecycle(self.root, "c3", "deprecated", "c1")
        failures = self._failures()
        self.assertEqual(len(failures), 3, failures)
        self.assertTrue(all("superseded_by cycle detected" in msg for msg in failures), failures)

    def test_tail_entering_cycle_reports_only_cycle_members(self):
        _write_claim_lifecycle(self.root, "c0", "deprecated", "c1")
        _write_claim_lifecycle(self.root, "c1", "deprecated", "c2")
        _write_claim_lifecycle(self.root, "c2", "deprecated", "c1")
        failures = self._failures()
        self.assertEqual(len(failures), 2, failures)
        self.assertTrue(all("superseded_by cycle detected" in msg for msg in failures), failures)
        self.assertFalse(any("c0.md" in msg for msg in failures), failures)

    def test_valid_linear_deprecation_chain_passes(self):
        _write_claim_lifecycle(self.root, "c1", "deprecated", "c2")
        _write_claim_lifecycle(self.root, "c2", "deprecated", "c3")
        _write_claim_lifecycle(self.root, "c3", "active")
        self.assertEqual(self._failures(), [])


if __name__ == "__main__":
    unittest.main()
