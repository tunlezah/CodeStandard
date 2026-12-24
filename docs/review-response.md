# Response to the design review

The review listed five outstanding items and ten design gaps. This file says, for each, what version
0.1 does and what is left. Backlog numbers refer to `docs/backlog.md`.

## Outstanding items

| # | Item | Status in 0.1 | Left to do |
| --- | --- | --- | --- |
| 1 | Implement the orchestrator | Done. Every listed part exists: pinned-commit handling, inventory, language and role detection, exclusions, recency filter, hashing and resumability, sampling, chunking, batching, prompt rendering, model calls, retries, parsing and validation, clustering and promotion, avoid checks, tallies and standing, draft packets, rendering, run report. | Repository checkout itself: `stdx` verifies a checkout, it does not clone. |
| 2 | Command-line interface | Done. One command per stage, plus `run --stage`, `run-all`, `resume`, `status`, `check`, `approve`, `audit-sample`, `init`. All listed flags exist; `--resume` is the `resume` command. | None. |
| 3 | Schemas and validators | Done. JSON Schemas for every JSON and JSONL file, a dependency-free validator, `stdx check` with cross-file id checks, config and question-bank validation on load, and 19 parser tests covering the cases the review named. | A formal schema for `avoid_seeds.csv`. |
| 4 | Repository access and reproducibility | Mostly done. Pinned commit verified, dirty tree flagged, symlinks and submodule links not followed, files over 1 MB excluded, and a manifest with every hash the review listed. | Submodule counts, LFS pointers, remote URL (backlog 16). Run comparison (backlog 17). |
| 5 | Language tooling | Python uses `ast` for naming, doc and type coverage, function length, chunking, import graph and masking. C measures function, local, type and constant naming and doc comment coverage from a declaration reader checked against libclang, and answers a pack of 24 C questions by script; C++ measures function, type and macro naming conservatively; other languages retain line scans, regex outlines and model questions. | C++ local-variable measurement and a Python pack remain open (backlog 6). |

Mixed-language repos: exclusion is by path glob and generated-file header, so generated TypeScript in
`generated/` is excluded while handwritten JavaScript stays. A small but important language is forced in
by listing it under `languages`. Checkpoint A's sheet names every language left out and its file count.

## Design gaps

| # | Gap | What 0.1 does | Left to do |
| --- | --- | --- | --- |
| 1 | Observed practice is not necessarily good | The standard opens with a boxed statement that it describes and does not prescribe, and that common does not mean good. `purpose` defaults to descriptive. | Nothing in code. Promotion to policy is a human step. |
| 2 | Sampling may miss important code | Seeded stratified sample by repo, language and role. `[areas]` adds path-glob strata with a guaranteed minimum, for auth, persistence, API and similar. Script-measured questions cover every in-scope file, not a sample. The standard states which counts are sample estimates. | Confidence intervals (backlog 12). Multi-seed comparison (backlog 10). |
| 3 | Per-repo weighting is incomplete | One repo, one vote, plus a pooled per-file view computed for every question. A rule whose answer changes under pooling is flagged. Research-tier code is tallied apart and its differences listed. | Full per-file and per-token standings (backlog 11). |
| 4 | Question bank is not complete | Out-of-scope areas are listed in Appendix E and in `docs/scope-decisions.md` as requiring owner input or separate checks. | Owner decisions and checks remain open (backlog 22). |
| 5 | Architecture analysis is shallow | For Python the outline now carries a deterministic import graph: internal import count, cycles and most-imported files. The model reads that summary; it does not infer it. Results are structural observations only. | Graphs for other languages (backlog 21). Layer rules. |
| 6 | Avoid system is vulnerable to false positives | User-editable seed file with severity, allowed-in globs and scope. Pattern self-test. Comment and string masking for Python. Exceptions listed with whether a justifying comment sits beside them. Research-tier hits counted apart. Every observed absence needs human confirmation. | Masking for C-like languages (backlog 4). AST engines (backlog 15). |
| 7 | Tool-enforced rules need stronger treatment | Two levels are reported, `configured` and `in_ci`, with a printed warning that neither proves enforcement. | Rule-to-question mapping (backlog 8). Blocking versus advisory (backlog 9). |
| 8 | Thresholds are arbitrary | All thresholds are config, printed at the top of the standard and stored in the manifest, with a line saying they are not statistics. Each rule shows bootstrap stability, single-repo support and whether it was counted by script or read by the model. | Multi-seed stability (backlog 10). |
| 9 | Drafting could overstate the evidence | The opening words of each rule are fixed by its standing: "We" for consensus, "Most of our code" for majority. The parser rejects a rule that opens any other way. A "Strength" line is written by script. The model may not write numbers. | Wording for area-specific practices. |
| 10 | Declared but not followed needs governance | Each conflict has a key in `checkpoints/B_review.md` and a `resolution` field in `decisions.toml` with the six outcomes the review listed. The standard prints the resolution or "Unresolved". | Owners, review dates, waivers (backlog 18, 19). |

## Priorities

| Review priority | Status |
| --- | --- |
| 1. Prove the design | Not done. Needs your model. `docs/pilot.md` is the procedure; `stdx audit-sample` produces the hand-check sheet. |
| 2. Narrow vertical slice | Done and wider than asked: the full pipeline runs for Python across all nine lenses, and end to end for other languages with model-answered questions. |
| 3. Formal validation and tests | Done: 53 tests covering the parser, anchors, sampling paths, tallies, rendering, avoid patterns, the HTTP client, a non-Python repo, chunking, checkpoints and resume. |
| 4. Expand coverage | Backlog 3 to 7. |
| 5. Standard-management features | Backlog 17 to 20. |

## What has not been validated

- No real model has answered these prompts. Reject rates and answer accuracy are unknown until the pilot.
- The demo's rule text is filler from the mock model.
- Performance on large repositories is untested. Inventory reads every candidate file once per run.
