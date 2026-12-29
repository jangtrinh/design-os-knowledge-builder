# Security Policy (`design-os-knowledge-builder`)

## Supported Versions

| Version | Supported |
| :--- | :--- |
| `1.x` / `main` | Yes |

## Security Model

- `design-os-knowledge-builder` executes locally with **zero external telemetry** (see [`PRIVACY.md`](PRIVACY.md)).
- Diagnostic commands (`/doctor` and `python3 scripts/self_check.py`) are strictly read-only verification checks.
- Web fetches (`ingest --freeze`, `ingest <url>`, `run review`, `--recheck`) validate every initial URL and redirect hop against public IP space, rejecting private, loopback, link-local, CGNAT, multicast, reserved, and unspecified addresses (including IPv4-mapped IPv6).

## Threat Model (T0 / T1 / T2)

| Tier | Adversary / Failure Mode | Protection in Local CLI | Residual Limit |
| :--- | :--- | :--- | :--- |
| **T0 — Accidental / Drift** | Stale quotes, edited claims/sources after review, broken hashes, wrong charset decoding, repeated or diluted saturation rounds, duplicate host mirrors, unresolved contradictions, invalid `round` metadata. | **Enforced.** Pure recomputation of saturation (`measure_rounds`), SHA-256 bindings across ledger/captures/claims/sources/state, word-boundary + negation-prefix quote rules, codec allowlist, plain-text `--from-file` handling, normalized publisher & body-hash deduplication, near-duplicate capture bodies (≥0.8 5-shingle containment) count as one publisher. | Paraphrased copies are semantic and out of scope; normal filesystem semantics otherwise. |
| **T1 — Uncooperative / Shortcut-Taking Agent** | Spoofing `state.json` saturation counters, bare `{"passed": true}` review files, self-review via case/whitespace tricks, SSRF to local/cloud metadata endpoints, hosting-host publisher spoofing, command-echo execution proof, duplicate stems from one page, `from-file` bypasses without confirmation, capture-header injection via page metadata. | **Enforced** against CLI-driven workflows. `gate` ignores stored saturation integers, rejects bare reviews, requires case-folded distinct runtimes, checks public URLs on every redirect hop, requires non-command quotes in executed captures, page metadata cannot inject capture-header lines, and flags `review provenance: unauthenticated`. Local `origin="prepared"` runs only out-of-process `pdftotext` or `mineru-kit` with telemetry env vars disabled and binds `Source-File-SHA256`. | A `--recheck` run validates public URLs reachable from the machine; `from-file` and `prepared` captures that return HTTP 401/403/429, PDF, or non-text bytes rely on explicit `--confirm-source`. |
| **T2 — Root / Shell Adversary Controlling the Local Filesystem & Network** | Directly rewriting `evidence.jsonl`, `captures.jsonl`, `review.json` with matching hashes and invented `reviewer_runtime`, spoofing DNS/TLS/proxy responses, or executing arbitrary commands recorded as `origin="executed"`. | **Not solvable purely inside a local single-host CLI.** Cryptographic signatures generated on the same host with keys readable by the agent offer no real separation. | Requires an **isolated external CI verifier / runner** that holds separate reviewer credentials, fetches public URLs independently from a clean network, and re-runs any required execution proofs out-of-band. |

## Reporting a Vulnerability

Please report suspected vulnerabilities via [GitHub Security Advisories](https://github.com/jangtrinh/design-os-knowledge-builder/security/advisories/new) rather than public issues. We acknowledge reports within 48 hours.
