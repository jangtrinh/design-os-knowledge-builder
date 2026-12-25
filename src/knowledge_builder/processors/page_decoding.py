"""Bytes of a fetched page to the text a reader sees, or a refusal.

Bytes that are valid UTF-8 are read as UTF-8 whatever the page declares, because
old servers label UTF-8 pages iso-8859-1. Otherwise the declared charset decides:
byte order mark, then the Content-Type header, then the meta tag.
"""

import codecs
import re
from html.parser import HTMLParser

_BOMS = (
    (codecs.BOM_UTF8, "utf-8-sig"),
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)
# What browsers use for these labels: the wider Windows or national set.
_WIDER = {
    "iso8859-1": "cp1252", "ascii": "cp1252", "shift_jis": "cp932",
    "gb2312": "gb18030", "gbk": "gb18030", "euc_kr": "cp949",
}
# Their bytes can also pass as UTF-8. The declaration wins only when the mark they always leave is there.
_LOOKS_LIKE_UTF8 = {"utf-16": b"\x00", "utf-32": b"\x00", "iso2022": b"\x1b", "hz": b"~{"}
_WIDE = ("utf-16", "utf-32")
_TAG = re.compile(r"<(?:!doctype|html|head|body|div|p)\b", re.IGNORECASE)
_CHARSET = re.compile(r"charset\s*=\s*[\"']?\s*([A-Za-z0-9._:-]+)", re.IGNORECASE)
_COMPRESSED = {"br", "zstd", "deflate", "compress", "x-compress"}
_HEAD_BYTES = 1024
_META_BYTES = 4096


def compression_left(content_encoding):
    """The first Content-Encoding token this tool cannot undo, or None. Unknown labels are ignored."""
    tokens = [token.strip().lower() for token in (content_encoding or "").split(",")]
    return next((token for token in tokens if token in _COMPRESSED), None)


def decode_page(blob, content_type="", errors="replace"):
    """Text of the page. ValueError names why the bytes are not a text page.

    errors="strict" also refuses a page with bytes its charset does not have.
    """
    if blob.lstrip()[:5] == b"%PDF-":
        raise ValueError(
            "it is a PDF, not a web page; save it, run `pdftotext -layout file.pdf page.txt`, "
            "and re-run with --from-file page.txt"
        )
    text = _decode(blob, content_type or "", errors)
    if "\x00" in text[:_HEAD_BYTES] and not _TAG.search(text[:_META_BYTES]):
        kind = f" (Content-Type: {content_type})" if content_type else ""
        raise ValueError(f"it is not text{kind}; pick a page that holds the words")
    return text


def _decode(blob, content_type, errors):
    for mark, codec in _BOMS:
        if blob.startswith(mark):
            return blob.decode(codec, errors=errors)
    declared = _declared(blob, content_type)
    for prefix, mark in _LOOKS_LIKE_UTF8.items():
        if declared and declared.startswith(prefix) and mark in blob:
            return blob.decode(declared, errors=errors)
    try:
        return blob.decode("utf-8")
    except UnicodeDecodeError:
        # A page with tags and no NUL byte is not UTF-16 or UTF-32, whatever it declares.
        usable = declared if declared and not declared.startswith(_WIDE) else "utf-8"
        return blob.decode(usable, errors=errors)


def _declared(blob, content_type):
    """Codec name from the header, else from the meta tag, else None. An unknown label is skipped."""
    header = _CHARSET.search(content_type)
    codec = _text_codec(header.group(1)) if header else None
    if codec:
        return codec
    codec = next(filter(None, map(_text_codec, _meta_labels(blob))), None)
    # A tag readable as ASCII proves the page is not UTF-16 or UTF-32.
    return None if codec and codec.startswith(_WIDE) else codec


class _MetaCharsets(HTMLParser):
    """Charsets named by a charset attribute or a content-type tag, not by a comment or a description."""

    def __init__(self):
        super().__init__()
        self.labels = []

    def handle_starttag(self, tag, attrs):
        if tag != "meta":
            return
        named = {name: value or "" for name, value in attrs}
        self.labels.append(named.get("charset", "").strip())
        if named.get("http-equiv", "").strip().lower() == "content-type":
            found = _CHARSET.search(named.get("content", ""))
            self.labels.append(found.group(1) if found else "")


def _meta_labels(blob):
    parser = _MetaCharsets()
    try:
        parser.feed(blob[:_META_BYTES].decode("latin-1"))
    except AssertionError:
        pass  # Some Python versions raise this on a malformed <![...] section; the tags before it still count
    return parser.labels


def _text_codec(label):
    try:
        name = codecs.lookup(label).name
        b"a".decode(name, errors="replace")  # base64 and the like are codecs, but not text
    except (LookupError, ValueError):
        return None
    return _WIDER.get(name, name)
