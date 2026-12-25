# Changelog (`design-os-knowledge-builder`)

All notable changes to `design-os-knowledge-builder` are documented in this file.

## [Unreleased]

### Fixed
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
