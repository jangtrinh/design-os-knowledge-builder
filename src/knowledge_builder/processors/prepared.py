"""Optional local prepared-capture plug-in for PDF, Office, and image files.

Invokes stateless local `pdftotext` or `mineru-kit parse` out-of-process with
telemetry disabled and `shell=False`. Never imports MinerU, never starts a
server, and never passes remote upload flags.
"""

import codecs
import hashlib
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import NamedTuple

from knowledge_builder.containment import ContainmentError, read_bytes_nofollow
from knowledge_builder.processors.web_freeze import (
    MIN_CHARS,
    STEM,
    FreezeError,
    _open_run_sources,
    _validate_url,
    write_capture_payload,
)
from knowledge_builder.quote_check import normalise_newlines

MAX_PREPARED_BYTES = 50 * 1024 * 1024
PDF_EXTENSIONS = frozenset({".pdf"})
OFFICE_EXTENSIONS = frozenset({
    ".docx", ".doc", ".pptx", ".ppt", ".xlsx", ".xls",
    ".odt", ".ods", ".odp", ".epub", ".ofd", ".rtf",
})
IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"})
PREPARABLE_EXTENSIONS = PDF_EXTENSIONS | OFFICE_EXTENSIONS | IMAGE_EXTENSIONS
MINERU_TIERED_EXTENSIONS = PDF_EXTENSIONS | IMAGE_EXTENSIONS
VALID_PREPARERS = ("auto", "pdftotext", "mineru")
VALID_MINERU_TIERS = ("flash", "basic", "standard", "advanced")

_PDFTOTEXT_TIMEOUT = 60
_MINERU_TIMEOUT = 300
_MINERU_INSTALL_HINT = (
    'install MinerU 4.x separately with: uv tool install --python 3.12 "mineru>=4.0,<5"'
)
_PDFTOTEXT_INSTALL_HINT = "install poppler (`brew install poppler` or `apt install poppler-utils`)"


class _PrepTimeout(FreezeError):
    """Subprocess exceeded its wall-clock timeout; do not retry with another preparer."""


class PreparedDocument(NamedTuple):
    body: str
    extract_label: str
    preparer: str
    command: list[str]
    source_file_sha256: str


def needs_preparation(from_file: str | Path, prepare: str | None = None) -> bool:
    """True when `--from-file` needs external preparation instead of HTML/text decoding."""
    if prepare is not None:
        return True
    path = Path(from_file)
    if path.suffix.lower() in PREPARABLE_EXTENSIONS:
        return True
    try:
        info = os.lstat(path)
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
            return False
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            probe = os.read(fd, 16)
        finally:
            os.close(fd)
    except OSError:
        return False
    while probe.startswith(codecs.BOM_UTF8):
        probe = probe[len(codecs.BOM_UTF8):]
    return probe.lstrip()[:5] == b"%PDF-"


def _read_input_metadata(from_file: str | Path) -> tuple[Path, str, bool]:
    path = Path(from_file).expanduser()
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise FreezeError(f"could not read --from-file {from_file}: {exc}") from exc
    if stat.S_ISLNK(info.st_mode):
        raise FreezeError(f"could not read --from-file {from_file}: refusing symlinked file")
    if not stat.S_ISREG(info.st_mode):
        raise FreezeError(f"could not read --from-file {from_file}: not a regular file")
    if info.st_size > MAX_PREPARED_BYTES:
        raise FreezeError(f"could not read --from-file {from_file}: exceeds {MAX_PREPARED_BYTES} bytes")
    try:
        raw = read_bytes_nofollow(path)
    except (ContainmentError, OSError) as exc:
        raise FreezeError(f"could not read --from-file {from_file}: {exc}") from exc
    if len(raw) > MAX_PREPARED_BYTES:
        raise FreezeError(f"could not read --from-file {from_file}: exceeds {MAX_PREPARED_BYTES} bytes")
    sha256 = hashlib.sha256(raw).hexdigest()
    probe = raw
    while probe.startswith(codecs.BOM_UTF8):
        probe = probe[len(codecs.BOM_UTF8):]
    is_pdf = path.suffix.lower() == ".pdf" or probe.lstrip()[:5] == b"%PDF-"
    return path.resolve(), sha256, is_pdf


def _child_env() -> dict[str, str]:
    env = dict(os.environ)
    env["MINERU_TELEMETRY"] = "0"
    env["DO_NOT_TRACK"] = "1"
    env["HF_HUB_DISABLE_TELEMETRY"] = "1"
    env["NO_TELEMETRY"] = "1"
    return env


def _run_pdftotext(abs_path: Path) -> str | None:
    binary = shutil.which("pdftotext")
    if binary is None:
        return None
    try:
        proc = subprocess.run(
            [binary, "-layout", str(abs_path), "-"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PDFTOTEXT_TIMEOUT,
            check=False,
            env=_child_env(),
        )
    except subprocess.TimeoutExpired as exc:
        raise _PrepTimeout(f"pdftotext timed out after {_PDFTOTEXT_TIMEOUT}s on {abs_path.name}") from exc
    except OSError as exc:
        raise FreezeError(f"pdftotext failed to start on {abs_path.name}: {exc}") from exc
    if proc.returncode != 0:
        detail = (proc.stderr or "").strip()[:200]
        raise FreezeError(f"pdftotext failed on {abs_path.name}: {detail}")
    return normalise_newlines(proc.stdout).strip()


def _read_mineru_output(out_md: Path, tmp_dir: Path) -> str:
    if out_md.is_symlink():
        raise FreezeError("mineru-kit produced symlinked markdown output")
    if out_md.exists():
        try:
            info = os.lstat(out_md)
            if not stat.S_ISREG(info.st_mode):
                raise FreezeError("mineru-kit output is not a regular file")
            return read_bytes_nofollow(out_md).decode("utf-8")
        except (UnicodeError, ContainmentError, OSError) as exc:
            raise FreezeError(f"could not read mineru-kit output: {exc}") from exc
    candidates: list[tuple[int, str, Path]] = []
    for dirpath, _dirnames, filenames in os.walk(tmp_dir, followlinks=False):
        for filename in filenames:
            if not filename.lower().endswith(".md"):
                continue
            full = Path(dirpath) / filename
            try:
                info = os.lstat(full)
            except OSError as exc:
                raise FreezeError(f"could not inspect mineru-kit output: {exc}") from exc
            if stat.S_ISLNK(info.st_mode):
                raise FreezeError("mineru-kit produced symlinked markdown output")
            if not stat.S_ISREG(info.st_mode):
                continue
            rel = full.relative_to(tmp_dir).as_posix()
            candidates.append((-info.st_size, rel, full))
    if not candidates:
        raise FreezeError("mineru-kit produced no markdown output")
    candidates.sort()
    chosen = candidates[0][2]
    try:
        return read_bytes_nofollow(chosen).decode("utf-8")
    except (UnicodeError, ContainmentError, OSError) as exc:
        raise FreezeError(f"could not read mineru-kit output: {exc}") from exc


def _run_mineru(abs_path: Path, *, is_pdf: bool, tier: str) -> tuple[str, str, list[str]]:
    binary = shutil.which("mineru-kit")
    if binary is None:
        raise FreezeError(f"mineru-kit is not installed on PATH; {_MINERU_INSTALL_HINT}")
    with tempfile.TemporaryDirectory(prefix="kb-mineru-") as tmp:
        tmp_dir = Path(tmp)
        out_md = tmp_dir / "output.md"
        argv = [binary, "parse", str(abs_path), "-o", str(out_md)]
        if is_pdf or abs_path.suffix.lower() in MINERU_TIERED_EXTENSIONS:
            argv.extend(["--tier", tier])
            extract_label = f"mineru-kit/{tier}"
            cmd_summary = ["mineru-kit", "parse", "--tier", tier]
        else:
            extract_label = "mineru-kit/native"
            cmd_summary = ["mineru-kit", "parse"]
        try:
            proc = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=_MINERU_TIMEOUT,
                check=False,
                env=_child_env(),
            )
        except subprocess.TimeoutExpired as exc:
            raise _PrepTimeout(f"mineru-kit timed out after {_MINERU_TIMEOUT}s on {abs_path.name}") from exc
        except OSError as exc:
            raise FreezeError(f"mineru-kit failed to start on {abs_path.name}: {exc}") from exc
        if proc.returncode != 0:
            detail = (proc.stderr or "").strip()[:200]
            raise FreezeError(f"mineru-kit failed on {abs_path.name}: {detail}")
        body = normalise_newlines(_read_mineru_output(out_md, tmp_dir)).strip()
    return body, extract_label, cmd_summary


def prepare_document(
    from_file: str | Path,
    *,
    preparer: str = "auto",
    mineru_tier: str = "standard",
    min_chars: int = MIN_CHARS,
) -> PreparedDocument:
    """Prepare a local PDF, Office file, or image into plain text/markdown."""
    if preparer not in VALID_PREPARERS:
        raise FreezeError(f"invalid --prepare value {preparer!r}; expected one of {', '.join(VALID_PREPARERS)}")
    if mineru_tier not in VALID_MINERU_TIERS:
        raise FreezeError(
            f"invalid --mineru-tier value {mineru_tier!r}; expected one of {', '.join(VALID_MINERU_TIERS)}"
        )
    abs_path, sha256, is_pdf = _read_input_metadata(from_file)
    if preparer == "pdftotext":
        if not is_pdf:
            raise FreezeError(f"--prepare pdftotext supports PDF files only: {abs_path.name}")
        body = _run_pdftotext(abs_path)
        if body is None:
            raise FreezeError(f"pdftotext is not installed on PATH; {_PDFTOTEXT_INSTALL_HINT}")
        if len(body) < min_chars:
            raise FreezeError(
                f"pdftotext extracted only {len(body)} chars from {abs_path.name}; "
                f"retry with --prepare mineru ({_MINERU_INSTALL_HINT})"
            )
        return PreparedDocument(body, "pdftotext-layout", "pdftotext", ["pdftotext", "-layout"], sha256)
    if preparer == "mineru":
        body, label, cmd = _run_mineru(abs_path, is_pdf=is_pdf, tier=mineru_tier)
        if len(body) < min_chars:
            raise FreezeError(
                f"mineru-kit extracted only {len(body)} chars from {abs_path.name}; pick another source or tier"
            )
        return PreparedDocument(body, label, "mineru", cmd, sha256)
    if not is_pdf:
        body, label, cmd = _run_mineru(abs_path, is_pdf=False, tier=mineru_tier)
        if len(body) < min_chars:
            raise FreezeError(
                f"mineru-kit extracted only {len(body)} chars from {abs_path.name}; pick another source or tier"
            )
        return PreparedDocument(body, label, "mineru", cmd, sha256)
    has_pdftotext = shutil.which("pdftotext") is not None
    has_mineru = shutil.which("mineru-kit") is not None
    if has_pdftotext:
        try:
            body = _run_pdftotext(abs_path)
        except _PrepTimeout:
            raise
        except FreezeError as exc:
            if not has_mineru:
                raise FreezeError(f"{exc}; retry with --prepare mineru ({_MINERU_INSTALL_HINT})") from exc
            body = None
        if body is not None and len(body) >= min_chars:
            return PreparedDocument(body, "pdftotext-layout", "pdftotext", ["pdftotext", "-layout"], sha256)
        if has_mineru:
            mineru_body, label, cmd = _run_mineru(abs_path, is_pdf=True, tier=mineru_tier)
            if len(mineru_body) < min_chars:
                raise FreezeError(
                    f"mineru-kit extracted only {len(mineru_body)} chars from {abs_path.name}; "
                    "pick another source or tier"
                )
            return PreparedDocument(mineru_body, label, "mineru", cmd, sha256)
        count = 0 if body is None else len(body)
        raise FreezeError(
            f"pdftotext extracted only {count} chars from {abs_path.name}; "
            f"{_PDFTOTEXT_INSTALL_HINT} or {_MINERU_INSTALL_HINT}"
        )
    if has_mineru:
        mineru_body, label, cmd = _run_mineru(abs_path, is_pdf=True, tier=mineru_tier)
        if len(mineru_body) < min_chars:
            raise FreezeError(
                f"mineru-kit extracted only {len(mineru_body)} chars from {abs_path.name}; "
                "pick another source or tier"
            )
        return PreparedDocument(mineru_body, label, "mineru", cmd, sha256)
    raise FreezeError(
        f"neither pdftotext nor mineru-kit is installed on PATH; "
        f"{_PDFTOTEXT_INSTALL_HINT} or {_MINERU_INSTALL_HINT}"
    )


def freeze_prepared_source(
    url: str,
    root: str | Path,
    run_id: str,
    stem: str,
    from_file: str | Path,
    *,
    preparer: str = "auto",
    mineru_tier: str = "standard",
) -> tuple[str, str, int, list[str]]:
    """Prepare a local binary file and write _evidence/<run>/sources/<stem>.txt."""
    if STEM.fullmatch(stem or "") is None:
        raise FreezeError("--stem must be kebab-case: lowercase letters, digits, hyphens")
    _validate_url(url)
    run_fd, extra = _open_run_sources(root, run_id)
    try:
        doc = prepare_document(
            from_file, preparer=preparer, mineru_tier=mineru_tier, min_chars=MIN_CHARS
        )
        fetched = datetime.now(timezone.utc).isoformat(timespec="seconds")
        payload = (
            f"Source-URL: {url}\n"
            f"Fetched: {fetched}\n"
            f"Extract: {doc.extract_label}\n"
            f"Source-File-SHA256: {doc.source_file_sha256}\n"
            f"Preparer: {doc.preparer}\n\n"
            f"{doc.body}\n"
        ).encode("utf-8")
        name = write_capture_payload(run_fd, stem, payload)
    finally:
        for descriptor in [run_fd, *extra]:
            if descriptor is not None:
                os.close(descriptor)
    lost = doc.body.count("\ufffd")
    if lost:
        print(
            f"[!] the stored text has {lost} unreadable characters (U+FFFD): quote around them",
            file=sys.stderr,
        )
    return f"_evidence/{run_id}/sources/{name}", hashlib.sha256(payload).hexdigest(), len(doc.body), doc.command
