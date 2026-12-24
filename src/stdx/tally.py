"""Stage 9. Tally: count answers per question per repo, assign a standing, list deviations.

All arithmetic in the final standard comes from this module. No model is involved.
"""

import csv
import random
import tomllib
from collections import Counter, defaultdict

from .prompts import file_lines
from .inventory import load_inventories
from .util import csv_safe, log, now_iso, read_json, read_jsonl, read_text, redact_secrets, write_json

RULE_STANDINGS = ("consensus", "majority", "decided")


def load_answers(ctx):
    rows = read_jsonl(ctx.p("obs/answers.jsonl"))
    for repo in ctx.active_repos():
        rows += read_jsonl(ctx.p(f"metrics/{repo['name']}.answers.jsonl"))
    return rows


def file_view(answers, absent):
    """{repo: {path: {option: answer}}} for one question.

    A 'not there' option from the model never votes for a practice: one chunk lacking a thing does
    not outweigh another chunk of the same file showing it, and a model that sees nothing may not
    have been shown the place. A script reads the whole file, so its 'not there' is a fact about
    that file and votes like any other answer.
    """
    view = defaultdict(dict)
    for a in answers:
        view[a["repo"]].setdefault(a["path"], {}).setdefault(a["option"], a)
    for files in view.values():
        for path, options in list(files.items()):
            positive = {o: answer for o, answer in options.items() if o not in absent}
            verified = {o: answer for o, answer in options.items() if answer.get("source") == "script"}
            if positive:
                files[path] = positive
            elif verified:
                files[path] = verified
            else:
                del files[path]
    return view


def summarise(option_lists, follows):
    """Summarise files. Each file is a list of options; a file showing k options gives each 1/k."""
    weights = Counter()
    for options in option_lists:
        for option in options:
            weights[option] += 1 / len(options)
    if not option_lists or not weights:
        return {"files": 0, "options": {}, "top": None, "share": 0.0, "dominant": None}
    top, score = max(weights.items(), key=lambda kv: (kv[1], kv[0]))
    share = score / len(option_lists)
    return {
        "files": len(option_lists),
        "options": {o: round(w, 2) for o, w in sorted(weights.items())},
        "top": top,
        "share": round(share, 3),
        "dominant": top if share >= follows else None,
    }


def team_standing(repo_lists, th, min_units, min_repos=1, total_repos=None, min_files_per_repo=1):
    """Standing for one question. repo_lists maps repo -> list of per-file option lists.

    Returns (standing, winner, per_repo). One repo, one vote.
    """
    per_repo = {repo: summarise(lists, th["repo_follows"]) for repo, lists in repo_lists.items() if lists}
    eligible = {repo: row for repo, row in per_repo.items() if row["files"] >= min_files_per_repo}
    denominator = total_repos if total_repos is not None else len(per_repo)
    if (
        sum(r["files"] for r in per_repo.values()) < min_units
        or len(eligible) < min_repos
        or denominator < 1
    ):
        return "insufficient", None, per_repo
    follow = Counter(r["dominant"] for r in eligible.values() if r["dominant"])
    if not follow:
        return "split", None, per_repo
    winner, count = max(follow.items(), key=lambda kv: (kv[1], kv[0]))
    share = count / denominator
    if share >= th["consensus_repos"]:
        return "consensus", winner, per_repo
    if share > th["majority_repos"]:
        return "majority", winner, per_repo
    return "split", None, per_repo


def stability(
    repo_lists, th, min_units, min_repos, base, seed, rounds=100, total_repos=None, min_files_per_repo=1
):
    """Share of bootstrap resamples (files redrawn within each repo) that give the same result."""
    rng = random.Random(seed)
    same = 0
    for _ in range(rounds):
        redrawn = {repo: [rng.choice(lists) for _ in lists] for repo, lists in repo_lists.items() if lists}
        standing, winner, _ = team_standing(
            redrawn, th, min_units, min_repos, total_repos, min_files_per_repo
        )
        same += (standing, winner) == base
    return same / rounds


def voting_repos(inventories, min_files):
    """{language: production repos with at least min_files in-scope files in that language}.

    Standings are counted over these repos only. A repo with no code in a language is not asked
    about it, so it must not lower that language's standing.
    """
    counts = Counter(
        (file["lang"], inv["repo"])
        for inv in inventories
        if inv["tier"] == "production"
        for file in inv["files"]
        if file["status"] == "in"
    )
    out = defaultdict(set)
    for (lang, repo), files in counts.items():
        if files >= min_files:
            out[lang].add(repo)
    return out


def _evidence(ctx, view, winner, limit=3):
    out = []
    for repo in sorted(view):
        for path in sorted(view[repo]):
            answer = view[repo][path].get(winner)
            if answer and answer["line"] > 0:
                lines = file_lines(ctx, repo, path)
                text = lines[answer["line"] - 1] if answer["line"] <= len(lines) else ""
                out.append(
                    {
                        "repo": repo,
                        "path": path,
                        "line": answer["line"],
                        "text": redact_secrets(text.rstrip()[:200]),
                        "source": answer["source"],
                    }
                )
                break
        if len(out) == limit:
            break
    return out


def evidence_by_question(answers):
    """{(language, question id): answers that count as evidence}: production code, not NA, not from documents."""
    out = defaultdict(list)
    for a in answers:
        if a["source"] != "doc" and a["tier"] != "research" and a["option"] != "NA":
            out[(a["lang"], a["qid"])].append(a)
    return out


def winner_deviations(per_repo, view, winner, qid, lang):
    """Return (repo deviations, deviations.csv rows) for one rule: every repo and file that differs."""
    repos, rows = [], []
    for repo, summary in sorted(per_repo.items()):
        if summary["dominant"] != winner:
            does = summary["dominant"] or f"mixed, mostly {summary['top']}"
            repos.append({"repo": repo, "does": does, "share": summary["share"]})
            rows.append([qid, lang, "repo", repo, "", "", does, winner])
            continue
        for path, options in sorted(view[repo].items()):
            if winner not in options:
                line = next(iter(options.values()))["line"]
                rows.append([qid, lang, "file", repo, path, line or "", "+".join(sorted(options)), winner])
    return repos, rows


def apply_winner(ctx, entry, view, winner, qid, lang):
    """Fill the fields of a tally entry that depend on which option won, and return the entry."""
    repos, rows = winner_deviations(entry["per_repo"], view, winner, qid, lang)
    entry["repos_following"] = sum(1 for r in entry["per_repo"].values() if r["dominant"] == winner)
    entry["files_following"] = sum(1 for files in view.values() for options in files.values() if winner in options)
    entry["evidence"] = _evidence(ctx, view, winner)
    entry["repo_deviations"] = repos
    entry["file_deviations"] = sum(1 for row in rows if row[2] == "file")
    return entry


def deviation_rows(ctx, tallies):
    """Rows for deviations.csv from the tallies as they now stand, Checkpoint B decisions included."""
    questions = {q["id"]: q for q in ctx.questions}
    evidence = evidence_by_question(load_answers(ctx))
    rows = []
    for lang, entries in sorted(tallies["languages"].items()):
        for qid, entry in sorted(entries.items()):
            if entry["winner"] and qid in questions:
                view = file_view(evidence[(lang, qid)], questions[qid]["absent"])
                rows += winner_deviations(entry["per_repo"], view, entry["winner"], qid, lang)[1]
    return rows


def write_deviations(ctx, rows):
    """Write out/deviations.csv and return the number of rows."""
    path = ctx.p("out/deviations.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["rule", "lang", "level", "repo", "path", "line", "observed", "team_practice"])
        writer.writerows([csv_safe(value) for value in row] for row in rows)
    return len(rows)


def run_tally(ctx):
    th = ctx.cfg["thresholds"]
    questions = {q["id"]: q for q in ctx.questions}
    production = [r["name"] for r in ctx.cfg["repos"] if r["tier"] == "production"]
    inventories = load_inventories(ctx)
    areas = {
        (inv["repo"], file["path"]): file.get("areas", [])
        for inv in inventories
        for file in inv["files"]
    }
    can_vote = voting_repos(inventories, th["min_files_per_repo"])
    observed, declared, research = defaultdict(list), defaultdict(list), defaultdict(list)
    response_counts = Counter()
    comment_anchored = Counter()
    response_sources = defaultdict(set)
    for a in load_answers(ctx):
        if a["qid"] not in questions:
            continue
        if a["source"] == "doc":
            if a["option"] != "NA":
                declared[a["qid"]].append(a)
        elif a["tier"] == "research":
            if a["option"] != "NA":
                research[(a["lang"], a["qid"])].append(a)
        else:
            key = (a["lang"], a["qid"])
            response_counts[(a["lang"], a["qid"], a["option"])] += 1
            comment_anchored[key] += a.get("anchor_in") == "comment_or_string"
            response_sources[key].add(a["source"])
            observed.setdefault(key, [])
            if a["option"] != "NA":
                observed[key].append(a)

    languages, conflicts = {}, {}
    for lang, qid in sorted(observed):
        q = questions[qid]
        source_answers = observed[(lang, qid)]
        view = file_view(source_answers, q["absent"])
        repo_lists = {repo: [sorted(options) for options in files.values()] for repo, files in view.items()}
        outline = q["applies_to"] in ("outline", "repo")  # one unit of evidence for each repo
        min_units = 1 if outline else th["min_evidence_units"]
        # a repo has exactly one outline, so one unit is all the evidence it can give on those questions
        min_files = 1 if outline else th["min_files_per_repo"]
        voters = len(production) if lang == "all" else len(can_vote[lang])
        min_repos = min(2, voters)
        standing, winner, per_repo = team_standing(
            repo_lists,
            th,
            min_units,
            min_repos,
            total_repos=voters,
            min_files_per_repo=min_files,
        )
        pooled = summarise([options for lists in repo_lists.values() for options in lists], th["repo_follows"])
        asked_files = set()
        units = {u["unit_id"]: u for u in read_jsonl(ctx.p("plan/units.jsonl"))}
        for call in read_jsonl(ctx.p("plan/calls.jsonl")):
            if qid not in call["qids"]:
                continue
            for unit_id in call["units"]:
                unit = units.get(unit_id)
                if unit and unit["lang"] == lang and unit["tier"] == "production":
                    asked_files.add((unit["repo"], unit["path"]))
        if not asked_files and q["source"] == "script":
            for inv in inventories:
                if inv["tier"] != "production":
                    continue
                for file in inv["files"]:
                    if file["status"] != "in" or file["lang"] != lang:
                        continue
                    if q["applies_to"] in ("any", file["role"]) or (
                        q["applies_to"] == "src" and file["role"] != "test"
                    ):
                        asked_files.add((inv["repo"], file["path"]))
            # a script answers wherever it finds the thing: a helper in a test file, tests inside a
            # source file, a manifest. Every file it answered about was asked.
            asked_files |= {(a["repo"], a["path"]) for a in source_answers if a["source"] == "script"}
        evidence_share = pooled["files"] / len(asked_files) if asked_files else 0.0
        # the share guards against a model that answers only where it guesses; a script answers
        # wherever the thing is, so few files with evidence means few files have the thing
        from_model = "model" in response_sources[(lang, qid)]
        insufficient_share = bool(asked_files) and from_model and evidence_share < th["min_evidence_share"]
        if insufficient_share:
            standing, winner = "insufficient", None
        entry = {
            "question": q["question"],
            "lens": q["lens"],
            "standing": standing,
            "winner": winner,
            "per_repo": per_repo,
            "repos_with_evidence": len(per_repo),
            "production_repos": voters,
            "repos_with_vote": sum(1 for r in per_repo.values() if r["files"] >= min_files),
            "files_with_evidence": pooled["files"],
            "files_asked": len(asked_files),
            "evidence_share": round(evidence_share, 3),
            "na_answers": sum(response_counts[(lang, qid, o)] for o in ["NA"]),
            "not_present_answers": sum(response_counts[(lang, qid, o)] for o in q["absent"]),
            "comment_anchored_answers": comment_anchored[(lang, qid)],
            "pooled_top": pooled["top"],
            "pooled_share": pooled["share"],
            "sources": sorted(response_sources[(lang, qid)]),
            "repos_following": 0,
            "files_following": 0,
            "file_deviations": 0,
            "repo_deviations": [],
            "weighting_sensitive": False,
            "stability": None,
            "evidence": [],
            "support": [
                {
                    "repo": repo,
                    "roles": sorted({answer["role"] for path, options in files.items() for answer in options.values()}),
                    "areas": sorted({area for path in files for area in areas.get((repo, path), [])}),
                }
                for repo, files in sorted(view.items())
            ],
        }
        if winner:
            apply_winner(ctx, entry, view, winner, qid, lang)
            entry["weighting_sensitive"] = pooled["top"] != winner or pooled["share"] < 0.5
            entry["stability"] = stability(
                repo_lists,
                th,
                min_units,
                min_repos,
                (standing, winner),
                f"{ctx.cfg['seed']}:{lang}:{qid}",
                total_repos=voters,
                min_files_per_repo=min_files,
            )
        for a in declared.get(qid, []):
            summary = per_repo.get(a["repo"])
            if summary and summary["dominant"] and summary["dominant"] != a["option"]:
                key = f"{a['repo']}:{qid}"
                conflicts.setdefault(
                    key,
                    {
                        "key": key,
                        "repo": a["repo"],
                        "qid": qid,
                        "question": q["question"],
                        "declared": a["option"],
                        "source": f"{a['path']}:{a['line']}",
                        "observed": {},
                    },
                )["observed"][lang] = summary["dominant"]
        if research.get((lang, qid)):
            rview = file_view(research[(lang, qid)], q["absent"])
            rsum = summarise([sorted(o) for files in rview.values() for o in files.values()], th["repo_follows"])
            entry["research"] = {
                "files": rsum["files"],
                "top": rsum["top"],
                "share": rsum["share"],
                "differs": bool(winner and rsum["top"] != winner),
            }
        languages.setdefault(lang, {})[qid] = entry

    write_json(
        ctx.p("tallies/tallies.json"),
        {
            "generated": now_iso(),
            "thresholds": th,
            "production_repos": production,
            "languages": languages,
            "declared_conflicts": sorted(conflicts.values(), key=lambda c: c["key"]),
        },
    )
    deviations = write_deviations(ctx, deviation_rows(ctx, {"languages": languages}))
    counts = Counter(e["standing"] for entries in languages.values() for e in entries.values())
    log("tally: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) + f"; {deviations} deviations")
    return dict(counts)


DECISION_KEYS = {"rules": {"winner", "why", "drop"}, "avoid": {"confirmed", "drop"}, "declared": {"resolution"}}
RESOLUTIONS = (
    "keep rule and fix code",
    "update rule",
    "restrict rule scope",
    "mark as aspirational",
    "remove rule",
    "keep as exception",
)


def load_decisions(ctx):
    """Human decisions from Checkpoint B, kept in checkpoints/decisions.toml, with their keys checked."""
    path = ctx.p("checkpoints/decisions.toml")
    try:
        data = tomllib.loads(read_text(path)) if path.exists() else {}
    except tomllib.TOMLDecodeError as error:
        raise SystemExit(f"{path}: not valid TOML: {error}")
    problems = [f"[{s}] is not a section; use rules, avoid or declared" for s in data if s not in DECISION_KEYS]
    for section, allowed in DECISION_KEYS.items():
        for name, decision in data.get(section, {}).items():
            unknown = sorted(set(decision) - allowed) if isinstance(decision, dict) else ["(not a table)"]
            use = ", ".join(sorted(allowed))
            problems += [f'[{section}."{name}"] {key} is not a known key; use {use}' for key in unknown]
    if problems:
        raise SystemExit(f"{path}:\n  " + "\n  ".join(problems))
    return {section: data.get(section, {}) for section in DECISION_KEYS}


def decision_problems(decisions, tallies, questions):
    """Return messages for decisions that name no question, no option of it, or no known conflict."""
    problems = []
    for name, decision in decisions["rules"].items():
        lang, _, qid = name.partition(":")
        if qid not in tallies["languages"].get(lang, {}) or qid not in questions:
            problems.append(f'[rules."{name}"] names no question of this run; keys look like "python:NAM-01"')
        elif decision.get("winner") and decision["winner"] not in questions[qid]["options"]:
            options = ", ".join(questions[qid]["options"])
            chosen = decision["winner"]
            problems.append(f'[rules."{name}"] winner = "{chosen}" is not an option; options are: {options}')
    conflicts = {c["key"] for c in tallies["declared_conflicts"]}
    for name, decision in decisions["declared"].items():
        if name not in conflicts:
            problems.append(f'[declared."{name}"] names no declared rule that the code contradicts')
        elif decision.get("resolution") not in RESOLUTIONS:
            problems.append(f'[declared."{name}"] resolution must be one of: {", ".join(RESOLUTIONS)}')
    return problems


def decided_tallies(ctx):
    """Tallies with Checkpoint B decisions applied: dropped rules removed, settled questions marked 'decided'.

    A decided question gets the counts, deviations and example of the option the person chose.
    """
    tallies = read_json(ctx.p("tallies/tallies.json"))
    questions = {q["id"]: q for q in ctx.questions}
    decisions = load_decisions(ctx)
    problems = decision_problems(decisions, tallies, questions)
    if problems:
        raise SystemExit(f"{ctx.p('checkpoints/decisions.toml')}:\n  " + "\n  ".join(problems))
    evidence = None
    for lang in list(tallies["languages"]):
        for qid in list(tallies["languages"][lang]):
            entry = tallies["languages"][lang][qid]
            decision = decisions["rules"].get(f"{lang}:{qid}", {})
            if decision.get("drop"):
                del tallies["languages"][lang][qid]
                continue
            if decision.get("winner"):
                evidence = evidence_by_question(load_answers(ctx)) if evidence is None else evidence
                view = file_view(evidence[(lang, qid)], questions[qid]["absent"])
                entry["winner"], entry["standing"] = decision["winner"], "decided"
                entry["stability"], entry["weighting_sensitive"] = None, False
                apply_winner(ctx, entry, view, decision["winner"], qid, lang)
            entry["why"] = decision.get("why", "")
    return tallies


def rule_items(ctx, tallies=None):
    """The rules the standard states. A question whose languages agree becomes one shared rule."""
    tallies = tallies or decided_tallies(ctx)
    questions = {q["id"]: q for q in ctx.questions}
    by_question = defaultdict(dict)
    for lang, entries in tallies["languages"].items():
        for qid, entry in entries.items():
            by_question[qid][lang] = entry
    items = []
    for qid in sorted(by_question):
        q = questions.get(qid)
        if q is None:
            continue
        promoted = qid.startswith("X-")
        langs = by_question[qid]
        ruled = {lang: e for lang, e in sorted(langs.items()) if e["standing"] in RULE_STANDINGS}
        if promoted:
            ruled = {lang: e for lang, e in ruled.items() if e["winner"] == "yes"}
        if not ruled:
            continue
        winners = {e["winner"] for e in ruled.values()}
        split_elsewhere = any(e["standing"] == "split" for e in langs.values())
        if list(ruled) == ["all"] or (len(ruled) > 1 and len(winners) == 1 and not split_elsewhere):
            scopes = {"all": ruled}
        else:
            scopes = {lang: {lang: e} for lang, e in ruled.items()}
        for scope, members in scopes.items():
            standings = {e["standing"] for e in members.values()}
            standing = next(s for s in ("majority", "decided", "consensus") if s in standings)
            winner = next(iter(members.values()))["winner"]
            items.append(
                {
                    "scope": scope,
                    "qid": qid,
                    "lens": q["lens"],
                    "question": q["question"],
                    "winner": winner,
                    "standing": standing,
                    "members": members,
                    "practice": q["statement"] if promoted else winner,
                    "why": "; ".join(sorted({e.get("why", "") for e in members.values()} - {""})),
                }
            )
    return items
