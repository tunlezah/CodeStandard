# Pilot: calibrate before the full run

The prompts have not been run against your models. The pilot finds out whether they work and which
batch size to use. Budget: about 40 model calls and an hour of hand-checking.

## Steps

The repository also carries reviewed parser-answer fixtures. Run
`python3 bin/stdx evaluate --fixtures tests/data/reviewed_answers.jsonl` to check the evaluation path offline.
These fixtures test scoring behavior; they are not observations from a real model or representative
private repositories.

1. Copy the example config. List **one** production repo. Set:

   ```toml
   lenses = ["NAM", "ERR"]
   [sample]
   files_per_repo_per_language = 20
   round2_fraction = 0
   [call]
   code_tokens = 15000      # the smallest size for your window, from the table below
   [model]
   context_tokens = 65536   # the window your server was started with
   ```

   With `model.context_tokens` set, `plan` builds every prompt and stops with advice if one cannot fit the
   window together with `max_output_tokens` and `reasoning_tokens`. Checkpoint A prints the largest call.
   Sizes to try, in tokens of code per call:

   | Window | Smallest | Middle | Largest |
   | --- | --- | --- | --- |
   | 8k | 1500 | 2500 | 3500 |
   | 16k | 4000 | 7000 | 10000 |
   | 32k | 8000 | 15000 | 22000 |
   | 64k or more | 15000 | 30000 | 45000 |

   Lower `max_unit_tokens` to about a third of `code_tokens` at the small sizes, or one large file fills a call.

2. Run the script stages and look at the plan. `--workdir` keeps each setting's results apart:

   ```sh
   W="--config pilot.toml --workdir pilot-15k"
   python3 bin/stdx $W inventory
   python3 bin/stdx $W measure
   python3 bin/stdx $W plan
   less pilot-15k/checkpoints/A_review.md
   ```

3. Send round 1 and read the reject rate it prints:

   ```sh
   python3 bin/stdx $W observe-r1
   ```

4. Write 30 responses out for checking (the seeded sample can contain accepted answers, `NA`,
   "not present", and question/unit pairs still unanswered after retry):

   ```sh
   python3 bin/stdx $W audit-sample -n 30
   ```

   Open `pilot-15k/out/audit_sample.csv`. Use `qid` and `unit_id` to identify each case. Read the code
   shown for answered rows, then fill `correct (y/n)` for every row. Treat an `NA` as correct only when
   the evidence genuinely does not support any option; treat "not present" as correct only when the
   construct is absent from the cited unit. A missing response is not correct. Rerun `render` after
   saving verdicts; `out/run_report.md` reports audited accuracy by question and language.

5. Repeat steps 2 to 4 with `code_tokens` at the middle and largest size for your window, each in its own
   `--workdir`.

6. Keep the largest setting where the reject rate stays under 5% and at least 27 of the 30 answers are right.

## Reading the results

- `obs/rejects.jsonl` gives every refused line with its reason. The report lists reject reasons and
  unanswered pairs; the audit table reports accuracy only for human-reviewed responses.
- Mostly `anchor not on line`: the model is inventing evidence. Lower `max_units` and `max_questions`.
- Mostly `anchor too short` or `anchor is only a keyword`: the model cites a line without copying a name
  from it. Answers anchored on one letter or on `def` were accepted before and proved nothing.
- Mostly `not a finding line`: the model is writing prose. Check the endpoint is not adding a chat template twice, and lower `max_output_tokens` only if answers are being cut off.
- Mostly `unknown option`: the model is paraphrasing options. Shorten option names in the bank.
- `unanswered` above zero after the retry: later units are being skipped. Lower `max_units`.

The 5% and 27-of-30 thresholds, and the two stage stops in the config (10% of answer lines rejected, 5% of
asked questions left without a usable answer), are starting points. Adjust them once you have seen your
model's behaviour.

The demo model and demo repositories are test fixtures, not a pilot. Do not report their output as
real-model accuracy. Record actual endpoint, repository commits, reject counts, audited verdicts, and
the selected call size in `docs/pilot-results.md` only after the human review is complete.
