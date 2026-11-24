# Pilot: calibrate before the full run

The prompts have not been run against your models. The pilot finds out whether they work and which
batch size to use. Budget: about 40 model calls and an hour of hand-checking.

## Steps

1. Copy the example config. List **one** production repo. Set:

   ```toml
   lenses = ["NAM", "ERR"]
   [sample]
   files_per_repo_per_language = 20
   round2_fraction = 0
   [call]
   code_tokens = 15000
   ```

2. Run the script stages and look at the plan. `--workdir` keeps each setting's results apart:

   ```sh
   W="--config pilot.toml --workdir pilot-15k"
   bin/stdx $W inventory
   bin/stdx $W measure
   bin/stdx $W plan
   less pilot-15k/checkpoints/A_review.md
   ```

3. Send round 1 and read the reject rate it prints:

   ```sh
   bin/stdx $W observe-r1
   ```

4. Write 30 accepted answers out for checking:

   ```sh
   bin/stdx $W audit-sample -n 30
   ```

   Open `pilot-15k/out/audit_sample.csv`. For each row, read the code line and mark whether the answer is right.

5. Repeat steps 2 to 4 with `code_tokens` at 30000 and 60000, each in its own `--workdir`.

6. Keep the largest setting where the reject rate stays under 5% and at least 27 of the 30 answers are right.

## Reading the results

- `obs/rejects.jsonl` gives every refused line with its reason. The reasons point at the fix.
- Mostly `anchor not on line`: the model is inventing evidence. Lower `max_units` and `max_questions`.
- Mostly `not a finding line`: the model is writing prose. Check the endpoint is not adding a chat template twice, and lower `max_output_tokens` only if answers are being cut off.
- Mostly `unknown option`: the model is paraphrasing options. Shorten option names in the bank.
- `unanswered` above zero after the retry: later units are being skipped. Lower `max_units`.

The 5% and 27-of-30 thresholds, and the 10% stage stop in the config, are starting points. Adjust them
once you have seen your model's behaviour.
