"""Command line for stdx. Every stage can be run alone; run-all runs them in order and stops at checkpoints."""

import argparse
import csv
import getpass
import random
import re
import shutil
import sys
from pathlib import Path

from . import __version__, util
from .avoid import run_avoid
from .cluster import run_cluster, run_promote
from .config import PACKAGE_DIR, Ctx, load_config
from .draft import run_draft
from .evaluation import evaluate_cases, load_cases
from .inventory import run_inventory
from .measure import run_measure
from .observe import rebuild, run_observe
from .plan import run_plan
from .policy import conform, draft_policy, load_policy, render_policy
from .prompts import file_lines
from .render import run_render
from .schema import run_check
from .stability import compare_runs
from .tally import run_tally
from .util import csv_safe, log, now_iso, read_json, read_jsonl, redact_secrets, write_json, write_text

STAGES = [
    "inventory",
    "measure",
    "plan",
    "observe-r1",
    "cluster",
    "promote",
    "observe-r2",
    "tally",
    "avoid",
    "draft",
    "render",
]
# stages that send prompts to the model
MODEL_STAGES = ("observe-r1", "cluster", "observe-r2", "avoid", "draft")
# a checkpoint must be approved before the stage it guards may run
CHECKPOINT_BEFORE = {"observe-r1": "A", "draft": "B"}
EXIT_REJECTS, EXIT_CHECKPOINT, EXIT_WAITING, EXIT_CHECK, EXIT_MODEL_FAILURE = 3, 10, 11, 4, 12


def run_stage(ctx, stage, args):
    if args.dry_run and stage in ("cluster", "avoid", "draft"):
        log(f"{stage}: dry run, so no prompt is built or sent; this stage calls the model")
        return {"dry_run": True}
    if stage == "inventory":
        return run_inventory(ctx, args.repo)
    if stage == "measure":
        return run_measure(ctx, args.repo)
    if stage == "plan":
        return run_plan(ctx, dry_run=args.dry_run)
    if stage in ("observe-r1", "observe-r2"):
        return run_observe(ctx, int(stage[-1]), limit=args.limit, dry_run=args.dry_run)
    if stage == "validate":
        done = rebuild(ctx)
        return {
            "calls": len(done),
            "accepted": sum(d["accepted"] for d in done),
            "rejected": sum(d["rejected"] for d in done),
        }
    if stage == "cluster":
        return run_cluster(ctx)
    if stage == "promote":
        return run_promote(ctx)
    if stage == "tally":
        return run_tally(ctx)
    if stage == "avoid":
        return run_avoid(ctx)
    if stage == "draft":
        return run_draft(ctx)
    if stage == "render":
        summary = run_render(ctx, args.config)
        if args.export_report:
            target = Path(args.export_report)
            target.mkdir(parents=True, exist_ok=True)
            for name in ("run_report.md", "manifest.json"):
                shutil.copy(ctx.p(f"out/{name}"), target / name)
        return summary
    raise SystemExit(f"unknown stage {stage!r}; stages are: {', '.join(STAGES + ['validate'])}")


def stage_exit(ctx, stage, summary, args):
    """Turn a stage summary into an exit code: 0 to carry on, non-zero to stop."""
    summary = summary or {}
    if summary.get("waiting"):
        log(
            f"{stage}: waiting for answers. Prompts are in {ctx.p('calls/in')}; put each answer in "
            f"{ctx.p('calls/out')} under the same file name, then run the stage again."
        )
        return EXIT_WAITING
    if stage.startswith("observe") and summary.get("unanswered", 0):
        share, stop = summary["unanswered_share"], ctx.cfg["thresholds"]["stage_stop_unanswered_share"]
        gap = (
            f"{stage}: {summary['unanswered']} of {summary['asked']} asked question/unit pairs have no usable "
            f"answer ({share:.1%}); {summary.get('errors', 0)} calls failed."
        )
        if share > stop:
            log(
                f"{gap} That is above the {stop:.0%} stage stop. Fix the endpoint or lower call.max_units, "
                "then run 'stdx resume'; it sends failed calls again."
            )
            return EXIT_MODEL_FAILURE
        log(f"{gap} That is within the {stop:.0%} stage stop, so the run goes on; run_report.md counts them.")
    limit = ctx.cfg["thresholds"]["stage_stop_reject_rate"]
    if stage.startswith("observe") and summary.get("reject_rate", 0) > limit:
        log(
            f"{stage}: reject rate {summary['reject_rate']:.1%} is above the {limit:.0%} stage stop. "
            "Recalibrate (smaller batches, fewer questions) before trusting this run."
        )
        if args.fail_on_rejects or args.command in ("run-all", "resume"):
            return EXIT_REJECTS
    return 0


def approved(ctx, checkpoint):
    return ctx.p(f"checkpoints/{checkpoint}.approved").exists()


def cmd_run_all(ctx, args):
    stages = STAGES[STAGES.index(args.from_stage) :] if args.from_stage else STAGES
    for stage in stages:
        checkpoint = CHECKPOINT_BEFORE.get(stage)
        if checkpoint and not args.no_checkpoints and not approved(ctx, checkpoint):
            log(
                f"stopped at Checkpoint {checkpoint}. Read {ctx.p(f'checkpoints/{checkpoint}_review.md')}, "
                f"then run 'stdx approve {checkpoint}' and 'stdx resume'."
            )
            return EXIT_CHECKPOINT
        log(f"== {stage}")
        code = stage_exit(ctx, stage, run_stage(ctx, stage, args), args)
        if code or args.dry_run and stage == "plan":
            return code
        if args.dry_run and stage in MODEL_STAGES:
            log(f"dry run: stopped at {stage}, the first stage that would call the model; nothing was sent")
            return 0
    log(f"done. Draft standard: {ctx.p('out/CODING_STANDARD.md')}. Checkpoint C: review it, then 'stdx approve C'.")
    return 0


def cmd_status(ctx, args):
    calls = read_jsonl(ctx.p("plan/calls.jsonl"))
    print(f"workdir: {ctx.workdir}")
    for repo in ctx.active_repos():
        print(f"inventory {repo['name']}: {'yes' if ctx.p('inventory/' + repo['name'] + '.json').exists() else 'no'}")
    for round_ in (1, 2):
        planned = [c for c in calls if c["round"] == round_]
        answered = sum(1 for c in planned if ctx.p(f"obs/raw/{c['call_id']}.txt").exists())
        print(f"round {round_}: {answered} of {len(planned)} calls answered")
    for name in (
        "clusters/clusters.jsonl",
        "tallies/tallies.json",
        "avoid/verified.jsonl",
        "draft/rules.jsonl",
        "out/CODING_STANDARD.md",
    ):
        print(f"{name}: {'yes' if ctx.p(name).exists() else 'no'}")
    for checkpoint in "ABC":
        print(f"checkpoint {checkpoint}: {'approved' if approved(ctx, checkpoint) else 'not approved'}")
    return 0


def cmd_approve(ctx, args):
    write_text(ctx.p(f"checkpoints/{args.checkpoint}.approved"), f"approved by {getpass.getuser()} at {now_iso()}\n")
    log(f"checkpoint {args.checkpoint} approved")
    return 0


def cmd_reask(ctx, args):
    """Remove one stored model answer, so the next run asks that call again. Returns 0."""
    call_id = args.call_id
    if not re.fullmatch(r"(c|clusters|avoid|draft)-[0-9a-f]{12}", call_id):
        raise SystemExit(
            f"{call_id!r} is not a call id. Observe calls look like c-0123456789ab (see obs/calls_done.jsonl and "
            "obs/rejects.jsonl); other stages use clusters-, avoid- or draft- with the file name under <stage>/raw/."
        )
    stage, key = call_id.split("-", 1)
    stored = ctx.p(f"obs/raw/{call_id}.txt") if stage == "c" else ctx.p(f"{stage}/raw/{key}.txt")
    found = [path for path in (stored, ctx.p(f"calls/out/{call_id}.txt")) if path.exists()]
    if not found:
        raise SystemExit(f"no stored answer for {call_id}; nothing to ask again. 'stdx status' shows what is answered.")
    for path in found:
        path.unlink()
    log(f"reask: removed the stored answer for {call_id}; 'stdx resume' will ask it again")
    return 0


def cmd_audit_sample(ctx, args):
    """Write a seeded sample of model answers, including NA, absent and missing responses."""
    questions = {q["id"]: q for q in ctx.questions}
    units = {u["unit_id"]: u for u in read_jsonl(ctx.p("plan/units.jsonl"))}
    calls = {c["call_id"]: c for c in read_jsonl(ctx.p("plan/calls.jsonl"))}
    answers = [a for a in read_jsonl(ctx.p("obs/answers.jsonl")) if a["source"] == "model"]
    rows = []
    for answer in answers:
        question = questions[answer["qid"]]
        if answer["option"] == "NA":
            status = "NA"
        elif answer["option"] in question["absent"]:
            status = "not present"
        else:
            status = "answered"
        rows.append({**answer, "status": status})
    covered = {(a["unit_id"], a["qid"]) for a in answers}
    for done in read_jsonl(ctx.p("obs/calls_done.jsonl")):
        call = calls.get(done["call_id"], {})
        for unit_id, qid in done["missing"]:
            if (unit_id, qid) in covered or qid not in questions or unit_id not in units:
                continue
            unit = units[unit_id]
            rows.append(
                {
                    "repo": unit["repo"], "path": unit["path"], "line": 0, "lang": unit["lang"],
                    "qid": qid, "unit_id": unit_id, "option": "", "status": "missing",
                    "call_id": done["call_id"], "round": call.get("round", 1),
                }
            )
    random.Random(ctx.cfg["seed"]).shuffle(rows)
    path = ctx.p("out/audit_sample.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow([
            "repo", "path", "lang", "unit_id", "qid", "line", "code", "question", "answer", "status",
            "correct (y/n)",
        ])
        for a in rows[: args.n]:
            lines = file_lines(ctx, a["repo"], a["path"]) if a["line"] else []
            code = redact_secrets(lines[a["line"] - 1].strip()) if 0 < a["line"] <= len(lines) else ""
            writer.writerow(csv_safe(value) for value in [
                a["repo"], a["path"], a["lang"], a["unit_id"], a["qid"], a["line"], code,
                questions[a["qid"]]["question"], a["option"], a["status"], "",
            ])
    log(f"audit sample: {min(args.n, len(rows))} responses written to {path}")
    return 0


def cmd_init(args):
    target = Path(args.path)
    if target.exists():
        raise SystemExit(f"{target} already exists")
    shutil.copy(PACKAGE_DIR / "data" / "stdx.example.toml", target)
    log(f"wrote {target}; edit it, then run 'stdx --config {target} run-all'")
    return 0


def cmd_policy_init(ctx, args):
    """Create pending human-review records from the completed evidence tally."""
    tallies = read_json(ctx.p("tallies/tallies.json"))
    commits = {row["name"]: row["commit"] for row in read_json(ctx.p("out/manifest.json"))["repos"]}
    data = draft_policy(tallies, ctx.questions, commits)
    target = Path(args.rules) if args.rules else ctx.p("policy/rules.json")
    write_json(target, data)
    log(f"policy-init: {len(data['rules'])} pending candidates written to {target}; no rule was approved")
    return 0


def cmd_policy_check(ctx, args):
    target = Path(args.rules) if args.rules else ctx.p("policy/rules.json")
    data = load_policy(target, ctx.questions)
    pending = sum(r["decision"] == "pending" for r in data["rules"])
    log(f"policy-check: {len(data['rules'])} rules valid; {pending} pending")
    return 0


def cmd_policy_render(ctx, args):
    target = Path(args.rules) if args.rules else ctx.p("policy/rules.json")
    data = load_policy(target, ctx.questions)
    render_policy(data, ctx.p("out/APPROVED_POLICY.md"), ctx.p("out/AGENTS.md"))
    log("policy-render: wrote approved policy and coding-agent guidance")
    return 0


def cmd_conform(ctx, args):
    target = Path(args.rules) if args.rules else ctx.p("policy/rules.json")
    data = load_policy(target, ctx.questions)
    advisories, findings = conform(data, args.target_repo, ctx.cfg["areas"], ctx.questions, ctx.cfg["exclude_globs"])
    for rule_id in advisories:
        log(f"advisory: {rule_id} is owner-approved but has no blocking check")
    for path, line, rule_id, message in findings:
        log(f"{path}:{line}: {rule_id}: {message}")
    log(f"conform: {len(advisories)} advisory rules; {len(findings)} blocking findings")
    return 1 if findings else 0


def cmd_evaluate(args):
    """Score reviewed raw-answer fixtures without contacting a model."""
    scores = evaluate_cases(load_cases(args.fixtures))
    print("language:question | cases | accuracy | rejects | missing | NA | not present")
    for key, row in sorted(scores.items()):
        print(
            f"{key} | {row['cases']} | {row['accuracy']:.1%} | {row['rejects']} | "
            f"{row['missing']} | {row['na']} | {row['not_present']}"
        )
    return 0


def cmd_seed_compare(args):
    """Compare separate seeded runs without treating any one sample as proof."""
    result = compare_runs(args.workdirs)
    print("seed | sampled files | overlap with first")
    for seed, sampled, overlap in zip(
        result["seeds"], result["sampled_files"], result["sample_overlap_with_first"]
    ):
        print(f"{seed} | {sampled} | {overlap}")
    print("language:question | results | agree")
    for row in result["questions"]:
        rendered = ", ".join(f"{standing}/{winner or 'none'}" for standing, winner in row["results"])
        print(f"{row['language']}:{row['qid']} | {rendered} | {'yes' if row['agree'] else 'no'}")
    return 0


def common_options(top_level):
    """Shared options. They are accepted before or after the command, so both
    'stdx --config x plan' and 'stdx plan --config x' work."""

    def default(value):
        return value if top_level else argparse.SUPPRESS

    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default=default("stdx.toml"), help="config file (.toml or .json)")
    common.add_argument("--workdir", default=default(None), help="working directory; overrides 'workdir' in the config")
    common.add_argument("--repo", default=default(None), help="inventory and measure: only this repo")
    common.add_argument("--limit", type=int, default=default(None), help="observe: send at most this many calls")
    common.add_argument(
        "--dry-run",
        action="store_true",
        default=default(False),
        help="report what would be sent; no model call is made in any stage, and run-all stops at the first one",
    )
    common.add_argument(
        "--fail-on-rejects",
        action="store_true",
        default=default(False),
        help="exit 3 when the reject rate passes the stage stop",
    )
    common.add_argument(
        "--export-report",
        metavar="DIR",
        default=default(None),
        help="render: also copy the run report and manifest to DIR",
    )
    common.add_argument(
        "--no-checkpoints", action="store_true", default=default(False), help="run-all: do not stop for approval"
    )
    common.add_argument("--from-stage", choices=STAGES, default=default(None), help="run-all: start at this stage")
    common.add_argument("--verbose", action="store_true", default=default(False))
    return common


def build_parser():
    common = common_options(top_level=False)
    parser = argparse.ArgumentParser(
        prog="stdx",
        parents=[common_options(top_level=True)],
        description="Extract one evidence-backed coding standard from several repos.",
    )
    parser.add_argument("--version", action="version", version=f"stdx {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)
    for stage in STAGES + ["validate"]:
        sub.add_parser(stage, parents=[common], help=f"run the {stage} stage")
    run = sub.add_parser("run", parents=[common], help="run one stage by name")
    run.add_argument("--stage", required=True, choices=STAGES + ["validate"])
    sub.add_parser("run-all", parents=[common], help="run every stage in order, stopping at checkpoints")
    sub.add_parser("resume", parents=[common], help="same as run-all; finished model calls are never repeated")
    sub.add_parser("status", parents=[common], help="show what exists in the working directory")
    sub.add_parser("check", parents=[common], help="validate working files against the schemas")
    approve = sub.add_parser("approve", parents=[common], help="approve a checkpoint")
    approve.add_argument("checkpoint", choices=["A", "B", "C"])
    reask = sub.add_parser("reask", parents=[common], help="forget one stored model answer so it is asked again")
    reask.add_argument("call_id", help="for example c-0123456789ab")
    audit = sub.add_parser("audit-sample", parents=[common], help="write model answers to hand-check")
    audit.add_argument("-n", type=int, default=30)
    policy_init = sub.add_parser("policy-init", parents=[common], help="create pending owner-review rules from tallies")
    policy_init.add_argument("--rules", help="output policy JSON path")
    policy_check = sub.add_parser("policy-check", parents=[common], help="validate a policy JSON file")
    policy_check.add_argument("--rules", help="policy JSON path")
    policy_render = sub.add_parser("policy-render", parents=[common], help="render accepted policy and agent guidance")
    policy_render.add_argument("--rules", help="policy JSON path")
    conform_cmd = sub.add_parser("conform", parents=[common], help="check a repository against approved policy checks")
    conform_cmd.add_argument("--rules", help="policy JSON path")
    conform_cmd.add_argument("--target-repo", required=True, help="repository directory to inspect")
    evaluate = sub.add_parser("evaluate", parents=[common], help="score reviewed raw-answer fixtures; no model call")
    evaluate.add_argument("--fixtures", required=True, help="reviewed JSONL answer cases")
    seed_compare = sub.add_parser("seed-compare", parents=[common], help="compare findings across separate seeded runs")
    seed_compare.add_argument("--workdirs", nargs="+", required=True, help="completed work directories, one per seed")
    init = sub.add_parser("init", help="write an example config")
    init.add_argument("path", nargs="?", default="stdx.toml")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "init":
        return cmd_init(args)
    if args.command == "evaluate":
        return cmd_evaluate(args)
    if args.command == "seed-compare":
        return cmd_seed_compare(args)
    util.VERBOSE = args.verbose
    cfg = load_config(args.config)
    workdir = Path(args.workdir) if args.workdir else Path(args.config).resolve().parent / cfg["workdir"]
    ctx = Ctx(cfg, workdir)
    if args.command in ("run-all", "resume"):
        return cmd_run_all(ctx, args)
    if args.command == "status":
        return cmd_status(ctx, args)
    if args.command == "approve":
        return cmd_approve(ctx, args)
    if args.command == "reask":
        return cmd_reask(ctx, args)
    if args.command == "audit-sample":
        return cmd_audit_sample(ctx, args)
    if args.command == "policy-init":
        return cmd_policy_init(ctx, args)
    if args.command == "policy-check":
        return cmd_policy_check(ctx, args)
    if args.command == "policy-render":
        return cmd_policy_render(ctx, args)
    if args.command == "conform":
        return cmd_conform(ctx, args)
    if args.command == "check":
        return EXIT_CHECK if run_check(ctx) else 0
    stage = args.stage if args.command == "run" else args.command
    summary = run_stage(ctx, stage, args)
    print(summary)
    return stage_exit(ctx, stage, summary, args)


if __name__ == "__main__":
    sys.exit(main())
