"""Freeze one web page as plain text under a run's sources/ directory.

The quote in an evidence atom must come from this file, not from a summary.
The request asks for identity encoding; a gzip body is decoded anyway because
some servers compress regardless. An existing file is never overwritten.
"""

import gzip
import hashlib
import http.client
import io
import os
import re
import stat
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from knowledge_builder.containment import ContainmentError, read_bytes_nofollow
from knowledge_builder.processors.html_text import extract_html, page_text
from knowledge_builder.processors.net_guard import validate_public_url
from knowledge_builder.processors.page_decoding import compression_left, decode_page
from knowledge_builder.quote_check import normalise_newlines


MIN_CHARS = 200
_BOT_STATUS_CODES = {401, 403, 429}
_BOT_FALLBACK_HINT = (
    "site blocks automated fetch; save the page from a browser and re-run with "
    "--from-file <saved.html>"
)
_HTML_LEAD = re.compile(r"\s*<(?:!doctype\b|html\b|head\b|body\b)", re.IGNORECASE)
STEM = re.compile(r"[a-z0-9][a-z0-9-]*")
_METADATA_HEADER_KEYS = ("Canonical-URL", "Published", "Modified", "Meta-Author", "Meta-Publisher")


class FreezeError(Exception):
    """The page could not be frozen. Nothing was written."""


class _HttpOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Check the scheme and public IP of every redirect before it is followed."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        scheme = urllib.parse.urlsplit(newurl).scheme.lower()
        if scheme not in ("http", "https"):
            raise FreezeError(f"refusing redirect to a non-http(s) url: {newurl}")
        try:
            validate_public_url(newurl)
        except ValueError as exc:
            raise FreezeError(f"refusing redirect: {exc}") from exc
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_MAX_BYTES = 10 * 1024 * 1024


def _validate_url(url):
    if not isinstance(url, str) or any(ch in url for ch in ("\r", "\n", "\t", " ")):
        raise FreezeError(f"--freeze needs an http or https url without whitespace: {url!r}")
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise FreezeError(f"--freeze needs an http or https url: {url}: {exc}") from exc
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc or not parsed.hostname:
        raise FreezeError(f"--freeze needs an http or https url: {url}")
    return url


def fetch_html(url):
    _validate_url(url)
    try:
        validate_public_url(url)
    except ValueError as exc:
        raise FreezeError(f"could not fetch {url}: {exc}") from exc
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Macintosh) knowledge-builder-freeze",
            "Accept-Encoding": "identity",
        },
    )
    try:
        with urllib.request.build_opener(_HttpOnlyRedirect).open(req, timeout=30) as resp:
            headers = resp.headers
            blob = resp.read(_MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        if code in _BOT_STATUS_CODES:
            raise FreezeError(f"could not fetch {url}: {exc} ({_BOT_FALLBACK_HINT})") from exc
        raise FreezeError(f"could not fetch {url}: {exc}") from exc
    except (OSError, http.client.HTTPException) as exc:
        raise FreezeError(f"could not fetch {url}: {exc}") from exc
    if len(blob) > _MAX_BYTES:
        raise FreezeError(f"response from {url} exceeds {_MAX_BYTES} bytes")
    _require_whole(url, headers, len(blob))
    if blob[:2] == b"\x1f\x8b":
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(blob)) as gz:
                blob = gz.read(_MAX_BYTES + 1)
        except (OSError, EOFError) as exc:
            raise FreezeError(f"could not decompress {url}: {exc}") from exc
        if len(blob) > _MAX_BYTES:
            raise FreezeError(f"decompressed response from {url} exceeds {_MAX_BYTES} bytes")
    try:
        return decode_page(blob, headers.get("Content-Type"))
    except ValueError as exc:
        raise FreezeError(f"could not freeze {url}: {exc}") from exc


def _require_whole(url, headers, size):
    """Refuse a body that is still compressed or shorter than the server announced."""
    coding = compression_left(",".join(headers.get_all("Content-Encoding") or ()))
    if coding:
        raise FreezeError(
            f"{url} answered with {coding} compression, which this tool cannot undo; "
            "save the page from a browser and re-run with --from-file <saved.html>"
        )
    announced = (headers.get("Content-Length") or "").strip()
    if "Transfer-Encoding" not in headers and re.fullmatch(r"[0-9]+", announced) and size < int(announced):
        raise FreezeError(f"{url} was cut off after {size} of {announced} bytes; run the same command again")


def read_local_html(from_file):
    path = Path(from_file)
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise FreezeError(f"could not read --from-file {from_file}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise FreezeError(f"could not read --from-file {from_file}: refusing symlinked file")
    if not stat.S_ISREG(info.st_mode):
        raise FreezeError(f"could not read --from-file {from_file}: not a regular file")
    if info.st_size > _MAX_BYTES:
        raise FreezeError(f"could not read --from-file {from_file}: exceeds {_MAX_BYTES} bytes")
    try:
        return decode_page(read_bytes_nofollow(path), errors="strict")
    except UnicodeError as exc:
        raise FreezeError(f"could not read --from-file {from_file}: {exc}; save it as UTF-8 and run the same command again") from exc
    except (OSError, ValueError) as exc:
        raise FreezeError(f"could not read --from-file {from_file}: {exc}") from exc


def _open_dir(name, dir_fd=None):
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_DIRECTORY", 0)
    return os.open(name, flags, dir_fd=dir_fd)


def _open_run_sources(root, run_id):
    """Descriptor of _evidence/<run>/sources, walked one name at a time with no symlink followed.

    The returned descriptor names the directory inode itself, so a later swap
    of any path component cannot redirect a write made through it.
    """
    if run_id in {"", ".", ".."} or "/" in run_id or "\\" in run_id:
        raise FreezeError(f"run id is not a single path segment: {run_id}")
    fds = []
    try:
        try:
            fds.append(_open_dir(os.path.realpath(root)))
            fds.append(_open_dir("_evidence", fds[-1]))
            fds.append(_open_dir(run_id, fds[-1]))
            info = os.stat("state.json", dir_fd=fds[-1], follow_symlinks=False)
        except FileNotFoundError:
            raise FreezeError(f"run is not initialized: {run_id}") from None
        except OSError as exc:
            raise FreezeError(f"refusing symlinked or non-directory output for run {run_id}: {exc}") from exc
        if not stat.S_ISREG(info.st_mode):
            raise FreezeError(f"run is not initialized: {run_id}")
        return fds.pop(), fds
    except BaseException:
        for fd in fds:
            os.close(fd)
        raise


def _open_sources(run_fd):
    try:
        try:
            return _open_dir("sources", run_fd)
        except FileNotFoundError:
            os.mkdir("sources", 0o755, dir_fd=run_fd)
            return _open_dir("sources", run_fd)
    except OSError as exc:
        raise FreezeError(f"refusing sources directory: {exc}") from exc


def _is_plain_text_file(from_file, raw):
    suffix = Path(from_file).suffix.lower()
    if suffix in (".html", ".htm", ".xhtml"):
        return False
    return _HTML_LEAD.match(raw[:512]) is None


def write_capture_payload(run_fd, stem, payload):
    """Write payload atomically (no overwrite, no symlink) to sources/<stem>.txt under run_fd."""
    sources_fd = _open_sources(run_fd)
    name = f"{stem}.txt"
    try:
        try:
            fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o644, dir_fd=sources_fd)
        except FileExistsError:
            raise FreezeError(f"refusing to overwrite frozen source {name}") from None
        except OSError as exc:
            raise FreezeError(f"refusing output {name}: {exc}") from exc
        try:
            view = memoryview(payload)
            while view:
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
    finally:
        os.close(sources_fd)
    return name


def freeze_web_source(url, root, run_id, stem, from_file=None):
    """Write _evidence/<run>/sources/<stem>.txt and return (relative path, sha256, chars).

    The run directory is pinned before the fetch and written through that
    descriptor, so the destination cannot move while the page downloads.
    """
    if STEM.fullmatch(stem or "") is None:
        raise FreezeError("--stem must be kebab-case: lowercase letters, digits, hyphens")
    _validate_url(url)
    run_fd, extra = _open_run_sources(root, run_id)
    try:
        raw_html = read_local_html(from_file) if from_file is not None else fetch_html(url)
        fetched = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if from_file is not None and _is_plain_text_file(from_file, raw_html):
            body = normalise_newlines(raw_html).strip()
            if len(body) < MIN_CHARS:
                raise FreezeError(
                    f"extracted only {len(body)} chars from {url}; page is likely client-rendered, pick another source"
                )
            payload = f"Source-URL: {url}\nFetched: {fetched}\n\n{body}\n".encode("utf-8")
        else:
            extracted = extract_html(raw_html, source_url=url, min_chars=MIN_CHARS)
            body = extracted.body
            if len(body) < MIN_CHARS:
                raise FreezeError(
                    f"extracted only {len(body)} chars from {url}; page is likely client-rendered, pick another source"
                )
            header_lines = [
                f"Source-URL: {url}",
                f"Fetched: {fetched}",
                f"Extract: {extracted.extract_mode}",
            ]
            for key in _METADATA_HEADER_KEYS:
                value = extracted.metadata.get(key)
                if isinstance(value, str) and value and "\r" not in value and "\n" not in value:
                    header_lines.append(f"{key}: {value}")
            payload = ("\n".join(header_lines) + f"\n\n{body}\n").encode("utf-8")
        name = write_capture_payload(run_fd, stem, payload)
    finally:
        for descriptor in [run_fd, *extra]:
            if descriptor is not None:
                os.close(descriptor)
    lost = body.count("\ufffd")
    if lost:
        advice = "" if from_file is not None else ", or save the page as UTF-8 and freeze it with --from-file and a new --stem"
        print(f"[!] the stored text has {lost} unreadable characters (U+FFFD): quote around them{advice}", file=sys.stderr)
    return f"_evidence/{run_id}/sources/{name}", hashlib.sha256(payload).hexdigest(), len(body)
