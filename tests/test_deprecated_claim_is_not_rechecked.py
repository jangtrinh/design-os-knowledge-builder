"""A deprecated claim keeps its history: its quote is not re-checked and it needs no citing document."""

import unittest

from knowledge_builder.ontology.objects import load_graph
from knowledge_builder.ontology.schema import load_ontology
from knowledge_builder.pack.graph_counts import coverage
from tests.pack_support import PackCase, build_basic, write_claim


class TestDeprecatedClaimIsNotRechecked(PackCase):
    def _broken_replaced_claim(self):
        atom = build_basic(self.root)
        write_claim(self.root, "c2", "s1", atom["source_uri"], atom["quote"], atom="a1")
        self.replace("claims/c1.md", f'quote: "{atom["quote"]}"', 'quote: "text that is not in the capture file"')

    def test_active_claim_with_bad_quote_fails(self):
        self._broken_replaced_claim()
        failures = self.verify(claims=True)
        self.assertTrue(any("claims/c1.md" in f and "not in the capture" in f for f in failures), failures)

    def test_deprecated_claim_with_bad_quote_does_not_fail(self):
        self._broken_replaced_claim()
        self.replace("claims/c1.md", 'confidence: "HIGH"', 'confidence: "HIGH"\nstatus: "deprecated"\nsuperseded_by: "c2"')
        failures = self.verify(claims=True)
        self.assertFalse([f for f in failures if "claims/c1.md" in f], failures)

    def test_deprecated_claim_is_not_counted_as_uncited(self):
        atom = build_basic(self.root)
        write_claim(self.root, "c2", "s1", atom["source_uri"], atom["quote"])
        self.replace("claims/c2.md", 'confidence: "HIGH"', 'confidence: "HIGH"\nstatus: "deprecated"\nsuperseded_by: "c1"')
        graph = load_graph(self.root)
        self.assertEqual(coverage(load_ontology(self.root), graph)["uncited_claims"], 0)


if __name__ == "__main__":
    unittest.main()
