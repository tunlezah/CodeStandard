"""Command line for stdx. Every stage can be run alone; run-all runs them in order and stops at checkpoints."""

import argparse
import csv
import getpass
import random
import shutil
import sys
from pathlib import Path

from . import __version__, util
from .avoid import run_avoid
from .cluster import run_cluster, run_promote
from .config import PACKAGE_DIR, Ctx, load_config
from .draft import run_draft
from .inventory import run_inventory
from .measure import run_measure
from .observe import rebuild, run_observe
from .plan import run_plan
from .prompts import file_lines
from .render import run_render
from .schema import run_check
from .tally import run_tally
from .util import log, now_iso, read_jsonl, write_text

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
# a checkpoint must be approved before the stage it guards may run
CHECKPOINT_BEFORE = {"observe-r1": "A", "draft": "B"}
EXIT_REJECTS, EXIT_CHECKPOINT, EXIT_WAITING, EXIT_CHECK = 3, 10, 11, 4


def run_stage(ctx, stage, args):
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


def cmd_audit_sample(ctx, args):
    """Write a random sample of accepted model answers with their code line, for hand-checking in the pilot."""
    questions = {q["id"]: q for q in ctx.questions}
    answers = [a for a in read_jsonl(ctx.p("obs/answers.jsonl")) if a["source"] == "model" and a["line"] > 0]
    random.Random(ctx.cfg["seed"]).shuffle(answers)
    path = ctx.p("out/audit_sample.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["repo", "path", "line", "code", "question", "answer", "correct (y/n)"])
        for a in answers[: args.n]:
            lines = file_lines(ctx, a["repo"], a["path"])
            code = lines[a["line"] - 1].strip() if a["line"] <= len(lines) else ""
            writer.writerow([a["repo"], a["path"], a["line"], code, questions[a["qid"]]["question"], a["option"], ""])
    log(f"audit sample: {min(args.n, len(answers))} answers written to {path}")
    return 0


def cmd_init(args):
    target = Path(args.path)
    if target.exists():
        raise SystemExit(f"{target} already exists")
    shutil.copy(PACKAGE_DIR / "data" / "stdx.example.toml", target)
    log(f"wrote {target}; edit it, then run 'stdx --config {target} run-all'")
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
        help="plan and observe: report what would be sent, send nothing",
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
    audit = sub.add_parser("audit-sample", parents=[common], help="write model answers to hand-check")
    audit.add_argument("-n", type=int, default=30)
    init = sub.add_parser("init", help="write an example config")
    init.add_argument("path", nargs="?", default="stdx.toml")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command == "init":
        return cmd_init(args)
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
    if args.command == "audit-sample":
        return cmd_audit_sample(ctx, args)
    if args.command == "check":
        return EXIT_CHECK if run_check(ctx) else 0
    stage = args.stage if args.command == "run" else args.command
    summary = run_stage(ctx, stage, args)
    print(summary)
    return stage_exit(ctx, stage, summary, args)


if __name__ == "__main__":
    sys.exit(main())
