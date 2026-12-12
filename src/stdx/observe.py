"""Stages 4, 5 and 8. Observe and validate: send each planned call, then rebuild the accepted findings.

Validation is a pure rebuild from plan/ and obs/raw/, so it can be rerun at any time and a
stopped run resumes by simply running the stage again.
"""

from concurrent.futures import ThreadPoolExecutor

from .languages import masked_lines
from .model import make_model
from .parse import anchor_place, parse_observe
from .prompts import file_lines, render_observe, render_units
from .util import log, read_jsonl, read_text, short_hash, write_jsonl, write_text


def raw_path(ctx, call):
    return ctx.p(f"obs/raw/{call['call_id']}.txt")


def _load(ctx):
    units = {u["unit_id"]: u for u in read_jsonl(ctx.p("plan/units.jsonl"))}
    questions = {q["id"]: q for q in ctx.questions}
    calls = read_jsonl(ctx.p("plan/calls.jsonl"))
    return units, questions, calls


def anchored_in(ctx, unit, answer, masked):
    """Where an answer's anchor lies: 'code', 'comment_or_string', or '' when that cannot be checked.

    masked caches each file's lines with comments and strings blanked out; None for a language
    stdx has no lexer for.
    """
    if not answer["line"]:
        return ""
    key = (unit["repo"], unit["path"])
    lines = file_lines(ctx, *key)
    if key not in masked:
        masked[key] = masked_lines(unit["lang"], "\n".join(lines))
    number = answer["line"]
    if masked[key] is None or number > len(lines) or number > len(masked[key]):
        return ""
    return anchor_place(answer["anchor"], lines[number - 1], masked[key][number - 1])


def rebuild(ctx):
    """Parse every raw answer again and rewrite answers, notes, rejects and the per-call log."""
    units, questions, calls = _load(ctx)
    answers, notes, rejects, done, seen = [], [], [], [], set()
    masked = {}
    for call in sorted(calls, key=lambda c: c["call_id"]):
        if not raw_path(ctx, call).exists():
            continue
        batch = [units[u] for u in call["units"]]
        asked = {q: questions[q] for q in call["qids"] if q in questions}
        _, tags, linemaps = render_units(ctx, batch)
        found, noted, bad, missing = parse_observe(
            read_text(raw_path(ctx, call)), tags, asked, linemaps, ctx.cfg["call"]["max_notes_per_unit"]
        )

        def where(tag):
            unit = tags[tag]
            return {k: unit[k] for k in ("repo", "tier", "path", "lang", "role", "unit_id")}

        for a in found:
            key = (tags[a["tag"]]["unit_id"], a["qid"], a["option"])
            if key in seen:
                continue
            seen.add(key)
            answers.append(
                {
                    **where(a["tag"]),
                    "qid": a["qid"],
                    "option": a["option"],
                    "line": a["line"],
                    "anchor": a["anchor"],
                    "anchor_in": anchored_in(ctx, tags[a["tag"]], a, masked),
                    "source": "doc" if call["role"] == "doc" else "model",
                    "round": call["round"],
                    "call_id": call["call_id"],
                }
            )
        for n in noted:
            notes.append(
                {
                    **where(n["tag"]),
                    "lens": call["lens"],
                    "kind": n["kind"],
                    "line": n["line"],
                    "text": n["text"],
                    "anchor": n["anchor"],
                    "call_id": call["call_id"],
                }
            )
        for reject in bad:
            fields = reject["line"].split("|", 3)
            tag = fields[1].strip().upper() if len(fields) > 1 and fields[0].startswith("A") else ""
            qid = fields[2].strip() if len(fields) > 2 and fields[0].startswith("A") else ""
            unit = tags.get(tag)
            rejects.append(
                {
                    "call_id": call["call_id"],
                    "lang": unit["lang"] if unit else "",
                    "qid": qid,
                    "unit_id": unit["unit_id"] if unit else "",
                    **reject,
                }
            )
        done.append(
            {
                "call_id": call["call_id"],
                "round": call["round"],
                "lens": call["lens"],
                "accepted": len(found) + len(noted),
                "rejected": len(bad),
                "missing": [[tags[tag]["unit_id"], qid] for tag, qid in missing],
            }
        )
    for number, note in enumerate(notes, 1):
        note["note_id"] = f"n{number:04d}"
    write_jsonl(ctx.p("obs/answers.jsonl"), answers)
    write_jsonl(ctx.p("obs/notes.jsonl"), notes)
    write_jsonl(ctx.p("obs/rejects.jsonl"), rejects)
    write_jsonl(ctx.p("obs/calls_done.jsonl"), done)
    return done


def add_retries(ctx, round_):
    """For each first-attempt call with unanswered questions, plan a retry with half the units."""
    _, _, calls = _load(ctx)
    by_id = {c["call_id"]: c for c in calls}
    has_child = {c["parent"] for c in calls if c["parent"]}
    new = []
    for row in read_jsonl(ctx.p("obs/calls_done.jsonl")):
        call = by_id.get(row["call_id"])
        if not call or call["round"] != round_ or call["parent"] or call["call_id"] in has_child or not row["missing"]:
            continue
        unit_ids = sorted({unit for unit, _ in row["missing"]})
        qids = [q for q in call["qids"] if any(q == missed for _, missed in row["missing"])]
        middle = (len(unit_ids) + 1) // 2
        for part in filter(None, (unit_ids[:middle], unit_ids[middle:])):
            new.append(
                {
                    **call,
                    "call_id": "c-" + short_hash(call["call_id"], "retry", ",".join(part)),
                    "units": part,
                    "qids": qids,
                    "parent": call["call_id"],
                }
            )
    if new:
        write_jsonl(ctx.p("plan/calls.jsonl"), calls + new)
    return len(new)


def asked_pairs(ctx, round_, failed):
    """Return the (unit id, question id) pairs this round has put to the model so far.

    A first-attempt call counts once it has an answer on file or has failed in this run. Retries
    ask a subset of their parent's pairs, so they add nothing.
    """
    _, _, calls = _load(ctx)
    sent = [
        c for c in calls
        if c["round"] == round_ and not c["parent"] and (raw_path(ctx, c).exists() or c["call_id"] in failed)
    ]
    return {(unit_id, qid) for c in sent for unit_id in c["units"] for qid in c["qids"]}


def run_observe(ctx, round_, limit=None, dry_run=False):
    """Run all pending calls of one round, validate, and retry incomplete calls once."""
    model = make_model(ctx)
    summary = {"round": round_, "called": 0, "errors": 0, "waiting": 0}
    failed = set()
    for _ in range(ctx.cfg["call"]["retries"] + 1):
        units, questions, calls = _load(ctx)
        pending = [c for c in calls if c["round"] == round_ and not raw_path(ctx, c).exists()]
        if limit is not None:
            pending = pending[: max(0, limit - summary["called"])]
        if dry_run:
            summary["pending"] = len(pending)
            log(f"observe round {round_}: {len(pending)} calls pending (dry run, nothing sent)")
            return summary
        if not pending:
            break

        def work(call):
            batch = [units[u] for u in call["units"]]
            asked = [questions[q] for q in call["qids"]]
            system, user, tags, linemaps = render_observe(ctx, call, batch, asked)
            meta = {
                "stage": "observe",
                "id": call["call_id"],
                "call": call,
                "questions": asked,
                "tags": tags,
                "linemaps": linemaps,
            }
            try:
                text = model.complete(system, user, meta)
            except Exception as error:  # one failed call must not stop the others
                log(f"observe: call {call['call_id']} failed: {error}")
                return "error"
            if text is None:
                return "waiting"
            if not text.strip():
                log(f"observe: call {call['call_id']} returned empty content; it was not cached")
                return "error"
            write_text(raw_path(ctx, call), text)
            return "called"

        workers = max(1, ctx.cfg["model"]["concurrency"])
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for call, outcome in zip(pending, pool.map(work, pending)):
                key = {"called": "called", "error": "errors", "waiting": "waiting"}[outcome]
                summary[key] += 1
                if outcome == "error":
                    failed.add(call["call_id"])
        rebuild(ctx)
        if summary["waiting"] or not add_retries(ctx, round_) or limit is not None:
            break
    done = [d for d in rebuild(ctx) if d["round"] == round_]
    accepted = sum(d["accepted"] for d in done)
    rejected = sum(d["rejected"] for d in done)
    covered = {(a["unit_id"], a["qid"]) for a in read_jsonl(ctx.p("obs/answers.jsonl"))}
    asked = asked_pairs(ctx, round_, failed)
    unanswered = len(asked - covered)
    summary.update(
        accepted=accepted,
        rejected=rejected,
        reject_rate=round(rejected / (accepted + rejected), 4) if accepted + rejected else 0.0,
        asked=len(asked),
        unanswered=unanswered,
        unanswered_share=round(unanswered / len(asked), 4) if asked else 0.0,
    )
    log(
        f"observe round {round_}: {summary['called']} calls sent, {accepted} lines accepted, "
        f"{rejected} rejected ({summary['reject_rate']:.1%})"
    )
    return summary
