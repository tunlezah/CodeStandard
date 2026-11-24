# Offline setup

## Getting the project into GitLab

This archive is a plain source tree with no `.git` directory, so it passes content inspection as text.

```sh
unzip stdx-gitlab-project.zip && cd stdx
git init -b main
git add .
git commit -m "Import stdx 0.1.0"
git remote add origin <your GitLab project URL>
git push -u origin main
```

Then, in the GitLab project:

1. **Issues**: on the project's Issues page choose **Import CSV** and select `issues/issues.csv`. You need at
   least the Developer role. The file uses only the `title` and `description` columns, which every GitLab
   version with CSV import accepts. Each description names its suggested labels in plain text, because
   label quick actions only work for labels that already exist. Import is hard to undo, so try a two-line
   copy of the file first.
2. **CI**: `.gitlab-ci.yml` needs a runner that has an image with Python 3.11 or newer. Set the CI variable
   `STDX_CI_IMAGE` to an image in your internal registry. No job downloads anything.
3. **Templates**: issue and merge request templates in `.gitlab/` are picked up automatically.

## Requirements

- Python 3.11+ (for `tomllib`). Nothing else. There is no `requirements.txt` on purpose.
- `git`, only if the repos to analyse are git checkouts.
- Run from a checkout with `bin/stdx`. `pip install -e .` also works where setuptools is available,
  but is not needed.

## Pointing at the model

`http` mode speaks the OpenAI chat-completions protocol through the standard library:

```toml
[model]
mode = "http"
endpoint = "http://<your gateway>/v1"
name = "<model id as the gateway knows it>"
api_key_env = "STDX_API_KEY"     # the name of the environment variable, not the key
concurrency = 4
```

- The key is read from the environment and never written to disk or to the manifest.
- `concurrency` is the number of simultaneous requests. Keep it low on a shared gateway.
- Run `stdx plan --dry-run` first: it prints the number of calls and an input-token estimate.
- `--limit N` on `observe-r1` sends at most N calls, which is useful for spreading a run over quiet hours.
  `resume` continues where it stopped.

## Using an agent CLI instead (`files` mode)

Set `mode = "files"`. Each stage that needs the model writes prompts to `<workdir>/calls/in/` and stops
with exit code 11. For each `<id>.txt` there is a `<id>.wrapper.txt` holding a one-line instruction for
the agent. Give each prompt to a fresh agent session, have it write `<workdir>/calls/out/<id>.txt`, then
run `stdx resume`. Expect more retries than in `http` mode.

## Reproducibility

`out/manifest.json` records the tool version, model name, seed, thresholds, exclusion rules, hashes of
the question bank, prompts and seed list, and for each repo its source, commit, dirty flag and a hash
over all in-scope file hashes. Two runs are comparable when their manifests match apart from the
timestamp. A repo with uncommitted changes is flagged `dirty` and the run warns.
