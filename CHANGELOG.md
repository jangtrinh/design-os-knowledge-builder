# Changelog (`design-os-knowledge-builder`)

All notable changes to `design-os-knowledge-builder` are documented in this file.

## [Unreleased]

### Added
- **`search` and `search --uncited`**: in-memory SQLite FTS5 BM25 search with Vietnamese `đ`/`Đ` folding, physical `path:line` leads, read-only uncited span filtering (blank-line-free captures split at 40 lines / 2000 chars), safe token compilation matching `unicode61` underscore splitting, and ANSI/control-character snippet sanitization.
- **Freeze fidelity in `ingest --freeze`**: single-pass HTML extraction saving sanitized `Canonical-URL`, `Published`, `Modified`, `Meta-Author`, and `Meta-Publisher` headers, landmark pruning with undo guard (`Extract: landmarks-v1|full`) and inline-landmark negation preservation, and legacy full-text `page_text()` for `--recheck` parity.
- **Near-duplicate capture independence**: 5-word shingle containment (`>= 0.8` when both captures have `>= 40` shingles, folding `Mn` and `Cf` characters such as soft hyphens) with order-independent, fail-closed minimum-cover clustering and canonical URI keys; `pack status` reports `near-duplicate captures`. **Behavior change:** near-copies can lower independent publisher counts, so a gate decision can move from `STOP_SUFFICIENT` to `DEEPEN`.
- **Optional prepared-capture plug-in (`origin="prepared"`)**: `ingest --freeze <url> --from-file <pdf|office|image>` auto-prepares local binaries (or via `--prepare auto|pdftotext|mineru` and `--mineru-tier`) using local stateless `pdftotext` or `mineru-kit parse` with telemetry disabled, logs `Extract:`, `Preparer:`, and `Source-File-SHA256:`, treats non-text live URLs as `blocked`, and requires explicit `--confirm-source` in `run review`.

### Fixed
- **Exact minimum-cover publisher counting (OR-1)**: replaced the greedy hitting-set tail with domination presolve, pairwise-disjoint packing lower bound, and exact MRV branch-and-bound in stdlib Python (with deterministic greedy fallback above 20 groups or 40 publishers), fixing greedy overcounts without depending on publisher names.
- **`superseded_by` self-loop and cycle detection (OR-3)**: `lifecycle_failures` now rejects self-references and cycles on `superseded_by` chains without emitting duplicate errors on non-cycle ancestors.
- **`look_sheet.py` near-duplicate capture warnings**: the look sheet now surfaces `near_duplicate_captures` entries in the `WARNINGS` list.
- **The stopping gate no longer certifies a pack whose evidence is gone.** A frozen source that the ledger cites and that was changed or deleted is now a hard condition: `gate`, `pack check` and the skill script all fail and name the file. Before, the gate skipped such a row and kept `STOP_SUFFICIENT`. A source that nothing cites can still be removed.
- **A check that read nothing now fails.** `pack check` fails when the gate cannot reach a decision, `verify` fails on a folder with no documents, and a run id that names no run is an error. Before, `--run ../../x` created a folder outside the pack.
- **`ingest --freeze` reads a page in its own charset or refuses it.** Latin-1, windows-1252 and UTF-16 pages are decoded correctly, also through `--from-file`. A PDF, another binary file, a compressed page or a cut download is refused with the next step. Before, these were saved with broken characters and a check mark.
- **`run record` refuses an evidence id the run already has**, so running a ledger script twice no longer counts each piece of evidence twice.
- **Bad input gives one line and exit code 1 instead of a traceback**: a missing file, a malformed address, a server that refuses, a folder given to `lint`, a closed pipe, a damaged PDF, or `pdftotext` not installed.

## [1.0.0] - 2026-10-14

### Added
- Standardized **AI-Ready Repository Delivery Package** (`.claude-plugin`, `.codex-plugin`, `.agents/plugins`, `.factory-plugin`).
- Added `/doctor` diagnostic command (`commands/doctor.md`, `prompts/doctor.md`) and offline `scripts/self_check.py`.
- Added 12-Section Editorial `README.md`, `PRIVACY.md`, `docs/cookbook.md`, and 13-engine `DESIGN:OS` ecosystem cross-links.
