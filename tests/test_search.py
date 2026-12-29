"""Phase 2 Slice A & B: in-memory FTS5 search and --uncited leads."""

import io
import json
import os
import random
import tempfile
import unicodedata
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from knowledge_builder.retrieval.chunks import MAX_FILE_BYTES, MAX_FENCE_LINES, chunk_lines
from knowledge_builder.retrieval.search import fts5_available, search_root
from tests.pack_support import PackCase, add_atom, write_document


def _run_cli(argv):
    import knowledge_builder.cli as cli_mod

    out = io.StringIO()
    err = io.StringIO()
    with patch("sys.argv", argv), redirect_stdout(out), redirect_stderr(err):
        try:
            cli_mod.main()
            code = 0
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class TestSearchAvailability(unittest.TestCase):
    def test_ci_requires_fts5(self):
        if os.environ.get("CI"):
            self.assertTrue(fts5_available(), "CI environment must provide SQLite FTS5")


class TestChunking(unittest.TestCase):
    def test_fenced_code_block_never_split_until_80_line_cap(self):
        # 55-line fenced block (> MAX_CHUNK_LINES=40, <= MAX_FENCE_LINES=80) stays intact
        body = "\n".join(f"line_{i} = {i}" for i in range(53))
        text = f"Intro line\n\n```python\n{body}\n```\n\nOutro line\n"
        chunks = chunk_lines(text)
        fence_chunks = [c for c in chunks if "```python" in c.lines]
        self.assertEqual(len(fence_chunks), 1)
        self.assertIn("```", fence_chunks[0].lines)
        self.assertEqual(fence_chunks[0].start, 3)
        self.assertEqual(fence_chunks[0].end, 57)

        # 90-line fenced block splits only at MAX_FENCE_LINES boundary
        big_body = "\n".join(f"row_{i}" for i in range(90))
        big_text = f"```text\n{big_body}\n```"
        big_chunks = chunk_lines(big_text)
        self.assertEqual(len(big_chunks), 2)
        self.assertEqual(big_chunks[0].end - big_chunks[0].start + 1, MAX_FENCE_LINES)
        self.assertEqual(big_chunks[1].start, MAX_FENCE_LINES + 1)
        self.assertEqual(big_chunks[1].end, 92)

    def test_blank_line_free_text_splits_on_line_and_char_caps_without_looping(self):
        # 200 lines * ~160 chars, no blank lines
        lines = [f"line {i:03d} " + ("x" * 150) for i in range(1, 201)]
        chunks = chunk_lines("\n".join(lines))
        self.assertGreaterEqual(len(chunks), 5)
        for chunk in chunks:
            self.assertLessEqual(len(chunk.lines), 40)
            self.assertLessEqual(sum(len(ln) for ln in chunk.lines) + len(chunk.lines) - 1, 2000)
        # Single huge line > 2000 chars still emits as 1 chunk (no infinite loop)
        huge = "y" * 2500
        huge_chunks = chunk_lines(huge)
        self.assertEqual(len(huge_chunks), 1)
        self.assertEqual((huge_chunks[0].start, huge_chunks[0].end), (1, 1))


@unittest.skipUnless(fts5_available(), "SQLite FTS5 unavailable in this Python build")
class TestSearch(unittest.TestCase):
    def _make_root(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        return Path(tmp.name)

    def _write(self, root: Path, rel: str, content: str) -> Path:
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return target

    def test_vietnamese_d_stroke_and_diacritics_nfc_and_nfd(self):
        root = self._make_root()
        nfc_line = "Đường phố Đà Nẵng nói tiếng Việt rất rõ ràng."
        nfd_line = unicodedata.normalize("NFD", "Đường cao tốc Đà Nẵng dùng tiếng Việt chuẩn.")
        self._write(root, "docs/nfc.md", f"Header\n\n{nfc_line}\n")
        self._write(root, "docs/nfd.md", f"Header\n\n{nfd_line}\n")

        for query in ("duong", "da nang", "tieng viet"):
            with self.subTest(query=query):
                code, lines, err = search_root(root, query)
                self.assertEqual(code, 0, err)
                joined = "\n".join(lines)
                self.assertIn("docs/nfc.md:3  doc  ", joined)
                self.assertIn("docs/nfd.md:3  doc  ", joined)
                # Original unfolded text is preserved in snippet
                self.assertIn("Đường", joined)
                self.assertIn("tiếng Việt", nfc_line)

    def test_fts5_injection_strings_never_raise_operational_error(self):
        root = self._make_root()
        self._write(
            root,
            "docs/notes.md",
            "alpha beta foo bar col term PIO-1384 path a/b.md NEAR something.\n",
        )
        queries = (
            'foo" OR "bar',
            "NEAR(a b)",
            "*",
            "-x",
            "col:term",
            "PIO-1384",
            "a/b.md",
        )
        for query in queries:
            with self.subTest(query=query):
                code, lines, err = search_root(root, query)
                self.assertIn(code, (0, 1, 2), (query, lines, err))
                self.assertNotIn("OperationalError", err)
                self.assertNotIn("no such column", err)

    def test_hit_line_numbers_are_physical_and_capture_headers_never_hit(self):
        root = self._make_root()
        capture = (
            "Source-URL: https://example.com/uniquetokenheader\n"
            "Fetched: 2026-12-29T00:00:00+00:00\n"
            "Extract: landmarks-v1\n"
            "Meta-Publisher: HeaderOnlyPublisher\n"
            "\n"
            "First body paragraph.\n"
            "\n"
            "Second body paragraph.\n"
            "Exact targetline phrase appears here on line nine.\n"
        )
        self._write(root, "_evidence/r1/sources/cap.txt", capture)

        # Header-only terms never match
        code, lines, err = search_root(root, "uniquetokenheader")
        self.assertEqual(code, 1, err)
        code, lines, err = search_root(root, "HeaderOnlyPublisher")
        self.assertEqual(code, 1, err)

        # Body hit reports exact physical 1-based line 9
        code, lines, err = search_root(root, "targetline")
        self.assertEqual(code, 0, err)
        self.assertEqual(lines[0], "leads only: a hit is not evidence; freeze, quote and promote before citing")
        self.assertTrue(lines[1].startswith("_evidence/r1/sources/cap.txt:9  source  Exact targetline phrase"), lines)

    def test_shuffled_creation_order_produces_identical_output(self):
        items = [
            (f"docs/doc-{i}.md", f"Paragraph alpha marker shared token number {i}.\n")
            for i in range(8)
        ]
        outputs = []
        rng = random.Random(42)
        for _ in range(3):
            root = self._make_root()
            shuffled = list(items)
            rng.shuffle(shuffled)
            for rel, content in shuffled:
                self._write(root, rel, content)
            code, lines, err = search_root(root, "shared marker", limit=10)
            self.assertEqual(code, 0, err)
            outputs.append(lines)
        self.assertEqual(outputs[0], outputs[1])
        self.assertEqual(outputs[1], outputs[2])

    def test_escaping_symlink_is_refused_with_exit_2(self):
        root = self._make_root()
        outside = self._make_root()
        secret = outside / "secret.md"
        secret.write_text("leaked token outside root\n", encoding="utf-8")
        (root / "escape.md").symlink_to(secret)
        code, lines, err = search_root(root, "leaked")
        self.assertEqual(code, 2)
        self.assertTrue(err)

        # Also check escaping symlink inside _evidence/<run>/sources/
        root2 = self._make_root()
        ext_txt = outside / "ext.txt"
        ext_txt.write_text("leaked source text\n", encoding="utf-8")
        src_dir = root2 / "_evidence" / "r1" / "sources"
        src_dir.mkdir(parents=True)
        (src_dir / "escape.txt").symlink_to(ext_txt)
        code, lines, err = search_root(root2, "leaked", scope="sources")
        self.assertEqual(code, 2)
        self.assertTrue(err)

    def test_oversized_file_is_skipped_and_counted_in_footer(self):
        root = self._make_root()
        self._write(root, "docs/small.md", "needle inside small file\n")
        big_size = MAX_FILE_BYTES + 100_000  # ~2.1 MB
        big = root / "docs" / "big.md"
        big.write_bytes(b"a" * big_size)
        code, lines, err = search_root(root, "needle")
        self.assertEqual(code, 0, err)
        self.assertEqual(lines[-1], "1 hits (scanned 1 files, 1 chunks; skipped 1)")

    def test_exit_codes_0_1_2_and_cli_wiring(self):
        root = self._make_root()
        self._write(root, "docs/a.md", "present token value here\n")
        code, out, err = _run_cli(["knowledge-builder", "search", "--root", str(root), "present"])
        self.assertEqual(code, 0, out + err)
        self.assertIn("docs/a.md:1  doc  present token value here", out)

        code, out, err = _run_cli(["knowledge-builder", "search", "--root", str(root), "absent"])
        self.assertEqual(code, 1, out + err)
        self.assertIn("0 hits (scanned 1 files, 1 chunks; skipped 0)", out)

        code, out, err = _run_cli(["knowledge-builder", "search", "--root", str(root), "!!!"])
        self.assertEqual(code, 2)
        self.assertTrue(err)

        for bad_limit in ("0", "51"):
            code, out, err = _run_cli(["knowledge-builder", "search", "--root", str(root), "--limit", bad_limit, "present"])
            self.assertEqual(code, 2)

        code, out, err = _run_cli(["knowledge-builder", "search", "--root", str(root / "missing"), "present"])
        self.assertEqual(code, 2)

    def test_underscore_tokens_match_unicode61_splitting(self):
        root = self._make_root()
        self._write(root, "docs/code.md", "Helper calls foo and __init__ setup.\n")
        code, lines, err = search_root(root, "foo _")
        self.assertEqual(code, 0, err)
        self.assertIn("docs/code.md:1  doc  ", "\n".join(lines))

        code, lines, err = search_root(root, "__init__")
        self.assertEqual(code, 0, err)
        self.assertIn("docs/code.md:1  doc  ", "\n".join(lines))

        code, lines, err = search_root(root, "___")
        self.assertEqual(code, 2)
        self.assertTrue(err)

    def test_ansi_and_control_sequences_are_sanitized_in_snippets(self):
        root = self._make_root()
        self._write(root, "docs/esc.md", "cleanlead \x1b[2J\x1b]0;pwned\x07 trailing\n")
        code, out, err = _run_cli(["knowledge-builder", "search", "--root", str(root), "cleanlead"])
        self.assertEqual(code, 0, out + err)
        self.assertIn("cleanlead", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("\x07", out)
        self.assertNotIn("pwned", out)


@unittest.skipUnless(fts5_available(), "SQLite FTS5 unavailable in this Python build")
class TestSearchUncited(PackCase):
    def setUp(self):
        super().setUp()
        code, out, err = _run_cli(
            ["knowledge-builder", "pack", "init", "--root", str(self.root), "--topic", "Search", "--run", "s1"]
        )
        self.assertEqual(code, 0, out + err)

    def _write_capture(self, stem: str, body: str) -> tuple[str, str]:
        import hashlib

        rel = f"_evidence/s1/sources/{stem}.txt"
        path = self.root / rel
        payload = f"Source-URL: https://example.com/{stem}\nFetched: 2026-12-29T00:00:00+00:00\n\n{body}\n"
        path.write_text(payload, encoding="utf-8")
        return rel, hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def test_uncited_excludes_cited_chunk_and_keeps_unquoted_neighbor(self):
        quoted = "This exact sentence is already cited inside a verified pack claim."
        # Force separate chunks using > 40 lines between the two paragraphs
        spacer = "\n".join(f"filler line {i}" for i in range(42))
        body = f"{quoted}\n\n{spacer}\n\nUnique leadword lives in this uncited neighbor paragraph."
        rel, sha = self._write_capture("cap-a", body)
        write_document(
            self.root,
            "doc-a",
            [],
            [
                quoted,
                f'<!-- ease:source ref="{rel}" sha256="{sha}" quote="{quoted}" -->',
            ],
            rel,
            sha,
        )

        # Normal search finds quoted text
        code, lines, err = search_root(self.root, "already cited", scope="sources")
        self.assertEqual(code, 0, err)
        self.assertIn("cap-a.txt", "\n".join(lines))

        # --uncited excludes quoted chunk
        code, lines, err = search_root(self.root, "already cited", uncited=True)
        self.assertEqual(code, 1, err)

        # --uncited keeps unquoted neighbor
        code, lines, err = search_root(self.root, "leadword", uncited=True)
        self.assertEqual(code, 0, err)
        self.assertIn("cap-a.txt", "\n".join(lines))

    def test_uncited_quote_crossing_chunk_boundary_excludes_both_chunks(self):
        filler_a = "\n".join(f"alpha filler line {i} boundaryword" for i in range(25))
        filler_b = "\n".join(f"beta filler line {i} boundaryword" for i in range(25))
        # Multi-line quote spanning the blank line separating the two 25-line blocks (25+25+1 = 51 > 40 -> 2 chunks)
        cross_quote = "alpha filler line 24 boundaryword\n\nbeta filler line 0 boundaryword"
        body = f"{filler_a}\n\n{filler_b}"
        rel, sha = self._write_capture("cap-cross", body)
        write_document(
            self.root,
            "doc-cross",
            [],
            [
                "Cross-boundary note.",
                f'<!-- ease:source ref="{rel}" sha256="{sha}" quote="{cross_quote}" -->',
            ],
            rel,
            sha,
        )

        code, lines, err = search_root(self.root, "boundaryword", scope="sources")
        self.assertEqual(code, 0, err)
        code, lines, err = search_root(self.root, "boundaryword", uncited=True)
        self.assertEqual(code, 1, err)

    def test_uncited_leaves_state_json_and_gate_output_byte_identical(self):
        add_atom(self.root, "a1", "p1", "Sample claim statement text here.", url="https://one.example/a", run="s1")
        state_path = self.root / "_evidence" / "s1" / "state.json"
        before_state = state_path.read_bytes()
        gate_before = _run_cli(["knowledge-builder", "gate", "--root", str(self.root), "--run-id", "s1"])

        code, out, err = _run_cli(["knowledge-builder", "search", "--root", str(self.root), "--uncited", "Sample"])
        self.assertIn(code, (0, 1), out + err)

        self.assertEqual(state_path.read_bytes(), before_state)
        gate_after = _run_cli(["knowledge-builder", "gate", "--root", str(self.root), "--run-id", "s1"])
        self.assertEqual(gate_after, gate_before)

    def test_uncited_blank_line_free_html_capture_excludes_only_cited_chunk(self):
        quoted = "First capture body line already cited in pack documentation." + (" filler" * 16)
        rows = [quoted]
        for i in range(2, 201):
            token = " zebrafish99" if i == 195 else ""
            rows.append(f"Row {i:03d} dense html capture paragraph without blank lines{token}." + (" detail" * 14))
        body = "\n".join(rows)
        self.assertGreater(len(body), 30_000)
        rel, sha = self._write_capture("cap-dense", body)
        write_document(
            self.root,
            "doc-dense",
            [],
            [quoted, f'<!-- ease:source ref="{rel}" sha256="{sha}" quote="{quoted}" -->'],
            rel,
            sha,
        )
        # Header (2 lines) + blank separator (1 line) -> body row 1 is physical line 4, row 195 is physical line 198
        code, lines, err = search_root(self.root, "already cited", uncited=True)
        self.assertEqual(code, 1, err)

        code, lines, err = search_root(self.root, "zebrafish99", uncited=True)
        self.assertEqual(code, 0, err)
        self.assertTrue(lines[1].startswith(f"{rel}:198  source  Row 195 "), lines)
        self.assertGreaterEqual(int(lines[-1].split()[5]), 5)


if __name__ == "__main__":
    unittest.main()
