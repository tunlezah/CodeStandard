# Changelog

## 0.1.0

First version.

- Full pipeline: inventory, measure, plan, observe (two rounds), cluster, promote, tally, avoid, draft, render.
- Model access over any OpenAI-compatible endpoint, through prompt files for an agent CLI, or a mock for tests.
- Python measured by script with `ast`; other languages through model-answered questions.
- Three checkpoints with generated review sheets and a decisions file.
- JSON Schemas and `stdx check` for every working file.
- 53 tests. No third-party dependencies.

Not yet validated against a real model. See `docs/pilot.md`.
