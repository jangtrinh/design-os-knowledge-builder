"""Contained file discovery and line-preserving chunking for local search."""

import os
import re
import stat
from pathlib import Path
from typing import NamedTuple

from knowledge_builder.containment import (
    ContainmentError,
    read_bytes_inside,
    reject_symlink,
    require_inside,
)
from knowledge_builder.index import DEFAULT_EXCLUDE, _markdown_files
from knowledge_builder.quote_check import normalise_newlines
from knowledge_builder.quote_rules import HEADER_PREFIXES

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_CHUNK_LINES = 40
MAX_CHUNK_CHARS = 2000
MAX_FENCE_LINES = 80
_FENCE_OPEN = re.compile(r"^\s*(`{3,}|~{3,})")


class Chunk(NamedTuple):
    start: int
    end: int
    lines: tuple[str, ...]


def _read_contained_utf8(path: Path, root: Path) -> str | None:
    """Return decoded UTF-8 text, or None when oversized or invalid UTF-8."""
    reject_symlink(path)
    require_inside(path, root)
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise ContainmentError(f"unreadable: {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise ContainmentError(f"not a regular file: {path}")
    if info.st_size > MAX_FILE_BYTES:
        return None
    raw = read_bytes_inside(path, root)
    if len(raw) > MAX_FILE_BYTES:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def iter_files(root: Path, scope: str) -> tuple[list[tuple[str, str, str]], int]:
    """Return (records, skipped) sorted by (kind, rel_posix)."""
    root = Path(root).expanduser().resolve()
    records: list[tuple[str, str, str]] = []
    skipped = 0

    if scope in ("all", "docs"):
        found, errors = _markdown_files(root, [DEFAULT_EXCLUDE])
        if errors:
            raise ContainmentError(errors[0])
        for path in found:
            text = _read_contained_utf8(path, root)
            if text is None:
                skipped += 1
                continue
            records.append(("doc", path.relative_to(root).as_posix(), text))

    if scope in ("all", "sources"):
        evidence = root / "_evidence"
        if os.path.lexists(evidence):
            reject_symlink(evidence)
            require_inside(evidence, root)
            if evidence.is_dir():
                for run_dir in sorted(evidence.iterdir(), key=lambda p: p.name):
                    reject_symlink(run_dir)
                    if not run_dir.is_dir():
                        continue
                    require_inside(run_dir, root)
                    sources_dir = run_dir / "sources"
                    if not os.path.lexists(sources_dir):
                        continue
                    reject_symlink(sources_dir)
                    require_inside(sources_dir, root)
                    if not sources_dir.is_dir():
                        continue
                    for entry in sorted(sources_dir.iterdir(), key=lambda p: p.name):
                        if entry.suffix.lower() != ".txt":
                            continue
                        reject_symlink(entry)
                        require_inside(entry, root)
                        if not stat.S_ISREG(os.lstat(entry).st_mode):
                            continue
                        text = _read_contained_utf8(entry, root)
                        if text is None:
                            skipped += 1
                            continue
                        records.append(("source", entry.relative_to(root).as_posix(), text))

    records.sort(key=lambda item: (item[0], item[1]))
    return records, skipped


def capture_body_start(lines: list[str]) -> int:
    """Return 0-based index of the first body line in a capture file."""
    if not lines or not any(lines[0].startswith(prefix) for prefix in HEADER_PREFIXES):
        return 0
    for index, line in enumerate(lines):
        if line.strip() == "":
            return index + 1
    return len(lines)


def _atomic_blocks(lines: list[str], start: int) -> list[tuple[int, int, bool]]:
    """Split lines[start:] into (start_idx, end_idx_excl, is_fence) blocks."""
    blocks: list[tuple[int, int, bool]] = []
    n = len(lines)
    pos = start
    while pos < n:
        if not lines[pos].strip():
            pos += 1
            continue
        match = _FENCE_OPEN.match(lines[pos])
        if match:
            fence_char = match.group(1)[0]
            fence_len = len(match.group(1))
            closer = re.compile(rf"^\s*{re.escape(fence_char)}{{{fence_len},}}\s*$")
            end = pos + 1
            while end < n:
                if closer.match(lines[end]):
                    end += 1
                    break
                end += 1
            for offset in range(pos, end, MAX_FENCE_LINES):
                blocks.append((offset, min(offset + MAX_FENCE_LINES, end), True))
            pos = end
            continue
        end = pos + 1
        chars = len(lines[pos])
        while end < n and lines[end].strip() and not _FENCE_OPEN.match(lines[end]):
            next_chars = chars + 1 + len(lines[end])
            if end - pos >= MAX_CHUNK_LINES or next_chars > MAX_CHUNK_CHARS:
                break
            chars = next_chars
            end += 1
        blocks.append((pos, end, False))
        pos = end
    return blocks


def chunk_lines(text: str, *, is_capture: bool = False) -> list[Chunk]:
    """Chunk text while keeping exact 1-based inclusive physical line spans."""
    lines = normalise_newlines(text).split("\n")
    start = capture_body_start(lines) if is_capture else 0
    blocks = _atomic_blocks(lines, start)
    chunks: list[Chunk] = []
    cur_start: int | None = None
    cur_end: int | None = None

    for b_start, b_end, _is_fence in blocks:
        if cur_start is None:
            cur_start, cur_end = b_start, b_end
            continue
        span_lines = b_end - cur_start
        span_chars = sum(len(line) for line in lines[cur_start:b_end]) + (span_lines - 1)
        if span_lines <= MAX_CHUNK_LINES and span_chars <= MAX_CHUNK_CHARS:
            cur_end = b_end
        else:
            chunks.append(Chunk(cur_start + 1, cur_end, tuple(lines[cur_start:cur_end])))
            cur_start, cur_end = b_start, b_end

    if cur_start is not None and cur_end is not None:
        chunks.append(Chunk(cur_start + 1, cur_end, tuple(lines[cur_start:cur_end])))
    return chunks
