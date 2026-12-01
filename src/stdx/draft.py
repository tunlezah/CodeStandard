"""Stage 11. Draft: the model writes a title, one rule sentence and a short detail per rule. Nothing else."""

from collections import defaultdict

from .config import LENS_NAMES
from .model import cached_complete, make_model
from .parse import parse_draft
from .tally import rule_items
from .util import fill, log, write_jsonl

PACKET = 12
VOICE = {
    "descriptive": {"consensus": "We", "decided": "We", "majority": "Most of our code"},
    "normative": {
        "consensus": "an instruction verb such as Use or Write",
        "decided": "an instruction verb such as Use or Write",
        "majority": "an instruction verb such as Prefer",
    },
}


def item_block(item, voice):
    evidence = [ev for entry in item["members"].values() for ev in entry["evidence"]][:2]
    code = [ev["text"] for ev in evidence]
    lines = [
        f"--- ITEM {item['qid']} ---",
        f"Question: {item['question']}",
        f"Team practice: {item['practice']}",
        f"Start the rule with: {voice}",
        "Seen in code:",
    ]
    lines += [f"  {ev['repo']}/{ev['path']}:{ev['line']}  {ev['text'].strip()}" for ev in evidence]
    if not evidence:
        lines.append("  (no single line shows this; the practice is the absence of something)")
    lines += ["Related notes: none", "Declared rule: none", "--- END ITEM ---"]
    return "\n".join(lines), code


def fallback(item):
    words = item["practice"].replace("_", " ")
    return {"title": " ".join(words.split()[:6]).capitalize(), "rule": f"Observed practice: {words}.", "detail": ""}


def run_draft(ctx):
    voices = VOICE[ctx.cfg["purpose"]]
    model = make_model(ctx)
    groups = defaultdict(list)
    for item in rule_items(ctx):
        groups[(item["scope"], item["lens"])].append(item)
    rules, rejected = [], 0
    for (scope, lens), members in sorted(groups.items()):
        for start in range(0, len(members), PACKET):
            packet = members[start : start + PACKET]
            written, todo = {}, packet
            for attempt in range(2):  # one retry for items the model skipped or got wrong
                if not todo:
                    break
                blocks, code, meta, openings = [], {}, [], {}
                for item in todo:
                    voice = voices[item["standing"]]
                    block, lines = item_block(item, voice)
                    blocks.append(block)
                    code[item["qid"]] = lines
                    if ctx.cfg["purpose"] == "descriptive":
                        openings[item["qid"]] = voice
                    meta.append({"id": item["qid"], "practice": item["practice"], "voice": voice, "code": lines})
                user = fill(
                    ctx.prompt("draft_user"),
                    lens_name=LENS_NAMES[lens],
                    n_items=len(todo),
                    scope="all languages" if scope == "all" else scope,
                    items="\n".join(blocks),
                )
                raw = cached_complete(
                    ctx, model, "draft", ctx.prompt("draft_system"), user, {"items": meta}, attempt=attempt
                )
                if raw is None:
                    return {"waiting": 1}
                parsed, bad = parse_draft(raw, code, openings)
                written.update(parsed)
                rejected += len(bad)
                todo = [item for item in todo if item["qid"] not in written]
            for item in packet:
                text = written.get(item["qid"]) or fallback(item)
                rules.append({"scope": scope, "qid": item["qid"], **text, "auto": item["qid"] not in written})
    write_jsonl(ctx.p("draft/rules.jsonl"), rules)
    auto = sum(1 for r in rules if r["auto"])
    log(f"draft: {len(rules)} rules, {auto} fell back to script text, {rejected} lines rejected")
    return {"rules": len(rules), "fallback": auto, "rejected": rejected}
