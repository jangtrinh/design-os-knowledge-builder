"""A6/M6: look renders one sheet PNG and measures L1-L4; skipped with a reason when no browser exists."""

import struct
import tempfile
import unittest
from pathlib import Path

from tests.skill_support import SKILL, BuiltExamples, browser_available, run_script


class TestLookWithoutBrowser(BuiltExamples):
    def test_missing_browser_is_exit_2_with_the_next_action(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, lines, err = run_script("look.py", "--root", self.packs["tiny-document-pack"], "--sheet", Path(tmp) / "s.png",
                                          "--browser", Path(tmp) / "no-such-browser")
        self.assertEqual(code, 2)
        self.assertIn("could not run", err)
        self.assertEqual(lines, [])

    def test_missing_index_is_exit_2(self):
        root = self.mutate("tiny-document-pack")
        (root / "index.json").unlink()
        code, _lines, err = run_script("look.py", "--root", root)
        self.assertEqual(code, 2)
        self.assertIn("index.json", err)


class TestLookSheetHtml(unittest.TestCase):
    def _load_sheet_html(self):
        import sys

        sys.path.insert(0, str(SKILL))
        try:
            from look_sheet import sheet_html
        finally:
            sys.path.remove(str(SKILL))
        return sheet_html

    def _base_status_and_graph(self, near_dups):
        status = {
            "topic": "Demo",
            "run": "r1",
            "root": "/tmp/pack",
            "gate": {"decision": "STOP_SUFFICIENT", "reason": "ok"},
            "saturation": None,
            "publisher_kind_conflicts": [],
            "deprecated_claims_cited": [],
            "near_duplicate_captures": near_dups,
            "objects": {"by_type": {"claim": 1}},
            "claims": {"with_2_publishers": 1, "duplicate_statements": []},
            "uncited_claims": 0,
            "documents_without_claims": 0,
            "unpromoted_atoms": 0,
            "derived_blocks": 0,
            "verify": {"failures": 0},
        }
        graph = {"documents": [], "cited_claims": 1, "sources": 2, "entities": []}
        return status, graph

    def test_sheet_html_renders_near_duplicate_warnings_and_none_when_empty(self):
        sheet_html = self._load_sheet_html()
        status, graph = self._base_status_and_graph(
            [{"a": "_evidence/r1/sources/a.txt", "b": "_evidence/r1/sources/b.txt", "containment": 0.95}]
        )
        rendered = sheet_html(status, graph)
        self.assertIn(
            "near-duplicate captures: _evidence/r1/sources/a.txt ~ _evidence/r1/sources/b.txt (0.95)",
            rendered,
        )
        self.assertNotIn("<h2>Warnings</h2><p class=\"sub\">none</p>", rendered)

        empty_status, empty_graph = self._base_status_and_graph([])
        empty_rendered = sheet_html(empty_status, empty_graph)
        self.assertIn("<h2>Warnings</h2><p class=\"sub\">none</p>", empty_rendered)
        self.assertNotIn("near-duplicate captures:", empty_rendered)


@unittest.skipUnless(browser_available(), "no Chrome/Chromium on this machine: look.py exits 2 (LOOK: NOT RUN)")
class TestLookWithBrowser(BuiltExamples):
    def test_a6_each_example_renders_a_sheet_and_passes_l1_to_l4(self):
        for name, root in self.packs.items():
            with tempfile.TemporaryDirectory() as tmp:
                sheet = Path(tmp) / f"{name}.png"
                code, lines, err = run_script("look.py", "--root", root, "--sheet", sheet)
                self.assertEqual(code, 0, (name, lines, err))
                self.assertEqual([line.split(" ")[0] for line in lines[:4]], ["L1", "L2", "L3", "L4"])
                self.assertTrue(all(" ok: " in line for line in lines[:4]), lines)
                self.assertEqual(lines[4], f"sheet: {sheet.resolve()}")
                head = sheet.read_bytes()[:24]
                self.assertEqual(head[:8], b"\x89PNG\r\n\x1a\n")
                self.assertEqual(struct.unpack(">I", head[16:20])[0], 1440)

    def test_a_failing_machine_item_exits_1(self):
        root = self.mutate("tiny-document-pack")
        # An object on disk that index.json does not list yet: L2 compares live status against the index.
        (root / "stray.md").write_text('---\nid: "stray"\ntitle: "Stray"\nobject_type: "concept"\n---\n', encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            code, lines, err = run_script("look.py", "--root", root, "--sheet", Path(tmp) / "s.png")
        self.assertEqual(code, 1, (lines, err))
        self.assertTrue(any(line.startswith("L2 FAIL") for line in lines), lines)
        self.assertTrue(all(" ok: " in line for line in lines if line[:2] in ("L1", "L4")), lines)
