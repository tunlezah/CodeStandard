# Backlog

Each item is small enough for one merge request. `issues/issues.csv` holds the same items for GitLab's
issue import. Priority 1 proves the design, 2 widens language coverage, 3 improves evidence quality,
4 adds standard-management features.

## 1. Run the pilot against the real model and record the results

- **Priority:** 1
- **Why.** The prompts have only been run against the mock model. Nothing else on this list matters until they work on the target model.
- **Files.** docs/pilot.md
- **Do.** Follow docs/pilot.md at 15k, 30k and 60k tokens of code per call. Hand-check 30 answers per setting.
- **Done when.** A file docs/pilot-results.md records, per setting, the reject rate, rejects by reason and how many of 30 answers were right, and names the chosen call size.
- **Labels:** pilot, human

## 2. Tune the observe prompt from pilot rejects

- **Priority:** 1
- **Why.** Reject reasons from the pilot show how the model misreads the prompt.
- **Files.** src/stdx/prompts/observe_user.txt, src/stdx/prompts/observe_system.txt, tests/test_parse.py
- **Do.** Change one thing at a time. Rerun the same pilot calls in a fresh --workdir and compare reject rates.
- **Done when.** Reject rate under 5% on the pilot repo, with the change and its effect noted in CHANGELOG.md.
- **Labels:** pilot, prompts

## 3. Add a C and C++ measurer for naming questions

- **Priority:** 2
- **Why.** NAM-01 to NAM-04 are script-measured only for Python. For C and C++ they go to the model, which costs calls and accuracy.
- **Files.** src/stdx/measure.py, new src/stdx/lang_c.py, tests/test_measure.py
- **Do.** Write measure_c(text) returning the same shape as measure_python: function names, struct/typedef names and #define constants classified with util.name_case. Regex is acceptable; skip what cannot be classified. Register the ids in is_script_measured.
- **Done when.** Unit tests cover snake_case, camelCase and mixed files; the C end-to-end test shows NAM-01 answered with source 'script'.
- **Labels:** language, script-measure

## 4. Mask comments and strings for C-like languages in the avoid search

- **Priority:** 2
- **Why.** Outside Python only whole-line comments are skipped, so a pattern can match inside a string or a trailing comment.
- **Files.** src/stdx/avoid.py, new helper beside lang_python.mask_python, tests
- **Do.** Write mask_c_like(text) that blanks // and /* */ comments and double-quoted strings while keeping line count and column positions. Use it in avoid.search for c, cpp, java, javascript, typescript, go, rust, csharp.
- **Done when.** Tests show strcpy( inside a comment or a string is not a hit and real code still is.
- **Labels:** avoid, language

## 5. Use ctags for the outline when it is installed

- **Priority:** 2
- **Why.** The outline for non-Python languages comes from one regex and misses many symbols.
- **Files.** src/stdx/measure.py
- **Do.** If 'ctags' is on PATH, run it once per repo with JSON output and build the symbol list from it. Fall back to the regex when it is absent. No new required dependency.
- **Done when.** With ctags present the outline of the C test repo lists its functions; with ctags absent the tests still pass.
- **Labels:** language, architecture

## 6. Write a Python language pack of 10 to 15 questions

- **Priority:** 2
- **Why.** The core bank is language-neutral and misses idiom-level habits.
- **Files.** src/stdx/data/questions.csv, docs/file-contracts.md
- **Do.** Add rows with ids PY-01 onward, lang=python, an existing lens, two to four options, no 'mixed' option. Each must be answerable from one file. Candidates: dataclass vs plain class, pathlib vs os.path, context managers, f-strings, type hints style, __all__, logging setup, exception chaining.
- **Done when.** The bank loads, 'stdx plan --dry-run' on the demo shows the new ids in calls, and tests pass.
- **Labels:** question-bank, language

## 7. Write a C language pack of 10 to 15 questions

- **Priority:** 2
- **Why.** Same as the Python pack. For a security team the C pack should lean on memory safety habits.
- **Files.** src/stdx/data/questions.csv
- **Do.** Add rows with ids C-01 onward, lang=c. Candidates: header guard style, error return convention, goto for cleanup, const correctness, size_t use, bounded string functions, integer overflow checks, static for internal linkage.
- **Done when.** The bank loads and the C end-to-end test asks the new questions.
- **Labels:** question-bank, language, security

## 8. Map linter and formatter rules to questions

- **Priority:** 3
- **Why.** The standard lists tools per repo but cannot yet say which rule a tool enforces.
- **Files.** src/stdx/inventory.py, src/stdx/render.py, new src/stdx/data/tool_rules.csv
- **Do.** Add a small table mapping tool settings to question options (for example ruff N802 -> NAM-01 snake_case). Read ruff, flake8 and clang-format configs. Show 'Enforced by' on matching rules and store them as declared answers.
- **Done when.** A rule in the demo standard shows 'Enforced by: ruff'. A repo whose config contradicts its code appears under 'Declared but not followed'.
- **Labels:** tooling

## 9. Tell apart tools that are configured, run in CI, and blocking

- **Priority:** 3
- **Why.** A config file does not prove a check runs or blocks a merge. Today there are two levels: configured and in_ci.
- **Files.** src/stdx/inventory.py
- **Do.** Parse .gitlab-ci.yml as text: find the job that names the tool, and whether it has allow_failure or a rules/only filter. Add levels 'in_ci_blocking' and 'in_ci_advisory'. Update the schema enum.
- **Done when.** Tests cover a blocking job, an allow_failure job and a tool that is configured but never run.
- **Labels:** tooling, ci

## 10. Report stability across sampling seeds

- **Priority:** 3
- **Why.** Bootstrap stability resamples the files already drawn. It does not show what a different sample would have found.
- **Files.** src/stdx/cli.py, src/stdx/tally.py
- **Do.** Add 'stdx seed-compare --seeds 1,2,3' that plans each seed, reports how many sampled files differ, and after runs in separate workdirs compares standings per question.
- **Done when.** The command prints, per question, whether standing and winner agree across the given workdirs.
- **Labels:** statistics

## 11. Add per-file and per-token weighting views

- **Priority:** 3
- **Why.** One vote per repo can overstate a small repo. The standard only flags rules that pooling would change.
- **Files.** src/stdx/tally.py, src/stdx/render.py, src/stdx/config.py
- **Do.** Compute standing under per_file and per_token weighting as well. Add a table to Appendix A listing every rule whose winner or standing differs between views. Then allow weighting = per_file in config.
- **Done when.** Tests show a case where the views disagree and the table lists it.
- **Labels:** statistics

## 12. Add confidence intervals to file shares

- **Priority:** 3
- **Why.** Shares from a 60-file sample are estimates but are printed as plain percentages.
- **Files.** src/stdx/tally.py, src/stdx/render.py
- **Do.** Compute a Wilson 95% interval for each repo's share on model-read questions and store it in tallies.json. Show it in the Standing line when the interval crosses the follow threshold.
- **Done when.** Unit test checks the interval against known values; script-measured questions show no interval.
- **Labels:** statistics

## 13. Merge promoted questions that describe the same habit

- **Priority:** 3
- **Why.** Two lenses can note the same practice, giving near-duplicate promoted questions.
- **Files.** src/stdx/cluster.py
- **Do.** After per-lens clustering, run one more clustering pass over all promoted statements and merge groups the model puts together, keeping the lens with the most notes.
- **Done when.** A test with the same statement in two lenses promotes one question.
- **Labels:** clustering

## 14. Implement declared_vs_observed = declared_wins

- **Priority:** 3
- **Why.** Some teams treat their linter config or contributor doc as authoritative.
- **Files.** src/stdx/tally.py, src/stdx/config.py
- **Do.** When set, a repo with a declared answer votes for the declared option, and the code's actual practice is listed as a deviation.
- **Done when.** Test with the demo's gamma repo shows NAM-01 voting snake_case and gamma's code listed as deviating.
- **Labels:** tally

## 15. Use semgrep or ast-grep for avoid patterns when available

- **Priority:** 3
- **Why.** Line regexes miss constructs that span lines.
- **Files.** src/stdx/avoid.py, src/stdx/data/avoid_seeds.csv
- **Do.** Add an optional 'engine' column to the seed file (regex, semgrep, ast-grep). If the engine's binary is on PATH use it, else mark the seed 'not searched: engine missing'.
- **Done when.** Tests pass with no engine installed; a seed using a missing engine is reported, not silently skipped.
- **Labels:** avoid

## 16. Handle git submodules, LFS pointers and remote URLs

- **Priority:** 3
- **Why.** Submodule links are skipped silently, LFS pointer files are read as text, and the manifest records only the local path.
- **Files.** src/stdx/inventory.py, src/stdx/render.py
- **Do.** Count skipped submodules in the inventory and run report. Detect LFS pointer files by their first line and mark them excluded:lfs. Record 'git remote get-url origin' in the manifest when present.
- **Done when.** Tests build a temp repo with an LFS-style pointer file and check its status.
- **Labels:** git, reproducibility

## 17. Compare two runs

- **Priority:** 4
- **Why.** A standard is only useful if changes between runs are visible.
- **Files.** src/stdx/cli.py, new src/stdx/diff.py
- **Do.** Add 'stdx diff <old workdir> <new workdir>' that lists rules added, removed, and changed in winner or standing, and avoid items added or removed. Compare manifests first and warn if thresholds or the question bank differ.
- **Done when.** Test runs the demo twice with one changed threshold and checks the diff output.
- **Labels:** product

## 18. Accepted exceptions and waivers

- **Priority:** 4
- **Why.** Known, agreed deviations should not reappear as findings in every run.
- **Files.** src/stdx/tally.py, docs/file-contracts.md
- **Do.** Read checkpoints/waivers.toml listing rule + repo or rule + path glob with a reason and review date. Mark matching deviations 'waived' in deviations.csv and leave them out of section 3.1.
- **Done when.** Test shows a waived repo deviation moved out of the table and counted in the run report.
- **Labels:** product, governance

## 19. Rule owners and review dates

- **Priority:** 4
- **Why.** The standard has no owner or review cadence per rule.
- **Files.** src/stdx/tally.py, src/stdx/render.py
- **Do.** Allow owner and review_by keys under [rules."lang:QID"] in decisions.toml and print them in the rule block. Add a top-level owner and version for the whole document.
- **Done when.** Rendered demo shows the owner on a rule that has one.
- **Labels:** product, governance

## 20. CI job that checks a repo against the agreed standard

- **Priority:** 4
- **Why.** Once a standard is approved, new code should be checked against the script-measured rules.
- **Files.** new src/stdx/conform.py, .gitlab-ci.yml example in docs
- **Do.** Add 'stdx conform --standard tallies.json --repo PATH' that runs stage 2 on one repo and reports files that break script-measured consensus rules. Exit non-zero above a configurable count.
- **Done when.** Test runs it on the demo's gamma repo and gets the NAM-01 files.
- **Labels:** product, ci

## 21. Import graph for languages other than Python

- **Priority:** 4
- **Why.** Cycle detection and fan-in exist only for Python.
- **Files.** src/stdx/measure.py
- **Do.** Build edges from #include (C, C++), import (Go, Java, JS/TS) and use (Rust) lines where the target resolves to a file in the repo. Reuse lang_python._cycles.
- **Done when.** Test builds a two-file C include cycle and finds it.
- **Labels:** architecture, language

## 22. Decide what to do about areas outside the bank

- **Priority:** 4
- **Why.** Process, test strategy, operations and security process are listed as not covered. The team should decide whether they get their own documents.
- **Files.** docs/review-response.md, src/stdx/render.py (NOT_COVERED)
- **Do.** For each area in Appendix E record a decision: separate document, future question pack, or permanently out of scope.
- **Done when.** docs/scope-decisions.md exists and Appendix E text matches it.
- **Labels:** scope, human

## 23. Allow model-inferred rationale, clearly labelled

- **Priority:** 4
- **Why.** 'Why' is 'Not recorded' unless a person fills it in at Checkpoint B.
- **Files.** src/stdx/draft.py, src/stdx/prompts/, src/stdx/config.py
- **Do.** With rationale = allow_inferred, add an optional fifth field to R lines. Render it as 'Why (inferred by the model, unverified)'. Keep recorded_only as the default.
- **Done when.** Tests cover both settings; the label is always present on inferred text.
- **Labels:** prompts
