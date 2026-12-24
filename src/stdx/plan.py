"""Stage 3. Plan: draw the sample, cut it into units, pack batches and write one call per batch and lens."""

import math
import random
from collections import Counter, defaultdict
from pathlib import Path

from .config import PROMPT_OVERHEAD
from .inventory import in_scope, load_inventories
from .languages import chunk, has_inner_tests, test_spans
from .measure import is_script_measured
from .model import check_fits, model_fingerprint
from .prompts import render_observe
from .util import (
    est_tokens,
    log,
    read_jsonl,
    read_text,
    safe_read_text,
    sha256_file,
    short_hash,
    split_lines,
    window_chunks,
    write_jsonl,
    write_text,
)

GROUP_APPLIES = {
    "src": ("src", "any"),
    "test": ("test", "any"),
    "doc": ("src", "test", "any", "repo"),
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


def pick_chunks(spans, limit, seed):
    """Return the chunks of one file that are read: the first, and a seeded choice of the others, in order."""
    rest = spans[1:]
    random.Random(seed).shuffle(rest)
    return spans[:1] + sorted(rest[: limit - 1])


def units_for_file(ctx, inv, f, round2):
    """One unit for a small file; up to max_chunks_per_file units for a large one.

    A test module written inside a source file becomes units of its own with the role 'test', so
    the questions about tests are asked of it and the questions about source code are not. Such a
    file gives up to max_chunks_per_file units of each kind.
    """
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

    def unit(start, end, header_end, tokens, role):
        unit_id = "u-" + short_hash(inv["repo"], f["path"], start, end, f["sha256"])
        return {
            **base,
            "role": role,
            "unit_id": unit_id,
            "start": start,
            "end": end,
            "header_end": header_end,
            "tokens": tokens,
        }

    text, inner = None, []
    if f["role"] != "test" and has_inner_tests(f["lang"]):
        text = safe_read_text(inv["path"], f["path"]) or ""
        inner = test_spans(f["lang"], text)
    if f["tokens"] <= call["max_unit_tokens"] and not inner:
        return [unit(1, f["lines"], 0, f["tokens"], f["role"])]
    if text is None:
        text = safe_read_text(inv["path"], f["path"]) or ""
    lines = split_lines(text)
    header_end, spans = chunk(f["lang"], text, call["max_unit_tokens"]) or (
        0,
        window_chunks(lines, call["max_unit_tokens"]),
    )

    def is_test(span):
        """True when every line of the chunk that is not blank lies inside a test module."""
        rows = [n for n in range(span[0], span[1] + 1) if lines[n - 1].strip()]
        return bool(rows) and all(any(first <= n <= last for first, last in inner) for n in rows)

    limit, chunk_seed = ctx.cfg["sample"]["max_chunks_per_file"], f"{seed}:{inv['repo']}:{f['path']}:chunks"
    tests = [span for span in spans if is_test(span)]
    keep = pick_chunks([span for span in spans if span not in tests], limit, chunk_seed)
    keep += pick_chunks(tests, limit, chunk_seed + ":tests")
    out = []
    for start, end in sorted(keep):
        shown = lines[start - 1 : end] + (lines[:header_end] if start > header_end else [])
        role = "test" if (start, end) in tests else f["role"]
        out.append(unit(start, end, header_end if start > header_end else 0, est_tokens("\n".join(shown)), role))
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
                    "end": len(split_lines(text)),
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


def questions_for(ctx, lang, group, lens, round_, present=None):
    """Questions one call asks: right lens, right round, right unit kind, and not already script-measured.

    present names the languages the run reads. A document is asked a language pack's questions only
    when the run reads that language: a Python team's contributor guide states no Go rules.
    """
    out = []
    for q in ctx.questions:
        promoted = q["id"].startswith("X-")
        if q["lens"] != lens or promoted != (round_ == 2):
            continue
        if q["applies_to"] not in GROUP_APPLIES[group]:
            continue
        if group == "doc":
            if promoted or (q["lang"] and present is not None and q["lang"] not in present):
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
    asked_of = model_fingerprint(ctx.cfg)
    present = {unit["lang"] for unit in units}
    calls = []
    for (repo, lang, group), batch in make_batches(units, call_cfg):
        for lens in ctx.cfg["lenses"]:
            questions = questions_for(ctx, lang, group, lens, round_, present)
            step = call_cfg["max_questions"]
            for i in range(0, len(questions), step):
                asked = questions[i : i + step]
                qids = [q["id"] for q in asked]
                wording = short_hash(*(f"{q['question']}|{q['options']}|{q['absent']}" for q in asked))
                unit_ids = [u["unit_id"] for u in batch]
                calls.append(
                    {
                        "call_id": "c-"
                        + short_hash(
                            "observe", round_, lens, ",".join(unit_ids), ",".join(qids), version, wording, asked_of
                        ),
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


def largest_prompt(ctx, units, calls):
    """Return (token estimate, call) for the biggest assembled observe prompt, or (0, None) with no calls.

    Every prompt is built and measured, so a call that cannot fit the model's window stops the plan
    with advice before anything is sent.
    """
    by_id = {u["unit_id"]: u for u in units}
    questions = {q["id"]: q for q in ctx.questions}
    largest = (0, None)
    for call in calls:
        system, user, _, _ = render_observe(
            ctx, call, [by_id[u] for u in call["units"]], [questions[q] for q in call["qids"]]
        )
        size = check_fits(ctx, f"plan: call {call['call_id']} ({call['repo']}, {call['lens']})", system, user)
        if size > largest[0]:
            largest = (size, call)
    return largest


def write_checkpoint_a(ctx, inventories, languages, sampled, units, calls, largest):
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
    links = [f"{inv['repo']} ({inv['skipped_links']})" for inv in inventories if inv.get("skipped_links")]
    if links:
        lines += ["", "Symbolic links are never followed or read. Skipped: " + ", ".join(links) + "."]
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
        _window_line(ctx, largest),
        "",
        "Round 2, clustering, avoid checks and drafting usually add 20 to 35 percent.",
        "",
    ]
    write_text(ctx.p("checkpoints/A_review.md"), "\n".join(lines))


def _window_line(ctx, largest):
    """One Checkpoint A line: the biggest call and whether it is known to fit the model's window."""
    size, call = largest
    if call is None:
        return "- Largest call: none planned."
    cfg = ctx.cfg["call"]
    need = size + cfg["max_output_tokens"] + cfg["reasoning_tokens"]
    text = (
        f"- Largest call: about {size:,} prompt tokens ({call['repo']}, {call['lens']}); with the answer and "
        f"thinking allowances it needs about {need:,}."
    )
    window = ctx.cfg["model"]["context_tokens"]
    if window:
        return f"{text} model.context_tokens is {window:,}, so every call fits."
    return (
        f"{text} model.context_tokens is not set, so nothing checks this against your model's window. "
        "Set it in the config."
    )


def run_plan(ctx, dry_run=False):
    inventories = load_inventories(ctx)
    languages = active_languages(ctx, inventories)
    if not languages:
        raise SystemExit("no language has enough in-scope files; lower min_files_per_language or list languages")
    units, sampled = build_units(ctx, inventories, languages)
    calls = make_calls(ctx, units, 1)
    largest = largest_prompt(ctx, units, calls)
    summary = {
        "languages": languages,
        "units": len(units),
        "calls": len(calls),
        "tokens": sum(c["tokens"] for c in calls),
        "largest_prompt_tokens": largest[0],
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
    write_checkpoint_a(ctx, inventories, languages, sampled, units, calls, largest)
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
