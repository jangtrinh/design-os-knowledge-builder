"""Tests for Phase 3 optional local prepared-capture plug-in (pdftotext + mineru-kit)."""

import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import knowledge_builder.cli as cli_mod
from knowledge_builder.processors.prepared import (
    MAX_PREPARED_BYTES,
    freeze_prepared_source,
    needs_preparation,
    prepare_document,
)
from knowledge_builder.processors.web_freeze import FreezeError
from knowledge_builder.research.capture_log import load_captures
from knowledge_builder.research.ledger import AtomicResearchLedger, EvidenceAtom
from knowledge_builder.research.ledger_gate import _counts_independent, _from_file_paths
from knowledge_builder.research.live_sources import live_source_findings
from knowledge_builder.research.review_check import assess

SAMPLE_BODY = (
    "Design systems preserve visual consistency across independent engineering teams "
    "by sharing immutable tokens, accessible component contracts, and verified usage "
    "constraints across every supported client platform and release channel."
)


def _minimal_pdf_bytes(lines: list[str]) -> bytes:
    """Build a valid single-page Type1 PDF containing the given ASCII text lines."""
    escaped = [line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") for line in lines]
    text_ops = ["BT", "/F1 11 Tf", "50 750 Td", "14 TL"]
    for idx, line in enumerate(escaped):
        text_ops.append(f"({line}) Tj" if idx == 0 else f"T* ({line}) Tj")
    text_ops.append("ET")
    stream = "\n".join(text_ops).encode("ascii")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream)} >>\nstream\n".encode("ascii")
        + stream
        + b"\nendstream\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(out))
        out.extend(obj)
    xref_start = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    out.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_start}\n%%EOF\n".encode("ascii")
    )
    return bytes(out)


def _init_run(root: Path, run_id: str = "r1", budget: int = 10) -> AtomicResearchLedger:
    root.mkdir(parents=True, exist_ok=True)
    ledger = AtomicResearchLedger(run_id, base_dir=root / "_evidence")
    ledger.save_state({
        "run_id": run_id,
        "topic": "prepared capture test",
        "researcher_runtime": "agent-a",
        "budget_total": budget,
        "budget_used": 0,
        "remaining_budget_calls": budget,
        "version_applicability": "not_applicable",
        "version_reason": "timeless fixture",
    })
    return ledger


def _run_cli(argv: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with patch("sys.argv", ["knowledge-builder", *argv]), patch("sys.stdout", out), patch("sys.stderr", err):
        try:
            cli_mod.main()
            code = 0
        except SystemExit as exc:
            code = int(exc.code) if isinstance(exc.code, int) else 1
    return code, out.getvalue(), err.getvalue()


def _parse_headers(text: str) -> tuple[dict[str, str], str]:
    head, body = text.split("\n\n", 1)
    headers = {}
    for line in head.splitlines():
        key, value = line.split(": ", 1)
        headers[key] = value
    return headers, body


def _make_fake_mineru_runner(calls: list[dict], *, write_nested: bool = False, output_text: str = SAMPLE_BODY):
    def fake_run(argv, **kwargs):
        calls.append({"argv": list(argv), "env": dict(kwargs.get("env") or {}), "kwargs": kwargs})
        out_index = argv.index("-o") + 1
        out_path = Path(argv[out_index])
        if write_nested:
            sub = out_path.parent / "nested"
            sub.mkdir(parents=True, exist_ok=True)
            (sub / "a-small.md").write_text("short", encoding="utf-8")
            (sub / "b-main.md").write_text(output_text, encoding="utf-8")
        else:
            out_path.write_text(output_text, encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    return fake_run


def _assert_no_telemetry_or_remote(test: unittest.TestCase, call: dict) -> None:
    argv = call["argv"]
    env = call["env"]
    test.assertNotIn("--remote", argv)
    test.assertNotIn("--remote-url", argv)
    test.assertNotIn("server", argv)
    test.assertFalse(call["kwargs"].get("shell", False))
    test.assertEqual(env.get("MINERU_TELEMETRY"), "0")
    test.assertEqual(env.get("DO_NOT_TRACK"), "1")
    test.assertEqual(env.get("HF_HUB_DISABLE_TELEMETRY"), "1")
    test.assertEqual(env.get("NO_TELEMETRY"), "1")


class TestPreparedCapture(unittest.TestCase):
    @unittest.skipUnless(shutil.which("pdftotext"), "pdftotext not installed")
    def test_real_pdftotext_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pack"
            ledger = _init_run(root, "r1", budget=5)
            pdf = Path(tmp) / "spec.pdf"
            raw_pdf = _minimal_pdf_bytes([
                "Design systems preserve visual consistency across independent engineering teams",
                "by sharing immutable tokens, accessible component contracts, and verified usage",
                "constraints across every supported client platform, review flow, and release.",
            ])
            pdf.write_bytes(raw_pdf)
            pdf_sha = hashlib.sha256(raw_pdf).hexdigest()

            code, out, err = _run_cli([
                "ingest", "--freeze", "https://example.org/spec.pdf",
                "--root", str(root), "--run", "r1", "--stem", "spec-pdf",
                "--from-file", str(pdf),
            ])
            self.assertEqual(code, 0, err)
            self.assertIn("_evidence/r1/sources/spec-pdf.txt", out)

            stored = root / "_evidence" / "r1" / "sources" / "spec-pdf.txt"
            headers, body = _parse_headers(stored.read_text(encoding="utf-8"))
            self.assertEqual(headers["Source-URL"], "https://example.org/spec.pdf")
            self.assertEqual(headers["Extract"], "pdftotext-layout")
            self.assertEqual(headers["Source-File-SHA256"], pdf_sha)
            self.assertEqual(headers["Preparer"], "pdftotext")
            self.assertIn("immutable tokens", body)

            rows = load_captures(root, "r1")
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["origin"], "prepared")
            self.assertEqual(rows[0]["command"], ["pdftotext", "-layout"])
            self.assertEqual(rows[0]["sha256"], hashlib.sha256(stored.read_bytes()).hexdigest())
            self.assertIsNone(rows[0]["exit_code"])

            state = ledger.load_state()
            self.assertEqual(state["remaining_budget_calls"], 4)
            self.assertEqual(state["budget_used"], 1)

    def test_scanned_pdf_auto_falls_through_to_mineru(self):
        for stub_stdout in ("", "scanned stub only 42 chars extracted from page"):
            with self.subTest(stub_stdout=stub_stdout), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp) / "pack"
                _init_run(root, "r1", budget=4)
                pdf = Path(tmp) / "scan.pdf"
                raw_pdf = b"%PDF-1.4\n% scanned binary fixture\n"
                pdf.write_bytes(raw_pdf)
                pdf_sha = hashlib.sha256(raw_pdf).hexdigest()
                calls: list[dict] = []
                mineru_run = _make_fake_mineru_runner(calls)

                def fake_which(name):
                    return {"pdftotext": "/fake/pdftotext", "mineru-kit": "/fake/mineru-kit"}.get(name)

                def fake_run(argv, **kwargs):
                    if argv[0] == "/fake/pdftotext":
                        calls.append({"argv": list(argv), "env": dict(kwargs.get("env") or {}), "kwargs": kwargs})
                        return subprocess.CompletedProcess(argv, 0, stdout=stub_stdout, stderr="")
                    return mineru_run(argv, **kwargs)

                with (
                    patch("knowledge_builder.processors.prepared.shutil.which", side_effect=fake_which),
                    patch("knowledge_builder.processors.prepared.subprocess.run", side_effect=fake_run),
                ):
                    code, _out, err = _run_cli([
                        "ingest", "--freeze", "https://example.org/scan.pdf",
                        "--root", str(root), "--run", "r1", "--stem", "scan-pdf",
                        "--from-file", str(pdf),
                    ])
                self.assertEqual(code, 0, err)
                self.assertEqual(len(calls), 2)
                mineru_call = calls[1]
                _assert_no_telemetry_or_remote(self, mineru_call)
                self.assertEqual(mineru_call["argv"][:3], ["/fake/mineru-kit", "parse", str(pdf.resolve())])
                self.assertEqual(mineru_call["argv"][-2:], ["--tier", "standard"])

                stored = root / "_evidence" / "r1" / "sources" / "scan-pdf.txt"
                headers, body = _parse_headers(stored.read_text(encoding="utf-8"))
                self.assertEqual(headers["Extract"], "mineru-kit/standard")
                self.assertEqual(headers["Source-File-SHA256"], pdf_sha)
                self.assertEqual(headers["Preparer"], "mineru")
                self.assertIn("immutable tokens", body)

                rows = load_captures(root, "r1")
                self.assertEqual(rows[0]["origin"], "prepared")
                self.assertEqual(rows[0]["command"], ["mineru-kit", "parse", "--tier", "standard"])

    def test_docx_uses_mineru_without_tier_and_rejects_pdftotext(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pack"
            ledger = _init_run(root, "r1", budget=3)
            docx = Path(tmp) / "report.docx"
            docx.write_bytes(b"PK\x03\x04fake-docx-bytes")
            calls: list[dict] = []

            def fake_which(name):
                return {"pdftotext": "/fake/pdftotext", "mineru-kit": "/fake/mineru-kit"}.get(name)

            with (
                patch("knowledge_builder.processors.prepared.shutil.which", side_effect=fake_which),
                patch(
                    "knowledge_builder.processors.prepared.subprocess.run",
                    side_effect=_make_fake_mineru_runner(calls, write_nested=True),
                ),
            ):
                code, _out, err = _run_cli([
                    "ingest", "--freeze", "https://example.org/report.docx",
                    "--root", str(root), "--run", "r1", "--stem", "report-doc",
                    "--from-file", str(docx),
                ])
            self.assertEqual(code, 0, err)
            self.assertEqual(len(calls), 1)
            _assert_no_telemetry_or_remote(self, calls[0])
            self.assertNotIn("--tier", calls[0]["argv"])

            stored = root / "_evidence" / "r1" / "sources" / "report-doc.txt"
            headers, _body = _parse_headers(stored.read_text(encoding="utf-8"))
            self.assertEqual(headers["Extract"], "mineru-kit/native")
            rows = load_captures(root, "r1")
            self.assertEqual(rows[0]["command"], ["mineru-kit", "parse"])
            self.assertEqual(ledger.load_state()["remaining_budget_calls"], 2)

            code, _out, err = _run_cli([
                "ingest", "--freeze", "https://example.org/report.docx",
                "--root", str(root), "--run", "r1", "--stem", "report-bad",
                "--from-file", str(docx), "--prepare", "pdftotext",
            ])
            self.assertEqual(code, 1)
            self.assertIn("PDF files only", err)
            self.assertFalse((root / "_evidence" / "r1" / "sources" / "report-bad.txt").exists())
            self.assertEqual(ledger.load_state()["remaining_budget_calls"], 2)
            self.assertEqual(ledger.load_state()["budget_used"], 1)
            self.assertEqual(len(load_captures(root, "r1")), 1)

    def test_missing_mineru_fails_closed_and_refunds_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pack"
            ledger = _init_run(root, "r1", budget=3)
            docx = Path(tmp) / "slides.pptx"
            docx.write_bytes(b"PK\x03\x04fake-pptx")

            with patch("knowledge_builder.processors.prepared.shutil.which", return_value=None):
                code, _out, err = _run_cli([
                    "ingest", "--freeze", "https://example.org/slides.pptx",
                    "--root", str(root), "--run", "r1", "--stem", "slides-ppt",
                    "--from-file", str(docx),
                ])
            self.assertEqual(code, 1)
            self.assertIn('uv tool install --python 3.12 "mineru>=4.0,<5"', err)
            self.assertFalse((root / "_evidence" / "r1" / "sources" / "slides-ppt.txt").exists())
            self.assertFalse((root / "_evidence" / "r1" / "captures.jsonl").exists())
            state = ledger.load_state()
            self.assertEqual(state["remaining_budget_calls"], 3)
            self.assertEqual(state["budget_used"], 0)

    def test_security_gauntlet(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pack"
            ledger = _init_run(root, "r1", budget=4)

            real_pdf = Path(tmp) / "real.pdf"
            real_pdf.write_bytes(b"%PDF-1.4\nbody")
            link_pdf = Path(tmp) / "link.pdf"
            os.symlink(real_pdf, link_pdf)
            with self.assertRaisesRegex(FreezeError, "symlink"):
                freeze_prepared_source("https://example.org/l.pdf", root, "r1", "sym-pdf", link_pdf)

            big_pdf = Path(tmp) / "big.pdf"
            big_pdf.write_bytes(b"%PDF-1.4\n")
            fake_stat = os.stat_result((stat.S_IFREG | 0o644, 0, 0, 1, 0, 0, MAX_PREPARED_BYTES + 1, 0, 0, 0))
            with patch("knowledge_builder.processors.prepared.os.lstat", return_value=fake_stat):
                with self.assertRaisesRegex(FreezeError, "exceeds"):
                    prepare_document(big_pdf)

            dash_pdf = Path(tmp) / "--remote.pdf"
            dash_pdf.write_bytes(b"%PDF-1.4\n")
            seen_argv = []

            def fake_run_dash(argv, **kwargs):
                seen_argv.append(list(argv))
                return subprocess.CompletedProcess(argv, 0, stdout=SAMPLE_BODY, stderr="")

            with (
                patch("knowledge_builder.processors.prepared.shutil.which", side_effect=lambda n: "/fake/pdftotext" if n == "pdftotext" else None),
                patch("knowledge_builder.processors.prepared.subprocess.run", side_effect=fake_run_dash),
            ):
                prepare_document(dash_pdf)
            self.assertEqual(seen_argv[0][2], str(dash_pdf.resolve()))
            self.assertFalse(seen_argv[0][2].startswith("-"))

            with (
                patch("knowledge_builder.processors.prepared.shutil.which", side_effect=lambda n: "/fake/pdftotext" if n == "pdftotext" else "/fake/mineru-kit"),
                patch("knowledge_builder.processors.prepared.subprocess.run", side_effect=subprocess.TimeoutExpired(["/fake/pdftotext"], 60)),
            ):
                code, _out, err = _run_cli([
                    "ingest", "--freeze", "https://example.org/slow.pdf",
                    "--root", str(root), "--run", "r1", "--stem", "slow-pdf",
                    "--from-file", str(real_pdf),
                ])
            self.assertEqual(code, 1)
            self.assertIn("timed out", err)
            self.assertEqual(ledger.load_state()["remaining_budget_calls"], 4)

            magic_bin = Path(tmp) / "no-ext-file"
            magic_bin.write_bytes(b"\xef\xbb\xbf %PDF-1.7\n")
            self.assertTrue(needs_preparation(magic_bin))

    def test_epistemic_gate_requires_confirm_source_and_blocks_nontext(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pack"
            ledger = _init_run(root, "r1", budget=5)
            pdf = Path(tmp) / "paper.pdf"
            pdf.write_bytes(b"%PDF-1.4\npaper")

            with (
                patch("knowledge_builder.processors.prepared.shutil.which", side_effect=lambda n: "/fake/pdftotext" if n == "pdftotext" else None),
                patch(
                    "knowledge_builder.processors.prepared.subprocess.run",
                    return_value=subprocess.CompletedProcess(["/fake/pdftotext"], 0, stdout=SAMPLE_BODY, stderr=""),
                ),
            ):
                code, _out, err = _run_cli([
                    "ingest", "--freeze", "https://example.org/paper.pdf",
                    "--root", str(root), "--run", "r1", "--stem", "paper-pdf",
                    "--from-file", str(pdf),
                ])
            self.assertEqual(code, 0, err)

            rel = "_evidence/r1/sources/paper-pdf.txt"
            digest = hashlib.sha256((root / rel).read_bytes()).hexdigest()
            quote = "Design systems preserve visual consistency across independent engineering teams"
            atom = EvidenceAtom(
                id="a1",
                run_id="r1",
                claim_type="FACT",
                statement="Design systems preserve consistency across independent teams.",
                source_uri=rel,
                source_digest=digest,
                captured_at="2026-12-29T08:00:00+00:00",
                confidence="HIGH",
                quote=quote,
                metadata={"round": 1, "url": "https://example.org/paper.pdf"},
            )
            ledger.record_atom(atom)
            rows = load_captures(root, "r1")

            self.assertEqual(_from_file_paths([atom], rows), frozenset({rel}))
            self.assertFalse(_counts_independent(atom, rows, frozenset()))

            with patch(
                "knowledge_builder.research.live_sources.fetch_html",
                side_effect=FreezeError("it is not text (Content-Type: application/octet-stream); pick a page that holds the words"),
            ):
                findings = live_source_findings(root, "r1", rows, [atom])
                self.assertEqual(len(findings), 1)
                self.assertEqual(findings[0]["status"], "blocked")

                code, _out, err = _run_cli([
                    "run", "review", "--root", str(root), "--id", "r1",
                    "--reviewer", "reviewer-b", "--verdict", "pass",
                ])
                self.assertEqual(code, 0, err)
                unconfirmed = assess(
                    root, "r1", ledger.load_state(), {"a1": rel},
                    quotes={"a1": quote}, from_file_paths=frozenset({rel}),
                )
                self.assertFalse(unconfirmed["passed"])
                self.assertFalse(_counts_independent(atom, rows, unconfirmed["found_paths"]))

                code, _out, err = _run_cli([
                    "run", "review", "--root", str(root), "--id", "r1",
                    "--reviewer", "reviewer-b", "--verdict", "pass",
                    "--confirm-source", rel,
                ])
                self.assertEqual(code, 0, err)

            review_json = json.loads((root / "_evidence" / "r1" / "review.json").read_text(encoding="utf-8"))
            self.assertEqual(review_json["confirmed_sources"], [rel])
            confirmed = assess(
                root, "r1", ledger.load_state(), {"a1": rel},
                quotes={"a1": quote}, from_file_paths=frozenset({rel}),
            )
            self.assertTrue(confirmed["passed"], confirmed)
            self.assertIn(rel, confirmed["found_paths"])
            self.assertTrue(_counts_independent(atom, rows, confirmed["found_paths"]))

    def test_backwards_compat_and_cli_validation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "pack"
            _init_run(root, "r1", budget=5)
            html_file = Path(tmp) / "page.html"
            html_file.write_text(f"<!doctype html><html><body><p>{SAMPLE_BODY}</p></body></html>", encoding="utf-8")
            txt_file = Path(tmp) / "note.txt"
            txt_file.write_text(SAMPLE_BODY, encoding="utf-8")

            self.assertFalse(needs_preparation(html_file))
            self.assertFalse(needs_preparation(txt_file))

            code, _out, err = _run_cli([
                "ingest", "--freeze", "https://example.org/page.html",
                "--root", str(root), "--run", "r1", "--stem", "page-html",
                "--from-file", str(html_file),
            ])
            self.assertEqual(code, 0, err)
            code, _out, err = _run_cli([
                "ingest", "--freeze", "https://example.org/note.txt",
                "--root", str(root), "--run", "r1", "--stem", "note-txt",
                "--from-file", str(txt_file),
            ])
            self.assertEqual(code, 0, err)

            rows = load_captures(root, "r1")
            self.assertEqual([r["origin"] for r in rows], ["from-file", "from-file"])
            self.assertEqual([r["command"] for r in rows], [None, None])

            code, _out, err = _run_cli(["ingest", "https://example.org/a", "--prepare", "auto"])
            self.assertEqual(code, 1)
            self.assertIn("--prepare requires --freeze and --from-file", err)

            code, _out, err = _run_cli([
                "ingest", "--freeze", "https://example.org/a",
                "--root", str(root), "--run", "r1", "--stem", "missing-file",
                "--prepare", "mineru",
            ])
            self.assertEqual(code, 1)
            self.assertIn("--prepare requires --from-file", err)


if __name__ == "__main__":
    unittest.main()
