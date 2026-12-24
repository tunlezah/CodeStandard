"""End-to-end runs over the demo repos with the mock model. No network, no third-party packages."""

import contextlib
import io
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import tomllib
import types
import unittest
from pathlib import Path
from unittest import mock

from stdx.cli import EXIT_CHECKPOINT, EXIT_MODEL_FAILURE, EXIT_WAITING, main
from stdx.config import PACKAGE_DIR, load_questions
from stdx.evaluation import evaluate_cases, load_cases
from stdx.mock import MockModel
from stdx.policy import conform, validate_policy
from stdx.stability import compare_runs
from stdx.util import read_json, read_jsonl, read_text, write_json

DEMO = Path(__file__).resolve().parent.parent / "examples" / "demo"
FIXTURES = Path(__file__).resolve().parent / "data" / "reviewed_answers.jsonl"


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="stdx-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        shutil.copytree(DEMO / "repos", self.tmp / "repos")
        shutil.copy(DEMO / "stdx.toml", self.tmp / "stdx.toml")
        shutil.copy(DEMO / "avoid_seeds.csv", self.tmp / "avoid_seeds.csv")
        self.config = str(self.tmp / "stdx.toml")
        self.work = self.tmp / "work"

    def run_cli(self, *args):
        return main(["--config", self.config, *args])

    def test_a_run_whose_config_names_no_seed_list_publishes_no_seeded_ban(self):
        base = read_text(self.config)
        Path(self.config).write_text("".join(line for line in base.splitlines(True) if "avoid_seeds" not in line))
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), 0)
        standard = read_text(self.work / "out" / "CODING_STANDARD.md")
        self.assertNotIn("Example seed", standard)
        self.assertNotIn("eval or exec on dynamic input", standard)
        self.assertEqual(read_json(self.work / "out" / "manifest.json")["avoid_seeds_sha256"], "")
        self.assertEqual(self.run_cli("check"), 0)

    def test_the_decisions_template_holds_each_decision_ready_to_fill_in(self):
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), 0)
        template = read_text(self.work / "checkpoints" / "decisions.template.toml")
        self.assertEqual(tomllib.loads(template), {})  # copied as it is, it decides nothing
        decided = re.sub(r"(?m)^# (?=\[|\w+ = )", "", template)
        self.assertEqual(sorted(tomllib.loads(decided)), ["avoid", "declared", "rules"])
        decisions = self.work / "checkpoints" / "decisions.toml"
        decisions.write_text(decided)
        with self.assertRaises(SystemExit) as stop:
            self.run_cli("render")
        options = "options are: logging_framework, print_statements, custom_wrapper"
        self.assertIn(f'[rules."python:ERR-05"] winner = "CHOOSE" is not an option; {options}', str(stop.exception))
        decided = decided.replace('"CHOOSE"', '"some"', 1).replace('winner = "CHOOSE"', 'winner = "logging_framework"')
        decisions.write_text(decided.replace('resolution = "CHOOSE"', 'resolution = "update rule"'))
        self.assertEqual(self.run_cli("render"), 0)
        self.assertIn("#### ERR-05", read_text(self.work / "out" / "CODING_STANDARD.md"))

    def test_full_run_produces_a_checked_standard(self):
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), 0)
        standard = read_text(self.work / "out" / "CODING_STANDARD.md")
        self.assertIn("This document describes; it does not prescribe.", standard)
        # script-measured naming: alpha and beta use snake_case, gamma is the outlier
        self.assertIn("#### NAM-01", standard)
        self.assertIn("| NAM-01 | python | gamma | camelCase | 100% |", standard)
        # a three-way split becomes an open decision, not a rule
        self.assertIn("- **ERR-05** (python)", standard)
        self.assertNotIn("#### ERR-05", standard)
        # the seeded ban on eval is searched everywhere; the one production use is listed with its justification
        self.assertIn("alpha/src/alpha/rules.py:18 (has a justifying comment)", standard)
        self.assertIn("2 in research-tier code", standard)
        # a model-proposed absence is only reported after a full search
        self.assertIn("bare except clauses (python) | Not used (verified)", standard)
        # a rule in a contributor doc that the code contradicts
        self.assertIn("gamma/CONTRIBUTING.md:3", standard)
        tallies = read_json(self.work / "tallies" / "tallies.json")
        # architecture questions are answered from one outline per repo, and that is enough for a vote
        arc01 = tallies["languages"]["all"]["ARC-01"]
        self.assertEqual((arc01["standing"], arc01["repos_with_vote"]), ("consensus", 3))
        self.assertIn("#### ARC-01", standard)
        nam01 = tallies["languages"]["python"]["NAM-01"]
        self.assertEqual((nam01["standing"], nam01["winner"], nam01["sources"]), ("majority", "snake_case", ["script"]))
        # Python answers say whether their anchor is code or only a comment or a string
        places = {a["anchor_in"] for a in read_jsonl(self.work / "obs" / "answers.jsonl") if a["lang"] == "python"}
        self.assertEqual(places, {"", "code", "comment_or_string"})
        self.assertGreater(tallies["languages"]["python"]["TYP-09"]["comment_anchored_answers"], 0)
        # a question promoted from notes is asked in round 2, and the files it was asked about are counted
        retry = tallies["languages"]["python"]["X-001"]
        self.assertGreaterEqual(retry["files_asked"], retry["files_with_evidence"])
        self.assertEqual(retry["evidence_share"], round(retry["files_with_evidence"] / retry["files_asked"], 3))
        self.assertNotIn("of 0 asked files", standard)
        self.assertEqual(self.run_cli("check"), 0)
        # nobody is asked another language's questions, not even the contributor guides
        asked = {q for call in read_jsonl(self.work / "plan" / "calls.jsonl") for q in call["qids"]}
        self.assertEqual({q for q in asked if q.startswith("GO-")}, set())
        manifest = read_json(self.work / "out" / "manifest.json")
        self.assertEqual([r["name"] for r in manifest["repos"]], ["alpha", "beta", "gamma", "poc"])

    def test_a_credential_in_an_example_line_is_masked_everywhere_it_is_written(self):
        (self.tmp / "repos" / "alpha" / "src" / "alpha" / "aaa_keys.py").write_text('API_TOKEN = "abc123"\n')
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), 0)
        standard = read_text(self.work / "out" / "CODING_STANDARD.md")
        self.assertIn('API_TOKEN = "[REDACTED]"', standard)
        written = "".join(read_text(p) for p in self.work.rglob("*") if p.is_file())
        self.assertNotIn("abc123", written)

    def test_resume_repeats_no_model_call_and_gives_the_same_result(self):
        self.run_cli("run-all", "--no-checkpoints")
        raw = {p: p.stat().st_mtime_ns for p in self.work.rglob("raw/*.txt")}
        first = read_text(self.work / "out" / "CODING_STANDARD.md")
        self.assertEqual(self.run_cli("resume", "--no-checkpoints"), 0)
        self.assertEqual(raw, {p: p.stat().st_mtime_ns for p in self.work.rglob("raw/*.txt")})
        self.assertEqual(first, read_text(self.work / "out" / "CODING_STANDARD.md"))

    def test_run_stops_at_checkpoints_until_approved(self):
        self.assertEqual(self.run_cli("run-all"), EXIT_CHECKPOINT)
        self.assertTrue((self.work / "checkpoints" / "A_review.md").exists())
        self.assertFalse((self.work / "obs").exists())
        self.run_cli("approve", "A")
        self.assertEqual(self.run_cli("resume"), EXIT_CHECKPOINT)
        self.assertTrue((self.work / "checkpoints" / "B_review.md").exists())
        self.assertFalse((self.work / "draft").exists())
        self.run_cli("approve", "B")
        self.assertEqual(self.run_cli("resume"), 0)

    def test_checkpoint_decisions_change_the_standard(self):
        self.run_cli("run-all", "--no-checkpoints")
        (self.work / "checkpoints" / "decisions.toml").write_text(
            '[rules."python:ERR-05"]\nwinner = "logging_framework"\nwhy = "Agreed at the March review."\n'
            '[rules."python:NAM-01"]\ndrop = true\n'
            '[avoid."A-001"]\nconfirmed = true\n'
            '[declared."gamma:NAM-01"]\nresolution = "keep rule and fix code"\n'
        )
        self.run_cli("run-all", "--no-checkpoints", "--from-stage", "draft")
        standard = read_text(self.work / "out" / "CODING_STANDARD.md")
        self.assertIn("#### ERR-05", standard)
        self.assertIn("Decided by the team at Checkpoint B", standard)
        # the decided rule is counted for the option the team chose: alpha follows it, beta and gamma do not
        self.assertIn("python: decided, 1 of 3 production repos with python code follow it", standard)
        self.assertIn("beta does print_statements", standard)
        self.assertIn("| ERR-05 | python | gamma | custom_wrapper |", standard)
        deviations = read_text(self.work / "out" / "deviations.csv")
        self.assertIn("ERR-05,python,repo,beta,,,print_statements,logging_framework", deviations)
        self.assertNotIn("NAM-01", deviations)  # a dropped rule has no deviations
        self.assertIn("Agreed at the March review.", standard)
        self.assertNotIn("#### NAM-01", standard)
        self.assertIn("Not used (verified), confirmed", standard)
        self.assertIn("keep rule and fix code", standard)

    def test_a_decision_that_cannot_be_applied_is_refused(self):
        self.run_cli("run-all", "--no-checkpoints")
        decisions = self.work / "checkpoints" / "decisions.toml"
        cases = {
            '[rules."python:ERR-05"]\nwinner = "carrier_pigeon"\n': (
                'winner = "carrier_pigeon" is not an option; '
                "options are: logging_framework, print_statements, custom_wrapper"
            ),
            '[rules."python:ERR-99"]\ndrop = true\n': "names no question of this run",
            '[rules."python:ERR-05"]\nwiner = "logging_framework"\n': "winer is not a known key",
            '[declared."gamma:NAM-01"]\nresolution = "ignore it"\n': "resolution must be one of",
            '[rule."python:ERR-05"]\ndrop = true\n': "[rule] is not a section",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                decisions.write_text(text)
                with self.assertRaises(SystemExit) as stop:
                    self.run_cli("run-all", "--no-checkpoints", "--from-stage", "draft")
                self.assertIn("decisions.toml", str(stop.exception))
                self.assertIn(expected, str(stop.exception))

    def test_files_mode_writes_prompts_and_waits(self):
        config = read_text(self.config).replace('mode = "mock"', 'mode = "files"')
        Path(self.config).write_text(config)
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), EXIT_WAITING)
        prompts = [p for p in (self.work / "calls" / "in").glob("c-*.txt") if "wrapper" not in p.name]
        self.assertEqual(len(prompts), len(read_jsonl(self.work / "plan" / "calls.jsonl")))
        self.assertIn("OUTPUT FORMAT", read_text(prompts[0]))

    def test_dry_run_sends_nothing(self):
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints", "--dry-run"), 0)
        self.assertFalse((self.work / "plan" / "calls.jsonl").exists())

    def test_dry_run_from_a_later_stage_makes_no_model_call(self):
        self.run_cli("run-all", "--no-checkpoints")
        for name in ("clusters", "avoid", "draft", "out"):
            shutil.rmtree(self.work / name)
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints", "--dry-run", "--from-stage", "cluster"), 0)
        for stage in ("cluster", "avoid", "draft"):
            self.assertEqual(self.run_cli(stage, "--dry-run"), 0)
        self.assertEqual([p for p in self.work.rglob("raw/*.txt") if p.parent.parent.name != "obs"], [])
        self.assertFalse((self.work / "out" / "CODING_STANDARD.md").exists())
        # with observe answers removed, a dry run reports the pending calls and still sends nothing
        shutil.rmtree(self.work / "obs")
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints", "--dry-run", "--from-stage", "observe-r1"), 0)
        self.assertFalse((self.work / "obs" / "raw").exists())
        self.assertFalse((self.work / "clusters").exists())

    def test_limit_caps_the_calls_sent(self):
        for stage in ("inventory", "measure", "plan"):
            self.run_cli(stage)
        self.run_cli("observe-r1", "--limit", "5")
        self.assertEqual(len(list((self.work / "obs" / "raw").glob("*.txt"))), 5)

    def test_incomplete_answers_are_retried_with_fewer_units(self):
        for stage in ("inventory", "measure", "plan"):
            self.run_cli(stage)
        calls = read_jsonl(self.work / "plan" / "calls.jsonl")
        victim = next(c for c in calls if len(c["units"]) > 1)
        raw = self.work / "obs" / "raw" / f"{victim['call_id']}.txt"
        raw.parent.mkdir(parents=True)
        raw.write_text("I could not read these files.\n")  # a useless answer from the first attempt
        self.run_cli("observe-r1")
        after = read_jsonl(self.work / "plan" / "calls.jsonl")
        children = [c for c in after if c["parent"] == victim["call_id"]]
        self.assertEqual(len(children), 2)
        self.assertEqual(sorted(u for c in children for u in c["units"]), sorted(victim["units"]))
        covered = {(a["unit_id"], a["qid"]) for a in read_jsonl(self.work / "obs" / "answers.jsonl")}
        self.assertTrue(all((u, q) in covered for u in victim["units"] for q in victim["qids"]))
        self.assertEqual(read_jsonl(self.work / "obs" / "rejects.jsonl")[0]["reason"], "not a finding line")

    def planned_calls(self):
        for stage in ("inventory", "measure", "plan"):
            self.run_cli(stage)
        return {tuple(c["qids"]): c["call_id"] for c in read_jsonl(self.work / "plan" / "calls.jsonl")}

    def test_rewording_a_question_or_changing_the_model_plans_new_calls(self):
        before = self.planned_calls()
        bank = self.tmp / "questions.csv"
        packaged = read_text(PACKAGE_DIR / "data" / "questions.csv")
        bank.write_text(packaged.replace("How broad are catch blocks?", "How wide are catch blocks?"))
        base = read_text(self.config)
        Path(self.config).write_text(base.replace("[paths]\n", f'[paths]\nquestions = "{bank.as_posix()}"\n'))
        reworded = self.planned_calls()
        changed = {qids for qids in before if before[qids] != reworded[qids]}
        self.assertTrue(changed)
        self.assertTrue(all("ERR-02" in qids for qids in changed))
        # an answer from one model is never reused for another
        Path(self.config).write_text(base + 'name = "another-model"\n')
        other_model = self.planned_calls()
        self.assertTrue(all(before[qids] != other_model[qids] for qids in before))

    def test_reask_makes_resume_send_exactly_that_call_again(self):
        self.run_cli("run-all", "--no-checkpoints")
        raw = {p: p.stat().st_mtime_ns for p in self.work.rglob("raw/*.txt")}
        victim = sorted((self.work / "obs" / "raw").glob("c-*.txt"))[0]
        self.assertEqual(self.run_cli("reask", victim.stem), 0)
        self.assertFalse(victim.exists())
        self.assertEqual(self.run_cli("resume", "--no-checkpoints"), 0)
        after = {p: p.stat().st_mtime_ns for p in self.work.rglob("raw/*.txt")}
        self.assertEqual({p for p in after if after[p] != raw.get(p)}, {victim})
        with self.assertRaises(SystemExit) as stop:
            self.run_cli("reask", "../../etc/passwd")
        self.assertIn("is not a call id", str(stop.exception))

    def test_draft_retry_is_asked_afresh_not_served_the_refused_answer(self):
        self.run_cli("run-all", "--no-checkpoints")
        shutil.rmtree(self.work / "draft")
        prompts = []

        def make_model(ctx):
            real = MockModel(ctx)

            def complete(system, user, meta):
                prompts.append(user)
                return "I would rather not." if len(prompts) == 1 else real.complete(system, user, meta)

            return types.SimpleNamespace(complete=complete)

        with mock.patch("stdx.draft.make_model", make_model):
            self.assertEqual(self.run_cli("draft"), 0)
        # the first packet was refused whole, so its retry is the same prompt: it must reach the model again
        self.assertEqual(prompts[0], prompts[1])
        self.assertFalse(any(rule["auto"] for rule in read_jsonl(self.work / "draft" / "rules.jsonl")))

    def set_window(self, context_tokens, max_output_tokens):
        Path(self.config).write_text(
            read_text(self.config)
            + f"context_tokens = {context_tokens}\n[call]\nmax_output_tokens = {max_output_tokens}\n"
        )

    def test_a_call_that_cannot_fit_the_context_window_is_refused_before_anything_is_sent(self):
        self.set_window(3000, 1000)
        for stage in ("inventory", "measure"):
            self.run_cli(stage)
        with self.assertRaises(SystemExit) as stop:
            self.run_cli("plan")
        message = str(stop.exception)
        self.assertIn("does not fit", message)
        self.assertIn("model.context_tokens is 3,000, which leaves 2,000 for the prompt", message)
        self.assertIn("Lower call.code_tokens", message)
        self.assertFalse((self.work / "plan" / "calls.jsonl").exists())

    def test_every_prompt_of_the_demo_fits_an_8k_window(self):
        self.set_window(8000, 3000)
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), 0)
        review = read_text(self.work / "checkpoints" / "A_review.md")
        self.assertIn("model.context_tokens is 8,000, so every call fits.", review)

    def add_file_with_one_unanswerable_question(self):
        """One unit whose NAM-06 answer is always refused, on the first attempt and on the retry."""
        (self.tmp / "repos" / "alpha" / "src" / "alpha" / "odd.py").write_text(
            "# MOCK NAM-06=not_an_option\nvalue_total = 1\n"
        )

    def test_a_few_unanswered_questions_do_not_stop_the_run(self):
        self.add_file_with_one_unanswerable_question()
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), 0)
        self.assertTrue((self.work / "out" / "CODING_STANDARD.md").exists())
        missing = {tuple(pair) for row in read_jsonl(self.work / "obs" / "calls_done.jsonl") for pair in row["missing"]}
        covered = {(a["unit_id"], a["qid"]) for a in read_jsonl(self.work / "obs" / "answers.jsonl")}
        self.assertEqual([qid for _, qid in missing - covered], ["NAM-06"])

    def test_unanswered_questions_above_the_stage_stop_end_the_run(self):
        self.add_file_with_one_unanswerable_question()
        strict = read_text(self.config).replace("[thresholds]\n", "[thresholds]\nstage_stop_unanswered_share = 0\n")
        Path(self.config).write_text(strict)
        self.assertEqual(self.run_cli("run-all", "--no-checkpoints"), EXIT_MODEL_FAILURE)
        self.assertFalse((self.work / "tallies").exists())

    def test_mock_answers_from_the_prompt_text_so_a_broken_prompt_fails(self):
        prompts = self.tmp / "prompts"
        shutil.copytree(PACKAGE_DIR / "prompts", prompts)
        (prompts / "observe_user.txt").write_text("Describe the code.\n")
        base = read_text(self.config)
        Path(self.config).write_text(base.replace("[paths]\n", f'[paths]\nprompts_dir = "{prompts.as_posix()}"\n'))
        for stage in ("inventory", "measure", "plan"):
            self.run_cli(stage)
        self.assertEqual(self.run_cli("observe-r1"), EXIT_MODEL_FAILURE)
        self.assertEqual(list((self.work / "obs" / "raw").glob("*.txt")), [])

    def test_policy_needs_an_owner_decision_before_anything_blocks(self):
        self.run_cli("run-all", "--no-checkpoints")
        self.assertEqual(self.run_cli("policy-init"), 0)
        rules = self.work / "policy" / "rules.json"
        policy = read_json(rules)
        self.assertEqual({rule["decision"] for rule in policy["rules"]}, {"pending"})
        gamma = str(self.tmp / "repos" / "gamma")
        # nothing is approved yet, so no rule is rendered and nothing blocks
        self.assertEqual(self.run_cli("policy-render"), 0)
        self.assertIn("No accepted rules are recorded", read_text(self.work / "out" / "AGENTS.md"))
        self.assertEqual(self.run_cli("conform", "--target-repo", gamma), 0)
        # an owner accepts two rules and names a check for one of them
        by_id = {rule["id"]: rule for rule in policy["rules"]}
        by_id["python:NAM-01"].update(
            decision="accept", owner="lead", rationale="PEP 8", strength="must",
            enforcement={"type": "check", "check": "python_function_snake_case"},
        )
        by_id["python:ERR-02"].update(decision="accept", owner="lead", rationale="Easier to debug", strength="should")
        write_json(rules, policy)
        self.assertEqual(self.run_cli("policy-check"), 0)
        self.assertEqual(self.run_cli("policy-render"), 0)
        agents = read_text(self.work / "out" / "AGENTS.md")
        self.assertIn("python:NAM-01", agents)
        self.assertIn("python:ERR-02", agents)
        self.assertNotIn("python:DEP-01", agents)
        # only the rule with a named check blocks: gamma names its functions in camelCase, alpha does not
        self.assertEqual(self.run_cli("conform", "--target-repo", gamma), 1)
        self.assertEqual(self.run_cli("conform", "--target-repo", str(self.tmp / "repos" / "alpha")), 0)

    def test_line_length_check_says_where_its_limit_goes(self):
        self.run_cli("run-all", "--no-checkpoints")
        self.run_cli("policy-init")
        rules = self.work / "policy" / "rules.json"
        policy = read_json(rules)
        rule = next(rule for rule in policy["rules"] if rule["id"] == "python:NAM-01")
        rule.update(decision="accept", owner="lead", rationale="Readable diffs", strength="must")
        rule["enforcement"] = {"type": "check", "check": "python_max_line_length"}
        write_json(rules, policy)
        alpha = str(self.tmp / "repos" / "alpha")
        with self.assertRaises(SystemExit) as stop:
            self.run_cli("conform", "--target-repo", alpha)
        self.assertIn('"params": {"limit": 100}', str(stop.exception))
        rule["enforcement"]["params"] = {"limit": 40}
        write_json(rules, policy)
        self.assertEqual(self.run_cli("conform", "--target-repo", alpha), 1)
        rule["enforcement"]["params"] = {"limit": 200}
        write_json(rules, policy)
        self.assertEqual(self.run_cli("conform", "--target-repo", alpha), 0)

    def test_policy_decision_without_an_owner_is_refused(self):
        self.run_cli("run-all", "--no-checkpoints")
        self.run_cli("policy-init")
        rules = self.work / "policy" / "rules.json"
        policy = read_json(rules)
        policy["rules"][0].update(decision="accept", strength="must")
        write_json(rules, policy)
        with self.assertRaises(SystemExit) as stop:
            self.run_cli("policy-check")
        self.assertIn("owner is required for a human decision", str(stop.exception))

    def test_evaluate_scores_reviewed_answers_by_language_and_question(self):
        scores = evaluate_cases(load_cases(FIXTURES))
        self.assertEqual((scores["python:NAM-06"]["cases"], scores["python:NAM-06"]["correct"]), (3, 2))
        self.assertEqual(scores["python:NAM-08"]["not_present"], 1)
        c_scores = scores["c:ERR-01"]
        self.assertEqual((c_scores["correct"], c_scores["na"]), (1, 1))
        # invented evidence and prose are both refused, and both leave the question unanswered
        self.assertEqual((c_scores["rejects"], c_scores["missing"]), (2, 2))
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(main(["evaluate", "--fixtures", str(FIXTURES)]), 0)
        self.assertIn("python:NAM-06 | 3 | 66.7%", printed.getvalue())

    def test_seed_compare_reports_sample_overlap_and_agreement(self):
        self.run_cli("run-all", "--no-checkpoints")
        other = self.tmp / "seed2.toml"
        other.write_text("seed = 2\n" + read_text(self.config))
        work2 = self.tmp / "work-seed2"
        self.assertEqual(main(["--config", str(other), "--workdir", str(work2), "run-all", "--no-checkpoints"]), 0)
        result = compare_runs([self.work, work2])
        self.assertEqual(result["seeds"], [1, 2])
        # the demo repos are smaller than the sample size, so both seeds read every file
        self.assertEqual(result["sample_overlap_with_first"], result["sampled_files"])
        self.assertTrue(result["questions"])
        self.assertTrue(all(row["agree"] for row in result["questions"]))
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            self.assertEqual(main(["seed-compare", "--workdirs", str(self.work), str(work2)]), 0)
        self.assertIn("python:NAM-01 | majority/snake_case, majority/snake_case | yes", printed.getvalue())


BANK = load_questions([PACKAGE_DIR / "data" / "questions.csv"])
TARGET = {
    "include/sensor.h": "int readSensor(int port);\nint read_value(int port);\n",
    "src/sensor.c": (
        '#include "sensor.h"\n\nint readSensor(int port) {\n    return port * 2;\n}\n\n'
        "int read_value(int port) {\n    return port + 1;\n}\n"
    ),
    "src/shape.cpp": (
        "class Shape {\npublic:\n    virtual ~Shape() = default;\n    virtual int area() const = 0;\n};\n\n"
        "class Square : public Shape {\npublic:\n    explicit Square(int side) : side_(side) {}\n"
        "    int area() const override { return side_ * side_; }\nprivate:\n    int side_;\n};\n\n"
        "int total() {\n    Shape *shape = new Square(2);\n    int result = shape->area();\n"
        "    delete shape;\n    return result;\n}\n"
    ),
    "src/main.go": "package main\n\nfunc ReadSensor(port int) int {\n\treturn port\n}\n",
    "src/gen_table.c": "/* Generated by tablegen. DO NOT EDIT. */\nint lookupTable(int key) {\n    return key;\n}\n",
    "third_party/vendored.c": "int vendorCall(int key) {\n    return key;\n}\n",
}


def approved(rule_id, enforcement, exceptions=(), **applicability):
    """Return an owner-accepted policy rule for the language its id names."""
    return {
        "id": rule_id, "decision": "accept", "owner": "lead", "rationale": "agreed", "strength": "must",
        "statement": "Follow the house practice.", "exceptions": list(exceptions), "evidence": [],
        "applicability": {"languages": [rule_id.split(":")[0]], "roles": [], "areas": [], **applicability},
        "enforcement": enforcement,
    }


def measured(option, **params):
    """Return the enforcement of a measured check that asks for the option."""
    return {"type": "check", "check": "measured", "params": {"option": option, **params}}


class ConformTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="stdx-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = self.tmp / "target"
        for path, text in TARGET.items():
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text(text)

    def findings(self, *rules, area_globs=None):
        """Return conform's (advisories, findings) for the target repo under the given rules."""
        policy = {"format_version": 1, "rules": list(rules)}
        return conform(policy, self.repo, area_globs, BANK, ["**/third_party/**"])

    def test_a_measured_check_reads_each_language_from_its_script_answers(self):
        advisories, findings = self.findings(
            approved("c:NAM-01", measured("snake_case")),
            approved("c:C-01", measured("pragma_once")),
            approved("cpp:CPP-03", measured("smart_pointers")),
            approved("go:NAM-01", {"type": "advisory"}),
        )
        # an advisory rule for a language other than Python is reported when the repo has its files
        self.assertEqual(advisories, ["go:NAM-01"])
        # the generated file and the one under third_party are not read, and the Go file is not C
        camel = "NAM-01 is camelCase at 'readSensor'; the rule accepts snake_case"
        heap = "CPP-03 is new_and_delete at 'new'; the rule accepts smart_pointers"
        self.assertEqual(
            findings,
            [
                ("include/sensor.h", 1, "c:NAM-01", camel),
                ("src/sensor.c", 3, "c:NAM-01", camel),
                ("include/sensor.h", 0, "c:C-01", "C-01 is no_guard for this file; the rule accepts pragma_once"),
                ("src/shape.cpp", 16, "cpp:CPP-03", heap),
            ],
        )

    def test_the_ci_job_in_the_docs_prints_what_the_docs_show(self):
        text = read_text(DEMO.parent.parent / "docs" / "offline-setup.md")
        job = text.split("```yaml\nconform:\n", 1)[1].split("```", 1)[0]
        command = " ".join(line.strip() for line in job.split("- >\n", 1)[1].splitlines())
        shown = text.split("```text\n", 1)[1].split("```", 1)[0]
        standard = self.tmp / "standard"
        write_json(standard / "policy" / "rules.json", {"format_version": 1, "rules": [
            approved("c:NAM-01", measured("snake_case"))]})
        (standard / "stdx.toml").write_text('[[repos]]\nname = "service"\npath = "service"\n')
        command = command.replace("/opt/standard", str(standard)).replace("$CI_PROJECT_DIR", str(self.repo))
        words = shlex.split(command)
        self.assertEqual(words[:2], ["python3", "/opt/stdx/bin/stdx"])
        printed = io.StringIO()
        with contextlib.redirect_stderr(printed):
            self.assertEqual(main(words[2:]), 1)
        self.assertEqual(printed.getvalue(), shown)

    def test_a_measured_check_takes_other_options_exceptions_and_areas(self):
        # Shape has no base class, which the question counts as an answer of its own
        _, findings = self.findings(approved("cpp:STR-02", measured("one_level")))
        message = "STR-02 is none at 'Shape'; the rule accepts one_level"
        self.assertEqual(findings, [("src/shape.cpp", 1, "cpp:STR-02", message)])
        self.assertEqual(self.findings(approved("cpp:STR-02", measured("one_level", accept=["none"]))), ([], []))
        headers = [{"path_glob": "include/**", "why": "the public API keeps its names"}]
        _, findings = self.findings(approved("c:NAM-01", measured("snake_case"), headers))
        self.assertEqual([finding[:2] for finding in findings], [("src/sensor.c", 3)])
        rule = approved("c:NAM-01", measured("snake_case"), areas=["api"])
        _, findings = self.findings(rule, area_globs={"api": ["include/**"]})
        self.assertEqual([finding[:2] for finding in findings], [("include/sensor.h", 1)])

    def test_a_measured_check_needs_a_question_a_script_answers(self):
        problems = validate_policy(
            {
                "format_version": 1,
                "rules": [
                    approved("c:NAM-01", measured("snake")),
                    approved("go:CPP-03", measured("smart_pointers")),
                    approved("c:NAM-02", {"type": "check", "check": "measured"}),
                    approved("SEC-01", measured("environment_or_secret_store", question="SEC-01"), languages=[]),
                    approved("c:XYZ-99", measured("yes")),
                ],
            },
            BANK,
        )
        self.assertEqual(len(problems), 5)
        options = "['snake_case', 'camelCase', 'PascalCase', 'other']"
        self.assertIn(f"are not options of NAM-01; choose from {options}", problems[0])
        self.assertIn("CPP-03 answered by script, and it is not in ['go']; drop those languages", problems[1])
        self.assertIn('params.option must name the option the rule asks for, as in "params"', problems[2])
        self.assertIn("SEC-01 answered by script, and a model answers it; make it advisory", problems[3])
        self.assertIn("params.question XYZ-99 is not in the question bank", problems[4])
        with self.assertRaises(SystemExit) as stop:
            self.findings(approved("c:NAM-01", measured("snake")))
        self.assertIn("policy rule c:NAM-01: params options ['snake']", str(stop.exception))

    def test_the_conform_command_blocks_on_a_measured_check(self):
        config = self.tmp / "stdx.toml"
        config.write_text(f'workdir = "{(self.tmp / "work").as_posix()}"\n[[repos]]\nname = "a"\npath = "target"\n')
        rules = self.tmp / "work" / "policy" / "rules.json"
        write_json(rules, {"format_version": 1, "rules": [approved("c:NAM-01", measured("snake"))]})
        with self.assertRaises(SystemExit) as stop:
            main(["--config", str(config), "policy-check"])
        self.assertIn("are not options of NAM-01", str(stop.exception))
        write_json(rules, {"format_version": 1, "rules": [approved("c:NAM-01", measured("snake_case"))]})
        self.assertEqual(main(["--config", str(config), "policy-check"]), 0)
        self.assertEqual(main(["--config", str(config), "conform", "--target-repo", str(self.repo)]), 1)
        (self.repo / "src" / "sensor.c").write_text("int read_sensor(int port) {\n    return port;\n}\n")
        (self.repo / "include" / "sensor.h").write_text("int read_sensor(int port);\n")
        self.assertEqual(main(["--config", str(config), "conform", "--target-repo", str(self.repo)]), 0)

    def test_the_python_checks_skip_files_the_standard_was_not_built_from(self):
        repo = self.tmp / "service"
        files = {
            "src/handler.py": "def read_sensor():\n    return 1\n",
            ".venv/lib/site.py": "def readSensor():\n    return 1\n",
            "src/service_pb2.py": "# Generated by the protocol buffer compiler.\ndef readSensor():\n    pass\n",
        }
        for path, text in files.items():
            (repo / path).parent.mkdir(parents=True, exist_ok=True)
            (repo / path).write_text(text)
        rule = approved("python:NAM-01", {"type": "check", "check": "python_function_snake_case"})
        self.assertEqual(conform({"format_version": 1, "rules": [rule]}, repo, None, BANK, ["**/.venv/**"]), ([], []))
        (repo / "src" / "handler.py").write_text("def readSensor():\n    return 1\n")
        _, findings = conform({"format_version": 1, "rules": [rule]}, repo, None, BANK, ["**/.venv/**"])
        self.assertEqual([finding[:2] for finding in findings], [("src/handler.py", 1)])

    def test_roles_are_read_from_the_path_inside_the_repo(self):
        repo = self.tmp / "tests" / "service"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "handler.py").write_text("def readSensor():\n    return 1\n")
        rule = approved("python:NAM-01", {"type": "check", "check": "python_function_snake_case"}, roles=["src"])
        _, findings = conform({"format_version": 1, "rules": [rule]}, repo)
        self.assertEqual(findings, [("src/handler.py", 1, "python:NAM-01", "function 'readSensor' is not snake_case")])


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class GitTest(unittest.TestCase):
    def committed_repo(self):
        """Return (tmp, repo, git): a copy of the demo's alpha repo with one commit, and a git runner for it."""
        tmp = Path(tempfile.mkdtemp(prefix="stdx-git-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        repo = tmp / "repo"
        shutil.copytree(DEMO / "repos" / "alpha", repo)

        def git(*args):
            env = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
            return subprocess.run(
                ["git", "-C", str(repo), *env, *args], check=True, capture_output=True, text=True
            ).stdout

        git("init", "-q")
        (repo / ".gitattributes").write_text("*.py filter=planted\n")
        git("add", ".")
        git("commit", "-q", "-m", "first")
        return tmp, repo, git

    def test_a_repo_cannot_make_git_run_its_programs(self):
        tmp, repo, git = self.committed_repo()
        marker = tmp / "program-ran.txt"
        program, content_filter = tmp / "program.sh", tmp / "filter.sh"
        program.write_text(f"#!/bin/sh\necho ran >> '{marker}'\n")
        content_filter.write_text(f"#!/bin/sh\necho ran >> '{marker}'\ncat\n")  # a filter must pass content on
        hooks = tmp / "hooks"
        hooks.mkdir()
        shutil.copy(program, hooks / "post-index-change")
        for script in (program, content_filter, hooks / "post-index-change"):
            script.chmod(0o755)
        for key, value in (
            ("core.fsmonitor", program), ("core.hooksPath", hooks), ("filter.planted.clean", content_filter),
            ("filter.planted.smudge", content_filter), ("gpg.program", program), ("log.showSignature", "true"),
        ):
            git("config", key, str(value))
        # a newer timestamp makes 'git status' hash the file again, through the repo's clean filter
        source = repo / "src" / "alpha" / "fetch.py"
        stamp = source.stat().st_mtime + 100
        os.utime(source, (stamp, stamp))
        config = tmp / "stdx.toml"
        config.write_text('[[repos]]\nname = "alpha"\npath = "repo"\n[model]\nmode = "mock"\n')
        self.assertEqual(main(["--config", str(config), "inventory"]), 0)
        self.assertFalse(marker.exists(), "a program named in the repo's git config was run")
        self.assertFalse(read_json(tmp / "stdx-work" / "inventory" / "alpha.json")["dirty"])
        # a real change is still seen, without git status
        source.write_text(source.read_text() + "\n# changed after the commit\n")
        self.assertEqual(main(["--config", str(config), "inventory"]), 0)
        self.assertTrue(read_json(tmp / "stdx-work" / "inventory" / "alpha.json")["dirty"])
        self.assertFalse(marker.exists())

    def test_a_git_failure_is_reported_in_gits_own_words(self):
        tmp, repo, _ = self.committed_repo()
        shutil.rmtree(repo / ".git")
        (repo / ".git").write_text("gitdir: /nonexistent/elsewhere\n")
        config = tmp / "stdx.toml"
        config.write_text('[[repos]]\nname = "alpha"\npath = "repo"\n[model]\nmode = "mock"\n')
        with self.assertRaises(SystemExit) as stop:
            main(["--config", str(config), "inventory"])
        self.assertIn("git rev-parse failed in", str(stop.exception))
        # git words this failure differently from version to version, so ask this git what it says
        said = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"], capture_output=True, text=True)
        self.assertNotEqual(said.returncode, 0)
        self.assertTrue(said.stderr.strip())
        self.assertIn(said.stderr.strip(), str(stop.exception))

    def test_pinned_commit_is_verified_and_recorded(self):
        tmp, repo, git = self.committed_repo()
        head = git("rev-parse", "HEAD").strip()
        config = tmp / "stdx.toml"
        template = (
            'min_files_per_language = 3\n[[repos]]\nname = "alpha"\npath = "repo"\ncommit = "{commit}"\n'
            '[model]\nmode = "mock"\n'
        )
        config.write_text(template.format(commit=head))
        self.assertEqual(main(["--config", str(config), "inventory"]), 0)
        inventory = read_json(tmp / "stdx-work" / "inventory" / "alpha.json")
        self.assertEqual((inventory["commit"], inventory["dirty"]), (head, False))
        self.assertTrue(all(f["last_change"] for f in inventory["files"]))
        config.write_text(template.format(commit="0" * 40))
        with self.assertRaises(SystemExit) as stop:
            main(["--config", str(config), "inventory"])
        self.assertIn("pins", str(stop.exception))


if __name__ == "__main__":
    unittest.main()
