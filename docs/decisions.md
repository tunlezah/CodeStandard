# Decisions before the first run

Six decisions have no safe default. Each is marked `DECIDE` in the example config.

| # | Decision | Config key | Options | Recommended |
| --- | --- | --- | --- | --- |
| 1 | Purpose | `purpose` | `descriptive` or `normative` | `descriptive`. People promote rules to "must" at sign-off. A common practice is not automatically a good one. |
| 2 | Which code counts | `[[repos]]`, `exclude_globs`, `recency_months` | Repos, pinned commits, excluded paths | Pin every commit. Exclude vendored, generated, third-party target code and test data. |
| 3 | Research and throwaway code | `tier` per repo | `production`, `research`, `excluded` | `research` for PoCs, exploit code, fuzz harnesses and one-off scripts. They are reported apart and never vote. |
| 4 | Who drives | `model.mode` | `http` or `files` | `http`. Small models plan long jobs poorly; here the model never chooses its next step. |
| 5 | Evidence shown | `evidence` | `snippets`, `paths`, `none` | `snippets` only if every reader of the standard may see every repo. |
| 6 | Budget | `[sample]`, `[call]`, `lenses` | Sample size, batch size, lenses | Run the pilot, then about 60 files per repo per language. |

Notes:

- **Decision 3** matters most for a security team. Deliberately unsafe code would otherwise count as team
  practice and would empty the avoid list.
- **Decision 5**: deviations are listed by repo and file, never by author. `stdx` reads no authorship.
- **Decision 6**: round-1 calls = batches x lenses. `stdx plan --dry-run` prints the count and a token
  estimate before anything is sent. As an illustration, 5 repos x 60 files at 6 files per batch is 50
  batches; about 7 lenses apply to a source batch, so 350 calls of roughly 35k tokens each.

## Defaults you can accept

| Decision | Default | Change it when |
| --- | --- | --- |
| Languages | Every language with at least 30 in-scope files | A small language matters: list it under `languages`. |
| Whose vote counts | One vote per repo; files changed in the last 24 months | Never, for now: other weightings are on the backlog. The standard flags rules that pooling would change. |
| Thresholds | 70% follows, 80% consensus, over 50% majority, 10 files minimum, 3 files per voting repo, 20% answer coverage | You have 2 or 3 repos: read every majority as an open decision. |
| Sample areas | None | Some code must not be missed: add path globs under `[areas]` (auth, persistence, API). |
| Language packs | Core bank only | You want idiom-level rules: add rows with a `lang` value to `questions.csv`. |
| Avoid seeds | None | You have banned-API lists or linter "disallow" rules: put them in your own `avoid_seeds.csv` and name it in `paths.avoid_seeds`. `examples/demo/avoid_seeds.csv` shows the columns. |
| Call size | 30k tokens, 6 files, 12 questions | The pilot shows a better setting. |
| Round 2 | Half the sample | Budget is tight: set `round2_fraction = 0`. Discovered practices are then listed without counts. |

Three options from the original design are not implemented yet and are rejected by config validation:
`weighting = "per_file"`, `declared_vs_observed = "declared_wins"` and `rationale = "allow_inferred"`.

Evidence sufficiency also uses `thresholds.min_files_per_repo` (default 3) and
`thresholds.min_evidence_share` (default 0.2). A missing repo vote cannot count toward consensus.
