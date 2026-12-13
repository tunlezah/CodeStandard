"""Stage 12. Render: build the standard, the run report and the manifest from data.

Only the rule title, rule sentence and 'in practice' sentence come from a model. Every count,
example, deviation and label is written here from the tallies.
"""

import csv
import platform
import re
import time
from collections import Counter, defaultdict

from . import __version__
from .avoid import decided_avoid
from .config import LENS_NAMES
from .inventory import in_scope, load_inventories
from .languages import decided as decided_by_language
from .tally import decided_tallies, deviation_rows, load_decisions, rule_items, write_deviations
from .util import (
    md_cell,
    md_text,
    now_iso,
    read_json,
    read_jsonl,
    redact_secrets,
    sha256_bytes,
    sha256_file,
    short_hash,
    write_json,
    write_text,
)

STRENGTH = {
    "consensus": "Consensus practice under the configured threshold",
    "majority": "Common practice, with exceptions",
    "decided": "Decided by the team at Checkpoint B",
}
SOURCE_TEXT = {
    ("script",): "counted by script over every in-scope file",
    ("model",): "read by the model in a sample of files",
    ("model", "script"): "from script counts and model reading",
}
NOT_COVERED = [
    "Engineering process: review rules, approvals, commit messages, branching, releases.",
    "Test strategy: coverage targets, flaky tests, integration, contract, load and end-to-end testing.",
    "Security process: threat modelling, key management, vulnerability and supply-chain management.",
    "Operations: metrics, tracing, health checks, timeouts, retries, rate limits, shutdown.",
    "Architecture policy: API versioning, compatibility, data ownership, schema migration.",
    "Developer experience: local setup, build commands, tool versions, IDE support.",
    "Accessibility, internationalisation and user-facing message conventions.",
]


def pct(value):
    return f"{value:.0%}"


def count(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def code_fence(text):
    """Return a tilde fence longer than every run in the embedded code."""
    longest = max((len(match.group()) for match in re.finditer(r"~+", text)), default=0)
    return "~" * max(3, longest + 1)


def _standing_line(lang, entry, stable_share):
    where = "all repos" if lang == "all" else lang
    voters = "production repos" if lang == "all" else f"production repos with {lang} code"
    source = SOURCE_TEXT.get(tuple(entry["sources"]), "from mixed sources")
    text = (
        f"{where}: {entry['standing']}, {entry['repos_following']} of {entry['production_repos']} {voters} "
        f"follow it ({entry['repos_with_evidence']} supplied evidence); {entry['files_following']} of "
        f"{count(entry['files_with_evidence'], 'file')} with evidence ({source})."
    )
    flags = []
    if entry["repos_with_evidence"] == 1:
        flags.append("Observed in only one repository.")
    if entry["repos_with_evidence"] < entry["production_repos"]:
        flags.append("Some production repositories supplied no evidence for this finding.")
    if entry["stability"] is not None and entry["stability"] < stable_share:
        flags.append(f"Unstable: holds in {pct(entry['stability'])} of resamples.")
    if entry["weighting_sensitive"]:
        flags.append("Changes if files are pooled instead of one vote per repo.")
    return " ".join([text] + flags)


def _rule_block(item, text, cfg, multi_lang):
    suffix = f" ({item['scope']})" if multi_lang and item["scope"] != "all" else ""
    title = md_text(text["title"] if text else item["practice"])
    lines = [f"#### {item['qid']} {title}{suffix}", ""]
    rule_text = md_text(text["rule"]) if text else "Observed practice: " + md_text(item["practice"]) + "."
    lines.append(f"- **Rule.** {rule_text}")
    if text and text["detail"]:
        lines.append(f"- **In practice.** {md_text(text['detail'])}")
    stable = cfg["thresholds"]["stable_share"]
    weakest = min((e["stability"] for e in item["members"].values() if e["stability"] is not None), default=None)
    strength = STRENGTH[item["standing"]]
    if item["standing"] != "decided" and weakest is not None:
        strength += ". Stable under resampling" if weakest >= stable else ". Not stable under resampling"
    lines.append(f"- **Strength.** {strength}.")
    for lang, entry in item["members"].items():
        lines.append(f"- **Standing.** {_standing_line(lang, entry, stable)}")
    deviations = []
    for lang, entry in item["members"].items():
        deviations += [
            f"{d['repo']} does {d['does']} ({pct(d['share'])} of its files)" for d in entry["repo_deviations"]
        ]
        if entry["file_deviations"]:
            deviations.append(
                f"{count(entry['file_deviations'], 'single file')} in conforming repos, listed in deviations.csv"
            )
    lines.append(f"- **Deviations.** {'; '.join(deviations) or 'None observed'}.")
    lines.append(f"- **Why.** {md_text(item['why'] or 'Not recorded.')}")
    for lang, entry in item["members"].items():
        support = []
        for row in entry.get("support", []):
            roles = ", ".join(row["roles"]) or "unknown role"
            areas = ", ".join(row["areas"]) or "no configured area"
            support.append(f"{md_text(row['repo'])} ({md_text(roles)}; areas: {md_text(areas)})")
        lines.append(f"- **Evidence scope ({lang}).** {', '.join(support) or 'No repository support recorded.'}")
    if text and text.get("auto"):
        lines.append(
            "- **Note.** The rule text above was filled in by script because the model's text failed its checks."
        )
    evidence = [(lang, ev) for lang, entry in item["members"].items() for ev in entry["evidence"]]
    if evidence and cfg["evidence"] != "none":
        lang, ev = evidence[0]
        source_path = md_text(f"{ev['repo']}/{ev['path']}:{ev['line']}")
        lines += ["", f"Example: {source_path}"]
        if cfg["evidence"] == "snippets":
            fence = "" if lang == "all" else lang
            snippet = redact_secrets(ev["text"])
            delimiter = code_fence(snippet)
            lines += ["", f"{delimiter}{fence}", snippet, delimiter]
    return lines + [""]


def settled_by_language(ctx, languages):
    """Return the lines of the table of questions a language leaves no choice on, or [] when there are none."""
    asked = {q["id"]: q for q in ctx.questions if q["lens"] in ctx.cfg["lenses"]}
    rows = [
        f"| {lang} | {qid} {md_cell(asked[qid]['question'])} | {md_cell(why)} |"
        for lang in sorted(languages)
        for qid, why in sorted(decided_by_language(lang).items())
        if qid in asked
    ]
    if not rows:
        return []
    return [
        "",
        "### Questions a language settles",
        "",
        "These questions are not asked about the language named, and no practice is reported for them: the "
        "language leaves no choice, so the code says nothing about the team.",
        "",
        "| Language | Question | Why there is no choice |",
        "| --- | --- | --- |",
        *rows,
    ]


def render_standard(ctx):
    cfg, th = ctx.cfg, ctx.cfg["thresholds"]
    tallies = decided_tallies(ctx)
    items = rule_items(ctx, tallies)
    texts = {(r["scope"], r["qid"]): r for r in read_jsonl(ctx.p("draft/rules.jsonl"))}
    avoid = decided_avoid(ctx)
    decisions = load_decisions(ctx)
    inventories = load_inventories(ctx)
    code_langs = [lang for lang in tallies["languages"] if lang != "all"]
    multi_lang = len(code_langs) > 1
    out = [f"# {md_text(cfg['team'])} Coding Standard", ""]
    if cfg["purpose"] == "descriptive":
        out += [
            "> **Status: DRAFT. This document describes; it does not prescribe.**",
            "> It records what a sample of the team's code does today. A practice being common does not make it",
            "> good: it may be inherited, forced by a tool, or a workaround. Nothing here is policy until an owner",
            "> promotes it.",
            "",
        ]
    else:
        out += [
            "> **Status: DRAFT standard, not yet approved.**",
            "> Rules are worded as instructions because the run was configured as normative. They are still",
            "> derived from observed code and need an owner's sign-off before they bind anyone.",
            "",
        ]
    out += [
        f"Generated {time.strftime('%Y-%m-%d')} by stdx {__version__} from {len(inventories)} repositories "
        "at pinned commits. Run details are in `run_report.md` and `manifest.json`.",
        "",
        "## How to read this",
        "",
        f"- A repo **follows** a practice when at least {pct(th['repo_follows'])} of its files with evidence use it.",
        f"- **Consensus**: at least {pct(th['consensus_repos'])} of the production repos with code in that "
        f"language follow the practice. A repo counts for a language when it has at least "
        f"{th['min_files_per_repo']} in-scope files in it. A repo needs the configured minimum evidence to vote; "
        "a missing vote does not count as support. One repo, one vote.",
        f"- **Majority**: more than {pct(th['majority_repos'])} of repos follow it; "
        "the others are listed as deviations.",
        "- **Open decision**: repos are split; no rule is stated.",
        f"- A question needs evidence from at least {th['min_evidence_units']} files, at least "
        f"{pct(th['min_evidence_share'])} of asked model files, and each voting repo needs "
        f"at least {th['min_files_per_repo']} files, or it is left to Appendix B.",
        f"- **Stable** means the same result in at least {pct(th['stable_share'])} of 100 resamples of files "
        "that already supplied evidence; this does not measure model correctness or alternate samples.",
        "- Counts for model-read questions are estimates from a sample. "
        "Script-counted questions cover every in-scope file.",
        "- These thresholds are configuration, not statistics. Changing them changes the standings.",
        "",
    ]
    if cfg["evidence"] != "none":
        out += ["Every example is real code, cited as `repo/path:line`.", ""]

    out += ["## 1. Rules by area", ""]
    section = 0
    for lens in cfg["lenses"]:
        lens_items = sorted(
            (i for i in items if i["lens"] == lens), key=lambda i: (i["qid"], i["scope"] != "all", i["scope"])
        )
        if not lens_items:
            continue
        section += 1
        out += [f"### 1.{section} {LENS_NAMES[lens]}", ""]
        for item in lens_items:
            out += _rule_block(item, texts.get((item["scope"], item["qid"])), cfg, multi_lang)
    if not section:
        out += ["No practice met the thresholds. See the open decisions and Appendix B.", ""]

    out += [
        "## 2. What we avoid",
        "",
        "### 2.1 Declared and verified",
        "",
        "**Prohibited (declared)** is forbidden by a document, a comment or the seed list. "
        "**Not used (verified)** had no match in any in-scope production file. **Rare** lists its exceptions. "
        "Absence is not intent: an item is an agreed prohibition only when marked confirmed.",
        "",
    ]
    searched = [a for a in avoid if a["source"] != "losing"]
    if searched:
        out += ["| Item | Label | Basis | Search result | Exceptions |", "| --- | --- | --- | --- | --- |"]
        for a in searched:
            tag = (
                a["label"]
                + (", confirmed" if a["confirmed"] else "")
                + (f", severity {a['severity']}" if a["severity"] else "")
            )
            if a["pattern"]:
                files = f"{a['production_files']} of {count(a['files_searched'], 'file')}"
                result = f"{count(a['production_hits'], 'hit')} in {files}"
                if a["research_hits"]:
                    result += f"; {a['research_hits']} in research-tier code"
                if a["allowed_hits"]:
                    result += f"; {a['allowed_hits']} in allowed paths"
            else:
                result = "not searched"
            exceptions = (
                "; ".join(
                    f"{h['repo']}/{h['path']}:{h['line']}" + (" (has a justifying comment)" if h["justified"] else "")
                    for h in a["exceptions"][:3]
                )
                or "none"
            )
            what = f"{a['what']} ({a['lang']})" if a["lang"] != "all" else a["what"]
            out.append(
                f"| {md_cell(what)} | {md_cell(tag)} | {md_cell(a['basis'])} | {result} | {md_cell(exceptions)} |"
            )
    else:
        out.append("Nothing was found.")
    out += [
        "",
        "### 2.2 Options we rarely choose",
        "",
        "For settled questions, the alternatives that almost never appear. These are sample counts of files, "
        "not searches, so treat them as leads.",
        "",
    ]
    losing = [a for a in avoid if a["source"] == "losing"]
    if losing:
        out += ["| Question | Scope | Team practice | Rarely or never seen (files) |", "| --- | --- | --- | --- |"]
        out += [f"| {md_cell(a['question'])} | {a['lang']} | {a['winner']} | {md_cell(a['rare'])} |" for a in losing]
    else:
        out.append("None.")
    out.append("")

    out += ["## 3. Where we deviate", "", "### 3.1 Repos that differ from the team rule", ""]
    rows = [(i["qid"], lang, d) for i in items for lang, e in i["members"].items() for d in e["repo_deviations"]]
    if rows:
        out += [
            "| Rule | Language | Repo | What it does instead | Share of its files |",
            "| --- | --- | --- | --- | --- |",
        ]
        out += [f"| {qid} | {lang} | {d['repo']} | {md_cell(d['does'])} | {pct(d['share'])} |" for qid, lang, d in rows]
    else:
        out.append("None.")
    out += ["", "File-level deviations are in `deviations.csv`.", "", "### 3.2 Open decisions", ""]
    splits = [
        (lang, qid, e)
        for lang, entries in sorted(tallies["languages"].items())
        for qid, e in sorted(entries.items())
        if e["standing"] == "split"
    ]
    for lang, qid, e in splits:
        per = "; ".join(f"{repo}: {s['top']} ({pct(s['share'])})" for repo, s in sorted(e["per_repo"].items()))
        out.append(f"- **{qid}** ({lang}) {e['question']} {per}.")
    if not splits:
        out.append("None.")
    out += ["", "### 3.3 Declared but not followed", ""]
    if tallies["declared_conflicts"]:
        out += ["| Declared rule | Source | What the code does | Resolution |", "| --- | --- | --- | --- |"]
        for c in tallies["declared_conflicts"]:
            observed = ", ".join(f"{lang}: {opt}" for lang, opt in sorted(c["observed"].items()))
            resolution = decisions["declared"].get(c["key"], {}).get("resolution", "Unresolved")
            out.append(
                f"| {md_cell(c['question'])} {c['declared']} | {c['repo']}/{c['source']} "
                f"| {observed} | {md_cell(resolution)} |"
            )
    else:
        out.append("None found.")

    out += [
        "",
        "## 4. Tooling and measured formatting",
        "",
        "### 4.1 Tools found",
        "",
        "`configured` means a config file exists. `in_ci` means a CI or pre-commit file also names the tool. "
        "Neither proves the check runs on every path or blocks a merge.",
        "",
    ]
    tools = [(inv["repo"], t) for inv in inventories for t in inv["tooling"]]
    if tools:
        out += ["| Repo | Tool | Config | Level |", "| --- | --- | --- | --- |"]
        out += [f"| {repo} | {t['tool']} | {t['config']} | {t['level']} |" for repo, t in tools]
    else:
        out.append("No linter or formatter configuration was found.")
    out += [
        "",
        "### 4.2 Measured formatting",
        "",
        "| Repo | Language | Files | Most common indent | Line length p95 "
        "| Function lines median / p95 | Comment share |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for inv in inventories:
        metrics = read_json(ctx.p(f"metrics/{inv['repo']}.json"))
        for lang, m in sorted(metrics["languages"].items()):
            indent = max(m["indent"].items(), key=lambda kv: kv[1])[0] if m["indent"] else "n/a"
            funcs = (
                f"{m['function_lines_median']} / {m['function_lines_p95']}"
                if m["function_lines_median"]
                else "not measured"
            )
            out.append(
                f"| {inv['repo']} | {lang} | {m['files']} | {indent} | {m['line_length_p95']} "
                f"| {funcs} | {pct(m['comment_share'])} |"
            )

    units = read_jsonl(ctx.p("plan/units.jsonl"))
    sampled = Counter(
        u["repo"] for u in {(u["repo"], u["path"]): u for u in units if u["role"] not in ("doc", "outline")}.values()
    )
    out += [
        "",
        "## Appendix A. Method and coverage",
        "",
        "Scripts measured formatting, naming case and similar facts over every in-scope file. A model answered "
        "closed questions about a seeded sample of files, and each answer had to cite a line that a script then "
        "checked. Results for model-read questions are sample-based estimates.",
        "",
        "| Repo | Tier | Commit | Files in scope | Files sampled |",
        "| --- | --- | --- | --- | --- |",
    ]
    out += [
        f"| {inv['repo']} | {inv['tier']} | {inv['commit'][:12]}{' (dirty)' if inv['dirty'] else ''} | "
        f"{sum(1 for f in in_scope(inv) if f['lang'] != 'doc')} | {sampled[inv['repo']]} |"
        for inv in inventories
    ]
    out += settled_by_language(ctx, code_langs)
    out += ["", "## Appendix B. Not enough evidence", ""]
    thin = [
        f"{qid} ({lang}): {e['question']} — {e['files_with_evidence']} of {e.get('files_asked', 0)} asked files "
        f"gave positive evidence ({pct(e.get('evidence_share', 0))}); {e.get('na_answers', 0)} NA and "
        f"{e.get('not_present_answers', 0)} not-present answers"
        for lang, entries in sorted(tallies["languages"].items())
        for qid, e in sorted(entries.items())
        if e["standing"] == "insufficient"
    ]
    out += [f"- {t}" for t in thin] or ["None."]
    out += [
        "",
        "## Appendix C. One-off observations",
        "",
        "Noted by the model but not seen widely enough to be measured.",
        "",
    ]
    promoted = {q["statement"] for q in ctx.questions if q["id"].startswith("X-")}
    loose = [
        c
        for c in read_jsonl(ctx.p("clusters/clusters.jsonl"))
        if c["kind"] == "practice" and c["statement"] != "MISC" and c["statement"] not in promoted
    ]
    out += [f"- {md_text(c['statement'])} ({c['files']} files, {c['repos']} repos)" for c in loose] or ["None."]
    research = [
        (lang, qid, e)
        for lang, entries in sorted(tallies["languages"].items())
        for qid, e in sorted(entries.items())
        if e.get("research", {}).get("differs")
    ]
    if research:
        out += [
            "",
            "## Appendix D. Where research-tier code differs",
            "",
            "| Rule | Language | Team practice | Research tier mostly does | Research files |",
            "| --- | --- | --- | --- | --- |",
        ]
        out += [
            f"| {qid} | {lang} | {e['winner']} | {e['research']['top']} ({pct(e['research']['share'])}) "
            f"| {e['research']['files']} |"
            for lang, qid, e in research
        ]
    out += [
        "",
        "## Appendix E. Not covered by this standard",
        "",
        "The question bank looks only at what can be seen in source files. No policy is inferred for these areas; "
        "they need owner input or separate checks (see `docs/scope-decisions.md`):",
        "",
    ]
    out += [f"- {line}" for line in NOT_COVERED] + [""]
    write_text(ctx.p("out/CODING_STANDARD.md"), "\n".join(out))
    return {"rules": len(items), "avoid": len(avoid), "open_decisions": len(splits)}


def write_manifest(ctx, config_path=None):
    inventories = load_inventories(ctx)
    prompt_hash = short_hash(*(sha256_file(p) for p in sorted(ctx.prompts_dir.glob("*.txt"))))
    model = {k: ctx.cfg["model"][k] for k in ("mode", "name", "endpoint")}
    manifest = {
        "tool_version": __version__,
        "generated": now_iso(),
        "python": platform.python_version(),
        "config_sha256": sha256_file(config_path) if config_path else "",
        "questions_sha256": sha256_file(ctx.bank_path),
        "promoted_questions_sha256": sha256_file(ctx.p("questions_promoted.csv")),
        "avoid_seeds_sha256": sha256_file(ctx.seeds_path) if ctx.seeds_path else "",
        "prompts_hash": prompt_hash,
        "model": model,
        "seed": ctx.cfg["seed"],
        "thresholds": ctx.cfg["thresholds"],
        "sample": ctx.cfg["sample"],
        "call": ctx.cfg["call"],
        "exclude_globs": ctx.cfg["exclude_globs"],
        "recency_months": ctx.cfg["recency_months"],
        "repos": [
            {
                "name": inv["repo"],
                "source": inv["path"],
                "tier": inv["tier"],
                "commit": inv["commit"],
                "dirty": inv["dirty"],
                "files_in_scope": len(in_scope(inv)),
                "files_sha256": sha256_bytes("\n".join(f"{f['path']} {f['sha256']}" for f in in_scope(inv)).encode()),
            }
            for inv in inventories
        ],
    }
    write_json(ctx.p("out/manifest.json"), manifest)
    return manifest


def write_report(ctx, manifest):
    calls = read_jsonl(ctx.p("plan/calls.jsonl"))
    done = {d["call_id"]: d for d in read_jsonl(ctx.p("obs/calls_done.jsonl"))}
    rejects = read_jsonl(ctx.p("obs/rejects.jsonl"))
    tallies = read_json(ctx.p("tallies/tallies.json"))
    rules = read_jsonl(ctx.p("draft/rules.jsonl"))
    candidates = read_jsonl(ctx.p("avoid/candidates.jsonl"))
    units = {u["unit_id"]: u for u in read_jsonl(ctx.p("plan/units.jsonl"))}
    calls_by_id = {call["call_id"]: call for call in calls}
    covered = {
        (answer["unit_id"], answer["qid"]) for answer in read_jsonl(ctx.p("obs/answers.jsonl"))
    }
    missing_by_question = defaultdict(set)
    unanswered_by_round = defaultdict(set)
    for row in done.values():
        for unit_id, qid in row["missing"]:
            if (unit_id, qid) in covered:
                continue
            unit = units.get(unit_id)
            if unit:
                missing_by_question[(unit["lang"], qid)].add((unit_id, qid))
                call = calls_by_id.get(row["call_id"])
                if call:
                    unanswered_by_round[call["round"]].add((unit_id, qid))
    rejected_by_question = Counter(
        (row.get("lang", ""), row.get("qid", "")) for row in rejects if row.get("lang") and row.get("qid")
    )
    out = [
        "# Run report",
        "",
        f"- Generated: {manifest['generated']}",
        f"- Tool: stdx {__version__}, Python {manifest['python']}",
        f"- Model: {md_text(manifest['model']['name'] or '(none)')} via {md_text(manifest['model']['mode'])}",
        f"- Prompts hash: {manifest['prompts_hash']}",
        f"- Seed: {manifest['seed']}",
        "",
        "## Repositories",
        "",
        "| Repo | Tier | Commit | Dirty | In-scope files, docs included |",
        "| --- | --- | --- | --- | --- |",
    ]
    out += [
        f"| {r['name']} | {r['tier']} | {r['commit'][:12]} | {'yes' if r['dirty'] else 'no'} | {r['files_in_scope']} |"
        for r in manifest["repos"]
    ]
    out += [
        "",
        "## Model calls",
        "",
        "| Round | Planned | Answered | Lines accepted | Lines rejected | Reject rate | Unanswered pairs |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for round_ in (1, 2):
        planned = [c for c in calls if c["round"] == round_]
        answered = [done[c["call_id"]] for c in planned if c["call_id"] in done]
        accepted = sum(d["accepted"] for d in answered)
        rejected = sum(d["rejected"] for d in answered)
        unanswered = len(unanswered_by_round[round_])
        rate = pct(rejected / (accepted + rejected)) if accepted + rejected else "n/a"
        out.append(f"| {round_} | {len(planned)} | {len(answered)} | {accepted} | {rejected} | {rate} | {unanswered} |")
    reasons = Counter(r["reason"] for r in rejects)
    out += [
        "",
        "Rejected lines by reason: "
        + (", ".join(f"{reason} {n}" for reason, n in reasons.most_common()) or "none")
        + ".",
    ]
    if missing_by_question:
        out += ["", "Unanswered question/unit pairs by language and question: "]
        out.append(
            ", ".join(
                f"{lang}:{qid} {len(pairs)}" for (lang, qid), pairs in sorted(missing_by_question.items())
            )
            + "."
        )
    quality_keys = set(missing_by_question) | set(rejected_by_question)
    quality_keys.update(
        (lang, qid) for lang, entries in tallies["languages"].items() for qid in entries
    )
    if quality_keys:
        out += [
            "",
            "## Evidence quality by language and question",
            "",
            "Positive evidence excludes NA and not-present answers. Rejects count refused answer lines; "
            "missing counts unanswered pairs.",
            "",
            "| Language | Question | Asked files | Positive evidence | NA | Not present | Rejects | Missing |",
            "| --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for lang, qid in sorted(quality_keys):
            entry = tallies["languages"].get(lang, {}).get(qid, {})
            out.append(
                f"| {md_cell(lang)} | {md_cell(qid)} | {entry.get('files_asked', 0)} | "
                f"{entry.get('files_with_evidence', 0)} | {entry.get('na_answers', 0)} | "
                f"{entry.get('not_present_answers', 0)} | {rejected_by_question[(lang, qid)]} | "
                f"{len(missing_by_question[(lang, qid)])} |"
            )
    audit_path = ctx.p("out/audit_sample.csv")
    if audit_path.exists():
        reviewed = Counter()
        audit_statuses = Counter()
        with open(audit_path, newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                audit_statuses[row.get("status", "")] += 1
                verdict = row.get("correct (y/n)", "").strip().lower()
                if verdict not in ("y", "n"):
                    continue
                key = (row.get("lang", ""), row.get("qid", ""))
                reviewed[key + ("reviewed",)] += 1
                reviewed[key + ("correct",)] += verdict == "y"
        out += [
            "", "## Human-reviewed answer audit", "",
            "Accuracy applies only to rows with a y/n verdict; it is not model confidence.", "",
        ]
        if reviewed:
            out += ["| Language | Question | Reviewed | Correct | Accuracy |", "| --- | --- | --- | --- | --- |"]
            for lang, qid in sorted({(k[0], k[1]) for k in reviewed}):
                total = reviewed[(lang, qid, "reviewed")]
                correct = reviewed[(lang, qid, "correct")]
                out.append(f"| {lang} | {qid} | {total} | {correct} | {pct(correct / total)} |")
        else:
            out.append("No audit verdicts recorded yet. Fill the correct (y/n) column and rerun render.")
        out.append(
            "Audit sample response types: "
            + (", ".join(f"{k} {v}" for k, v in sorted(audit_statuses.items())) or "none")
            + "."
        )
    standings = Counter(e["standing"] for entries in tallies["languages"].values() for e in entries.values())
    out += [
        "",
        "## Results",
        "",
        "- Standings: " + (", ".join(f"{n} {s}" for s, n in sorted(standings.items())) or "none"),
        f"- Rules drafted: {len(rules)}, of which {sum(1 for r in rules if r['auto'])} use script fallback text",
        f"- Avoid candidates: {len(candidates)}, "
        f"of which {sum(1 for c in candidates if c['problem'])} failed the pattern self-test",
        f"- Declared rules not followed: {len(tallies['declared_conflicts'])}",
        "",
    ]
    write_text(ctx.p("out/run_report.md"), "\n".join(out))


def run_render(ctx, config_path=None):
    # deviations.csv is written again here so that it follows the Checkpoint B decisions
    write_deviations(ctx, deviation_rows(ctx, decided_tallies(ctx)))
    summary = render_standard(ctx)
    write_report(ctx, write_manifest(ctx, config_path))
    return summary
