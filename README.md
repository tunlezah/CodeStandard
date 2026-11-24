# stdx: coding standard extractor

`stdx` reads several repositories from one team and writes one evidence-backed `CODING_STANDARD.md`:
what the team does, where repos deviate, and what the team avoids.

It is built for small models with small context windows. Scripts measure and count. The model only
answers closed questions about a few files at a time, and every answer must cite a line that a script
then checks.

**Status: version 0.1.** The whole pipeline runs and is tested with a built-in mock model. It has not
yet been run against a real model. Do the pilot in `docs/pilot.md` before trusting any output.

## Runs fully offline

- Python 3.11 or newer. **No third-party packages.** Nothing to `pip install`.
- `git` is needed only to pin and verify commits. Plain directories work too.
- The model is reached through any OpenAI-compatible endpoint, or through an agent CLI (`files` mode).
- No telemetry and no network access other than the model endpoint you configure.

## Try it in one minute

From the project root:

```sh
python3 -m unittest discover -s tests -t .          # 53 tests, about 3 seconds
bin/stdx --config examples/demo/stdx.toml run-all --no-checkpoints
less examples/demo/work/out/CODING_STANDARD.md
```

The demo uses the mock model, so its rule text is filler. It shows the shape of the output: rules with
standing and examples, the avoid list, deviations, open decisions and declared rules the code breaks.

## Run it on real repositories

1. `bin/stdx init stdx.toml`, then edit the file. Six entries are marked `DECIDE`; `docs/decisions.md` explains them.
2. `bin/stdx plan --dry-run` after `inventory` and `measure` to see the call count before sending anything.
3. Do the pilot (`docs/pilot.md`) on one repo and two lenses.
4. `bin/stdx run-all`. It stops at each checkpoint and tells you what to read.

```sh
bin/stdx --config stdx.toml run-all     # stops at Checkpoint A
bin/stdx --config stdx.toml approve A
bin/stdx --config stdx.toml resume      # model calls, tallies; stops at Checkpoint B
bin/stdx --config stdx.toml approve B
bin/stdx --config stdx.toml resume      # drafts and renders the standard
```

`resume` never repeats a finished model call. Outputs land in `<workdir>/out/`:
`CODING_STANDARD.md`, `deviations.csv`, `run_report.md`, `manifest.json`.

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
| `check` | Validate working files against `src/stdx/schemas/` and cross-check ids. |
| `audit-sample -n 30` | Write model answers with their code lines for hand-checking. |

Options, accepted before or after the command: `--config`, `--workdir`, `--repo`, `--limit`, `--dry-run`,
`--fail-on-rejects`, `--export-report DIR`, `--no-checkpoints`, `--from-stage`, `--verbose`.

Exit codes: 0 done, 3 reject rate above the stage stop, 4 `check` found problems, 10 waiting at a
checkpoint, 11 waiting for answers in `files` mode.

## Where things are

| Path | Contents |
| --- | --- |
| `src/stdx/` | The tool. One module per stage. |
| `src/stdx/data/questions.csv` | The question bank: 71 closed questions in nine lenses. |
| `src/stdx/data/avoid_seeds.csv` | Example banned-construct list. Replace it with yours. |
| `src/stdx/prompts/` | The prompt templates. |
| `src/stdx/schemas/` | JSON Schemas for every working file. |
| `tests/` | Unit and end-to-end tests. Standard library `unittest`. |
| `examples/demo/` | Four tiny repos and a config for the mock run. |
| `docs/` | Design, decisions, pilot, file contracts, offline setup, review response, backlog. |
| `issues/issues.csv` | The backlog, ready for GitLab's issue import. |
| `AGENTS.md` | Rules for coding agents and small models working on this repo. |

## What it does not do

It records what code shows, not why, and not whether the practice is good. Review rules, test strategy,
security process, operations and architecture policy are out of scope; `docs/review-response.md` lists them.
