"""Stages 6 and 7. Cluster free-form notes into practices, then promote recurring ones to yes/no questions."""

import csv

from .config import LENS_NAMES
from .model import cached_complete, make_model
from .parse import parse_cluster
from .plan import plan_round2
from .util import est_tokens, fill, log, read_jsonl, write_jsonl

BATCH = 150


class Waiting(Exception):
    """A files-mode answer is still outstanding."""


def note_batches(ctx, items):
    """Split [(id, text)] into batches of at most 150 notes that also fit the prompt budget, when one is set."""
    room = None
    if ctx.prompt_budget is not None:
        room = ctx.prompt_budget - est_tokens(ctx.prompt("cluster_system")) - est_tokens(ctx.prompt("cluster_user"))
    out, current, used = [], [], 0
    for item in items:
        size = est_tokens(f"{item[0]} | {item[1]}")
        if current and (len(current) >= BATCH or (room is not None and used + size > room)):
            out.append(current)
            current, used = [], 0
        current.append(item)
        used += size
    return out + ([current] if current else [])


def cluster_items(ctx, model, items, lens_name, kind):
    """Group [(id, text)] into [(statement, [ids])]. One call per batch, then one merge pass over the groups."""
    repaired = 0

    def one(batch):
        nonlocal repaired
        user = fill(
            ctx.prompt("cluster_user"),
            lens_name=lens_name,
            kind=kind,
            n_notes=len(batch),
            notes="\n".join(f"{i} | {text}" for i, text in batch),
        )
        raw = cached_complete(ctx, model, "clusters", ctx.prompt("cluster_system"), user, {"items": batch})
        if raw is None:
            raise Waiting()
        groups, dropped = parse_cluster(raw, [i for i, _ in batch])
        repaired += dropped
        return groups

    if len(items) == 1:
        return [(items[0][1], [items[0][0]])], 0
    parts = note_batches(ctx, items)
    if len(parts) == 1:
        return one(items), repaired
    first = []
    for part in parts:
        first += one(part)
    named = [(f"g{k:03d}", statement, ids) for k, (statement, ids) in enumerate(g for g in first if g[0] != "MISC")]
    misc = [i for statement, ids in first if statement == "MISC" for i in ids]
    if len(named) > 1 and len(note_batches(ctx, [(gid, statement) for gid, statement, _ in named])) == 1:
        members = {gid: ids for gid, _, ids in named}
        merged = []
        for statement, gids in one([(gid, statement) for gid, statement, _ in named]):
            if statement == "MISC":
                merged += [(s, ids) for gid, s, ids in named if gid in gids]
            else:
                merged.append((statement, [i for gid in gids for i in members[gid]]))
        named_out = merged
    else:
        named_out = [(statement, ids) for _, statement, ids in named]
    return named_out + ([("MISC", misc)] if misc else []), repaired


def run_cluster(ctx):
    notes = read_jsonl(ctx.p("obs/notes.jsonl"))
    by_id = {n["note_id"]: n for n in notes}
    model = make_model(ctx)
    jobs = [
        (lens, "practice", [n for n in notes if n["lens"] == lens and n["kind"] == "practice"])
        for lens in ctx.cfg["lenses"]
    ]
    jobs.append(("ALL", "avoid", [n for n in notes if n["kind"] in ("avoid", "declared")]))
    rows, repaired = [], 0
    try:
        for lens, kind, members in jobs:
            if not members:
                continue
            items = [(n["note_id"], n["text"]) for n in members]
            groups, fixed = cluster_items(ctx, model, items, LENS_NAMES.get(lens, "All lenses"), kind)
            repaired += fixed
            for number, (statement, ids) in enumerate(groups, 1):
                group_notes = [by_id[i] for i in ids]
                rows.append(
                    {
                        "cluster_id": f"{lens}-G{number}",
                        "lens": lens,
                        "kind": kind,
                        "statement": statement,
                        "note_ids": ids,
                        "files": len({(n["repo"], n["path"]) for n in group_notes}),
                        "repos": len({n["repo"] for n in group_notes if n["tier"] == "production"}),
                        "langs": sorted({n["lang"] for n in group_notes}),
                        "roles": sorted({n["role"] for n in group_notes}),
                    }
                )
    except Waiting:
        return {"waiting": 1}
    write_jsonl(ctx.p("clusters/clusters.jsonl"), rows)
    log(f"cluster: {len(notes)} notes in {len(rows)} groups ({repaired} note ids repaired)")
    return {"notes": len(notes), "groups": len(rows), "repaired": repaired}


def run_promote(ctx):
    """Write promoted questions for groups seen widely enough, then plan round 2 for them."""
    th = ctx.cfg["thresholds"]
    production = sum(1 for r in ctx.cfg["repos"] if r["tier"] == "production")
    need_repos = min(th["promote_min_repos"], max(1, production))
    promoted = []
    for cluster in read_jsonl(ctx.p("clusters/clusters.jsonl")):
        if cluster["kind"] != "practice" or cluster["statement"] == "MISC":
            continue
        if cluster["files"] < th["promote_min_files"] or cluster["repos"] < need_repos:
            continue
        code_langs = [lang for lang in cluster["langs"] if lang not in ("doc", "all")]
        promoted.append(
            {
                "id": f"X-{len(promoted) + 1:03d}",
                "lens": cluster["lens"],
                "applies_to": "test" if cluster["roles"] == ["test"] else "src",
                "source": "model",
                "lang": code_langs[0] if len(code_langs) == 1 else "",
                "question": f"Does this unit do the following: {cluster['statement']}?",
                "options": "yes;no*",
                "cluster_id": cluster["cluster_id"],
                "statement": cluster["statement"],
            }
        )
    path = ctx.p("questions_promoted.csv")
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as handle:
        fields = ["id", "lens", "applies_to", "source", "lang", "question", "options", "cluster_id", "statement"]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(promoted)
    ctx.reload_questions()
    calls = plan_round2(ctx)
    log(f"promote: {len(promoted)} questions promoted, {calls} round-2 calls planned")
    return {"promoted": len(promoted), "round2_calls": calls}
