"""Prompt rendering. Units are shown with their real file line numbers so answers can cite them."""

import re
from pathlib import Path

from .config import LENS_NAMES
from .util import fill, read_text, redact_secrets, safe_read_text, split_lines

DATA_TAG = re.compile(r"<(/?)unit-data")
_line_cache = {}


def file_lines(ctx, repo, path):
    """All lines of a repo file (or of the repo's outline), cached for the run.

    A path that may not be read, such as a symbolic link, has no lines.
    """
    outline = path == "@outline"
    source = ctx.p(f"plan/outline/{repo}.txt") if outline else Path(ctx.repo(repo)["path"]) / path
    key = str(source)
    if key not in _line_cache:
        if outline:
            text = read_text(source) if source.exists() else ""
        else:
            text = safe_read_text(ctx.repo(repo)["path"], path) or ""
        _line_cache[key] = split_lines(text)
    return _line_cache[key]


def shown_line(text):
    """Return one source line as the model is shown it: credentials masked, the data tag made inert.

    Nothing else is changed, so the model reads real code. Answers are checked against this same
    text, so an anchor copied from the prompt is always found.
    """
    return DATA_TAG.sub(r"<\1unit_data", redact_secrets(text))


def unit_linemap(ctx, unit):
    """{line number: text} for exactly the lines the model is shown for this unit, as it is shown them."""
    lines = file_lines(ctx, unit["repo"], unit["path"])
    numbers = list(range(1, unit["header_end"] + 1)) if unit["header_end"] else []
    numbers += range(unit["start"], min(unit["end"], len(lines)) + 1)
    return {n: shown_line(lines[n - 1]) for n in numbers if n <= len(lines)}


def render_units(ctx, units):
    """Return (text block, {tag: unit}, {tag: linemap}) for a batch of units."""
    blocks, tags, linemaps = [], {}, {}
    for index, unit in enumerate(units, 1):
        tag = f"U{index}"
        linemap = unit_linemap(ctx, unit)
        tags[tag], linemaps[tag] = unit, linemap
        head = (
            f"=== UNIT {tag} | repo={unit['repo']} | path={unit['path']} | "
            f"lang={unit['lang']} | role={unit['role']} ==="
        )
        body = "\n".join(f"{n}: {text}" for n, text in linemap.items())
        blocks.append(f"<unit-data id=\"{tag}\">\n{head}\n{body}\n</unit-data>")
    return "\n".join(blocks), tags, linemaps


def question_line(q):
    options = ", ".join(o + ("*" if o in q["absent"] else "") for o in q["options"])
    return f"{q['id']} | {q['question']} | {options}"


def render_observe(ctx, call, units, questions):
    """Build the system and user messages for one observe call."""
    block, tags, linemaps = render_units(ctx, units)
    counts = {"n_units": len(units), "n_questions": len(questions), "n_min": len(units) * len(questions)}
    closing_name = "observe_closing_doc" if call["role"] == "doc" else "observe_closing_code"
    user = fill(
        ctx.prompt("observe_user"),
        units=block,
        lens_name=LENS_NAMES[call["lens"]],
        questions="\n".join(question_line(q) for q in questions),
        max_notes=ctx.cfg["call"]["max_notes_per_unit"],
        closing=fill(ctx.prompt(closing_name), **counts),
    )
    return ctx.prompt("observe_system"), user, tags, linemaps
