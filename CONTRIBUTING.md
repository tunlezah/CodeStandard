# Contributing

1. Pick an issue. The backlog is in `docs/backlog.md` and `issues/issues.csv`.
2. Read `AGENTS.md`. Its rules apply to people as well as agents.
3. Branch from `main`, make one focused change with tests, and open a merge request using the template.
4. CI must pass. It runs the unit tests, the demo pipeline with the mock model, and `stdx check`: on GitLab
   from `.gitlab-ci.yml`, on GitHub from `.github/workflows/ci.yml`.

Changes to prompts or to the question bank change what every later run produces. Say so in the merge
request, and record the change in `CHANGELOG.md` so that two runs can be compared.
