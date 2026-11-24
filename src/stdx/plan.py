"""Stage 3. Plan: draw the sample, cut it into units, pack batches and write one call per batch and lens."""

import math
import random
from collections import Counter, defaultdict
from pathlib import Path

from .inventory import in_scope, load_inventories
from .lang_python import chunk_python
from .measure import is_script_measured
from .util import (
    est_tokens,
    log,
    read_jsonl,
    read_text,
    sha256_file,
    short_hash,
    window_chunks,
    write_jsonl,
    write_text,
)

PROMPT_OVERHEAD = 1200  # tokens of instructions and questions around the code in one call
GROUP_APPLIES = {
    "src": ("src", "any"),
    "test": ("test", "any"),
    "doc": ("src", "test", "any"),
    "outline": ("outline",),
}


def active_languages(ctx, inventories):
    """Languages the run covers: the configured list, or every language with enough in-scope files."""
    if ctx.cfg["languages"]:
        return sorted(ctx.cfg["languages"])
    counts = Counter(f["lang"] for inv in inventories for f in in_scope(inv) if f["lang"] != "doc")
    return sorted(lang for lang, n in counts.items() if n >= ctx.cfg["min_files_per_language"])


def sample_files(ctx, inv, lang):
    """Stratified, seeded sample of one repo's files in one language."""
    sample, seed = ctx.cfg["sample"], ctx.cfg["seed"]
    pool = in_scope(inv, lang)
    by_role = defaultdict(list)
    for f in pool:
        by_role[f["role"]].append(f)
    strata = [role for role in sample["strata"] if by_role.get(role)]
    pool_size = sum(len(by_role[role]) for role in strata)
    total = sample["files_per_repo_per_language"]
    chosen = {}
    for role in strata:
        files = sorted(by_role[role], key=lambda f: f["path"])
        if pool_size <= total:
            quota = len(files)
        else:
            quota = max(min(3, len(files)), round(total * len(files) / pool_size))
        random.Random(f"{seed}:{inv['repo']}:{lang}:{role}").shuffle(files)
        for f in files[:quota]:
            chosen[f["path"]] = f
    # every configured area gets a minimum presence, so rare but important code is not missed
    for area in sorted(ctx.cfg["areas"]):
        files = sorted((f for f in pool if area in f["areas"] and f["role"] in strata), key=lambda f: f["path"])
        random.Random(f"{seed}:{inv['repo']}:{lang}:area:{area}").shuffle(files)
        have = sum(1 for f in chosen.values() if area in f["areas"])
        for f in files:
            if have >= sample["min_per_area"]:
                break
            if f["path"] not in chosen:
                chosen[f["path"]] = f
                have += 1
    return [chosen[path] for path in sorted(chosen)]


def units_for_file(ctx, inv, f, round2):
    """One unit for a small file; up to max_chunks_per_file units for a large one."""
    call, seed = ctx.cfg["call"], ctx.cfg["seed"]
    base = {
        "repo": inv["repo"],
        "tier": inv["tier"],
        "path": f["path"],
        "lang": f["lang"],
        "role": f["role"],
        "sha256": f["sha256"],
        "areas": f.get("areas", []),
        "round2": round2,
    }

    def unit(start, end, header_end, tokens):
        unit_id = "u-" + short_hash(inv["repo"], f["path"], start, end, f["sha256"])
        return {**base, "unit_id": unit_id, "start": start, "end": end, "header_end": header_end, "tokens": tokens}

    if f["tokens"] <= call["max_unit_tokens"]:
        return [unit(1, f["lines"], 0, f["tokens"])]
    text = read_text(Path(inv["path"]) / f["path"])
    lines = text.splitlines()
    if f["lang"] == "python":
        header_end, spans = chunk_python(text, call["max_unit_tokens"])
    else:
        header_end, spans = 0, window_chunks(lines, call["max_unit_tokens"])
    keep = spans[:1]
    rest = spans[1:]
    random.Random(f"{seed}:{inv['repo']}:{f['path']}:chunks").shuffle(rest)
    keep += sorted(rest[: ctx.cfg["sample"]["max_chunks_per_file"] - 1])
    out = []
    for start, end in keep:
        shown = lines[start - 1 : end] + (lines[:header_end] if start > header_end else [])
        out.append(unit(start, end, header_end if start > header_end else 0, est_tokens("\n".join(shown))))
    return out


def build_units(ctx, inventories, languages):
    units, sampled = [], Counter()
    seed, fraction = ctx.cfg["seed"], ctx.cfg["sample"]["round2_fraction"]
    for inv in inventories:
        for lang in languages:
            files = sample_files(ctx, inv, lang)
            order = [f["path"] for f in files]
            random.Random(f"{seed}:{inv['repo']}:{lang}:round2").shuffle(order)
            in_round2 = set(order[: math.ceil(len(order) * fraction)])
            for f in files:
                units += units_for_file(ctx, inv, f, f["path"] in in_round2)
            sampled[(inv["repo"], lang)] = len(files)
        for f in in_scope(inv, "doc"):
            units += units_for_file(ctx, inv, f, False)
        outline = ctx.p(f"plan/outline/{inv['repo']}.txt")
        if outline.exists():
            text = read_text(outline)
            units.append(
                {
                    "unit_id": "u-" + short_hash(inv["repo"], "@outline", sha256_file(outline)),
                    "repo": inv["repo"],
                    "tier": inv["tier"],
                    "path": "@outline",
                    "lang": "all",
                    "role": "outline",
                    "sha256": sha256_file(outline),
                    "areas": [],
                    "round2": False,
                    "start": 1,
                    "end": len(text.splitlines()),
                    "header_end": 0,
                    "tokens": est_tokens(text),
                }
            )
    return units, sampled


def group_of(unit):
    return unit["role"] if unit["role"] in ("test", "doc", "outline") else "src"


def make_batches(units, call):
    """Pack units of the same repo, language and role group into batches within the call budget."""
    groups = defaultdict(list)
    for unit in units:
        groups[(unit["repo"], unit["lang"], group_of(unit))].append(unit)
    for key in sorted(groups):
        current, tokens = [], 0
        for unit in sorted(groups[key], key=lambda u: (u["path"], u["start"])):
            if current and (len(current) >= call["max_units"] or tokens + unit["tokens"] > call["code_tokens"]):
                yield key, current
                current, tokens = [], 0
            current.append(unit)
            tokens += unit["tokens"]
        if current:
            yield key, current


def questions_for(ctx, lang, group, lens, round_):
    """Questions one call asks: right lens, right round, right unit kind, and not already script-measured."""
    out = []
    for q in ctx.questions:
        promoted = q["id"].startswith("X-")
        if q["lens"] != lens or promoted != (round_ == 2):
            continue
        if q["applies_to"] not in GROUP_APPLIES[group]:
            continue
        if group == "doc":
            if promoted:
                continue
        elif (q["lang"] and q["lang"] != lang) or is_script_measured(q, lang):
            continue
        out.append(q)
    return out


def make_calls(ctx, units, round_):
    call_cfg = ctx.cfg["call"]
    version = short_hash(
        *(ctx.prompt(n) for n in ("observe_system", "observe_user", "observe_closing_code", "observe_closing_doc"))
    )
    calls = []
    for (repo, lang, group), batch in make_batches(units, call_cfg):
        for lens in ctx.cfg["lenses"]:
            questions = questions_for(ctx, lang, group, lens, round_)
            step = call_cfg["max_questions"]
            for i in range(0, len(questions), step):
                qids = [q["id"] for q in questions[i : i + step]]
                unit_ids = [u["unit_id"] for u in batch]
                calls.append(
                    {
                        "call_id": "c-"
                        + short_hash("observe", round_, lens, ",".join(unit_ids), ",".join(qids), version),
                        "stage": "observe",
                        "round": round_,
                        "lens": lens,
                        "repo": repo,
                        "lang": lang,
                        "role": group,
                        "units": unit_ids,
                        "qids": qids,
                        "parent": None,
                        "tokens": sum(u["tokens"] for u in batch) + PROMPT_OVERHEAD,
                    }
                )
    return calls


def write_checkpoint_a(ctx, inventories, languages, sampled, units, calls):
    lines = ["# Checkpoint A: review before any model call", ""]
    lines += ["Check three things, then run `stdx approve A`.", ""]
    lines += [
        "## 1. Scope",
        "",
        "| Repo | Tier | Commit | Dirty | In scope | Excluded (reason: count) |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for inv in inventories:
        reasons = Counter(f["status"].split(":", 1)[1] for f in inv["files"] if f["status"] != "in")
        reason_text = ", ".join(f"{r}: {n}" for r, n in sorted(reasons.items())) or "none"
        lines.append(
            f"| {inv['repo']} | {inv['tier']} | {inv['commit'][:12]} | {'yes' if inv['dirty'] else 'no'} | "
            f"{len(in_scope(inv))} | {reason_text} |"
        )
    lines += ["", f"Languages covered: {', '.join(languages) or 'none'}.", ""]
    skipped = Counter(
        f["lang"] for inv in inventories for f in in_scope(inv) if f["lang"] not in languages and f["lang"] != "doc"
    )
    if skipped:
        lines += [
            "Languages left out for too few files: "
            + ", ".join(f"{l} ({n})" for l, n in sorted(skipped.items()))
            + ". List a language under `languages` in the config to force it in.",
            "",
        ]
    lines += ["## 2. Sample", "", "| Repo | Language | Files sampled | Files in scope |", "| --- | --- | --- | --- |"]
    for inv in inventories:
        for lang in languages:
            lines.append(f"| {inv['repo']} | {lang} | {sampled[(inv['repo'], lang)]} | {len(in_scope(inv, lang))} |")
    tokens = sum(c["tokens"] for c in calls)
    per_lens = Counter(c["lens"] for c in calls)
    lines += [
        "",
        "## 3. Cost",
        "",
        f"- Units: {len(units)}",
        f"- Round 1 model calls: {len(calls)}",
        f"- Estimated input tokens: {tokens:,}",
        "- Calls per lens: " + ", ".join(f"{lens} {n}" for lens, n in sorted(per_lens.items())),
        "",
        "Round 2, clustering, avoid checks and drafting usually add 20 to 35 percent.",
        "",
    ]
    write_text(ctx.p("checkpoints/A_review.md"), "\n".join(lines))


def run_plan(ctx, dry_run=False):
    inventories = load_inventories(ctx)
    languages = active_languages(ctx, inventories)
    if not languages:
        raise SystemExit("no language has enough in-scope files; lower min_files_per_language or list languages")
    units, sampled = build_units(ctx, inventories, languages)
    calls = make_calls(ctx, units, 1)
    summary = {
        "languages": languages,
        "units": len(units),
        "calls": len(calls),
        "tokens": sum(c["tokens"] for c in calls),
    }
    log(f"plan: {len(units)} units, {len(calls)} round-1 calls, about {summary['tokens']:,} input tokens")
    if dry_run:
        return summary
    # keep retry and round-2 calls made by later stages; their ids are deterministic
    kept = [c for c in read_jsonl(ctx.p("plan/calls.jsonl")) if c["round"] == 2 or c["parent"]]
    known = {u["unit_id"] for u in units}
    kept = [c for c in kept if all(u in known for u in c["units"])]
    write_jsonl(ctx.p("plan/units.jsonl"), units)
    write_jsonl(ctx.p("plan/calls.jsonl"), calls + kept)
    write_checkpoint_a(ctx, inventories, languages, sampled, units, calls)
    return summary


def plan_round2(ctx):
    """Add round-2 calls: promoted questions over the units flagged for round 2."""
    units = [u for u in read_jsonl(ctx.p("plan/units.jsonl")) if u["round2"]]
    calls = make_calls(ctx, units, 2)
    old = [c for c in read_jsonl(ctx.p("plan/calls.jsonl")) if c["round"] != 2]
    retries = [
        c
        for c in read_jsonl(ctx.p("plan/calls.jsonl"))
        if c["round"] == 2 and c["parent"] and c["parent"] in {x["call_id"] for x in calls}
    ]
    write_jsonl(ctx.p("plan/calls.jsonl"), old + calls + retries)
    return len(calls)
