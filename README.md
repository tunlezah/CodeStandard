# stdx: coding standard extractor

`stdx` reads several repositories from one team and writes one evidence-backed `CODING_STANDARD.md`:
what the team does, where repos deviate, and what the team avoids.

It is built for small models with small context windows. Scripts measure and count. The model only
answers closed questions about a few files at a time, and every answer must cite a line that a script
then checks.

**Status: pilot not yet complete.** The pipeline and its offline evaluation fixtures run with the built-in
mock model. It has not been run against a real model or representative private repositories. Do the pilot
in `docs/pilot.md` before relying on model-read findings.

## Runs fully offline

- Python 3.11 or newer. **No third-party packages.** Nothing to `pip install`.
- `git` is needed only to pin and verify commits. Plain directories work too.
- The model is reached through any OpenAI-compatible endpoint, or through an agent CLI (`files` mode).
- No telemetry and no network access other than the model endpoint you configure.

## Try it in one minute

From the project root:

```sh
python3 -m unittest discover -s tests -t .          # a few seconds
python3 bin/stdx --config examples/demo/stdx.toml run-all --no-checkpoints
less examples/demo/work/out/CODING_STANDARD.md
```

The demo uses the mock model, so its rule text is filler. It shows the shape of the output: rules with
standing and examples, the avoid list, deviations, open decisions and declared rules the code breaks.

## Run it on real repositories

1. `python3 bin/stdx init stdx.toml`, then edit the file. Six entries are marked `DECIDE`; `docs/decisions.md` explains them.
2. `python3 bin/stdx plan --dry-run` after `inventory` and `measure` to see the call count before sending anything.
3. Do the pilot (`docs/pilot.md`) on one repo and two lenses.
4. `python3 bin/stdx run-all`. It stops at each checkpoint and tells you what to read.

```sh
python3 bin/stdx --config stdx.toml run-all     # stops at Checkpoint A
python3 bin/stdx --config stdx.toml approve A
python3 bin/stdx --config stdx.toml resume      # model calls, tallies; stops at Checkpoint B
python3 bin/stdx --config stdx.toml approve B
python3 bin/stdx --config stdx.toml resume      # drafts and renders the standard
```

`resume` never repeats a finished model call. A call is the same call only while its units, its questions' wording,
the prompts and the model settings are unchanged; change any of them and it is asked again. Outputs land in
`<workdir>/out/`:
`CODING_STANDARD.md`, `deviations.csv`, `run_report.md`, `manifest.json`.

## Languages

Scripts read Python, Go, Rust, C and C++ without a compiler and answer every question that needs no
judgement, so the model is asked only the rest. A question the language itself settles, such as how Go
marks an exported name, is not asked at all. Files in other languages, such as Java or JavaScript, get
script answers for their file names and test locations, and the model is asked the rest.

| | Python | Go | Rust | C | C++ |
| --- | --- | --- | --- | --- | --- |
| Read by | Python's own `ast` | stdx's lexer and declaration reader | the same | the same, as written: macros are not expanded | the same as C |
| Questions asked of its code | 71 | 88 | 96 | 95 | 86 |
| of them in the language's own pack | 0 | 17 | 25 | 24 | 15 |
| answered by script | 9 | 28 | 43 | 43 | 37 |
| settled by the language | 0 | 6 | 6 | 5 | 1 |
| asked of the model | 62 | 54 | 47 | 47 | 48 |
| A large file is split at | top-level definitions | top-level declarations | items | top-level declarations | top-level declarations |
| Import graph between | files | packages | module files | a source file with its header | the same as C |
| Dependency pins read from | `requirements*.txt` | `go.mod` | `Cargo.toml` | CMake, Meson, Conan, vcpkg, Bazel, autoconf and `.gitmodules` | the same as C |
| Reader checked against | — | `go/parser` | `syn` | libclang | libclang |

`tools/validate/` holds the checks of each reader against its language's own parser, and the results.
Any rule a script answers, in any of these languages, can block `stdx conform` once an owner accepts it
with a `measured` check (`docs/file-contracts.md`).

## Commands

| Command | What it does |
| --- | --- |
| `init [path]` | Write an example config. |
| `inventory`, `measure`, `plan` | Script stages. No model. |
| `observe-r1`, `observe-r2` | Send model calls for a round, validate, retry incomplete calls once. |
| `validate` | Rebuild accepted answers from the stored raw model output. |
| `cluster`, `promote` | Group free-form notes; turn recurring ones into yes/no questions. |
| `tally`, `avoid`, `draft`, `render` | Count, search for avoided constructs, write rule text, build the document. |
| `run --stage NAME` | Run one stage by name. |
| `run-all`, `resume` | Run every stage in order, stopping at checkpoints. |
| `approve A\|B\|C` | Approve a checkpoint. |
| `status` | Show what exists in the working directory. |
| `reask CALL_ID` | Forget one stored model answer, so `resume` asks that call again. Never edit `obs/raw/` by hand. |
| `check` | Validate working files against `src/stdx/schemas/` and cross-check ids. |
| `audit-sample -n 30` | Write model answers with their code lines for hand-checking. |
| `evaluate --fixtures FILE.jsonl` | Score reviewed raw-answer cases by language and question; no model call. |
| `seed-compare --workdirs DIR...` | Compare sampled files and standings across completed, independently seeded runs. |
| `policy-init` | Create pending owner-review records from settled findings; approves nothing. |
| `policy-check` | Validate `policy/rules.json`, including owner decisions and enforcement declarations. |
| `policy-render` | Generate `APPROVED_POLICY.md` and `AGENTS.md` from accepted rules only. |
| `conform --target-repo PATH` | Run named blocking checks; advisory rules are reported separately and never block. |

Options, accepted before or after the command: `--config`, `--workdir`, `--repo`, `--limit`, `--dry-run`,
`--fail-on-rejects`, `--export-report DIR`, `--no-checkpoints`, `--from-stage`, `--verbose`.

Exit codes: 0 done, 1 conformance findings, 3 reject rate above the stage stop, 4 `check` found problems,
10 waiting at a checkpoint, 11 waiting for answers in `files` mode, 12 too many asked questions left without a
usable answer (above `thresholds.stage_stop_unanswered_share`; failed calls count).

## Where things are

| Path | Contents |
| --- | --- |
| `src/stdx/` | The tool. One module per stage. |
| `src/stdx/data/questions.csv` | The question bank: 152 closed questions in nine lenses, 71 for every language and packs for Go, Rust, C and C++. |
| `examples/demo/avoid_seeds.csv` | Example banned-construct list, used by the demo. Name your own in `paths.avoid_seeds`. |
| `src/stdx/prompts/` | The prompt templates. |
| `src/stdx/schemas/` | JSON Schemas for every working file. |
| `tests/` | Unit and end-to-end tests. Standard library `unittest`. |
| `examples/demo/` | Four tiny repos and a config for the mock run. |
| `docs/` | Design, decisions, pilot, file contracts, offline setup, review response, backlog. |
| `issues/issues.csv` | The open backlog items, ready for GitLab's issue import. |
| `AGENTS.md` | Rules for coding agents and small models working on this repo. |
| `.gitlab-ci.yml`, `.github/workflows/ci.yml` | CI for GitLab and GitHub: the three checks `AGENTS.md` names. |
| `.gitlab/`, `.github/pull_request_template.md` | Issue and merge request templates. |

## What it does not do

Source observations do not establish review, release, security process, operations or other policy. See
`docs/scope-decisions.md` for owner input that remains open. Observed findings become enforceable policy
only after an owner records a decision in the separate policy file. Only the built-in Python naming and
line-length checks, and `measured` checks of rules on questions a script answers in any language, block
conformance; other accepted rules remain advisory.
