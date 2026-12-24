# Backlog

Each item is small enough for one merge request. `issues/issues.csv` holds the open items for GitLab's
issue import. Priority 1 proves the design, 2 widens language coverage, 3 improves evidence quality,
4 adds standard-management features.

Items 24 to 44 come from a review of version 0.1 that used stub models and synthetic repositories.
They use the same priority numbers: 1 also covers failures that give a wrong result with no error,
2 also covers reading repositories we do not trust. Items 24 to 30 had to come before the pilot in
item 1, because without them a pilot could pass while the run stated rules the code does not support.
They are now done, apart from the open parts of items 26 and 27. Several of these items hold two or
three related fixes. Split one into separate merge requests if it grows.

A **Status** line marks an item that is done or partly done; `CHANGELOG.md` says what changed.
`issues/issues.csv` holds only the items that are still open. Items 45 onward come from a second review,
which ran the tool on real C and Python code and answered a few of its prompts with a real model. The
defects that review found and fixed are in the changelog; these items are what it left open.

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

- **Status:** Done. For C, `src/stdx/lang_c.py` measures NAM-01 to NAM-04 and DOC-01 from the declarations
  `lang_cfamily.py` reads. For C++, `src/stdx/lang_cpp.py` measures function, type and macro names by
  regular expressions.
- **Priority:** 2
- **Why.** NAM-01 to NAM-04 are script-measured only for Python. For C and C++ they go to the model, which costs calls and accuracy.
- **Files.** src/stdx/measure.py, new src/stdx/lang_c.py, tests/test_measure.py
- **Do.** Write measure_c(text) returning the same shape as measure_python: function names, struct/typedef names and #define constants classified with util.name_case. Regex is acceptable; skip what cannot be classified. Register the ids in is_script_measured.
- **Done when.** Unit tests cover snake_case, camelCase and mixed files; the C end-to-end test shows NAM-01 answered with source 'script'.
- **Labels:** language, script-measure

## 4. Mask comments and strings for C-like languages in the avoid search

- **Status:** Done for C, C++, Go and Rust, with `stdx.lexing`. Java, JavaScript, TypeScript and C# have no lexer yet.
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

- **Status:** Done, with 24 questions, C-01 to C-24, answered by `src/stdx/pack_c.py`. Of the candidates, const
  correctness is not measured: whether a function writes through a pointer needs more than a reading of
  declarations. Integer overflow is covered only where a size is multiplied inside `malloc` (C-06).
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

- **Status:** Done as `stdx seed-compare --workdirs DIR...`, which compares completed runs.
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
- **Files.** src/stdx/avoid.py, examples/demo/avoid_seeds.csv
- **Do.** Add an optional 'engine' column to the seed file (regex, semgrep, ast-grep). If the engine's binary is on PATH use it, else mark the seed 'not searched: engine missing'.
- **Done when.** Tests pass with no engine installed; a seed using a missing engine is reported, not silently skipped.
- **Labels:** avoid

## 16. Handle git submodules, LFS pointers and remote URLs

- **Status:** Partly done: Git LFS pointer files are excluded. Open: submodule counts and the remote URL in the manifest.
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

- **Status:** Done. `stdx conform` runs two Python checks named by owner-approved rules, and a `measured` check that holds the stage 2 script answers of every language to the option an approved rule asks for. Both read only the files inventory would put in scope. `docs/offline-setup.md` gives a GitLab job that runs it on each merge request, and a test runs that job's command. It fails on any finding rather than above a count: a rule the code cannot meet yet takes an exception or is made advisory.
- **Priority:** 4
- **Why.** Once a standard is approved, new code should be checked against the script-measured rules.
- **Files.** new src/stdx/conform.py, .gitlab-ci.yml example in docs
- **Do.** Add 'stdx conform --standard tallies.json --repo PATH' that runs stage 2 on one repo and reports files that break script-measured consensus rules. Exit non-zero above a configurable count.
- **Done when.** Test runs it on the demo's gamma repo and gets the NAM-01 files.
- **Labels:** product, ci

## 21. Import graph for languages other than Python

- **Status:** Partly done: Go packages, resolved through `go.mod`; Rust module files; C and C++ modules, a source file with its headers, from `#include`. Open: Java, JavaScript and TypeScript.
- **Priority:** 4
- **Why.** Cycle detection and fan-in exist only for Python.
- **Files.** src/stdx/measure.py
- **Do.** Build edges from #include (C, C++), import (Go, Java, JS/TS) and use (Rust) lines where the target resolves to a file in the repo. Reuse lang_python._cycles.
- **Done when.** Test builds a two-file C include cycle and finds it.
- **Labels:** architecture, language

## 22. Decide what to do about areas outside the bank

- **Status:** Done. See `docs/scope-decisions.md`.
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

## 24. Treat empty, failed and cut-off model calls as failures

- **Status:** Done. Failed, empty and cut-off calls are not stored as answers, and a stage stops when more than `thresholds.stage_stop_unanswered_share` of the asked questions has no usable answer.
- **Priority:** 1
- **Why.** A call that fails or returns no text counts as done. With every answer empty the run exits 0, writes a standard from script answers alone, and 'stdx check' reports 0 problems. The reject rate counts lines, so it reads 0%, and an empty answer is cached and never asked again.
- **Files.** src/stdx/model.py, src/stdx/observe.py, src/stdx/cli.py, src/stdx/render.py, README.md, tests/test_other_paths.py, tests/test_pipeline.py
- **Do.** In HttpModel.complete read finish_reason; treat empty content and finish_reason 'length' as errors, and do not cache them. In run_observe count failed calls and the question and unit pairs still unanswered after the retry, and add both to the stage summary and to run_report.md. Stop the stage with its own exit code when either share is above a new threshold. In cluster, avoid and draft turn an HTTP error into SystemExit with the server's message.
- **Done when.** Tests with a stub endpoint show that all-empty answers stop observe-r1 with a non-zero exit and leave no raw file, that an HTTP 400 on every call does the same and prints the response body, and that run_report.md has an unanswered column.
- **Labels:** model, reliability

## 25. Strip thinking text before parsing and allow extra request parameters

- **Status:** Done.
- **Priority:** 1
- **Why.** A reasoning model can put its thinking in the answer text. Answer-shaped lines inside it were accepted as findings in observe, cluster, avoid and draft. The request holds only the model, messages, temperature and max_tokens, so an operator cannot send the server's switch for thinking.
- **Files.** src/stdx/parse.py, src/stdx/model.py, src/stdx/config.py, src/stdx/data/stdx.example.toml, docs/offline-setup.md, tests/test_parse.py, tests/test_other_paths.py
- **Do.** Add strip_reasoning(text) to parse.py. It removes blocks wrapped in think tags, and any text before a closing think tag that has no opening tag. Call it before every parser. Add a [model.extra_body] table that is merged into the request body. Describe both in docs/offline-setup.md, with the server settings an operator must check: context length, thinking mode and chat template.
- **Done when.** Tests show that an answer with a thinking block holding A, C and R lines parses the same as the answer without the block, and that a key under [model.extra_body] appears in the request.
- **Labels:** model, parser

## 26. Stop starred and NA answers from creating rules

- **Status:** Partly done: a 'not there' option never votes, and `min_evidence_share` applies to every question, promoted ones included. Open: make the two observe prompts agree on NA versus a starred option, and calibrate the 0.2 in the pilot.
- **Priority:** 1
- **Why.** An option that ends in a star (the 'not there' options) needs no line or anchor but votes as evidence, and NA answers are dropped before counting. A model that names the usual option for a construct the code does not have then supplies the only evidence, and all of it agrees. In a simulation, 5% of such answers produced rules such as 'We use async await' for code with no async in it, with no warning.
- **Files.** src/stdx/tally.py, src/stdx/render.py, src/stdx/config.py, src/stdx/schemas/tally_entry.schema.json, docs/file-contracts.md, src/stdx/prompts/observe_system.txt, src/stdx/prompts/observe_user.txt, tests/test_tally.py
- **Do.** Store for each question the number of files asked, answered NA and answered with a starred option. Add thresholds.min_evidence_share: below it the standing is 'insufficient'. Start at 0.2 and calibrate it in the pilot. Render a winner that is a starred option as 'not seen in the sample', never as a practice. Make the two observe prompts agree on when to answer NA and when to pick a starred option.
- **Done when.** Tests show that a question with evidence in 10% of the files asked is 'insufficient', and that a question whose every answer is a starred option states no practice. The prompt change is noted in CHANGELOG.md.
- **Labels:** tally, statistics, prompts

## 27. Show what consensus and stable are counted over

- **Status:** Partly done: each rule shows the repos and files it is counted over, repos are counted per language, `min_files_per_repo` exists and the stability wording is corrected. Open: name the repos that gave no evidence.
- **Priority:** 1
- **Why.** Consensus is a share of the repos that happened to give evidence. The demo calls NAM-05 a team-wide practice on '2 of 2 repos, 3 of 3 files' although it has three production repos, and a repo with one file has a full vote. 'Stable under resampling' redraws only the files with evidence, so it says nothing about model error or about a different sample.
- **Files.** src/stdx/tally.py, src/stdx/render.py, src/stdx/config.py, docs/design.md, tests/test_tally.py, tests/test_pipeline.py
- **Do.** Print on every rule the number of production repos in the run beside the repos with evidence, and the files asked beside the files with evidence (item 26 stores that count). Call a rule 'Team-wide practice' only when every production repo gave evidence; otherwise name the repos that gave none. Add thresholds.min_files_per_repo, the evidence a repo needs before its vote counts. Reword the stability flag to say that only files with evidence were redrawn.
- **Done when.** The demo rule NAM-05 shows 2 of 3 production repos and is not called team-wide, and a test shows that a repo with one file does not vote at the default setting.
- **Labels:** tally, statistics

## 28. Strengthen the anchor check

- **Status:** Done.
- **Priority:** 1
- **Why.** An answer is accepted when its anchor is any text found on the cited line, so one character is enough and a wrong option passes: 'full_words' was accepted for the line 'def ld_cfg(p):' with the anchor 'e'. The example lines in the prompt are accepted when a model copies them. A comment that claims something is accepted as proof of it.
- **Files.** src/stdx/parse.py, src/stdx/prompts/observe_user.txt, src/stdx/schemas/answer.schema.json, docs/file-contracts.md, tests/test_parse.py
- **Do.** In find_anchor require at least three characters, one of them a letter or digit, and refuse an anchor that is only a keyword of the language. Change the example in observe_user.txt to question ids that are not in the bank, so a copied example line is rejected as an unknown question. For Python, mark an answer whose anchor lies wholly inside a comment (lang_python.mask_python shows this) so the tally can count such answers apart.
- **Done when.** Tests show that 'A|U1|NAM-06|full_words|41|e' is rejected, that every example line in the prompt is rejected, and that an answer anchored on a comment carries the mark.
- **Labels:** parser, prompts

## 29. Key cached answers on the model and the question text

- **Status:** Done.
- **Priority:** 1
- **Why.** Call ids hash question ids and prompt templates but not the question wording, its options, the model name or the sampling settings. After a question is reworded or the model is changed, old answers are reused without a word. A half-written answer file is trusted for good, and the draft retry sends the same prompt and gets its own cached answer back.
- **Files.** src/stdx/plan.py, src/stdx/model.py, src/stdx/observe.py, src/stdx/draft.py, src/stdx/util.py, src/stdx/cli.py, README.md, tests/test_pipeline.py
- **Do.** Add each question's text and options, model.name, temperature and max_output_tokens to the hash in make_calls and in cached_complete. Write every working file to a temporary name and move it into place with os.replace. Give the draft retry its own cache key. Add 'stdx reask CALL_ID', which removes one cached answer, so that nobody edits obs/raw by hand.
- **Done when.** Tests show that rewording a question or changing model.name plans new calls, that an interrupted write leaves no partial file, and that reask followed by resume sends exactly one call.
- **Labels:** reproducibility, model

## 30. Add a context window setting and fit every call to it

- **Status:** Done, with two differences. `max_unit_tokens` is not held below a third of `code_tokens`, because that would refuse the pilot's own settings. The avoid lists are not trimmed to the budget; an avoid prompt that does not fit stops with advice.
- **Priority:** 1
- **Why.** Nothing checks a prompt against the model's window. On ordinary Python the largest default call was about 105,000 characters, which is 35k to 44k tokens with the answer. Clustering sends up to 150 notes whatever the settings, the per-repo outline is sent whole, and the avoid prompt grows with the seed list. A full answer is about 2,500 tokens by the tool's own estimate against a cap of 2,000.
- **Files.** src/stdx/config.py, src/stdx/plan.py, src/stdx/cluster.py, src/stdx/measure.py, src/stdx/avoid.py, src/stdx/data/stdx.example.toml, docs/pilot.md, docs/decisions.md, tests/test_pipeline.py
- **Do.** Add model.context_tokens and call.reasoning_tokens. In plan, measure each assembled prompt and stop with advice when the prompt plus max_output_tokens plus reasoning_tokens is over the window; print the largest call in A_review.md. Refuse max_unit_tokens above a third of code_tokens. Size cluster batches, the outline and the avoid lists from the same budget. Raise the default max_output_tokens to cover max_units times the questions asked, plus notes. Replace the 15k, 30k and 60k pilot sizes with sizes for 8k, 16k and 32k windows.
- **Done when.** Tests show that a config that cannot fit an 8k window is refused before any call, and that with context_tokens = 8000 no observe, cluster or avoid prompt in the demo is over budget.
- **Labels:** model, config, pilot

## 31. Run git safely in repositories we do not trust

- **Status:** Done. The operator's global and system git config are still read, so that a `safe.directory` entry works.
- **Priority:** 2
- **Why.** inventory runs git ls-files, status and log inside each repo. A repo that arrives as a directory or an archive can carry a .git/config that makes those commands run a program: a file system monitor, a hook, a filter driver or a signature program. All four ran in the review.
- **Files.** src/stdx/inventory.py, docs/offline-setup.md, tests/test_pipeline.py
- **Do.** Give every git call '-c core.fsmonitor=false -c core.hooksPath=/dev/null -c log.showSignature=false --no-optional-locks', the environment GIT_CONFIG_NOSYSTEM=1 and GIT_CONFIG_GLOBAL=/dev/null, and a timeout. Find a dirty tree without running a clean or smudge filter, for example by hashing files and comparing with 'git ls-tree -r HEAD'. When git fails, raise SystemExit with git's own message, such as its 'dubious ownership' hint. Say in docs/offline-setup.md that repos should be fresh clones made by the operator.
- **Done when.** A test repo whose .git/config sets core.fsmonitor, a hooks path, a clean filter, and gpg.program with log.showSignature runs none of them during inventory.
- **Labels:** security, git

## 32. Read only regular files inside the repo and mask secrets in snippets

- **Status:** Done for file reads and for stored snippets. The masking gaps that remain are item 45.
- **Priority:** 2
- **Why.** The rule that symlinks are not followed covers one loop. A requirements file linked to a credentials file outside the repo was read and its line printed in the standard, a linked directory was followed, and a link to /dev/zero used up memory. Credentials in code are copied as examples into the standard, the tallies and the audit sample.
- **Files.** src/stdx/util.py, src/stdx/inventory.py, src/stdx/measure.py, src/stdx/prompts.py, src/stdx/tally.py, src/stdx/render.py, src/stdx/cli.py, tests/test_measure.py, tests/test_pipeline.py
- **Do.** Add safe_read(root, relative) that refuses a path with a symlink in any part, anything that is not a regular file, and files over MAX_BYTES. Use it for every read of repo content. Add mask_secrets(line) that blanks the value in assignments to names such as token, secret, password and key, and the credentials in URLs. Apply it to every snippet written under out/.
- **Done when.** Tests show that a symlinked requirements file and a symlinked directory are skipped and counted in the inventory, and that the line API_TOKEN = "abc123" appears in the standard with its value masked.
- **Labels:** security

## 33. Keep model traffic on the configured endpoint

- **Status:** Done.
- **Priority:** 2
- **Why.** The HTTP client takes proxy settings from the environment and follows redirects. With http_proxy set and no_proxy unset, the call to the default localhost endpoint went to the proxy with the source code and the API key. A 302 answer sent the key to another host, and that host's reply was stored as a model answer.
- **Files.** src/stdx/model.py, src/stdx/config.py, src/stdx/data/stdx.example.toml, docs/offline-setup.md, tests/test_other_paths.py
- **Do.** Build the opener with ProxyHandler({}) and a handler that refuses redirects. Add model.use_env_proxy, false by default, for sites that must use a proxy. Warn when the endpoint is plain http and not a loopback address.
- **Done when.** Tests show that with http_proxy set the request still goes straight to the endpoint, and that a 302 raises an error and stores no answer.
- **Labels:** security, model

## 34. Escape repository text in Markdown and CSV outputs

- **Priority:** 2
- **Why.** File names, code lines and model text are written into the outputs as they are. A directory name with a newline in it forged a rule block in the standard, a name with pipes broke a table, and cells that start with an equals sign reached deviations.csv and audit_sample.csv.
- **Files.** src/stdx/util.py, src/stdx/render.py, src/stdx/avoid.py, src/stdx/tally.py, src/stdx/cli.py, src/stdx/inventory.py, tests/test_pipeline.py
- **Do.** Add md_text(value) that escapes Markdown and HTML and removes control characters. Use it, or md_cell, for every value that comes from a repo or from the model. Mark a file excluded when its path holds a control character. Put a single quote in front of CSV cells that start with =, +, - or @.
- **Done when.** A test repo with a newline, a pipe and an HTML tag in its file names renders a standard with no extra heading and no broken table, and no CSV cell starts with a formula character.
- **Labels:** security, render

## 35. Bound avoid-list regexes and survive files that cannot be parsed

- **Status:** Partly done: `pattern_problem` refuses long patterns, nested repetition and repeated wildcards. Open: a time budget for each pattern, and carrying on past a file that cannot be parsed.
- **Priority:** 2
- **Why.** Avoid patterns run on every file with no time limit. A pattern with a nested quantifier passed its self-test and then hung on an ordinary line of the demo. One file can also stop a stage with a traceback: a deeply nested expression, a path that starts with @, a file name that is not UTF-8, a broken pyproject.toml or a dangling link.
- **Files.** src/stdx/parse.py, src/stdx/avoid.py, src/stdx/lang_python.py, src/stdx/inventory.py, src/stdx/measure.py, tests/test_parse.py, tests/test_measure.py
- **Do.** In pattern_problem refuse nested quantifiers such as (a+)+. Run each pattern's search in a child process with a time budget, and report a pattern that runs out as 'not searched: timed out'. Catch RecursionError, MemoryError, ValueError and decode errors per file, mark the file 'unparsed' and carry on. Read git output with -z.
- **Done when.** Tests show that a nested-quantifier pattern is refused or timed out and never hangs, and that each file above gives an 'unparsed' entry and exit 0.
- **Labels:** security, avoid, reliability

## 36. Fix Checkpoint B rendering and stop publishing example seeds

- **Status:** Done. Decisions are checked and a decided rule is restated; a run reads a seed list only when `paths.avoid_seeds` names one, and the example list is the demo's; `checkpoints/decisions.template.toml` holds every Checkpoint B decision, commented out, with the values it takes.
- **Priority:** 3
- **Why.** A split settled in decisions.toml renders with a count of 0 repos and 0 files and no deviations. Overriding a majority keeps the old winner's counts and lists the repo that follows the new winner as deviating. The file is not checked, so a winner that is not an option becomes a rule. The packaged example seeds appear in the standard as 'Prohibited (declared)'.
- **Files.** src/stdx/tally.py, src/stdx/render.py, src/stdx/avoid.py, src/stdx/cli.py, examples/demo/stdx.toml, docs/file-contracts.md, tests/test_tally.py, tests/test_pipeline.py
- **Do.** Recompute the repo counts, the deviations and the example for the decided winner. Check decisions.toml when it is loaded: known rule ids, winners that are options of their question, known keys; on error name the file and the key. Write a decisions.toml template with the valid options beside B_review.md. Use the packaged seeds only when the config asks for them, as the demo config should.
- **Done when.** Tests show that a settled split lists the repos that follow and deviate from the chosen option, that an unknown winner is refused, and that a run with no seed file has no 'Example seed' row.
- **Labels:** tally, render, avoid

## 37. Give notes stable ids and keep single declared rules

- **Priority:** 3
- **Why.** Note ids are positions and are renumbered on every rebuild. After round 2 a cluster can point at other notes: 'do not use eval' was cited to a file that does not say it. The cluster prompt sends single notes to MISC and MISC is dropped, so a rule stated once in a team document is lost. Declared notes are clustered as kind 'avoid', which turned 'function names use snake_case' into a prohibition. The mock hides all three.
- **Files.** src/stdx/observe.py, src/stdx/cluster.py, src/stdx/avoid.py, src/stdx/mock.py, src/stdx/prompts/cluster_user.txt, src/stdx/schemas/note.schema.json, docs/file-contracts.md, tests/test_pipeline.py
- **Do.** Make note_id a hash of the unit, kind, line and text. Keep avoid and declared notes that end in MISC as single items. Cluster declared notes apart from avoid notes, and render a declared rule that is not a prohibition as declared, not prohibited. Let the mock emit notes in round 2 and follow the MISC instruction, and say so in its docstring.
- **Done when.** A test with notes in both rounds shows that every avoid item cites the note it came from, and that a rule stated once in CONTRIBUTING.md still reaches the standard.
- **Labels:** clustering, avoid

## 38. Make --dry-run, --limit and lenses do what they say

- **Status:** Partly done: a dry run sends nothing in any stage. Open: stop after a round left partial by `--limit`, filter tally, draft and render by the configured lenses, and apply the reject-rate stop to single stages.
- **Priority:** 3
- **Why.** 'run-all --dry-run --from-stage observe-r1' sends avoid and draft calls and writes a standard. 'resume --limit N' carries on to later stages with a partial round. A lens dropped from the config still has its rules tallied and drafted, and its deviations listed. Single-stage commands skip the reject-rate stop, and docs/pilot.md runs observe-r1 that way.
- **Files.** src/stdx/cli.py, src/stdx/tally.py, src/stdx/draft.py, src/stdx/render.py, docs/pilot.md, README.md, tests/test_pipeline.py
- **Do.** Make every model stage honour --dry-run. Stop run-all and resume after a stage that still has pending calls. Filter tally, draft and render by the configured lenses. Apply the reject-rate stop to single-stage commands.
- **Done when.** Tests show that a dry run writes no raw file in any stage, that a limited resume stops at the unfinished round, and that a dropped lens leaves no rule and no deviation in the standard.
- **Labels:** cli

## 39. Validate the config, make check thorough and show progress

- **Status:** Partly done: the config is validated when it is loaded. Open: a thorough `stdx check` and progress lines during observe.
- **Priority:** 3
- **Why.** Unknown keys and wrong types are merged without a word, so a typo such as code_token changes nothing. Values such as retries = -1, a questions path that does not exist, or a majority threshold above the consensus threshold gut a run that still exits 0. 'stdx check' crashes when a required field is missing and does not see duplicate ids, dangling parents or deleted answer files. A long stage prints nothing until it ends.
- **Files.** src/stdx/config.py, src/stdx/schema.py, src/stdx/cli.py, src/stdx/observe.py, tests/test_other_paths.py, tests/test_pipeline.py
- **Do.** In validate_config refuse keys that are not in DEFAULTS, check types and ranges, and check relations: majority below consensus, max_unit_tokens below code_tokens, files named under [paths] exist. In check report a missing field as a problem, and test for unique ids, known parents, a raw file for each finished call and answers that match their unit. In observe log one line for every 10 finished calls with the count, the errors and the time taken.
- **Done when.** Tests show that each config above is refused with a message that names the key, that check reports each corruption above and exits 4, and that observe prints progress.
- **Labels:** config, cli, reliability

## 40. Be exact about pinned commits, shallow clones and Python versions

- **Priority:** 3
- **Why.** File content always comes from the working tree. A pin only has to match the start of HEAD, a dirty tree gives a warning, and the standard says 'at pinned commits' even for plain directories. A shallow clone has no history, so the recency filter keeps every file and says nothing. Script answers differ between Python versions, because an older parser cannot read newer syntax.
- **Files.** src/stdx/inventory.py, src/stdx/render.py, src/stdx/measure.py, docs/offline-setup.md, tests/test_pipeline.py
- **Do.** Require a full commit hash for a pin. Refuse a dirty tree unless a flag allows it. Print in the standard how many repos were pinned, unpinned, dirty or plain directories. Find a shallow clone with 'git rev-parse --is-shallow-repository' and stop unless recency_months is 0. List in run_report.md the files this Python version could not parse, and say in docs/offline-setup.md that two runs compare only on the same Python version.
- **Done when.** Tests show that a dirty tree and a shallow clone are refused with advice, and that the demo standard does not say 'at pinned commits'.
- **Labels:** git, reproducibility

## 41. Stop wrong script answers and silent gaps outside Python

- **Priority:** 2
- **Why.** Outside Python, scripts measure only file-name case and test location, and both can be wrong. Rust tests inside source files are never seen, a Go consensus on snake_case rested on the test-file suffix that Go requires, and .h files always count as C. A large file is cut into windows that can start inside a function, and at most two are read: a 3,010-line C file was read to line 1495. Files with an unknown extension are counted and never listed. Items 3, 4 and 5 add coverage; this item removes wrong answers.
- **Files.** src/stdx/inventory.py, src/stdx/measure.py, src/stdx/plan.py, src/stdx/util.py, src/stdx/render.py, docs/design.md, tests/test_measure.py, tests/test_pipeline.py
- **Do.** List unrecognised extensions with their counts in A_review.md. Give no script answer for file names a language requires, or for test location in a language whose tests can live in the source file. Decide the language of a .h file from the other files in its directory. Cut C-like files at a closing brace in the first column. Print in the standard what share of each long file was read. Correct docs/design.md, which says large files are cut at top-level definitions.
- **Done when.** Tests show that a Rust file with a #[cfg(test)] module gets no 'separate_tree' answer, that a header beside .cpp files is cpp, and that Checkpoint A lists unrecognised extensions.
- **Labels:** language, script-measure

## 42. Write the agreed rules to a machine-readable file

- **Priority:** 4
- **Why.** out/ holds a Markdown document and deviations.csv. The final rules, after the Checkpoint B decisions, exist only as rendered text, so a linter mapping, a CI check or a coding agent has nothing stable to read. Ids of promoted questions and avoid items are positions and can change between runs. Items 8 and 20 need this file.
- **Files.** src/stdx/render.py, src/stdx/cluster.py, src/stdx/avoid.py, new src/stdx/schemas/standard.schema.json, docs/file-contracts.md, tests/test_pipeline.py
- **Do.** Write out/standard.json with one entry per rule: id, language, option, standing, counts, deviating repos, example location and the Checkpoint B decision; and one entry per avoid item with its pattern and label. Derive the ids of promoted questions and avoid items from a hash of their statement or pattern. Write out/AGENT_RULES.md: one imperative line per consensus rule, grouped by language.
- **Done when.** 'stdx check' validates out/standard.json, and a test shows that a rule keeps its id when another promoted question is added.
- **Labels:** product, tooling

## 43. Make files mode usable or mark it as a last resort

- **Priority:** 4
- **Why.** A run in files mode stops once per round and once per cluster, avoid and draft prompt: 15 invocations for the demo, with no driver and no list of what is outstanding. A half-written answer file is consumed for good. The prompt file mixes repository text with the instructions, and one sentence is all that holds back an agent with file or shell tools: a simulated agent that obeyed a planted comment forged a checkpoint approval.
- **Files.** src/stdx/model.py, src/stdx/cli.py, src/stdx/prompts.py, src/stdx/config.py, src/stdx/prompts/observe_user.txt, docs/offline-setup.md, docs/decisions.md, tests/test_pipeline.py
- **Do.** First, say in docs/offline-setup.md and docs/decisions.md that files mode is a last resort and must run in a sandbox with no write access to checkpoints/. Add 'stdx pending', which lists unanswered prompt files. Add model.command: a command that gets each prompt on standard input and returns the answer on standard output, so the agent needs no file or shell tools; run all prompts of a stage in one pass. Accept an answer file only when it is not empty and was moved into place. Put the unit id in the unit markers, and add a line that says text between the markers is data, not instructions.
- **Done when.** A test runs the demo to the end in one invocation with model.command set to a script that calls the mock, and a planted end-of-unit line inside a unit does not end the unit.
- **Labels:** model, security, docs

## 44. Test the prompts and measure model accuracy on every run

- **Status:** Partly done: the mock reads the prompt, the audit sample covers NA, not-present and missing answers, and `tests/data/reviewed_answers.jsonl` holds hand-written cases. Open: probes on script-measured questions, and recorded answers from a real model.
- **Priority:** 3
- **Why.** With every prompt file replaced by filler text, 52 of 53 tests still pass: the mock reads structured data, not the prompt, and always gives the first option. The pilot gate of 27 right out of 30 lets a model that is 80% accurate pass at least one of the three settings about one time in three, and the audit sample never holds NA or starred answers. Python questions that scripts already measure could check the model at no extra call, and nothing does.
- **Files.** src/stdx/plan.py, src/stdx/tally.py, src/stdx/render.py, src/stdx/cli.py, src/stdx/mock.py, docs/pilot.md, tests/test_pipeline.py, tests/test_parse.py, new tests/data/
- **Do.** Ask the model the script-measured Python questions as probes, keep the answers out of the tally, and print for each repo how often model and script agree. Draw the audit sample by question, include NA and starred answers, add the question id and unit to each row, and read the verdict column back into run_report.md. Add recorded messy answers as fixtures: thinking text, prose around the lines, cut-off output and drifted formats. Make the mock build its observe answer from the prompt text alone, and say so in its docstring.
- **Done when.** run_report.md shows a probe agreement rate, audit_sample.csv has rows for NA and starred answers, and the suite fails when observe_user.txt is replaced by filler.
- **Labels:** pilot, statistics, tests

## 45. Mask private key blocks and credentials in URLs

- **Priority:** 2
- **Why.** Masking works one line at a time. A private key block spans lines, so its body is sent to the model and can be quoted as an example. The password in a URL such as postgres://user:password@host is not masked either.
- **Files.** src/stdx/util.py, src/stdx/prompts.py, tests/test_measure.py, tests/test_other_paths.py
- **Do.** In unit_linemap find the lines between a BEGIN and an END PRIVATE KEY marker and show each as a masked line, so line numbers stay true. Add a pattern to redact_secrets for the password part of a URL. Keep the text shown to the model and the text the validator checks the same.
- **Done when.** Tests show that no line of a key block reaches a prompt, that the URL password is masked in prompts and snippets, and that an anchor copied from a masked line is still accepted.
- **Labels:** security

## 46. Make conform skip the paths the standard was not built from

- **Status:** Done. `stdx conform` reads only the code files inventory would put in scope: not those `exclude_globs` names, and not generated, minified, binary or large files.
- **Priority:** 3
- **Why.** 'stdx conform' checks every .py file under the target repo. A repo with a virtual environment or vendored code gets thousands of findings from code the team did not write, and exclude_globs is ignored.
- **Files.** src/stdx/policy.py, src/stdx/cli.py, tests/test_pipeline.py
- **Do.** Pass the configured exclude_globs to conform and skip matching paths, and skip files whose first lines mark them as generated, as inventory does.
- **Done when.** A test repo with a .venv directory holding a camelCase function reports no finding for it.
- **Labels:** product, ci

## 47. Write coding-agent rules an agent can follow

- **Priority:** 4
- **Why.** The generated AGENTS.md states each accepted rule as 'Observed: <question> - <option>', with escaped underscores, no example, no exceptions, no avoid list and no formatting or tooling facts. An owner has to edit dozens of JSON records by hand before anything is accepted. Item 42 asks for the machine-readable file; this item is about text an agent can act on.
- **Files.** src/stdx/policy.py, src/stdx/cli.py, src/stdx/render.py, docs/file-contracts.md, tests/test_pipeline.py
- **Do.** Start each candidate's statement from the drafted rule text, as an instruction. For each accepted rule write one real example with its repo, path and line, and its exceptions. Add the confirmed avoid items with their patterns, the measured indent and line length, and the tools found. Group by language. Add 'stdx policy accept RULE --owner NAME --why TEXT --strength must' and 'policy reject', so that nobody edits the JSON by hand. Do this after the pilot, when the rule text is known to be worth passing on.
- **Done when.** The demo's generated AGENTS.md holds an imperative sentence and an example for each accepted rule and a list of avoided constructs, and a test accepts a rule through the command.
- **Labels:** product, tooling

## 48. Add the GitLab files the documents describe, or correct the documents

- **Status:** Done. `.gitlab-ci.yml` runs the three checks, `.gitlab/` holds an issue and a merge request template, and GitHub shows the same merge request template for a pull request. A test checks that each CI runs the checks `AGENTS.md` names and that every file the documents name exists.
- **Priority:** 3
- **Why.** docs/offline-setup.md describes a .gitlab-ci.yml and issue and merge request templates under .gitlab/, and CONTRIBUTING.md asks for 'the template'. None of these files is in the repository. A GitHub Actions workflow now runs the three checks.
- **Files.** docs/offline-setup.md, CONTRIBUTING.md, new .gitlab-ci.yml and .gitlab/ if GitLab is the target
- **Do.** Decide where the project lives. For GitLab, add a .gitlab-ci.yml that runs the three checks from AGENTS.md and the two templates. Otherwise remove the GitLab steps from the documents.
- **Done when.** Every file the documents name exists, or the documents no longer name it.
- **Labels:** docs, ci
