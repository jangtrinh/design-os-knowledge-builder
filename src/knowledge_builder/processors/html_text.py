"""Single-pass HTML text extraction with landmark pruning and metadata capture.

`page_text(raw_html)` preserves full-page extraction so verification and
`--recheck` always see a superset of pruned captures.
"""

from datetime import date
import html
from html.parser import HTMLParser
import json
import re
from typing import NamedTuple
import urllib.parse

_SKIP = {"script", "style", "noscript", "svg", "head"}
_BLOCK = {
    "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "br", "pre",
    "section", "article", "td", "th", "dt", "dd",
}
_VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input",
    "link", "meta", "param", "source", "track", "wbr",
})
_DROP_ANYWHERE_TAGS = frozenset({"nav"})
_DROP_ANYWHERE_ROLES = frozenset({"navigation", "menu", "menubar", "dialog", "alertdialog", "search"})
_DROP_OUTSIDE_CONTENT_TAGS = frozenset({"aside", "header", "footer", "form"})
_DROP_OUTSIDE_CONTENT_ROLES = frozenset({"complementary", "banner", "contentinfo"})
_CONTENT_TAGS = frozenset({"main", "article"})
_MAX_JSONLD_CHARS = 65536
_MAX_META_CHARS = 200
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_WS_RE = re.compile(r"[ \t\xa0]+")


class ExtractedPage(NamedTuple):
    body: str
    full_text: str
    extract_mode: str
    metadata: dict[str, str]


def _clean_text(parts: list[str]) -> str:
    text = html.unescape("".join(parts))
    lines = [_WS_RE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _has_bad_template(raw: str) -> bool:
    return "{{" in raw or "}}" in raw or "${" in raw


def _sanitize_text(raw: object) -> str | None:
    if not isinstance(raw, str) or _has_bad_template(raw):
        return None
    cleaned = "".join(" " if (ord(ch) < 32 or ord(ch) == 127) else ch for ch in raw)
    cleaned = " ".join(cleaned.split())[:_MAX_META_CHARS].strip()
    if not cleaned or not any(ch.isalnum() for ch in cleaned):
        return None
    return cleaned


def _sanitize_url(raw: object, source_url: str) -> str | None:
    if not isinstance(raw, str) or _has_bad_template(raw):
        return None
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return None
    stripped = raw.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        return None
    try:
        resolved = urllib.parse.urljoin(source_url, stripped) if source_url else stripped
        parsed = urllib.parse.urlsplit(resolved)
    except ValueError:
        return None
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return None
    if len(resolved) > _MAX_META_CHARS:
        return None
    return resolved


def _sanitize_date(raw: object) -> str | None:
    if not isinstance(raw, str) or _has_bad_template(raw):
        return None
    cleaned = "".join(" " if (ord(ch) < 32 or ord(ch) == 127) else ch for ch in raw).strip()
    match = _DATE_RE.match(cleaned)
    if not match:
        return None
    iso_day = match.group(1)
    try:
        date.fromisoformat(iso_day)
    except ValueError:
        return None
    return iso_day


def _name_candidates(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        name = value.get("name")
        return [name] if isinstance(name, str) else []
    if isinstance(value, list):
        names: list[str] = []
        for item in value:
            if isinstance(item, str):
                names.append(item)
            elif isinstance(item, dict) and isinstance(item.get("name"), str):
                names.append(item["name"])
        return names
    return []


def _walk_jsonld(node: object, buckets: dict[str, list[str]], depth: int = 0) -> None:
    if depth > 20:
        return
    if isinstance(node, list):
        for item in node:
            _walk_jsonld(item, buckets, depth + 1)
        return
    if not isinstance(node, dict):
        return
    if "datePublished" in node and isinstance(node["datePublished"], str):
        buckets["ld_published"].append(node["datePublished"])
    if "dateModified" in node and isinstance(node["dateModified"], str):
        buckets["ld_modified"].append(node["dateModified"])
    if "author" in node:
        buckets["ld_author"].extend(_name_candidates(node["author"]))
    if "publisher" in node:
        buckets["ld_publisher"].extend(_name_candidates(node["publisher"]))
    if "@graph" in node:
        _walk_jsonld(node["@graph"], buckets, depth + 1)


def _first_valid(candidates: list[str], fn) -> str | None:
    for item in candidates:
        cleaned = fn(item)
        if cleaned is not None:
            return cleaned
    return None


class _PageExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.full_parts: list[str] = []
        self.pruned_parts: list[str] = []
        self.skip_depth = 0
        self.prune_depth = 0
        self.content_depth = 0
        self._stack: list[tuple[str, bool, bool]] = []
        self._in_title = False
        self._title_parts: list[str] = []
        self._in_jsonld = False
        self._jsonld_parts: list[str] = []
        self._jsonld_len = 0
        self._jsonld_overflow = False
        self.buckets: dict[str, list[str]] = {
            "title": [],
            "canonical": [],
            "og_url": [],
            "ld_published": [],
            "article_published": [],
            "ld_modified": [],
            "article_modified": [],
            "ld_author": [],
            "meta_author": [],
            "ld_publisher": [],
            "meta_publisher": [],
            "og_site_name": [],
        }

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if tag == "title" and not self._in_title:
            self._in_title = True
            self._title_parts = []
        elif tag == "link":
            if "canonical" in attr_map.get("rel", "").lower().split() and attr_map.get("href"):
                self.buckets["canonical"].append(attr_map["href"])
        elif tag == "meta":
            key = (attr_map.get("property") or attr_map.get("name") or "").strip().lower()
            content = attr_map.get("content", "")
            if content:
                target = {
                    "og:url": "og_url",
                    "og:site_name": "og_site_name",
                    "article:published_time": "article_published",
                    "article:modified_time": "article_modified",
                    "og:updated_time": "article_modified",
                    "author": "meta_author",
                    "article:author": "meta_author",
                    "publisher": "meta_publisher",
                }.get(key)
                if target:
                    self.buckets[target].append(content)
        elif tag == "script":
            media_type = attr_map.get("type", "").split(";", 1)[0].strip().lower()
            if media_type == "application/ld+json":
                self._in_jsonld = True
                self._jsonld_parts = []
                self._jsonld_len = 0
                self._jsonld_overflow = False

        if tag in _SKIP:
            self.skip_depth += 1
        elif tag in _BLOCK:
            if not self.skip_depth:
                self.full_parts.append("\n")
                if not self.prune_depth:
                    self.pruned_parts.append("\n")

        roles = set(attr_map.get("role", "").strip().lower().split())
        drop = (
            tag in _DROP_ANYWHERE_TAGS
            or bool(roles & _DROP_ANYWHERE_ROLES)
            or (
                self.content_depth == 0
                and (tag in _DROP_OUTSIDE_CONTENT_TAGS or bool(roles & _DROP_OUTSIDE_CONTENT_ROLES))
            )
        )
        is_content = tag in _CONTENT_TAGS
        if tag not in _VOID_TAGS:
            was_pruned = self.prune_depth > 0
            self._stack.append((tag, drop, is_content))
            if drop:
                self.prune_depth += 1
            if is_content:
                self.content_depth += 1
            if not self.skip_depth and not was_pruned and self.prune_depth > 0:
                self.pruned_parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag == "title" and self._in_title:
            self._in_title = False
            if self._title_parts:
                self.buckets["title"].append("".join(self._title_parts))
        elif tag == "script" and self._in_jsonld:
            self._in_jsonld = False
            if not self._jsonld_overflow:
                try:
                    data = json.loads("".join(self._jsonld_parts), strict=False)
                except (ValueError, TypeError, RecursionError):
                    data = None
                if data is not None:
                    _walk_jsonld(data, self.buckets)
            self._jsonld_parts = []

        if tag in _SKIP and self.skip_depth:
            self.skip_depth -= 1
        elif tag in _BLOCK:
            if not self.skip_depth:
                self.full_parts.append("\n")
                if not self.prune_depth:
                    self.pruned_parts.append("\n")

        for idx in range(len(self._stack) - 1, -1, -1):
            if self._stack[idx][0] == tag:
                was_pruned = self.prune_depth > 0
                for _t, dropped, is_content in self._stack[idx:]:
                    if dropped and self.prune_depth:
                        self.prune_depth -= 1
                    if is_content and self.content_depth:
                        self.content_depth -= 1
                del self._stack[idx:]
                if not self.skip_depth and was_pruned and self.prune_depth == 0:
                    self.pruned_parts.append("\n")
                break

    def handle_data(self, data: str) -> None:
        if self._in_title:
            self._title_parts.append(data)
        if self._in_jsonld and not self._jsonld_overflow:
            self._jsonld_len += len(data)
            if self._jsonld_len > _MAX_JSONLD_CHARS:
                self._jsonld_overflow = True
                self._jsonld_parts = []
            else:
                self._jsonld_parts.append(data)
        if not self.skip_depth:
            self.full_parts.append(data)
            if not self.prune_depth:
                self.pruned_parts.append(data)


def extract_html(raw_html: str, source_url: str = "", min_chars: int = 200) -> ExtractedPage:
    """Extract pruned body, full text, extract mode label, and sanitized metadata."""
    parser = _PageExtractor()
    parser.feed(raw_html)
    full = _clean_text(parser.full_parts)
    pruned = _clean_text(parser.pruned_parts)
    if len(pruned) < max(min_chars, 0.2 * len(full)):
        body, mode = full, "full"
    else:
        body, mode = pruned, "landmarks-v1"

    b = parser.buckets
    metadata: dict[str, str] = {}
    url_val = _first_valid(b["canonical"] + b["og_url"], lambda raw: _sanitize_url(raw, source_url))
    pub_val = _first_valid(b["ld_published"] + b["article_published"], _sanitize_date)
    mod_val = _first_valid(b["ld_modified"] + b["article_modified"], _sanitize_date)
    author_val = _first_valid(b["ld_author"] + b["meta_author"], _sanitize_text)
    publisher_val = _first_valid(b["ld_publisher"] + b["meta_publisher"] + b["og_site_name"], _sanitize_text)
    for key, val in (
        ("Canonical-URL", url_val),
        ("Published", pub_val),
        ("Modified", mod_val),
        ("Meta-Author", author_val),
        ("Meta-Publisher", publisher_val),
    ):
        if val is not None:
            metadata[key] = val
    return ExtractedPage(body=body, full_text=full, extract_mode=mode, metadata=metadata)


def page_text(raw_html: str) -> str:
    """Full visible page text (matches legacy _TextExtractor output)."""
    return extract_html(raw_html).full_text
