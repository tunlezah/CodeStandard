## What this changes

<!-- One issue per change: name the backlog item or issue, and do nothing else in this merge request. -->

Closes:

## How it was tested

- [ ] A test in `tests/` fails without this change and passes with it
- [ ] `python3 -m unittest discover -s tests -t .`
- [ ] `python3 bin/stdx --config examples/demo/stdx.toml run-all --no-checkpoints`
- [ ] `python3 bin/stdx --config examples/demo/stdx.toml check`

## What later runs will see

- [ ] No prompt or question bank change, or the change and its effect are recorded in `CHANGELOG.md`
- [ ] No working file changes shape, or its schema in `src/stdx/schemas/` and `docs/file-contracts.md` say so
- [ ] Standard library only: no new import outside it, no network call

Rules for this repo are in AGENTS.md.
