"""In-memory SQLite FTS5 search over a knowledge root (read-only leads)."""

import re
import sqlite3
import sys
import unicodedata
from pathlib import Path

from knowledge_builder.containment import ContainmentError
from knowledge_builder.quote_check import normalise_newlines
from knowledge_builder.research.saturation import cited_quotes
from knowledge_builder.retrieval.chunks import Chunk, capture_body_start, chunk_lines, iter_files
from knowledge_builder.text_fold import fold, fold_strict

_TOKEN_RE = re.compile(r"[^\W_]+")
_ANSI_RE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))")
_PATH_SEP_RE = re.compile(r"[/._-]+")
_MAX_TOKENS = 32
_SNIPPET_CHARS = 160
_HEADER_LINE = "leads only: a hit is not evidence; freeze, quote and promote before citing"


def _sanitize_snippet(line: str) -> str:
    stripped = _ANSI_RE.sub("", line)
    cleaned = "".join(" " if unicodedata.category(ch)[0] == "C" else ch for ch in stripped)
    return " ".join(cleaned.split())[:_SNIPPET_CHARS]


def _fts5_tokenizer() -> str | None:
    """Return a usable unicode61 FTS5 tokenizer string, or None if unavailable."""
    for tokenizer in ("unicode61 remove_diacritics 2", "unicode61 remove_diacritics 1"):
        conn = None
        try:
            conn = sqlite3.connect(":memory:")
            conn.execute(f"CREATE VIRTUAL TABLE _probe USING fts5(x, tokenize='{tokenizer}')")
            return tokenizer
        except sqlite3.OperationalError:
            continue
        finally:
            if conn is not None:
                conn.close()
    return None


def fts5_available() -> bool:
    """True when this Python's sqlite3 supports FTS5 with unicode61."""
    return _fts5_tokenizer() is not None


def compile_query(query: str) -> tuple[str, list[str]]:
    """Compile free text into a safe quoted-token AND FTS5 MATCH string."""
    tokens = _TOKEN_RE.findall(fold(query))[:_MAX_TOKENS]
    if not tokens:
        return "", []
    return " AND ".join(f'"{token}"' for token in tokens), tokens


def _cited_spans(text: str, cited: set[str]) -> list[tuple[int, int]]:
    """1-based inclusive line spans of every occurrence of cited quotes in the capture body."""
    if not cited:
        return []
    lines = normalise_newlines(text).split("\n")
    body_start = capture_body_start(lines)
    body_text = "\n".join(lines[body_start:])
    spans: list[tuple[int, int]] = []
    for quote in cited:
        if not quote:
            continue
        pos = 0
        while True:
            idx = body_text.find(quote, pos)
            if idx == -1:
                break
            q_start = body_start + 1 + body_text.count("\n", 0, idx)
            q_end = body_start + 1 + body_text.count("\n", 0, idx + len(quote) - 1)
            spans.append((q_start, q_end))
            pos = idx + 1
    return spans


def _overlaps_any(chunk: Chunk, spans: list[tuple[int, int]]) -> bool:
    return any(chunk.start <= q_end and q_start <= chunk.end for q_start, q_end in spans)


def _best_line_offset(chunk: Chunk, query_strict: set[str]) -> int:
    """Index into chunk.lines with the most distinct matched tokens (earliest on tie)."""
    best_offset = 0
    best_score = -1
    for offset, line in enumerate(chunk.lines):
        tokens = set(_TOKEN_RE.findall(fold_strict(line)))
        score = len(query_strict & tokens)
        if score > best_score:
            best_score = score
            best_offset = offset
    if best_score == 0:
        for offset, line in enumerate(chunk.lines):
            if line.strip():
                return offset
        return 0
    return best_offset


def search_root(
    root: Path,
    query: str,
    *,
    scope: str = "all",
    uncited: bool = False,
    limit: int = 10,
) -> tuple[int, list[str], str]:
    """Run an in-memory FTS5 search. Return (exit_code, stdout_lines, stderr_text)."""
    if limit < 1 or limit > 50:
        return 2, [], "--limit must be between 1 and 50"
    root_path = Path(root).expanduser()
    if not root_path.is_dir():
        return 2, [], f"root directory not found: {root}"
    tokenizer = _fts5_tokenizer()
    if tokenizer is None:
        return 2, [], f"search needs SQLite FTS5 (sqlite {sqlite3.sqlite_version})"
    match_expr, tokens = compile_query(query)
    if not tokens:
        return 2, [], "query contains no searchable word tokens"

    effective_scope = "sources" if uncited else scope
    try:
        records, skipped = iter_files(root_path, effective_scope)
    except (ContainmentError, OSError) as exc:
        return 2, [], str(exc)

    cited = cited_quotes(root_path) if uncited else set()
    stored_lines: list[tuple[str, ...]] = []
    chunk_count = 0

    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE VIRTUAL TABLE docs USING fts5("
            "kind UNINDEXED, path UNINDEXED, start UNINDEXED, chunk_idx UNINDEXED, "
            f"path_terms, body, tokenize='{tokenizer}')"
        )
        rows = []
        for kind, rel_path, text in records:
            is_capture = kind == "source"
            chunks = chunk_lines(text, is_capture=is_capture)
            if uncited and is_capture and cited:
                spans = _cited_spans(text, cited)
                chunks = [c for c in chunks if not _overlaps_any(c, spans)]
            path_terms = fold(_PATH_SEP_RE.sub(" ", rel_path))
            for chunk in chunks:
                chunk_idx = len(stored_lines)
                stored_lines.append(chunk.lines)
                rows.append((kind, rel_path, chunk.start, chunk_idx, path_terms, fold("\n".join(chunk.lines))))
                chunk_count += 1
        conn.executemany(
            "INSERT INTO docs(kind, path, start, chunk_idx, path_terms, body) VALUES (?, ?, ?, ?, ?, ?)",
            rows,
        )
        hits = conn.execute(
            "SELECT kind, path, start, chunk_idx, bm25(docs, 0.0, 0.0, 0.0, 0.0, 3.0, 1.0) AS score "
            "FROM docs WHERE docs MATCH ? ORDER BY score ASC, path ASC, start ASC LIMIT ?",
            (match_expr, limit),
        ).fetchall()
    finally:
        conn.close()

    query_strict = {fold_strict(token) for token in tokens}
    lines = [_HEADER_LINE]
    for kind, rel_path, start, chunk_idx, _score in hits:
        chunk_body = stored_lines[chunk_idx]
        offset = _best_line_offset(Chunk(start, start + len(chunk_body) - 1, chunk_body), query_strict)
        snippet = _sanitize_snippet(chunk_body[offset])
        lines.append(f"{rel_path}:{start + offset}  {kind}  {snippet}")
    lines.append(f"{len(hits)} hits (scanned {len(records)} files, {chunk_count} chunks; skipped {skipped})")
    return (0 if hits else 1), lines, ""


def cmd_search(args) -> None:
    code, lines, err = search_root(
        Path(args.root),
        " ".join(args.words),
        scope=args.scope,
        uncited=args.uncited,
        limit=args.limit,
    )
    if err:
        print(f"[-] {err}", file=sys.stderr)
    for line in lines:
        print(line)
    sys.exit(code)


def register_search(subparsers, parser_cls) -> None:
    search = subparsers.add_parser(
        "search",
        help="Rank pack and frozen-source lines for words (read-only leads, never evidence)",
    )
    search.add_argument("--root", required=True, help="External knowledge repository root")
    search.add_argument("words", nargs="+", help="Words to match across pack docs and captures")
    search.add_argument("--in", dest="scope", choices=("all", "docs", "sources"), default="all", help="Search scope")
    search.add_argument("--uncited", action="store_true", help="Only frozen-source chunks with no cited quote (implies --in sources)")
    search.add_argument("--limit", type=int, default=10, help="Maximum hits to print (1-50)")
    search.set_defaults(func=cmd_search)
