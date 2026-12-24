# Rules for agents working on this repository

These rules are for coding agents, including small models, and for people. Read them before changing anything.

## Hard rules

1. **Standard library only.** Do not add a third-party import, a `requirements.txt` or a network call. The project must run on an air-gapped machine with only Python 3.11+.
2. **One issue per change.** Do the task in the issue and nothing else. Do not reformat or rename unrelated code.
3. **Tests with every change.** Add or update a test in `tests/` that fails without your change. Run all tests before you finish:

   ```sh
   python3 -m unittest discover -s tests -t .
   ```

4. **The model never counts.** Any number that reaches the standard is computed in `tally.py` or `measure.py`. Never ask a model for a count, a percentage or a ranking.
5. **Nothing from a model is used unparsed.** All model output goes through `parse.py`. If you add a line format, add its parser and its rejection tests there.
6. **Keep file contracts in step.** If you change a working file's shape, update its schema in `src/stdx/schemas/` and `docs/file-contracts.md`, and make `stdx check` pass.
7. **Stages stay rerunnable.** A stage reads earlier files and rewrites its own. It must give the same output when run twice. Never edit `obs/raw/`.

## Where things go

| To change | Edit | Test in |
| --- | --- | --- |
| A question or its options | `src/stdx/data/questions.csv` | load is checked by every pipeline test |
| A prompt | `src/stdx/prompts/*.txt` | rerun the pilot; note the effect in `CHANGELOG.md` |
| How model lines are accepted | `src/stdx/parse.py` | `tests/test_parse.py` |
| A script measurement | `src/stdx/measure.py`, `src/stdx/lang_python.py` | `tests/test_measure.py` |
| How C, C++, Go or Rust is read | `src/stdx/lexing.py`, `src/stdx/lang_*.py` | `tests/test_languages.py`, then `tools/validate/` against the real toolchain |
| Standing rules or deviations | `src/stdx/tally.py` | `tests/test_tally.py` |
| The rendered document | `src/stdx/render.py` | `tests/test_pipeline.py` |
| A command or flag | `src/stdx/cli.py` | `tests/test_pipeline.py` |

## Checking your work

```sh
python3 -m unittest discover -s tests -t .
bin/stdx --config examples/demo/stdx.toml run-all --no-checkpoints
bin/stdx --config examples/demo/stdx.toml check
```

All three must succeed. The mock model in `src/stdx/mock.py` is a test double: change it only when a
test needs new behaviour, and describe that behaviour in its docstring.

## Style of this code base

- Small functions with a docstring that says what the function returns.
- No classes unless state must be carried; most modules are plain functions.
- Lines up to 120 characters. Double quotes. No commented-out code.
- Errors a user can fix raise `SystemExit` with a message that says what to do.
