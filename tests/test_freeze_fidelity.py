"""Phase 2 Slice C & D: freeze metadata capture and landmark pruning invariants."""

import html
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from html.parser import HTMLParser
from pathlib import Path
from unittest.mock import patch

from knowledge_builder.ontology.claim_atoms import header_field
from knowledge_builder.processors.html_text import extract_html, page_text
from knowledge_builder.processors.web_freeze import MIN_CHARS, freeze_web_source
from knowledge_builder.quote_rules import capture_body, quote_failure
from tests.test_freeze_decodes_or_refuses import JAPANESE, PAGES, VIET, WESTERN
from tests.test_ingest_freeze import PAGE as INGEST_PAGE

_LEGACY_SKIP = {"script", "style", "noscript", "svg", "head"}
_LEGACY_BLOCK = {
    "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "br", "pre",
    "section", "article", "td", "th", "dt", "dd",
}


class _LegacyTextExtractor(HTMLParser):
    """Frozen copy of pre-Phase-2 _TextExtractor for golden parity checks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip_depth = 0

    def handle_starttag(self, tag, attrs):
        if tag in _LEGACY_SKIP:
            self.skip_depth += 1
        elif tag in _LEGACY_BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _LEGACY_SKIP and self.skip_depth:
            self.skip_depth -= 1
        elif tag in _LEGACY_BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip_depth:
            self.parts.append(data)


def _legacy_page_text(raw_html: str) -> str:
    parser = _LegacyTextExtractor()
    parser.feed(raw_html)
    text = html.unescape("".join(parser.parts))
    lines = [re.sub(r"[ \t\xa0]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _filler(tag: str = "article", n: int = 8) -> str:
    sentence = "Verified benchmark measurements remain stable across repeated local test executions. "
    return f"<{tag}><p>{sentence * n}</p></{tag}>"


def _init_run(root: Path, run_id: str = "r1") -> None:
    import knowledge_builder.cli as cli_mod

    out, err = io.StringIO(), io.StringIO()
    with (
        patch("sys.argv", ["knowledge-builder", "run", "init", "--root", str(root), "--id", run_id, "--budget", "10"]),
        redirect_stdout(out),
        redirect_stderr(err),
    ):
        cli_mod.main()


def _freeze_html(root: Path, html_doc: str, url: str = "https://news.example.com/posts/item", stem: str = "item") -> Path:
    saved = root / f"{stem}.html"
    saved.write_text(html_doc, encoding="utf-8")
    rel, _sha, _chars = freeze_web_source(url, root, "r1", stem, from_file=saved)
    return root / rel


class TestFreezeMetadata(unittest.TestCase):
    def test_jsonld_graph_news_article_extracts_published_and_publisher(self):
        ld = json.dumps({
            "@context": "https://schema.org",
            "@graph": [
                {"@type": "WebSite", "name": "Ignored Site"},
                {
                    "@type": "NewsArticle",
                    "datePublished": "2024-03-05T10:00:00Z",
                    "dateModified": "2024-03-06T12:30:00+07:00",
                    "author": {"@type": "Person", "name": "Ada Lovelace"},
                    "publisher": {"@type": "Organization", "name": "Analytical Press"},
                },
            ],
        })
        doc = f'<html><head><script type="application/ld+json">{ld}</script></head><body>{_filler()}</body></html>'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_run(root)
            path = _freeze_html(root, doc)
            text = path.read_text(encoding="utf-8")
        self.assertIn("Extract: landmarks-v1\n", text)
        self.assertIn("Published: 2024-03-05\n", text)
        self.assertIn("Modified: 2024-03-06\n", text)
        self.assertIn("Meta-Author: Ada Lovelace\n", text)
        self.assertIn("Meta-Publisher: Analytical Press\n", text)

    def test_malformed_jsonld_and_placeholder_values_are_rejected(self):
        doc = (
            '<html><head>'
            '<script type="application/ld+json">{not valid json</script>'
            '<meta name="author" content="{{title}}">'
            '<meta name="publisher" content="-">'
            '<meta property="og:site_name" content="${env.SITE}">'
            '<meta property="article:published_time" content="2024-02-30T00:00:00Z">'
            f'</head><body>{_filler()}</body></html>'
        )
        extracted = extract_html(doc, source_url="https://example.com/a", min_chars=MIN_CHARS)
        self.assertEqual(extracted.metadata, {})

    def test_iso_timestamp_with_z_suffix_becomes_date_only(self):
        doc = (
            '<html><head>'
            '<meta property="article:published_time" content="2024-03-05T10:00:00Z">'
            f'</head><body>{_filler()}</body></html>'
        )
        extracted = extract_html(doc, source_url="https://example.com/a", min_chars=MIN_CHARS)
        self.assertEqual(extracted.metadata.get("Published"), "2024-03-05")

    def test_header_injection_in_metadata_cannot_forge_source_url_or_break_header(self):
        evil = "Fake\n\nSource-URL: https://evil.example/forged"
        doc = (
            '<html><head>'
            f'<link rel="canonical" href="https://example.com/ok\n\nSource-URL: https://evil.example/forged">'
            f'<meta property="og:title" content="{evil}">'
            f'<meta property="og:site_name" content="{evil}">'
            f'<meta name="publisher" content="{evil}">'
            f'</head><body>{_filler()}</body></html>'
        )
        real_url = "https://real.example.com/article"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_run(root)
            path = _freeze_html(root, doc, url=real_url)
            raw = path.read_text(encoding="utf-8")
            header, sep, body = raw.partition("\n\n")
            self.assertEqual(sep, "\n\n")
            self.assertNotIn("\n\n", header)
            source_url_lines = [ln for ln in header.splitlines() if ln.startswith("Source-URL:")]
            self.assertEqual(source_url_lines, [f"Source-URL: {real_url}"])
            self.assertEqual(header_field(path, "Source-URL"), real_url)
            self.assertEqual(capture_body(raw), body)
            self.assertNotIn("Canonical-URL:", header)

    def test_oversized_70kb_jsonld_script_is_ignored(self):
        huge = '{"@type":"NewsArticle","datePublished":"2024-01-01","pad":"' + ("x" * 70_000) + '"}'
        doc = f'<html><head><script type="application/ld+json">{huge}</script></head><body>{_filler()}</body></html>'
        extracted = extract_html(doc, source_url="https://example.com/a", min_chars=MIN_CHARS)
        self.assertNotIn("Published", extracted.metadata)

    def test_relative_canonical_url_is_resolved_and_javascript_url_dropped(self):
        doc_rel = (
            '<html><head><link rel="canonical" href="../canonical-page">'
            f'</head><body>{_filler()}</body></html>'
        )
        ext_rel = extract_html(doc_rel, source_url="https://example.com/dir/page", min_chars=MIN_CHARS)
        self.assertEqual(ext_rel.metadata.get("Canonical-URL"), "https://example.com/canonical-page")

        doc_js = (
            '<html><head><link rel="canonical" href="javascript:alert(1)">'
            '<meta property="og:url" content="javascript:void(0)">'
            f'</head><body>{_filler()}</body></html>'
        )
        ext_js = extract_html(doc_js, source_url="https://example.com/dir/page", min_chars=MIN_CHARS)
        self.assertNotIn("Canonical-URL", ext_js.metadata)


class TestLandmarkPruning(unittest.TestCase):
    def test_golden_page_text_parity_with_legacy_extractor(self):
        rich = (
            "<html><head><title>Title</title><style>p{color:red}</style><script>const x = 1;</script></head>"
            "<body><header><h1>Site Banner</h1><nav><a>Home</a><a>About</a></nav></header>"
            "<main><article><h2>Article Heading</h2><p>Alpha &amp; beta&nbsp;gamma.</p>"
            "<div role='dialog'>Popup text</div><footer>Article byline footer.</footer></article></main>"
            "<aside><p>Related links</p></aside><footer>Site copyright</footer></body></html>"
        )
        samples = [
            INGEST_PAGE,
            rich,
            f"<html><body><p>{WESTERN}</p></body></html>",
            f"<html><body><p>{VIET}</p></body></html>",
            f"<html><body><p>{JAPANESE}</p></body></html>",
            "<span>Revenue</span><noscript><div>x</div></noscript><span>grew</span>",
            "Price<svg><foreignObject><div>hidden</div></foreignObject></svg>rose",
        ]
        self.assertEqual(page_text("<span>Revenue</span><noscript><div>x</div></noscript><span>grew</span>"), "Revenue\ngrew")
        self.assertEqual(page_text("Price<svg><foreignObject><div>hidden</div></foreignObject></svg>rose"), "Price\nrose")
        for _name, (mime, raw_bytes, _extra) in PAGES.items():
            if mime.startswith("text/html"):
                try:
                    samples.append(raw_bytes.decode("utf-8"))
                except UnicodeDecodeError:
                    continue
        for idx, sample in enumerate(samples):
            with self.subTest(sample=idx):
                self.assertEqual(page_text(sample), _legacy_page_text(sample))

    def test_pruning_drops_chrome_but_keeps_footer_inside_article_and_main(self):
        doc = (
            "<html><body>"
            "<header>SITE_HEADER_CHROME</header>"
            "<nav>TOP_NAV_CHROME</nav>"
            "<aside>SIDEBAR_ASIDE_CHROME</aside>"
            "<div role='dialog'>MODAL_DIALOG_CHROME</div>"
            "<main><article>"
            f"<p>{'Substantive article evidence sentence for reliable extraction. ' * 5}</p>"
            "<nav>IN_ARTICLE_NAV_DROP</nav>"
            "<footer>ARTICLE_BYLINE_KEEP</footer>"
            "</article></main>"
            "<footer>SITE_FOOTER_CHROME</footer>"
            "</body></html>"
        )
        extracted = extract_html(doc, min_chars=MIN_CHARS)
        self.assertEqual(extracted.extract_mode, "landmarks-v1")
        for dropped in (
            "SITE_HEADER_CHROME",
            "TOP_NAV_CHROME",
            "SIDEBAR_ASIDE_CHROME",
            "MODAL_DIALOG_CHROME",
            "IN_ARTICLE_NAV_DROP",
            "SITE_FOOTER_CHROME",
        ):
            self.assertNotIn(dropped, extracted.body)
        self.assertIn("ARTICLE_BYLINE_KEEP", extracted.body)

    def test_nav_only_page_triggers_undo_guard_full(self):
        nav_body = "Navigation link entry label. " * 15
        doc = f"<html><body><nav><p>{nav_body}</p></nav></body></html>"
        extracted = extract_html(doc, min_chars=MIN_CHARS)
        self.assertEqual(extracted.extract_mode, "full")
        self.assertEqual(extracted.body, extracted.full_text)
        self.assertGreaterEqual(len(extracted.body), MIN_CHARS)

    def test_page_with_full_text_at_least_min_chars_is_never_refused(self):
        doc = f"<html><body><nav><p>{'Menu item entry text here. ' * 12}</p></nav><p>Short body.</p></body></html>"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_run(root)
            path = _freeze_html(root, doc, stem="nav-only")
            text = path.read_text(encoding="utf-8")
        self.assertIn("Extract: full\n", text)

    def test_superset_invariant_and_cross_landmark_quote_fails_recheck(self):
        doc = (
            "<html><body>"
            "<article>"
            "<p>First intact sentence inside the main article body stays verbatim.</p>"
            "<nav>Removed navigation banner separating adjacent article blocks.</nav>"
            "<p>Second intact sentence inside the main article body stays verbatim.</p>"
            f"<p>{'Supporting evidence sentence to exceed the extraction threshold. ' * 4}</p>"
            "</article>"
            "</body></html>"
        )
        extracted = extract_html(doc, min_chars=MIN_CHARS)
        self.assertEqual(extracted.extract_mode, "landmarks-v1")
        full = page_text(doc)
        capture_text = f"Source-URL: https://example.com/a\nFetched: 2026-12-29T00:00:00+00:00\nExtract: {extracted.extract_mode}\n\n{extracted.body}\n"

        # Intra-block quotes passing on pruned capture also pass on full page_text
        for quote in (
            "First intact sentence inside the main article body stays verbatim.",
            "Second intact sentence inside the main article body stays verbatim.",
        ):
            self.assertIsNone(quote_failure(capture_text, quote))
            self.assertIsNone(quote_failure(full, quote))

        # Quote crossing removed <nav> passes on pruned capture, fails on full live page_text (--recheck)
        crossing = (
            "First intact sentence inside the main article body stays verbatim.\n"
            "Second intact sentence inside the main article body stays verbatim."
        )
        self.assertIsNone(quote_failure(capture_text, crossing))
        self.assertIsNotNone(quote_failure(full, crossing))

    def test_inline_aside_negation_is_kept_while_block_nav_is_pruned(self):
        doc = (
            "<html><body>"
            "<p>The new drug is <aside>not</aside> effective for adults over sixty in clinical trials.</p>\n"
            "  <nav>Menu Item Should Drop</nav>\n"
            f"{_filler('article', 6)}"
            "</body></html>"
        )
        extracted = extract_html(doc, min_chars=MIN_CHARS)
        self.assertEqual(extracted.extract_mode, "landmarks-v1")
        self.assertIn("The new drug is not effective for adults over sixty", extracted.body)
        self.assertNotIn("Menu Item Should Drop", extracted.body)
        capture_text = (
            "Source-URL: https://example.com/trial\n"
            "Fetched: 2026-12-29T00:00:00+00:00\n"
            f"Extract: {extracted.extract_mode}\n\n{extracted.body}\n"
        )
        dropped_neg = "The new drug is effective for adults over sixty"
        self.assertIsNotNone(quote_failure(capture_text, dropped_neg))
        self.assertIsNotNone(quote_failure(page_text(doc), dropped_neg))

    def test_legacy_capture_without_extract_header_verifies_identically(self):
        quote = "Legacy frozen capture text remains fully verifiable without an Extract header."
        legacy_capture = (
            "Source-URL: https://example.com/legacy\n"
            "Fetched: 2026-10-01T00:00:00+00:00\n"
            "\n"
            f"{quote}\n"
        )
        self.assertIsNone(quote_failure(legacy_capture, quote))
        self.assertEqual(capture_body(legacy_capture), f"{quote}\n")


if __name__ == "__main__":
    unittest.main()
