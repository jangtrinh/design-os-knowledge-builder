"""Phase 2 Slice E & G10: near-duplicate capture independence and mutation tests."""

import hashlib
import io
import itertools
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from knowledge_builder.ontology.actions import run_action
from knowledge_builder.ontology.claim_publishers import publisher_count
from knowledge_builder.ontology.near_dup import cluster_keys
from knowledge_builder.quote_rules import quote_failure
from tests.pack_support import PackCase, add_atom, write_document


def _run_cli(argv):
    import knowledge_builder.cli as cli_mod

    out, err = io.StringIO(), io.StringIO()
    with patch("sys.argv", argv), redirect_stdout(out), redirect_stderr(err):
        try:
            cli_mod.main()
            code = 0
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


def _words(prefix: str, count: int) -> str:
    return " ".join(f"{prefix}{i}" for i in range(count))


BASE_ARTICLE = _words("alpha", 60)


class TestNearDuplicateIndependence(PackCase):
    def setUp(self):
        super().setUp()
        code, out, err = _run_cli(
            ["knowledge-builder", "pack", "init", "--root", str(self.root), "--topic", "Dup", "--run", "d1"]
        )
        self.assertEqual(code, 0, out + err)

    def _add_atom_raw(self, atom_id: str, stem: str, body: str, quote: str, url: str) -> str:
        atom = add_atom(
            self.root,
            atom_id,
            stem,
            body,
            quote=quote,
            url=url,
            run="d1",
            extra={"round": 1, "novel": True},
        )
        return atom["source_uri"]

    def _promote(self, atom_id: str, claim_id: str, publisher: str, *, into: str | None = None, kind: str = "vendor"):
        params = {"atom": atom_id, "publisher": publisher, "kind": kind}
        if into:
            params["into"] = into
        else:
            params["id"] = claim_id
        run_action(self.root, "promote-claim", params)

    def test_case_whitespace_punctuation_syndication_counts_as_one(self):
        quote_a = " ".join(BASE_ARTICLE.split()[:8])
        body_b = "  " + BASE_ARTICLE.upper().replace(" ", ", ") + "!"
        quote_b = " ".join(body_b.split()[:8])
        self._add_atom_raw("a1", "s1", BASE_ARTICLE, quote_a, "https://one.example/a")
        self._add_atom_raw("a2", "s2", body_b, quote_b, "https://two.example/b")
        self._promote("a1", "claim-1", "Publisher One")
        self._promote("a2", "claim-1", "Publisher Two", into="claim-1")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2"}), 1)

    def test_anti_dilution_three_times_padding_counts_as_one(self):
        quote = " ".join(BASE_ARTICLE.split()[:8])
        padded = f"{BASE_ARTICLE} {_words('padding', 180)}"
        self._add_atom_raw("a1", "s1", BASE_ARTICLE, quote, "https://one.example/a")
        self._add_atom_raw("a2", "s2", padded, quote, "https://two.example/b")
        self._promote("a1", "claim-1", "Publisher One")
        self._promote("a2", "claim-1", "Publisher Two", into="claim-1")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2"}), 1)

    def test_anti_diacritic_evasion_vietnamese_copy_counts_as_one(self):
        vi = " ".join(
            [
                "Đường phố Đà Nẵng nói tiếng Việt rất rõ ràng và chuẩn xác",
                "mỗi buổi sáng khi người dân đi làm qua cầu sông Hàn dài đẹp",
                "với ánh nắng vàng trải rộng khắp những con đường ven biển xanh",
                "cùng hàng cây rợp bóng mát cho du khách và cư dân địa phương",
                "tận hưởng không khí trong lành của thành phố đáng sống nhất miền Trung",
            ]
        )
        stripped = " ".join(
            [
                "Duong pho Da Nang noi tieng Viet rat ro rang va chuan xac",
                "moi buoi sang khi nguoi dan di lam qua cau song Han dai dep",
                "voi anh nang vang trai rong khap nhung con duong ven bien xanh",
                "cung hang cay rop bong mat cho du khach va cu dan dia phuong",
                "tan huong khong khi trong lanh cua thanh pho dang song nhat mien Trung",
            ]
        )
        self._add_atom_raw("a1", "vi1", vi, "Đường phố Đà Nẵng nói tiếng Việt rất rõ ràng", "https://vi1.example/a")
        self._add_atom_raw("a2", "vi2", stripped, "Duong pho Da Nang noi tieng Viet rat ro rang", "https://vi2.example/b")
        self._promote("a1", "claim-vi", "Bao Mot")
        self._promote("a2", "claim-vi", "Bao Hai", into="claim-vi")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2"}), 1)

    def test_two_distinct_articles_sharing_30_word_boilerplate_count_as_two(self):
        boilerplate = _words("boiler", 30)
        body_a = f"{boilerplate} {_words('uniquea', 55)}"
        body_b = f"{boilerplate} {_words('uniqueb', 55)}"
        quote = " ".join(boilerplate.split()[:8])
        self._add_atom_raw("a1", "b1", body_a, quote, "https://one.example/a")
        self._add_atom_raw("a2", "b2", body_b, quote, "https://two.example/b")
        self._promote("a1", "claim-1", "Publisher One")
        self._promote("a2", "claim-1", "Publisher Two", into="claim-1")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2"}), 2)

    def test_article_quoting_two_sentences_of_press_release_counts_as_two(self):
        release_excerpt = _words("pressquote", 24)
        body_a = f"{_words('relbody', 50)} {release_excerpt}"
        body_b = f"{_words('analysis', 70)} {release_excerpt} {_words('commentary', 40)}"
        quote = " ".join(release_excerpt.split()[:8])
        self._add_atom_raw("a1", "pr1", body_a, quote, "https://press.example/a")
        self._add_atom_raw("a2", "pr2", body_b, quote, "https://news.example/b")
        self._promote("a1", "claim-1", "Press Org")
        self._promote("a2", "claim-1", "News Org", into="claim-1")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2"}), 2)

    def test_short_bodies_under_40_shingles_merge_only_on_exact_match(self):
        short_a = _words("tiny", 15)
        short_b = short_a.upper()
        # Different casing under 40 shingles -> stay separate
        self.assertEqual(cluster_keys({"a": short_a, "b": short_b}), {"a": "a", "b": "b"})
        # Exact match under 40 shingles -> merge
        self.assertEqual(cluster_keys({"a": short_a, "b": short_a}), {"a": "a", "b": "a"})

    def test_transitive_chain_is_one_group_across_all_6_permutations(self):
        part_a = _words("sega", 45)
        part_b = _words("segb", 25)
        part_c = _words("segc", 45)
        body_a = part_a
        body_b = f"{part_a} {part_b} {part_c}"
        body_c = part_c
        # Sanity: A and C share 0 shingles, while B contains both A and C (>= 40 shingles each)
        self.assertEqual(cluster_keys({"a": body_a, "c": body_c}), {"a": "a", "c": "c"})
        self.assertEqual(cluster_keys({"a": body_a, "b": body_b, "c": body_c}), {"a": "a", "b": "a", "c": "a"})

        self._add_atom_raw("a1", "ta", body_a, " ".join(body_a.split()[:8]), "https://a.example/1")
        self._add_atom_raw("a2", "tb", body_b, " ".join(body_b.split()[:8]), "https://b.example/2")
        self._add_atom_raw("a3", "tc", body_c, " ".join(body_c.split()[:8]), "https://c.example/3")
        self._promote("a1", "claim-t", "Pub A")
        self._promote("a2", "claim-t", "Pub B", into="claim-t")
        self._promote("a3", "claim-t", "Pub C", into="claim-t")

        claim_path = self.root / "claims" / "claim-t.md"
        raw_text = claim_path.read_text(encoding="utf-8")
        head, ev_section = raw_text.split("evidence:\n", 1)
        if "\nlink_types:\n" in ev_section:
            ev_body, after = ev_section.split("\nlink_types:\n", 1)
            tail_sep = "\nlink_types:\n"
        else:
            ev_body, after = ev_section.split("\n---\n", 1)
            tail_sep = "\n---\n"
        entries: list[str] = []
        for line in (ev_body + "\n").splitlines(keepends=True):
            if line.startswith("  - ") or (line.startswith("- ") and not line.startswith("  ")):
                entries.append(line)
            elif entries:
                entries[-1] += line
        self.assertEqual(len(entries), 3, ev_body)
        for perm in itertools.permutations(entries):
            rebuilt = head + "evidence:\n" + "".join(perm).rstrip("\n") + tail_sep + after
            claim_path.write_text(rebuilt, encoding="utf-8")
            self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2", "a3"}), 1)

    def test_same_publisher_with_two_near_copies_counts_as_one(self):
        quote = " ".join(BASE_ARTICLE.split()[:8])
        padded = f"{BASE_ARTICLE} {_words('extra', 100)}"
        self._add_atom_raw("a1", "p1", BASE_ARTICLE, quote, "https://same.example/1")
        self._add_atom_raw("a2", "p2", padded, quote, "https://same.example/2")
        self._promote("a1", "claim-1", "Same Org")
        self._promote("a2", "claim-1", "Same Org", into="claim-1")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2"}), 1)

    def test_pack_status_reports_near_duplicate_captures_text_and_json(self):
        quote = " ".join(BASE_ARTICLE.split()[:8])
        padded = f"{BASE_ARTICLE} {_words('more', 100)}"
        rel1 = self._add_atom_raw("a1", "s1", BASE_ARTICLE, quote, "https://one.example/a")
        rel2 = self._add_atom_raw("a2", "s2", padded, quote, "https://two.example/b")
        self._promote("a1", "claim-1", "Publisher One")
        self._promote("a2", "claim-1", "Publisher Two", into="claim-1")
        sha1 = hashlib.sha256((self.root / rel1).read_bytes()).hexdigest()
        write_document(self.root, "doc-1", ["claim-1"], ["Statement.", "<!-- ease:claim id=claim-1 -->"], rel1, sha1)

        code, out, err = _run_cli(["knowledge-builder", "pack", "status", "--root", str(self.root), "--json"])
        self.assertEqual(code, 0, out + err)
        report = json.loads(out)
        self.assertEqual(len(report["near_duplicate_captures"]), 1)
        item = report["near_duplicate_captures"][0]
        self.assertEqual((item["a"], item["b"]), (rel1, rel2))
        self.assertGreaterEqual(item["containment"], 0.8)

        code, text_out, err = _run_cli(["knowledge-builder", "pack", "status", "--root", str(self.root)])
        self.assertEqual(code, 0, text_out + err)
        self.assertIn(f"near-duplicate captures: {rel1} ~ {rel2} ({item['containment']:.2f})", text_out)

    def test_filename_renaming_invariance_across_all_permutations(self):
        part_a = _words("fnseg", 55)
        part_b = _words("fnother", 55)
        body_a = part_a
        body_b = f"{part_a} {part_b}"
        body_c = part_a
        # A(X)~B(Y) + C(X): greedy filename order could previously pick Y for A~B and X for C -> 2!
        from knowledge_builder.ontology.claim_publishers import _independent

        src_dir = self.root / "_evidence" / "d1" / "sources"
        src_dir.mkdir(parents=True, exist_ok=True)
        for name_a, name_b, name_c in itertools.permutations(("a.txt", "0.txt", "c.txt")):
            for fname, body in ((name_a, body_a), (name_b, body_b), (name_c, body_c)):
                (src_dir / fname).write_text(
                    f"Source-URL: https://example.com/{fname}\nFetched: 2026-12-29T00:00:00+00:00\n\n{body}\n",
                    encoding="utf-8",
                )
            entries = [
                (f"_evidence/d1/sources/{name_a}", "pub x"),
                (f"_evidence/d1/sources/{name_b}", "pub y"),
                (f"_evidence/d1/sources/{name_c}", "pub x"),
            ]
            self.assertEqual(_independent(self.root, entries, {}), 1, (name_a, name_b, name_c))
            for fname in (name_a, name_b, name_c):
                (src_dir / fname).unlink()

    def test_fail_closed_aggregator_two_pairs_sharing_one_publisher(self):
        body_ab = _words("aggone", 55)
        body_cd = _words("aggtwo", 55)
        quote_ab = " ".join(body_ab.split()[:8])
        quote_cd = " ".join(body_cd.split()[:8])
        self._add_atom_raw("a1", "ab1", body_ab, quote_ab, "https://x.example/1")
        self._add_atom_raw("a2", "ab2", f"{body_ab} {_words('padab', 10)}", quote_ab, "https://z.example/1")
        self._add_atom_raw("a3", "cd1", body_cd, quote_cd, "https://y.example/1")
        self._add_atom_raw("a4", "cd2", f"{body_cd} {_words('padcd', 10)}", quote_cd, "https://z.example/2")
        self._promote("a1", "claim-agg", "Pub X")
        self._promote("a2", "claim-agg", "Pub Z", into="claim-agg")
        self._promote("a3", "claim-agg", "Pub Y", into="claim-agg")
        self._promote("a4", "claim-agg", "Pub Z", into="claim-agg")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2", "a3", "a4"}), 1)

    def test_soft_hyphen_evasion_keeps_containment_one_and_counts_as_one(self):
        from knowledge_builder.ontology.near_dup import containment, shingles

        words = BASE_ARTICLE.split()
        evaded = " ".join(
            (w[:2] + "\u00ad" + w[2:]) if idx % 4 == 0 and len(w) > 3 else w
            for idx, w in enumerate(words)
        )
        self.assertEqual(containment(shingles(BASE_ARTICLE), shingles(evaded)), 1.0)
        quote_a = " ".join(words[:8])
        quote_b = " ".join(evaded.split()[:8])
        self._add_atom_raw("a1", "sh1", BASE_ARTICLE, quote_a, "https://one.example/a")
        self._add_atom_raw("a2", "sh2", evaded, quote_b, "https://two.example/b")
        self._promote("a1", "claim-sh", "Publisher One")
        self._promote("a2", "claim-sh", "Publisher Two", into="claim-sh")
        self.assertEqual(publisher_count(self.root, "d1", {"a1", "a2"}), 1)

    def test_canonical_path_variants_do_not_self_duplicate_in_pack_status(self):
        from knowledge_builder.pack.status_report import build_status

        quote = " ".join(BASE_ARTICLE.split()[:8])
        rel = self._add_atom_raw("a1", "canon", BASE_ARTICLE, quote, "https://one.example/a")
        self._promote("a1", "claim-c", "Publisher One")
        claim_path = self.root / "claims" / "claim-c.md"
        raw = claim_path.read_text(encoding="utf-8")
        # Duplicate evidence block referencing the same file with non-canonical URI spellings
        variants = [f"./{rel}", f" {rel}", rel.replace("_evidence/d1/", "_evidence/d1//")]
        # Re-read source id from existing evidence entry to keep claim valid
        for line in raw.splitlines():
            if line.strip().startswith("source:"):
                src_id = line.split(":", 1)[1].strip()
                break
        else:
            self.fail(f"no source field in {raw}")
        block = "".join(
            f'  - run: d1\n    atom: a1\n    evidence_uri: "{uri}"\n    source: {src_id}\n'
            for uri in variants
        )
        head, tail = raw.split("\n---\n", 1)
        claim_path.write_text(head + "\n" + block + "---\n" + tail, encoding="utf-8")
        report = build_status(self.root)
        self.assertEqual(report["near_duplicate_captures"], [])

    def test_exact_min_hitting_set_beats_greedy_counterexample(self):
        from knowledge_builder.ontology.claim_publishers import _min_hitting_set_size

        raw_sets = [
            {"P0", "P1"},
            {"P0", "P2"},
            {"P0", "P3"},
            {"P1", "P4"},
            {"P2", "P5"},
            {"P3", "P6"},
        ]
        # Greedy picks P0 first (hits 3) then P1, P2, P3 (4 total); exact optimum is {P1, P2, P3} (3).
        self.assertEqual(_min_hitting_set_size(raw_sets), 3)

        first = True
        for idx, pair in enumerate((("P0", "P1"), ("P0", "P2"), ("P0", "P3"), ("P1", "P4"), ("P2", "P5"), ("P3", "P6"))):
            body = _words(f"orcluster{idx}w", 55)
            quote = " ".join(body.split()[:8])
            atom_a = f"or{idx}a"
            atom_b = f"or{idx}b"
            self._add_atom_raw(atom_a, f"or{idx}sa", body, quote, f"https://or{idx}a.example/page")
            self._add_atom_raw(atom_b, f"or{idx}sb", f"{body} {_words(f'orpad{idx}', 10)}", quote, f"https://or{idx}b.example/page")
            if first:
                self._promote(atom_a, "claim-or1", pair[0])
                first = False
            else:
                self._promote(atom_a, "claim-or1", pair[0], into="claim-or1")
            self._promote(atom_b, "claim-or1", pair[1], into="claim-or1")

        atom_ids = {f"or{idx}{side}" for idx in range(6) for side in ("a", "b")}
        self.assertEqual(publisher_count(self.root, "d1", atom_ids), 3)

    def test_domination_presolve_and_publisher_renaming_invariance(self):
        from knowledge_builder.ontology.claim_publishers import _domination_presolve, _min_hitting_set_size

        groups = [{"a", "b"}, {"a", "b", "c"}, {"a", "b", "d"}, {"c", "e"}]
        self.assertEqual(_domination_presolve(groups), [frozenset({"a", "b"}), frozenset({"c", "e"})])
        self.assertEqual(_min_hitting_set_size(groups), 2)

        raw_sets = [
            {"P0", "P1"},
            {"P0", "P2"},
            {"P0", "P3"},
            {"P1", "P4"},
            {"P2", "P5"},
            {"P3", "P6"},
        ]
        renamings = [
            {f"P{i}": f"Z{6 - i}" for i in range(7)},
            {"P0": "omega", "P1": "delta", "P2": "alpha", "P3": "zeta", "P4": "beta", "P5": "gamma", "P6": "epsilon"},
            {f"P{i}": f"pub-{(i * 3) % 7}" for i in range(7)},
        ]
        for mapping in renamings:
            renamed = [{mapping[p] for p in group} for group in raw_sets]
            self.assertEqual(_min_hitting_set_size(renamed), 3, mapping)


class TestNegativeMutationFixtures(unittest.TestCase):
    """G10: flipping a number or inserting negation must still fail quote_failure."""

    def test_mutated_number_or_negation_fails_quote_failure(self):
        capture = (
            "Source-URL: https://example.com/bench\n"
            "Fetched: 2026-12-29T00:00:00+00:00\n"
            "\n"
            "The index builds in 310 ms and supports Vietnamese search queries accurately.\n"
        )
        valid_quote = "The index builds in 310 ms and supports Vietnamese search queries accurately."
        self.assertIsNone(quote_failure(capture, valid_quote))

        changed_number = "The index builds in 31 ms and supports Vietnamese search queries accurately."
        self.assertIsNotNone(quote_failure(capture, changed_number))

        added_negation = "The index does not build in 310 ms and supports Vietnamese search queries accurately."
        self.assertIsNotNone(quote_failure(capture, added_negation))

        negated_capture = (
            "Source-URL: https://example.com/bench\n"
            "Fetched: 2026-12-29T00:00:00+00:00\n"
            "\n"
            "The tool does not support Vietnamese search queries accurately without folding.\n"
        )
        dropped_negation_quote = "support Vietnamese search queries accurately without folding."
        self.assertIn("negated", quote_failure(negated_capture, dropped_negation_quote))


if __name__ == "__main__":
    unittest.main()
