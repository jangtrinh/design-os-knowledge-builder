"""C-A4: promote-claim turns a verified ledger atom into claims/<id>.md + sources/<id>.md."""

import json
import unittest

from knowledge_builder.frontmatter import parse_frontmatter

from knowledge_builder.ontology.actions import ActionError, run_action
from tests.pack_support import PackCase, add_atom, scaffold_root


class PromoteCase(PackCase):
    def setUp(self):
        super().setUp()
        scaffold_root(self.root)
        self.a1 = add_atom(self.root, "a1", "page-one", "Alpha holds in every case.", url="https://docs.one.example/guide/")
        self.a2 = add_atom(self.root, "a2", "page-two", "Alpha also holds under load.", url="https://blog.two.example/post")

    def log(self):
        path = self.root / "_actions" / "actions.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def promote(self, **params):
        params.setdefault("kind", "official")
        return run_action(self.root, "promote-claim", params)

    def ids(self, folder):
        return sorted(p.stem for p in (self.root / folder).glob("*.md"))


class TestPromote(PromoteCase):
    def test_atom_becomes_claim_source_and_supported_by_link(self):
        record = self.promote(atom="a1")
        self.assertEqual(self.ids("claims"), ["statement-for-a1"])
        self.assertEqual(self.ids("sources"), ["docs-one-example-guide"])
        claim = self.read("claims/statement-for-a1.md")
        self.assertIn('claim_type: "FACT"', claim)
        self.assertIn('atom_ids: ["a1"]', claim)
        self.assertIn('target_id: "docs-one-example-guide"', claim)
        source = self.read("sources/docs-one-example-guide.md")
        self.assertIn('url: "https://docs.one.example/guide/"', source)
        self.assertIn('publisher: "docs.one.example"', source)
        self.assertIn('fetched: "2026-10-13T05:00:00+00:00"', source)
        self.assertEqual(self.verify(claims=True), [])
        self.assertEqual(sorted(record["files"]), ["claims/statement-for-a1.md", "sources/docs-one-example-guide.md"])

    def test_explicit_id_is_used_and_a_taken_id_is_refused(self):
        self.promote(atom="a1", id="alpha-holds")
        self.assertEqual(self.ids("claims"), ["alpha-holds"])
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a2", id="alpha-holds")
        self.assertIn("alpha-holds", str(caught.exception))

    def test_same_statement_head_gets_a_numeric_suffix(self):
        add_atom(self.root, "a3", "page-three", "Gamma.", statement="Statement for a1.", url="https://three.example/x")
        self.promote(atom="a1")
        self.promote(atom="a3")
        self.assertEqual(self.ids("claims"), ["statement-for-a1", "statement-for-a1-2"])

    def test_already_promoted_atom_is_refused_naming_the_claim(self):
        self.promote(atom="a1")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a1")
        self.assertIn("already promoted to claim 'statement-for-a1'", str(caught.exception))

    def test_unverified_atom_is_refused_by_criteria_not_by_post_verify(self):
        path = self.root / "_evidence" / "r1" / "evidence.jsonl"
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        rows[0]["source_digest"] = "0" * 64
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a1")
        self.assertIn("sha256 does not match", str(caught.exception))
        self.assertNotIn("verify failed", str(caught.exception))
        self.assertEqual(self.ids("claims"), [])

    def test_quote_missing_from_the_file_is_refused(self):
        add_atom(self.root, "a4", "page-four", "Real text.", quote="This invented sentence is not in the frozen capture.", url="https://four.example/x")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a4")
        self.assertIn("quote is not in the frozen file", str(caught.exception))

    def test_unknown_atom_and_unknown_parameter(self):
        with self.assertRaises(ActionError):
            self.promote(atom="ghost")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a1", bogus="x")
        self.assertIn("unknown parameter 'bogus'", str(caught.exception))

    def test_new_source_needs_a_valid_kind_but_a_reused_one_does_not(self):
        with self.assertRaises(ActionError) as caught:
            run_action(self.root, "promote-claim", {"atom": "a1"})
        self.assertIn("kind", str(caught.exception))
        with self.assertRaises(ActionError):
            self.promote(atom="a1", kind="bogus")
        self.promote(atom="a1")
        add_atom(self.root, "a5", "page-one-again", "Again.", url="https://docs.one.example/guide")
        run_action(self.root, "promote-claim", {"atom": "a5"})  # same url (trailing slash ignored): source reused
        self.assertEqual(self.ids("sources"), ["docs-one-example-guide"])
        self.assertIn("page-one-again.txt", self.read("sources/docs-one-example-guide.md"))
        self.assertEqual(self.verify(claims=True), [])

    def test_quotes_colons_unicode_and_newlines_survive_the_round_trip(self):
        body = 'He said "go": 100% — naïve café\nsecond line # not a comment'
        add_atom(self.root, "sp", "special", body, statement='Claim: "quoted" text\nwith a second line', url="https://special.example/x?a=1&b=2")
        self.promote(atom="sp", id="special-claim")
        self.assertEqual(self.verify(claims=True), [])
        evidence = parse_frontmatter(self.read("claims/special-claim.md"))["evidence"][0]
        self.assertEqual(evidence["quote"], body)
        self.assertEqual(parse_frontmatter(self.read("claims/special-claim.md"))["statement"], 'Claim: "quoted" text\nwith a second line')
        import hashlib
        expected_hash = hashlib.sha256(b"https://special.example/x?a=1&b=2").hexdigest()[:8]
        self.assertEqual(
            parse_frontmatter(self.read(f"sources/special-example-x-{expected_hash}.md"))["url"],
            "https://special.example/x?a=1&b=2",
        )

    def test_statement_that_would_break_the_body_is_rejected_and_rolled_back(self):
        add_atom(self.root, "bad", "bad-statement", "Fine text.", statement="Line one\n## Evidence\nforged", url="https://bad.example/x")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="bad")
        self.assertIn("## Statement section must repeat the statement", str(caught.exception))
        self.assertEqual(self.ids("claims"), [])

    def test_log_line_per_promotion(self):
        self.promote(atom="a1")
        (line,) = self.log()
        self.assertEqual(line["action"], "promote-claim")
        self.assertEqual(line["params"]["atom"], "a1")
        self.assertTrue(all(v is None for v in line["before_sha"].values()))


class TestInto(PromoteCase):
    def test_into_adds_a_supporting_atom_and_source(self):
        self.promote(atom="a1", id="alpha")
        self.promote(atom="a2", into="alpha")
        claim = self.read("claims/alpha.md")
        self.assertIn('atom_ids: ["a1", "a2"]', claim)
        self.assertEqual(claim.count("supported-by"), 2)
        self.assertEqual(self.ids("sources"), ["blog-two-example-post", "docs-one-example-guide"])
        self.assertEqual(self.verify(claims=True), [])

    def test_into_unknown_or_deprecated_claim_and_type_mismatch(self):
        with self.assertRaises(ActionError):
            self.promote(atom="a2", into="ghost")
        self.promote(atom="a1", id="alpha")
        add_atom(self.root, "f1", "page-f", "A failure.", claim_type="FAILURE_MODE", url="https://f.example/x")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="f1", into="alpha")
        self.assertIn("claim_type", str(caught.exception))

    def test_into_with_the_same_atom_twice_is_refused(self):
        self.promote(atom="a1", id="alpha")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a1", into="alpha")
        self.assertIn("already promoted", str(caught.exception))


class TestPromoteDx(PromoteCase):
    def test_auto_title_wraps_at_word_boundary_up_to_140(self):
        long_stmt = " ".join(f"word{i:02d}" for i in range(30)) + " end"
        add_atom(self.root, "lt", "long-title", "Body text for long title.", statement=long_stmt, url="https://long.example/p")
        self.promote(atom="lt", id="long-claim")
        title = parse_frontmatter(self.read("claims/long-claim.md"))["title"]
        self.assertLessEqual(len(title), 140)
        self.assertTrue(long_stmt.startswith(title))
        self.assertEqual(long_stmt[len(title)], " ")
        self.assertFalse(title.endswith((" ", ",", ";", ":", "-")))
        # Single word longer than 140 falls back to hard cut
        huge = "x" * 160
        add_atom(self.root, "hw", "huge-word", "Body text for huge word.", statement=huge, url="https://huge.example/p")
        self.promote(atom="hw", id="huge-claim")
        self.assertEqual(parse_frontmatter(self.read("claims/huge-claim.md"))["title"], "x" * 140)
        # Leading punctuation followed by overlong word never collapses to an empty title
        lead = "- " + "y" * 150
        add_atom(self.root, "lp", "lead-punct", "Body text for leading punctuation.", statement=lead, url="https://lead.example/p")
        self.promote(atom="lp", id="lead-claim")
        self.assertEqual(parse_frontmatter(self.read("claims/lead-claim.md"))["title"], "- " + "y" * 138)

    def test_title_param_sets_title_and_refuses_into(self):
        self.promote(atom="a1", id="custom-title-claim", title="  Short   Curated Title  ")
        self.assertEqual(parse_frontmatter(self.read("claims/custom-title-claim.md"))["title"], "Short Curated Title")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a2", into="custom-title-claim", title="Nope")
        self.assertIn("title", str(caught.exception))

    def test_query_urls_get_distinct_deterministic_hashes_and_plain_urls_keep_slug(self):
        import hashlib
        u1 = "https://query.example/search?a=1"
        u2 = "https://query.example/search?a=2"
        add_atom(self.root, "q1", "q1", "First query result holds.", url=u1)
        add_atom(self.root, "q2", "q2", "Second query result holds.", url=u2)
        self.promote(atom="q1", id="q-one")
        self.promote(atom="q2", id="q-two")
        h1 = hashlib.sha256(u1.encode("utf-8")).hexdigest()[:8]
        h2 = hashlib.sha256(u2.encode("utf-8")).hexdigest()[:8]
        self.assertEqual(self.ids("sources"), sorted([f"query-example-search-{h1}", f"query-example-search-{h2}"]))

    def test_source_id_param_validates_reuses_and_reports_conflict(self):
        self.promote(atom="a1", id="c-src-1", source_id="custom-doc-source")
        self.assertEqual(self.ids("sources"), ["custom-doc-source"])
        # Same URL + same source_id reuses it
        add_atom(self.root, "a1b", "page-one-b", "Alpha again holds here.", url="https://docs.one.example/guide/")
        self.promote(atom="a1b", id="c-src-2", source_id="custom-doc-source")
        self.assertEqual(self.ids("sources"), ["custom-doc-source"])
        # Same URL + different source_id fails naming both
        add_atom(self.root, "a1c", "page-one-c", "Alpha third holds here.", url="https://docs.one.example/guide/")
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a1c", id="c-src-3", source_id="other-source-id")
        self.assertIn("custom-doc-source", str(caught.exception))
        self.assertIn("other-source-id", str(caught.exception))
        # Non-kebab source_id gives non-mutating hint
        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a2", id="c-src-4", source_id="My_Bad_Source")
        self.assertIn("did you mean 'my-bad-source'", str(caught.exception))

    def test_non_kebab_id_gives_non_mutating_hint(self):
        from knowledge_builder.ontology.action_plan import parse_params
        from knowledge_builder.ontology.objects import load_graph

        with self.assertRaises(ActionError) as caught:
            self.promote(atom="a1", id="Bad_Claim_ID")
        self.assertIn("did you mean 'bad-claim-id'", str(caught.exception))
        self.assertEqual(self.ids("claims"), [])
        with self.assertRaises(ActionError) as caught:
            parse_params({"parameters": {"id": {"type": "id"}}}, load_graph(self.root), {"id": "Bad_Obj_ID"})
        self.assertIn("did you mean 'bad-obj-id'", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
