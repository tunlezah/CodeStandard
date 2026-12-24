# File contracts

All state lives in the working directory. Each stage reads files written by earlier stages and writes
its own. JSON Schemas for these files are in `src/stdx/schemas/`; `stdx check` validates them and
cross-checks the ids between files.

```text
<workdir>/
  inventory/<repo>.json          every candidate file: path, lang, role, lines, tokens, sha256, status, areas
  metrics/<repo>.json            measured formatting facts and the Python import graph
  metrics/<repo>.answers.jsonl   script answers, same row shape as obs/answers.jsonl
  plan/outline/<repo>.txt        the outline unit: directories, import graph, symbols, imports
  plan/units.jsonl               one row per unit (a file, or a chunk of a large file); a unit's role is its
                                 file's, or `test` for a test module written inside a source file
  plan/calls.jsonl               one row per model call: id, round, lens, unit ids, question ids, parent
  obs/raw/<call_id>.txt          model output exactly as returned; never edited
  obs/answers.jsonl              accepted A lines
  obs/notes.jsonl                accepted N lines, numbered n0001...
  obs/rejects.jsonl              refused lines with the reason
  obs/calls_done.jsonl           per call: lines accepted, rejected, and unit/question pairs still missing
  clusters/raw/                  raw clustering answers
  clusters/clusters.jsonl        notes grouped into practices
  questions_promoted.csv         round-2 questions written by `promote`
  tallies/tallies.json           per language and question: asked/evidenced, NA/not-present, standing, evidence, deviations
  avoid/raw/                     raw avoid proposals
  avoid/candidates.jsonl         every candidate with its pattern self-test result
  avoid/verified.jsonl           searched candidates with hit counts, label and exceptions
  draft/raw/                     raw drafting answers
  draft/rules.jsonl              model-written title, rule and detail per rule
  checkpoints/A_review.md        generated sheet for Checkpoint A
  checkpoints/B_review.md        generated sheet for Checkpoint B
  checkpoints/decisions.template.toml  generated: each Checkpoint B decision, commented out
  checkpoints/decisions.toml     written by a person at Checkpoint B
  checkpoints/<A|B|C>.approved   written by `stdx approve`
  calls/in, calls/out            prompt and answer files in `files` mode
  out/CODING_STANDARD.md
  out/deviations.csv             rule, lang, level (repo or file), repo, path, line, observed, team_practice;
                                 written by `tally`, and again by `render` with Checkpoint B decisions applied
  out/run_report.md
  out/manifest.json              versions, hashes, thresholds, repos and commits for reproducibility
  out/audit_sample.csv           written by `stdx audit-sample`
  policy/rules.json             versioned policy candidates and owner decisions
```

`out/audit_sample.csv` has `repo,path,lang,unit_id,qid,line,code,question,answer,status,correct (y/n)`.
`status` is `answered`, `NA`, `not present`, or `missing`. A human fills the final column with `y` or
`n`; render reports accuracy only for rows with a verdict. The sample is deterministic for a given
run seed, but its accuracy is a reviewed sample estimate, not proof of policy correctness.

Inventory status includes `excluded:lfs` for Git LFS pointer files; the pointer text is not inspected as
source evidence.

Only regular files inside a repo are read. A symbolic link is never followed or read, whether it is a file,
a directory or one part of a longer path, and neither is anything that is not a regular file. Each
inventory counts the links it skipped in `skipped_links`, and Checkpoint A lists the repos that have any.

A model answer about a Python, C, C++, Go or Rust unit carries `anchor_in`: `comment_or_string` when the
anchor lies wholly inside a comment or a string, so the answer rests on what that text says, and `code`
when any part of it is code. It is empty for other languages, for answers without a line, and when the
anchor cannot be placed on the unmasked line. Each `tallies/tallies.json` entry counts the first kind in `comment_anchored_answers`.

In each `tallies/tallies.json` entry, `production_repos` is the number of production repos that can vote
on that language: those with at least `thresholds.min_files_per_repo` in-scope files in it (every production
repo for the language `all`). Standings are shares of that number, so it can be smaller than the number of
production repos in the run, and it is 0 when no repo has enough files.

Rejected answer lines include `lang`, `qid`, and `unit_id` when the parser can resolve those fields, so
reject counts can be grouped with the corresponding evidence and unanswered pairs.

`policy/rules.json` uses format version 1. `stdx policy-init` creates pending entries from settled
findings; a person records `accept`, `reject`, or `revise`, owner, rationale, applicability, path-glob
exceptions with reasons, strength, and evidence provenance. Only accepted or revised entries appear in generated policy guidance.
An `advisory` entry does not block; a `check` entry names one of the built-in conformance checks.
`python_max_line_length` takes its limit from `"params": {"limit": N}` in the same `enforcement` object.
`measured` works in every language stdx reads: it runs the measure stage's scripts over the target repo
and reports each script answer to the rule's question that is not the option the rule asks for. Its params
are `"option"`, the option the rule asks for; `"accept"`, a list of other options that also pass, such as
`not_used` for a rule that asks a `goto` to jump to a cleanup label; and `"question"`, which defaults to the
question id after the colon of a `language:question id` rule id. The question must be one a script answers
in each language the rule applies to, so a question the model answers stays advisory. `stdx policy-check`
checks the question, the options and the languages against the question bank. Every check reads only the
target repo's code files that inventory would put in scope: not those `exclude_globs` names, and not
generated, minified, binary or large files.
`stdx policy-check` validates it, `stdx policy-render` writes `out/APPROVED_POLICY.md` and `out/AGENTS.md`,
and `stdx conform --target-repo PATH` runs only explicit blocking checks.

## Line formats the model writes

The anchor is always the last field, because code often contains the `|` character.

```text
A|<unit>|<question id>|<option or NA>|<line>|<anchor>     answer
N|<unit>|<kind>|<line>|<text>|<anchor>                    note; kind = practice, avoid, declared, odd
C|<group id>|<statement>|<note ids>                       cluster of notes
R|<item id>|<title>|<rule>|<detail>                       rule text
```

Avoid candidates use four labelled lines per block: `CANDIDATE`, `BASIS`, `PATTERN`, `EXAMPLE`.

`parse.py` is the only place these are read. Its checks:

| Check | Effect |
| --- | --- |
| Wrong field count, unknown unit, unknown question, unknown option | Line rejected. |
| Anchor shorter than three characters, without a letter or digit, or only a keyword | Line rejected. |
| Anchor not on the cited line | One line either side is accepted and corrected; otherwise rejected. |
| Option marked `*` in the bank, or NA | No line or anchor needed. |
| Note contains a judgement word (good, clean, messy...) | Note rejected. |
| More than `max_notes_per_unit` notes | Extra notes rejected. |
| Unit and question with no accepted answer | Listed as missing; the call is retried once with half the units. |
| Cluster line names an unknown or repeated note | That id is ignored; leftover notes go to MISC. |
| Avoid pattern fails to compile, matches an empty line, or misses its own example | Candidate kept in `candidates.jsonl` with the problem, never searched. |
| Rule text has a percentage or standalone number, a detail that names nothing from the item's code, or an opening that does not match its standing | Line rejected; one retry; then script fallback text, marked in the standard. |

## questions.csv

Columns: `id, lens, applies_to, source, lang, question, options`.

- `applies_to`: `src`, `test`, `any`, `outline` or `repo`. A `repo` question has one answer for each repo
  or module, read by a script from a manifest such as `go.mod`, `Cargo.toml`, `requirements.txt` or
  `CMakeLists.txt`, from a crate's root file, or from the layout of its files. It is never asked of the model
  about source code, only about a contributor guide, and one answer is enough for a repo to vote.
- `source`: `script` means stage 2 answers it where a measurer exists; otherwise the model is asked. A
  question can be script-answered in one language and model-answered in another.
- `lang`: empty for every language, or one language name for a language-pack question. Pack ids carry the
  language: `GO-01`, `RS-01` and so on.
- `options`: separated by `;`. A trailing `*` marks an option that means "not there".
- There is no "mixed" option. When a unit shows two styles the model writes two lines.

## avoid_seeds.csv

The team's list of banned constructs, read only when `paths.avoid_seeds` names it; a run without one has
no seeded items. Every item on it is reported as **Prohibited (declared)**, so it must hold the team's own
bans, not examples. `examples/demo/avoid_seeds.csv` is the demo's.

Columns: `id, lang, what, pattern, example, severity, allowed_in, scope, note`.

- `allowed_in`: globs separated by `;` where hits are permitted and counted apart.
- `scope`: `code` masks comments and strings first (Python) or skips whole-line comments (others); `raw` searches the line as written.

## checkpoints/decisions.toml

```toml
[rules."python:ERR-05"]            # settle a split, or override a winner
winner = "logging_framework"
why = "Agreed at the design review."

[rules."python:NAM-09"]            # remove a rule from the standard
drop = true

[avoid."A-001"]                    # confirm an observed absence as intended, or drop it
confirmed = true

[declared."repo-a:NAM-01"]         # record what to do about a declared rule the code breaks
resolution = "keep rule and fix code"
```

`checkpoints/B_review.md` lists every key that needs a decision, and `checkpoints/decisions.template.toml`
holds each one commented out, with the options or resolutions it takes and `CHOOSE` where a value must be
picked. Copy it to `decisions.toml` and uncomment what you decide; a `CHOOSE` left in is refused.

The file is checked whenever it is read, and a problem stops the stage with the file name and the key:

- sections are `rules`, `avoid` and `declared`; their keys are the ones shown above;
- a `rules` key must name a language and question of this run, and `winner` must be one of that question's
  options;
- a `declared` key must name a conflict listed in `B_review.md`, and `resolution` must be one of: keep rule
  and fix code, update rule, restrict rule scope, mark as aspirational, remove rule, keep as exception.

A question with a `winner` is restated for that option: the repos and files that follow it, the repos and
files that deviate, and its example. `render` writes `out/deviations.csv` again with these decisions applied.
