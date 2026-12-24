"""Stage 2. Measure: everything that needs no judgement is counted here, not asked of a model."""

import re
from collections import Counter, defaultdict
from pathlib import Path

from .config import PROMPT_OVERHEAD
from .inventory import TEST_DIRS, in_scope, load_inventories
from .languages import decided, import_graph, measure, measured, plain_file_name, repo_answers, repo_context
from .util import (
    est_tokens,
    log,
    name_case,
    percentile,
    safe_read_text,
    split_lines,
    write_json,
    write_jsonl,
    write_text,
)

# questions answered by script for every language
MEASURED_ALL = {"NAM-05", "TST-01"}
HASH_COMMENT = ("python", "shell", "ruby", "powershell")
SYMBOL = re.compile(
    r"^\s*(?:pub\s+|export\s+|static\s+|async\s+|public\s+|private\s+)*"
    r"(def|class|func|fn|function|struct|interface|enum|impl|trait|type|module|namespace)\s+([A-Za-z_][\w:]*)"
)
IMPORT = re.compile(r"^\s*(?:import|from|#include|use|require)\b\s*(.{1,80})")


def comment_prefixes(lang):
    return ("#",) if lang in HASH_COMMENT else ("//", "/*", "*")


def file_stats(lines, lang):
    """Formatting facts for one file: indent style, line lengths, comment lines."""
    tabs = sum(1 for line in lines if line.startswith("\t"))
    widths = [len(line) - len(line.lstrip(" ")) for line in lines if line.startswith(" ") and line.strip()]
    if tabs > len(widths):
        indent = "tabs"
    elif widths:
        unit = min(widths)
        indent = f"spaces-{unit}" if unit in (2, 3, 4, 8) else "spaces-other"
    else:
        indent = None
    prefixes = comment_prefixes(lang)
    return {
        "indent": indent,
        "lengths": [len(line) for line in lines],
        "comment_lines": sum(1 for line in lines if line.strip().startswith(prefixes)),
        "code_lines": sum(1 for line in lines if line.strip()),
    }


def file_name_answer(path):
    stem = path.rsplit("/", 1)[-1].split(".")[0]
    if "-" in stem:
        return "kebab-case" if stem.islower() else "other"
    case = name_case(stem)
    return {"snake_case": "snake_case", "PascalCase": "PascalCase", "camelCase": "camelCase"}.get(case)


def test_location_answer(path, src_dirs):
    parts = path.split("/")
    if parts[0].lower() in TEST_DIRS:
        return "separate_tree"
    return "beside_source" if "/".join(parts[:-1]) in src_dirs else "separate_tree"


def pinning_answers(root):
    """DEP-05 from requirements*.txt at the repo root: exact, range or unpinned."""
    out = []
    for req in sorted(Path(root).glob("requirements*.txt")):
        text = safe_read_text(root, req.name)
        if text is None:
            continue  # a link, or not a regular file: never read
        seen = Counter()
        for number, line in enumerate(split_lines(text), 1):
            spec = line.split("#")[0].strip()
            if not spec or spec.startswith("-"):
                continue
            option = "exact" if "==" in spec else "range" if re.search(r"[<>~!]=?|\^", spec) else "unpinned"
            if not seen[option]:
                out.append((req.name, option, number, spec.split()[0][:40]))
            seen[option] += 1
    return out


def build_outline(repo, files, symbols, imports, graph_lines, budget):
    """A text view of the whole repo for the architecture lens: tree, import graph, symbols, imports."""
    dirs = Counter("/".join(f["path"].split("/")[:-1]) or "." for f in files)
    lines = [f"REPO {repo}", "", "DIRECTORIES (files in each)"]
    lines += [f"{d}/ ({n})" for d, n in sorted(dirs.items())[:200]]
    if graph_lines:
        lines += [""] + graph_lines
    lines += ["", "TOP-LEVEL SYMBOLS PER FILE"]
    lines += [f"{path}: {'; '.join(symbols[path][:12])}" for path in sorted(symbols) if symbols[path]]
    lines += ["", "IMPORTS PER FILE"]
    lines += [f"{path}: {', '.join(sorted(set(imports[path]))[:15])}" for path in sorted(imports) if imports[path]]
    kept, used = [], 0
    for line in lines:
        used += est_tokens(line)
        if used > budget:
            kept.append("(outline truncated to fit the call budget)")
            break
        kept.append(line)
    return "\n".join(kept) + "\n"


def language_graph(lang, root, file_imports):
    """Return (summary, outline lines) for one language's import graph, or ({}, []) when there is none.

    The summary counts the nodes and the imports between them and lists the import cycles and the
    most imported nodes. The lines say the same to the model that reads the outline.
    """
    built = import_graph(lang, root, file_imports) if len(file_imports) > 1 else None
    if built is None:
        return {}, []
    edges, cycles, unit = built
    fan_in = Counter(target for targets in edges.values() for target in targets)
    graph = {
        "unit": unit,
        "modules": len(edges),
        "edges": sum(len(targets) for targets in edges.values()),
        "cycles": cycles,
        "top_fan_in": fan_in.most_common(5),
    }
    lines = [
        f"{lang.upper()} IMPORT GRAPH: {graph['modules']} {unit}, {graph['edges']} internal imports, "
        f"{len(cycles)} import cycles"
    ]
    lines += [f"cycle: {' <-> '.join(node or '.' for node in group)}" for group in cycles[:10]]
    lines += [f"most imported: {node or '.'} (by {n} {unit})" for node, n in graph["top_fan_in"]]
    return graph, lines


def file_contexts(root, code):
    """Return {language: repo_context()} for the languages of a repo's code files."""
    listed = [(f["path"], f["lang"]) for f in code]
    return {lang: repo_context(lang, root, listed) for lang in sorted({f["lang"] for f in code})}


def file_answers(f, text, src_dirs, context):
    """Return (reading, answers) for one code file.

    reading is what measure() gives for the file. answers are its script answers as (question id,
    option, line, anchor): the file name, where a test file lives, then what its reader found.
    src_dirs are the directories that hold the repo's source files.
    """
    settled = decided(f["lang"])
    found = []
    option = file_name_answer(plain_file_name(f["lang"], f["path"]))
    if option and "NAM-05" not in settled:
        found.append(("NAM-05", option, 0, ""))
    if f["role"] == "test" and "TST-01" not in settled:
        found.append(("TST-01", test_location_answer(f["path"], src_dirs), 0, ""))
    reading = measure(f["lang"], text, f["path"], context)
    if reading:
        found += reading["answers"]
    return reading, found


def build_answers(root, code):
    """Return the answers read from a repo's dependency and build files as (file, question id, option,
    line, anchor). file stands for the build file: its path, the language it serves and the role src."""
    out = []
    if any(f["lang"] == "python" for f in code):
        for name, option, line, anchor in pinning_answers(root):
            out.append(({"path": name, "lang": "python", "role": "src"}, "DEP-05", option, line, anchor))
    for lang in sorted({f["lang"] for f in code}):
        paths = [f["path"] for f in code if f["lang"] == lang]
        for name, qid, option, line, anchor in repo_answers(lang, root, paths):
            out.append(({"path": name, "lang": lang, "role": "src"}, qid, option, line, anchor))
    return out


def script_answers(root, code):
    """Return every script answer for a repo's code files as (file, question id, option, line, anchor).

    code are inventory entries; the answers are those stage 2 writes for them.
    """
    src_dirs = source_dirs(code)
    contexts = file_contexts(root, code)
    out = []
    for f in code:
        _, found = file_answers(f, safe_read_text(root, f["path"]) or "", src_dirs, contexts[f["lang"]])
        out += [(f, *row) for row in found]
    return out + build_answers(root, code)


def source_dirs(code):
    """Return the directories that hold a repo's non-test code files."""
    return {"/".join(f["path"].split("/")[:-1]) for f in code if f["role"] != "test"}


def measure_repo(ctx, inv):
    root = Path(inv["path"])
    files = in_scope(inv)
    code = [f for f in files if f["lang"] != "doc"]
    src_dirs = source_dirs(code)
    answers, symbols, imports, read_imports = [], {}, {}, defaultdict(dict)
    stats = defaultdict(
        lambda: {
            "files": 0,
            "indent": Counter(),
            "lengths": Counter(),
            "comment_lines": 0,
            "code_lines": 0,
            "file_lines": [],
            "function_lines": [],
            "unparsed": 0,
        }
    )

    def answer(f, qid, option, line, anchor):
        answers.append(
            {
                "repo": inv["repo"],
                "tier": inv["tier"],
                "path": f["path"],
                "lang": f["lang"],
                "role": f["role"],
                "unit_id": "",
                "qid": qid,
                "option": option,
                "line": line,
                "anchor": anchor,
                "source": "script",
                "round": 0,
                "call_id": "",
            }
        )

    contexts = file_contexts(root, code)
    for f in code:
        text = safe_read_text(root, f["path"]) or ""
        lines = split_lines(text)
        one = file_stats(lines, f["lang"])
        agg = stats[f["lang"]]
        agg["files"] += 1
        agg["file_lines"].append(len(lines))
        agg["comment_lines"] += one["comment_lines"]
        agg["code_lines"] += one["code_lines"]
        agg["lengths"].update(one["lengths"])
        if one["indent"]:
            agg["indent"][one["indent"]] += 1
        reading, found = file_answers(f, text, src_dirs, contexts[f["lang"]])
        for qid, opt, line, anchor in found:
            answer(f, qid, opt, line, anchor)
        if reading is None:
            agg["unparsed"] += 1
            continue
        if reading:
            agg["function_lines"] += reading["function_lines"]
        if reading and (reading["symbols"] or reading["imports"]):
            symbols[f["path"]], imports[f["path"]] = reading["symbols"], reading["imports"]
        else:  # no reader for this language, or one that does not list declarations: fall back to line patterns
            symbols[f["path"]] = [f"{m.group(1)} {m.group(2)}" for m in map(SYMBOL.match, lines) if m]
            imports[f["path"]] = [m.group(1).strip() for m in map(IMPORT.match, lines) if m]
        if reading:
            read_imports[f["lang"]][f["path"]] = reading["imports"]

    for f, qid, option, line, anchor in build_answers(root, code):
        answer(f, qid, option, line, anchor)

    graphs, graph_lines = {}, []
    for lang, file_imports in sorted(read_imports.items()):
        graph, lines_for_outline = language_graph(lang, root, file_imports)
        if graph:
            graphs[lang] = graph
            graph_lines += lines_for_outline

    budget = ctx.cfg["call"]["code_tokens"]
    if ctx.prompt_budget is not None:
        budget = min(budget, max(0, ctx.prompt_budget - PROMPT_OVERHEAD))
    outline = build_outline(inv["repo"], code, symbols, imports, graph_lines, budget)
    write_text(ctx.p(f"plan/outline/{inv['repo']}.txt"), outline)

    languages = {}
    for lang, agg in sorted(stats.items()):
        lengths = [length for length, n in agg["lengths"].items() for _ in range(n)]
        languages[lang] = {
            "files": agg["files"],
            "unparsed": agg["unparsed"],
            "indent": dict(agg["indent"]),
            "line_length_p95": percentile(lengths, 95),
            "line_length_max": max(lengths, default=0),
            "file_lines_median": percentile(agg["file_lines"], 50),
            "function_lines_median": percentile(agg["function_lines"], 50),
            "function_lines_p95": percentile(agg["function_lines"], 95),
            "comment_share": round(agg["comment_lines"] / agg["code_lines"], 3) if agg["code_lines"] else 0,
        }
    write_json(
        ctx.p(f"metrics/{inv['repo']}.json"),
        {
            "repo": inv["repo"],
            "languages": languages,
            "import_graph": graphs.get("python", {}),
            "import_graphs": graphs,
            "script_answers": len(answers),
            "outline_tokens": est_tokens(outline),
        },
    )
    write_jsonl(ctx.p(f"metrics/{inv['repo']}.answers.jsonl"), answers)
    return len(answers)


def run_measure(ctx, only_repo=None):
    summary = {}
    for inv in load_inventories(ctx):
        if only_repo and inv["repo"] != only_repo:
            continue
        summary[inv["repo"]] = measure_repo(ctx, inv)
        log(f"measure {inv['repo']}: {summary[inv['repo']]} script answers")
    return summary


def is_script_measured(question, lang):
    """True when no model call is needed for this question in this language.

    Either stage 2 answers it, or the language itself settles it and there is no practice to find.
    """
    if question["id"] in decided(lang):
        return True
    if question["source"] != "script":
        return False
    return question["id"] in MEASURED_ALL or question["id"] in measured(lang)
