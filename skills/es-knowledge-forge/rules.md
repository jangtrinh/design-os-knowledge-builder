# Rules

Numbered; each has the statement, the CLI that keeps it (flags are in [contract.txt](contract.txt)),
and when it is rejected. **Home** says who rejects: `validate:<check>` (mechanical, [validate.py](validate.py)),
`tool` (the product CLI refuses or `verify` fails; validate shows it as a `verify:` line),
`look L<n>` ([look.md](look.md)) or `hand-over` (a field in SKILL.md section 4; a reviewer reads it).
`K` below means `python3 -m knowledge_builder.cli`.

## R1. The schema is proposed, then approved by the owner
Keep it: write `ontology.proposal.yaml` + a short rationale next to the pack, ask the owner through
AskUserQuestion, and only then copy it to `ontology.yaml`. Start from `K pack init` (starter ontology).
Rejected when: `ontology.yaml` differs from the starter with no recorded approval, or building began before the answer.
Home: hand-over (`APPROVAL`).

## R2. Freeze every source before quoting it
Keep it: a web page is `K ingest --freeze <url> --root <pack> --run <run> --stem <kebab-stem>` (this fetches that URL);
a saved page is the same command with `--from-file <saved.html>` (no fetch); a command is
`K run exec --root <pack> --id <run> --stem <kebab-stem> -- <argv...>` (no fetch). Each successful write appends
`_evidence/<run>/captures.jsonl` with the path and sha256, and spends one budget call. At 0 remaining both refuse
before fetching or running (`budget exhausted (used N of N): the gate will PAUSE_BUDGET`). The quote comes from the
capture body (after a `Source-URL:`, `Fetched:` or `Command:` header), has at least 6 words and 30 characters, and
the file counts only when the log matches its path and sha256.
A frozen web page keeps its main text: nav, aside, site header/footer, menus and dialogs are dropped (`Extract: landmarks-v1`)
unless too little survives (`Extract: full`). Header metadata (`Canonical-URL:`, `Published:`, `Modified:`, `Meta-Author:`,
`Meta-Publisher:`) is a hint, never a quote. `--recheck` always searches the whole live page.
Binary `--from-file` (PDF/Office/images, or `--prepare auto|pdftotext|mineru` with `--mineru-tier`) runs local `pdftotext`
or `mineru-kit` only, writes `Extract:`, `Preparer:`, `Source-File-SHA256:`, logs `origin="prepared"`, and uses `--confirm-source`.
Rejected when: a quote is shorter than that, sits only in the header, is absent from the body, or the capture is unattested;
or a file the ledger cites is missing or changed after the freeze.
Home: validate:verify.

## R3. Every atom carries its round
Keep it: `K run record --root <pack> --id <run>` with `metadata.round` (integer >= 1) and
`metadata.url` when the frozen file has no `Source-URL:` header. One atom, one quote, one fact.
`metadata.novel` may be recorded; `run measure` does not read it. An atom is novel when its quote
did not occur on any atom of an earlier round.
Rejected when: `run record` answers `invalid atom`.
Home: tool.

## R4. Measure saturation on material atoms, then write it
Keep it: `K run measure --root <pack> --id <run> --material --write-state` after citing each round's claims in a document.
A round with fewer than 5 non-backfill atoms is printed `(too small: N < 5, not counted)` and neither extends nor resets the low-delta streak.
`consecutive_low_delta_rounds` and `last_weighted_delta` are written only by that command. `run state set` refuses them.
Rejected when: the gate prints `delta 100.0%` only because `last_weighted_delta` was never written, or `--material --write-state` was called before citing.
Home: hand-over (`GATE`).

## R5. Claims come from the ledger through promote-claim
Keep it: `K action promote-claim --root <pack> --param atom=<id> --param id=<curated-kebab-id>`; corroborate an
existing claim with `--param into=<claim>`; optional `--param title=<text>` (new claims only) and
`--param source_id=<kebab-id>`; many at once with `--batch file.jsonl` (all or nothing). A local frozen
file with no URL (execution output, authored example) takes `--param kind=first-party`; it never adds to independence. A pack made before this kind existed adds `first-party` to the `source` `kind` values in its own `ontology.yaml` first (the tool refuses otherwise and names the allowed list).
Never hand-write a claim or source file.
`K search` returns leads with `path:line`; freeze, quote and promote before anything counts.
Rejected when: a claim names an atom the ledger does not hold, the quote is under 6 words or 30 characters, or the quote is not in the capture body.
Home: validate:verify.

## R6. A publisher is who wrote the page, never the host that serves it
Keep it: for `arxiv.org`, `github.com`, `raw.githubusercontent.com`, `githubusercontent.com`, `web.archive.org`,
`hackmd.io`, `drive.google.com`, `docs.google.com`, `huggingface.co`, `isca-archive.org`, `medium.com`,
`substack.com`, `zenodo.org`, `biorxiv.org`, `medrxiv.org`, `reddit.com`, `wikipedia.org`, `gitlab.com`,
`bitbucket.org`, `pastebin.com` (and subdomains) pass `--param publisher=<author organisation>`; the tool refuses a hosting host
that is derived from the URL. A Source already made is corrected with
`K action set-source --root <pack> --param source=<source-id> --param publisher=<name>` (and/or `--param kind=<kind>`):
same refusal, and only those two keys change.
Near-copies count once: two captures whose word 5-grams are ≥80% contained in the shorter add one publisher,
whoever is named (syndication, mirrors, press releases); `pack status` lists them.
Rejected when: a Source's `publisher` is one of those hosts.
Home: validate:hosting-publisher.

## R7. One publisher, one kind
Keep it: pick `official`, `academic`, `vendor`, `practitioner`, `community` or `first-party` once per publisher and pass the same
`--param kind=` every time; a docs site and a blog on one host are two judgments, so choose the dominant one.
Rejected when: one publisher appears under two kinds.
Home: validate:publisher-kind.

## R8. Documents and entities are made by create-object, with the type's own properties
Keep it: `K action create-object --root <pack> --param id=<id> --param object_type=<type> --param title=<t>`
plus the type's declared properties (`--param family=x`); a document adds `domain`, `description` and repeatable
`--param when=` / `--param source=` (one entry each). The tool writes into the type's `folder:` (entities in `entities/`).
Rejected when: a parameter is not declared, a type lives in the wrong folder, or `verify` fails after the edit (rolled back).
Home: tool.

## R9. Every claim a document uses is cited twice: anchor and link
Keep it: the body line `<!-- ease:claim id=<claim> -->` directly under the sentence, and
`K action add-link --root <pack> --param source=<doc> --param link_type=cites --param target=<claim>`.
Anchors and `cites` links must be the same set. Write the body after create-object, before add-link.
Rejected when: a claim is cited by no document, a document cites no claim, or anchors and links differ.
Home: validate:uncited-claims, validate:documents-without-claims, validate:verify.

## R10. Relations are links, and link types are declared
Keep it: `about` (document or claim -> entity), `compares` (comparison -> each compared concept), `depends-on`,
`contradicts`, all through `add-link`. Author the `compares` links; a comparison without them looks complete and is not.
Rejected when: a link type is undeclared, a target is missing, or its type differs from `to`.
Home: tool.

## R11. A contradiction is recorded, then resolved with a reason
Keep it: the CONTRADICTION atom has `metadata.contradicts=<atom id>`; after promoting,
`K action resolve-contradiction --root <pack> --param claim=<id> --param resolution=<why both stand or which wins>`,
or `K run resolve --root <pack> --id <run> --atom <contradiction-atom-id> --reason "<text>"`,
or deprecate one side. A string list in `state.json` `resolved` does not resolve the atom.
Rejected when: a CONTRADICTION claim has no resolution and neither side is deprecated, and no `resolutions` entry names that atom with a reason.
Home: validate:contradictions.

## R12. A different runtime reviews the pack
Keep it: `K run review --root <pack> --id <run> --reviewer <runtime> --verdict pass|fail`. The reviewer runtime
must be non-empty and must differ from `researcher_runtime`. The command re-fetches every logged `fetched` or
`from-file` URL and checks each atom quote on the live page. It writes `_evidence/<run>/review.json` bound to the
ledger hash, the capture-log hash, the claim-file hash, the source/ontology hash, and the decision-state hash.
A hand-written file without those fields is not a review — `validate.py` and the stopping gate both reject bare
`{"passed": true}` files. Local `review.json` provenance is unauthenticated (see `SECURITY.md`).
Offline, the gate trusts the sources list in that file. Certify with `K pack check --root <pack> --recheck`
or `K gate --root <pack> --run-id <run> --recheck`: that fetch replaces the stored findings on public URLs.
Blocked or PDF `from-file` captures may be explicitly confirmed with `--confirm-source <path>`. The hashes, verdict,
reviewer and confirm flags are still required. An unreachable page fails closed unless confirmed as `from-file`.
Execution captures are not re-run.
Rejected when: the file is missing, the verdict is not pass, the reviewer equals the researcher, the hashes no longer match, or a required quote was not on the live page.
Home: validate:review.

## R13. A pack with no target library or executable code declares it
Keep it: `K run state set --root <pack> --id <run> --key version_applicability --value not_applicable` and
`--key version_reason --value "<why>"` (and `execution_applicability` / `execution_reason` when the topic has no executable code).
The gate passes that declaration only when the reason is non-empty and the current review sets
`confirm_version_na` or `confirm_execution_na` (`run review --confirm-version-na` / `--confirm-execution-na`).
Rejected when: the gate lists a version or execution deficiency for a concept pack.
Home: hand-over (`GATE`).

## R14. The index is fresh after every hand edit
Keep it: `K index --root <pack>` after editing a document body. Actions rebuild it themselves.
Rejected when: `index.json` hash differs from a file.
Home: validate:index.

## R15. The gate is reported, never forced
Keep it: certify by printing the `gate:` line of `K pack check --root <pack> --recheck` as is
(`K gate --root <pack> --run-id <run> --recheck` for one run). `STOP_SUFFICIENT` needs ledger, sources,
saturation and review; nothing in this skill can grant it. Offline `pack check` trusts `review.json`.
Rejected when: a hand-over says "sufficient" while the gate says DEEPEN, PAUSE_BUDGET or ABSTAIN_BLOCKED,
or the gate line was not from `--recheck`.
Home: hand-over (`GATE`).

## R16. Knowledge lives apart from the tool
Keep it: the pack root is `<project>/knowledge/<topic>/` when the topic has its own project, else
`~/Products/jang-knowledge/<domain>/<topic>/`. This repository stores no topic files.
Rejected when: a pack root is inside the knowledge-builder checkout.
Home: hand-over (`PACK`).

## R17. Check output decides, not memory
Keep it: run `validate.py` and `look.py` after the last edit; quote their real output.
Rejected when: a hand-over claims a check passed without its output from after the final change.
Home: hand-over (`VALIDATE`, `LOOK`).
