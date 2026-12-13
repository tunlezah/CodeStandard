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
3. **Templates**: `.gitlab/` holds an issue template and a merge request template, which GitLab offers when
   an issue or a merge request is created.

## Requirements

- Python 3.11+ (for `tomllib`). Nothing else. There is no `requirements.txt` on purpose.
- Config files use TOML or JSON; YAML is intentionally unsupported so loading config never needs PyYAML.
- `git`, only if the repos to analyse are git checkouts.
- Run from a checkout with `python3 bin/stdx`. `pip install -e .` also works where setuptools is available,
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
# proxy = "http://proxy.internal:8080"  # optional; ambient proxy variables are ignored
```

- The key is read from the environment and never written to disk or to the manifest.
- No proxy is used unless `model.proxy` is set explicitly. Repository credentials are redacted from model
  prompts and evidence snippets before they are written to Markdown.
- The configured HTTP endpoint is stored in the manifest, so embedded URL credentials and query parameters
  are rejected. Use HTTPS for a remote endpoint; an explicitly configured proxy can read traffic sent to an
  HTTP endpoint.
- Redirects are refused: set `endpoint` to the address that answers directly. A redirect would send the
  prompt and the key to a host you did not configure.
- `concurrency` is the number of simultaneous requests. Keep it low on a shared gateway.
- Run `stdx plan --dry-run` first: it prints the number of calls and an input-token estimate.
- `--limit N` on `observe-r1` sends at most N calls, which is useful for spreading a run over quiet hours.
  `resume` continues where it stopped.

### Server settings to check before the pilot

`stdx` sends `model`, `messages`, `temperature` and `max_tokens`. Anything else your server needs goes in
`[model.extra_body]`, a table merged into every request:

```toml
[model.extra_body]
chat_template_kwargs = { enable_thinking = false }   # the key depends on your server
```

Check three things on the server, because each one changes answers without an error:

- **Context length.** The server must be started with a context window at least as large as your biggest
  call plus `max_output_tokens`. A server that truncates the prompt silently drops the questions at its end.
- **Thinking mode.** Turn it off if you can. Thinking text spends the output budget, and a reasoning model
  drafts answer-shaped lines while it thinks. `stdx` removes `<think>` and `<thinking>` blocks before it
  parses an answer, including a block whose opening tag the server dropped, but it cannot give back the
  tokens they used.
- **Chat template.** The server, not `stdx`, wraps the two messages in the model's template. A template
  applied twice, or a missing one, shows up as prose instead of answer lines.

## Using an agent CLI instead (`files` mode)

Set `mode = "files"`. Each stage that needs the model writes prompts to `<workdir>/calls/in/` and stops
with exit code 11. For each `<id>.txt` there is a `<id>.wrapper.txt` holding a one-line instruction for
the agent. Give each prompt to a fresh agent session, have it write `<workdir>/calls/out/<id>.txt`, then
run `stdx resume`. Expect more retries than in `http` mode.

Repository text in prompts is untrusted data and common credentials are redacted, but redaction is a
best-effort filter. Run the agent CLI in a sandbox with access only to its prompt and answer path, no
shell/tools, and no write access to `checkpoints/` or the source repositories. Create the answer file
only after the complete response is ready; empty files remain pending. Treat every answer as untrusted:
`stdx` parses it before use.

## Checking merge requests against the approved rules

Once owners have accepted rules in `policy/rules.json` and `stdx policy-check` passes, `stdx conform` can
check each merge request of a repository against them. It reads the repository's files as the measure stage
does, with no model and no `git`, and writes nothing. The job's image needs three things:

- Python 3.11 or newer;
- this source tree, at `/opt/stdx` below;
- the standard, at `/opt/standard` below: the `stdx.toml` of the run the rules came from and the approved
  `policy/rules.json`. The config supplies the areas, the `exclude_globs` and the question bank; the
  repository paths it names need not exist in the image.

Build the image in your internal registry, rebuild it when the owners change the rules, and set
`STDX_CI_IMAGE` to it in the repository's or the group's CI/CD variables. Then add this job to the
repository's `.gitlab-ci.yml`:

```yaml
conform:
  stage: test
  image: $STDX_CI_IMAGE
  rules:
    - if: $CI_PIPELINE_SOURCE == "merge_request_event"
    - if: $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH
  script:
    - >
      python3 /opt/stdx/bin/stdx --config /opt/standard/stdx.toml conform
      --rules /opt/standard/policy/rules.json --target-repo "$CI_PROJECT_DIR"
```

The job fails with exit code 1 when a file breaks an accepted rule whose enforcement is a check, and
prints each place as `path:line: rule: message`; line 0 means the whole file. Under a rule `c:NAM-01` that
asks for `snake_case`, a repository with one camelCase function declared in a header and defined in a
source file gives:

```text
include/sensor.h:1: c:NAM-01: NAM-01 is camelCase at 'readSensor'; the rule accepts snake_case
src/sensor.c:3: c:NAM-01: NAM-01 is camelCase at 'readSensor'; the rule accepts snake_case
conform: 0 advisory rules; 2 blocking findings
```

A missing or invalid rules file, or a config with no `[[repos]]`, also fails the job with exit code 1 and
a message that says what to fix. Accepted rules with no check are listed as advisory and never fail it.
For a rule the code cannot meet yet, add an exception for the paths it should not hold, or make its
enforcement advisory until it can.

## Reproducibility

`out/manifest.json` records the tool version, model name, seed, thresholds, exclusion rules, hashes of
the question bank, prompts and seed list, and for each repo its source, commit, dirty flag and a hash
over all in-scope file hashes. Two runs are comparable when their manifests match apart from the
timestamp. A repo whose files differ from its commit is flagged `dirty` and the run warns. `stdx` hashes
the files itself for this, so a checkout that rewrites files (line-ending conversion, a content filter)
also counts as dirty.

## Repositories you did not write

`stdx` only reads a repo, but it reads it with `git`, and a repo's own `.git/config` can name programs
that git runs. Every git command `stdx` issues switches off the file system monitor, hooks and signature
checks, and `git status` is never used because it runs the repo's content filters. A git failure stops the
run with git's own message; for "dubious ownership", follow git's hint and add the path as a
`safe.directory` in your own git config.

Still, analyse a fresh clone that you made yourself, not a directory or an archive that someone handed
you: cloning does not copy the sender's `.git/config`.
