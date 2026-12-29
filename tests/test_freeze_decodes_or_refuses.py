"""`ingest --freeze` must store the words a reader sees, or refuse.

It decoded every body as UTF-8 with replacement, so a windows-1252 page, a PDF
and a PNG were all frozen as "✓ Frozen" files full of U+FFFD, a body cut off by
the network was frozen as if it were whole, and a compressed body was kept raw.
"""

import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from knowledge_builder.processors.page_decoding import decode_page
from tests.test_ontology_support import run_cli

WESTERN = "The café résumé shows a naïve façade that an old server sends in its own bytes. " * 5
VIET = "Tiếng Việt có dấu nên bảng mã rất quan trọng khi đóng băng một trang web cũ. " * 5
JAPANESE = "日本語のページを凍結するときは文字コードがとても大切です。" * 12


def page(text, head=""):
    return f"<html><head>{head}</head><body><p>{text}</p></body></html>"


HTML, UTF8 = "text/html", "text/html; charset=utf-8"
PAGES = {
    "header": ("text/html; charset=ISO-8859-1", page(WESTERN).encode("cp1252"), {}),
    "quoted-header": ('text/html; charset="windows-1252"', page(WESTERN).encode("cp1252"), {}),
    "meta": (HTML, page(WESTERN, '<meta charset="windows-1252">').encode("cp1252"), {}),
    "old-meta": (HTML, page(JAPANESE, '<meta http-equiv="Content-Type" content="text/html; charset=Shift_JIS">').encode("shift_jis"), {}),
    "escape-codes": ("text/html; charset=iso-2022-jp", page(JAPANESE).encode("iso2022_jp"), {}),
    "utf16-bom": (HTML, page(VIET).encode("utf-16"), {}),
    "utf16-header": ("text/html; charset=utf-16le", page(VIET).encode("utf-16-le"), {}),
    "utf8-bom": (HTML, page(VIET).encode("utf-8-sig"), {}),
    "utf8-called-latin": ("text/html; charset=iso-8859-1", page(VIET).encode("utf-8"), {}),
    "unknown-charset": ("text/html; charset=x-no-such", page(VIET).encode("utf-8"), {}),
    "utf8-called-utf16": ("text/html; charset=utf-16", page(VIET).encode("utf-8"), {}),
    "utf8-called-japanese": ("text/html; charset=iso-2022-jp", page(VIET).encode("utf-8"), {}),
    "stray-nul": (UTF8, page("\x00" + VIET).encode("utf-8"), {}),
    "meta-talks-about-charset": (HTML, page(WESTERN, '<!-- <meta charset="koi8-r"> --><meta name="description" content="Moving from charset=shift_jis"><meta charset="windows-1252">').encode("cp1252"), {}),
    "meta-quotes-an-arrow": (HTML, page(WESTERN, '<meta name="description" content="From charset=shift_jis -> utf-8"><meta charset="windows-1252">').encode("cp1252"), {}),
    "meta-quotes-a-tag": (HTML, page(WESTERN, '<meta name="description" content="http-equiv=content-type; charset=shift_jis"><meta charset="windows-1252">').encode("cp1252"), {}),
    "meta-in-a-long-comment": (HTML, page(WESTERN, '<!-- <meta charset="koi8-r">' + "x" * 5000 + " -->").encode("cp1252"), {}),
    "json": ("application/json", ('{"k": "' + VIET + '"}').encode("utf-8"), {}),
    "undeclared": (HTML, page(WESTERN).encode("cp1252"), {}),
    "pdf": ("application/pdf", b"%PDF-1.7\n" + bytes(range(256)) * 20, {}),
    "png": ("image/png", b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 20, {}),
    "brotli": (UTF8, page(VIET).encode("utf-8"), {"Content-Encoding": "br"}),
    "gzip-then-brotli": (UTF8, page(VIET).encode("utf-8"), {"Content-Encoding": ["gzip", "br"]}),
    "odd-length": (UTF8, page(VIET).encode("utf-8"), {"Content-Length": "\u00b2"}),
    "odd-encoding-label": (UTF8, page(VIET).encode("utf-8"), {"Content-Encoding": "UTF-8"}),
    "cut": (UTF8, page(VIET).encode("utf-8"), {"Content-Length": "99999"}),
    "cut-chunk": (UTF8, b"ffff\r\n" + page(VIET).encode("utf-8"), {"Transfer-Encoding": "chunked"}),
}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        kind, body, extra = PAGES[self.path.strip("/")]
        self.send_response(200)
        headers = {"Content-Type": kind, "Connection": "close", **extra}
        if "Transfer-Encoding" not in headers:
            headers.setdefault("Content-Length", str(len(body)))
        for name, value in headers.items():
            for item in value if isinstance(value, list) else [value]:
                self.send_header(name, item)
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def log_message(self, *args):
        pass


class TestFreezeDecodesOrRefuses(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from knowledge_builder.processors import net_guard

        cls._orig_allow_private = net_guard._ALLOW_PRIVATE_HOSTS
        net_guard._ALLOW_PRIVATE_HOSTS = True
        cls.server = HTTPServer(("127.0.0.1", 0), _Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        from knowledge_builder.processors import net_guard

        cls.server.shutdown()
        cls.server.server_close()
        net_guard._ALLOW_PRIVATE_HOSTS = cls._orig_allow_private

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        code, out, err = run_cli(["knowledge-builder", "run", "init", "--root", str(self.root), "--id", "r", "--budget", "50"])
        self.assertEqual(code, 0, out + err)

    def freeze(self, name):
        url = f"http://127.0.0.1:{self.server.server_port}/{name}"
        code, out, err = run_cli(
            ["knowledge-builder", "ingest", "--freeze", url, "--root", str(self.root), "--run", "r", "--stem", name]
        )
        path = self.root / "_evidence/r/sources" / f"{name}.txt"
        return code, out, err, path.read_text(encoding="utf-8") if path.exists() else None

    def test_page_is_stored_in_the_words_it_was_written_in(self):
        for name, words in (
            ("header", WESTERN), ("quoted-header", WESTERN), ("meta", WESTERN), ("meta-talks-about-charset", WESTERN), ("meta-quotes-an-arrow", WESTERN),
                            ("meta-quotes-a-tag", WESTERN), ("old-meta", JAPANESE),
            ("escape-codes", JAPANESE), ("utf16-bom", VIET), ("utf16-header", VIET), ("utf8-bom", VIET),
            ("utf8-called-latin", VIET), ("unknown-charset", VIET), ("utf8-called-utf16", VIET),
            ("utf8-called-japanese", VIET), ("stray-nul", VIET), ("json", VIET), ("odd-encoding-label", VIET), ("odd-length", VIET),
        ):
            with self.subTest(page=name):
                code, out, err, text = self.freeze(name)
                self.assertEqual(code, 0, out + err)
                self.assertIn(words.strip(), text)
                self.assertNotIn("\ufffd", text)
                self.assertNotIn("\ufeff", text)
                self.assertNotIn("unreadable", out + err)

    def test_label_that_names_no_text_charset_is_ignored(self):
        body = page(WESTERN, '<meta charset="windows-1252">').encode("cp1252")
        for label in ("base64", "zlib", "rot13", "idna", "undefined", "x" * 300):
            with self.subTest(label=label):
                self.assertIn(WESTERN.strip(), decode_page(body, f"text/html; charset={label}"))

    def test_body_that_is_not_a_whole_text_page_is_refused_with_the_reason(self):
        for name, reason in (
            ("pdf", "pdftotext"), ("png", "not text"), ("brotli", "br"), ("gzip-then-brotli", "br"), ("cut", "cut off"), ("cut-chunk", "could not fetch"),
        ):
            with self.subTest(page=name):
                code, out, err, text = self.freeze(name)
                self.assertEqual(code, 1, out + err)
                self.assertIn(reason, err)
                self.assertIsNone(text)
        self.assertEqual((self.root / "_evidence/r/captures.jsonl").exists(), False)

    def test_characters_that_stay_unreadable_are_counted(self):
        for name in ("undeclared", "meta-in-a-long-comment"):
            with self.subTest(page=name):
                code, out, err, text = self.freeze(name)
                self.assertEqual(code, 0, out + err)
                lost = text.count("\ufffd")
                self.assertGreater(lost, 0)
                self.assertIn(f"{lost} unreadable characters", err)


class TestSavedFileDecodesOrRefuses(unittest.TestCase):
    """`--from-file` is where every refusal sends the reader, so it must read the same pages."""

    def freeze(self, blob):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code, out, err = run_cli(["knowledge-builder", "run", "init", "--root", tmp, "--id", "r", "--budget", "5"])
            self.assertEqual(code, 0, out + err)
            saved = root / "saved.html"
            saved.write_bytes(blob)
            code, out, err = run_cli(["knowledge-builder", "ingest", "--freeze", "https://example.com/a", "--from-file", str(saved),
                                      "--root", tmp, "--run", "r", "--stem", "a"])
            path = root / "_evidence/r/sources/a.txt"
            return code, out + err, path.read_text(encoding="utf-8") if path.exists() else None

    def test_saved_page_is_read_in_its_own_charset(self):
        for name, words in (("meta", WESTERN), ("old-meta", JAPANESE), ("utf16-bom", VIET), ("utf8-bom", VIET)):
            with self.subTest(page=name):
                code, said, text = self.freeze(PAGES[name][1])
                self.assertEqual(code, 0, said)
                self.assertIn(words.strip(), text)
                self.assertNotIn("\ufeff", text)
                self.assertNotIn("unreadable", said)

    def test_saved_file_that_cannot_be_read_as_text_is_refused(self):
        plain_pdf = b"%PDF-1.4\n" + b"1 0 obj << /Type /Catalog >> endobj\n" * 20
        for blob, reason in ((PAGES["pdf"][1], "pdftotext"), (plain_pdf, "pdftotext"), (PAGES["png"][1], "--from-file"), (PAGES["undeclared"][1], "UTF-8")):
            with self.subTest(start=blob[:12]):
                code, said, text = self.freeze(blob)
                self.assertEqual(code, 1, said)
                self.assertIn(reason, said)
                self.assertNotIn("Traceback", said)
                self.assertIsNone(text)

    def test_replacement_character_that_is_in_the_file_is_not_called_a_new_save(self):
        code, said, text = self.freeze(page("\ufffd " + VIET).encode("utf-8"))
        self.assertEqual(code, 0, said)
        self.assertIn("1 unreadable characters", said)
        self.assertNotIn("--from-file", said)


if __name__ == "__main__":
    unittest.main()
