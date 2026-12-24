"""Stage 10. Avoid: find what the team stays away from, and prove each absence by searching every file."""

import csv
import json
import re
from collections import defaultdict

from .inventory import in_scope, load_inventories
from .languages import masked_lines
from .measure import comment_prefixes
from .model import cached_complete, make_model
from .parse import parse_avoid_blocks, pattern_problem
from .plan import active_languages
from .tally import RESOLUTIONS, decided_tallies, load_decisions, rule_items
from .util import any_glob, fill, log, read_jsonl, safe_read_text, split_lines, write_jsonl, write_text

JUSTIFY = re.compile(r"(safety|security|nosec|noqa|nolint|justif|intentional|deliberate|because|reason)", re.I)


def load_seeds(ctx):
    """Return the rows of the config's avoid_seeds.csv, constructs the team has banned, with search patterns;
    none when the config names no such file."""
    path = ctx.seeds_path
    if path is None or not path.exists():
        return []
    out = []
    with open(path, newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            out.append(
                {
                    "id": row["id"],
                    "source": "seed",
                    "lang": row["lang"],
                    "what": row["what"],
                    "pattern": row["pattern"],
                    "example": row["example"],
                    "severity": row.get("severity", ""),
                    "allowed_in": [g for g in (row.get("allowed_in") or "").split(";") if g],
                    "scope": row.get("scope") or "code",
                    "basis": row.get("note") or "seed list",
                }
            )
    return out


def propose(ctx, model, lang, tallies, declared, existing):
    """Ask the model (prompt P3) for constructs this team probably avoids in one language."""
    entries = {**tallies["languages"].get("all", {}), **tallies["languages"].get(lang, {})}
    practices = [
        f"- {e['question']}: {e['winner']} ({e['standing']})"
        for e in entries.values()
        if e["standing"] in ("consensus", "majority", "decided")
    ]
    if not practices and not declared:
        log(f"avoid: nothing measured or declared for {lang}, so the model is not asked to propose anything")
        return []
    user = fill(
        ctx.prompt("avoid_user"),
        lang=lang,
        practices="\n".join(practices) or "- (none measured)",
        declared="\n".join(f"- {d}" for d in declared) or "- (none found)",
        existing="\n".join(f"- {e}" for e in existing) or "- (none)",
    )
    raw = cached_complete(ctx, model, "avoid", ctx.prompt("avoid_system"), user, {"lang": lang})
    if raw is None:
        return None
    return [
        {
            "source": "model",
            "lang": lang,
            "what": b["candidate"],
            "pattern": b["pattern"],
            "example": b["example"],
            "severity": "",
            "allowed_in": [],
            "scope": "code",
            "basis": b.get("basis", ""),
        }
        for b in parse_avoid_blocks(raw)
    ]


def search(ctx, inventories, candidates):
    """Run every usable pattern over every in-scope file of its language. Returns {candidate id: [hits]}."""
    hits = defaultdict(list)
    searched = defaultdict(int)
    compiled = [(c, re.compile(c["pattern"])) for c in candidates]
    for inv in inventories:
        for f in in_scope(inv):
            relevant = [(c, rx) for c, rx in compiled if c["lang"] in ("", f["lang"])]
            if f["lang"] == "doc" or not relevant:
                continue
            text = safe_read_text(inv["path"], f["path"]) or ""
            raw = split_lines(text)
            masked = masked_lines(f["lang"], text)
            prefixes = comment_prefixes(f["lang"])
            for c, rx in relevant:
                if inv["tier"] == "production":
                    searched[c["id"]] += 1
                for number, line in enumerate(raw, 1):
                    if c["scope"] == "code":
                        if masked is not None:
                            line = masked[number - 1] if number <= len(masked) else line
                        elif line.strip().startswith(prefixes):
                            continue  # no lexer for this language: only whole-line comments are skipped
                    if not rx.search(line):
                        continue
                    nearby = " ".join(raw[max(0, number - 2) : number])
                    has_comment = any(p in nearby for p in prefixes)
                    hits[c["id"]].append(
                        {
                            "repo": inv["repo"],
                            "tier": inv["tier"],
                            "path": f["path"],
                            "line": number,
                            "text": raw[number - 1].strip()[:160],
                            "allowed": any_glob(f["path"], c["allowed_in"]),
                            "justified": bool(has_comment and JUSTIFY.search(nearby)),
                        }
                    )
    return hits, searched


def label(candidate, hits, rare_max):
    production = [h for h in hits if h["tier"] == "production" and not h["allowed"]]
    files = {(h["repo"], h["path"]) for h in production}
    if candidate["source"] == "seed":
        return "Prohibited (declared)", production
    if not files:
        return "Not used (verified)", production
    if len(files) <= rare_max:
        return "Rare (exceptions listed)", production
    return "Dropped", production


def losing_options(ctx, tallies, rare_max):
    """For settled questions, the options that almost never appear in the sample."""
    questions = {q["id"]: q for q in ctx.questions}
    out = []
    for item in rule_items(ctx, tallies):
        q = questions[item["qid"]]
        if item["standing"] != "consensus" or item["qid"].startswith("X-"):
            continue
        counts = defaultdict(float)
        for entry in item["members"].values():
            for summary in entry["per_repo"].values():
                for option, weight in summary["options"].items():
                    counts[option] += weight
        skip = {item["winner"], "other", *q["absent"]}  # 'not there' is not something one can avoid
        rare = [o for o in q["options"] if o not in skip and counts[o] <= rare_max]
        if rare:
            seen = ", ".join(f"{o} ({counts[o]:g})" for o in rare)
            out.append(
                {
                    "id": f"L-{item['scope']}-{item['qid']}",
                    "source": "losing",
                    "lang": item["scope"],
                    "question": q["question"],
                    "winner": item["winner"],
                    "rare": seen,
                    "what": f"{q['question']} Rarely or never: {seen}",
                    "label": "Rarely used (sampled)",
                    "basis": f"{item['qid']} is settled on {item['winner']}",
                    "severity": "",
                    "pattern": "",
                    "files_searched": 0,
                    "production_hits": 0,
                    "production_files": 0,
                    "research_hits": 0,
                    "allowed_hits": 0,
                    "exceptions": [],
                }
            )
    return out


def write_checkpoint_b(ctx, tallies, verified):
    """A review sheet listing everything a person should decide before drafting."""
    lines = [
        "# Checkpoint B: decisions before drafting",
        "",
        "Record decisions in `checkpoints/decisions.toml`, then run `stdx approve B`.",
        "`checkpoints/decisions.template.toml` holds each one below, commented out, with the values it takes.",
        "Every key below is ready to paste. Leave an item out to accept what the data shows.",
        "",
        "## 1. Open decisions (repos are split)",
        "",
    ]
    for lang, entries in sorted(tallies["languages"].items()):
        for qid, e in sorted(entries.items()):
            if e["standing"] != "split":
                continue
            per = "; ".join(f"{r}: {s['top']} ({s['share']:.0%})" for r, s in sorted(e["per_repo"].items()))
            lines += [
                f"- `[rules.\"{lang}:{qid}\"]` {e['question']} {per}",
                '  - settle it with `winner = "<option>"` and optionally `why = "..."`, or leave it open',
            ]
    lines += ["", "## 2. Declared but not followed", ""]
    for c in tallies["declared_conflicts"]:
        observed = ", ".join(f"{lang}: {opt}" for lang, opt in sorted(c["observed"].items()))
        lines += [
            f"- `[declared.\"{c['key']}\"]` {c['question']} "
            f"Declared {c['declared']} at {c['source']}; code does {observed}.",
            "  - set `resolution` to one of: keep rule and fix code, update rule, restrict rule scope, "
            "mark as aspirational, remove rule, keep as exception",
        ]
    lines += [
        "",
        "## 3. Absences to confirm",
        "",
        "Absence is not intent. Confirm only the ones the team avoids on purpose.",
        "",
    ]
    for v in verified:
        if v["label"] in ("Not used (verified)", "Rare (exceptions listed)"):
            lines.append(
                f"- `[avoid.\"{v['id']}\"]` {v['what']} ({v['label']}): set `confirmed = true` or `drop = true`"
            )
    lines += [
        "",
        "## 4. Any rule you do not want stated",
        "",
        'Add `[rules."<language>:<question id>"]` with `drop = true`. This also removes near-duplicates.',
        "",
    ]
    write_text(ctx.p("checkpoints/B_review.md"), "\n".join(lines))
    write_text(ctx.p("checkpoints/decisions.template.toml"), decisions_template(ctx, tallies, verified))


def decisions_template(ctx, tallies, verified):
    """Return a decisions.toml with every Checkpoint B decision written out and commented, the values it takes
    beside it. A choice is left as CHOOSE, so a line uncommented and not filled in is refused, not applied."""
    options = {q["id"]: q["options"] for q in ctx.questions}
    lines = [
        "# Checkpoint B decisions. checkpoints/B_review.md explains each item. Copy this file to decisions.toml,",
        '# remove the "# " before each decision you make, replace CHOOSE, then run `stdx approve B`.',
        "# Whatever stays a comment accepts what the data shows.",
        "",
        "# 1. Open decisions (repos are split)",
    ]
    for lang, entries in sorted(tallies["languages"].items()):
        for qid, e in sorted(entries.items()):
            if e["standing"] == "split":
                lines += [
                    "",
                    f"# {e['question']} Options: {', '.join(options.get(qid, []))}.",
                    f"# [rules.{json.dumps(f'{lang}:{qid}')}]",
                    '# winner = "CHOOSE"',
                    '# why = ""',
                ]
    lines += ["", "# 2. Declared but not followed. Resolutions:", *(f"#    {r}" for r in RESOLUTIONS)]
    for c in tallies["declared_conflicts"]:
        lines += [
            "",
            f"# {c['question']} Declared {c['declared']} at {c['source']}.",
            f"# [declared.{json.dumps(c['key'])}]",
            '# resolution = "CHOOSE"',
        ]
    lines += ["", "# 3. Absences to confirm: set confirmed = true, or drop = true to leave one out."]
    for v in verified:
        if v["label"] in ("Not used (verified)", "Rare (exceptions listed)"):
            lines += ["", f"# {v['what']}: {v['label']}", f"# [avoid.{json.dumps(v['id'])}]", "# confirmed = true"]
    lines += [
        "",
        '# 4. To leave any rule out of the standard, add [rules."<language>:<question id>"] with drop = true.',
        "",
    ]
    return "\n".join(lines)


def run_avoid(ctx):
    th = ctx.cfg["thresholds"]
    inventories = load_inventories(ctx)
    tallies = decided_tallies(ctx)
    notes = read_jsonl(ctx.p("obs/notes.jsonl"))
    clusters = read_jsonl(ctx.p("clusters/clusters.jsonl"))
    declared_groups = [c for c in clusters if c["kind"] == "avoid" and c["statement"] != "MISC"]
    by_note = {n["note_id"]: n for n in notes}

    languages = active_languages(ctx, inventories)
    candidates = [c for c in load_seeds(ctx) if c["lang"] in ("", *languages)]
    model = make_model(ctx)
    for lang in languages:
        existing = [c["what"] for c in candidates if c["lang"] in ("", lang)]
        proposed = propose(ctx, model, lang, tallies, [c["statement"] for c in declared_groups], existing)
        if proposed is None:
            return {"waiting": 1}
        for p in proposed:
            if any(c["pattern"] == p["pattern"] and c["lang"] in ("", lang) for c in candidates):
                continue  # already on the list under another name
            p["id"] = f"A-{sum(1 for c in candidates if c['source'] == 'model') + 1:03d}"
            candidates.append(p)
    for c in candidates:
        c["problem"] = pattern_problem(c["pattern"], c["example"])
    write_jsonl(ctx.p("avoid/candidates.jsonl"), candidates)

    usable = [c for c in candidates if not c["problem"]]
    hits, searched = search(ctx, inventories, usable)
    verified = []
    for c in usable:
        tag, production = label(c, hits[c["id"]], th["rare_max_files"])
        verified.append(
            {
                "id": c["id"],
                "source": c["source"],
                "lang": c["lang"] or "all",
                "what": c["what"],
                "label": tag,
                "basis": c["basis"],
                "severity": c["severity"],
                "pattern": c["pattern"],
                "files_searched": searched[c["id"]],
                "production_hits": len(production),
                "production_files": len({(h["repo"], h["path"]) for h in production}),
                "research_hits": sum(1 for h in hits[c["id"]] if h["tier"] == "research"),
                "allowed_hits": sum(1 for h in hits[c["id"]] if h["allowed"]),
                "exceptions": production[:20],
            }
        )
    for number, group in enumerate(declared_groups, 1):
        members = [by_note[i] for i in group["note_ids"] if i in by_note]
        verified.append(
            {
                "id": f"D-{number:03d}",
                "source": "declared",
                "lang": "all",
                "what": group["statement"],
                "label": "Prohibited (declared)",
                "severity": "",
                "pattern": "",
                "basis": "; ".join(f"{n['repo']}/{n['path']}:{n['line']}" for n in members[:3]),
                "files_searched": 0,
                "production_hits": 0,
                "production_files": 0,
                "research_hits": 0,
                "allowed_hits": 0,
                "exceptions": [],
            }
        )
    verified += losing_options(ctx, tallies, th["rare_max_files"])
    write_jsonl(ctx.p("avoid/verified.jsonl"), verified)
    write_checkpoint_b(ctx, tallies, verified)
    rejected = sum(1 for c in candidates if c["problem"])
    log(f"avoid: {len(verified)} items, {rejected} patterns failed their self-test")
    return {"items": len(verified), "patterns_rejected": rejected}


def decided_avoid(ctx):
    """Verified avoid items with Checkpoint B decisions applied."""
    decisions = load_decisions(ctx)["avoid"]
    out = []
    for item in read_jsonl(ctx.p("avoid/verified.jsonl")):
        decision = decisions.get(item["id"], {})
        if decision.get("drop") or item["label"] == "Dropped":
            continue
        item["confirmed"] = bool(decision.get("confirmed"))
        out.append(item)
    return out
