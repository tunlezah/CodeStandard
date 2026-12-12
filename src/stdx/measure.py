"""Stage 2. Measure: everything that needs no judgement is counted here, not asked of a model."""

import re
from collections import Counter, defaultdict
from pathlib import Path

from .config import PROMPT_OVERHEAD
from .inventory import TEST_DIRS, in_scope, load_inventories
from .lang_c import MEASURED as C_MEASURED, measure_c
from .lang_python import import_graph, measure_python
from .util import est_tokens, log, name_case, percentile, safe_read_text, write_json, write_jsonl, write_text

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
        for number, line in enumerate(text.splitlines(), 1):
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


def measure_repo(ctx, inv):
    root = Path(inv["path"])
    files = in_scope(inv)
    code = [f for f in files if f["lang"] != "doc"]
    src_dirs = {"/".join(f["path"].split("/")[:-1]) for f in code if f["role"] != "test"}
    answers, symbols, imports, py_imports = [], {}, {}, {}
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

    for f in code:
        text = safe_read_text(root, f["path"]) or ""
        lines = text.splitlines()
        one = file_stats(lines, f["lang"])
        agg = stats[f["lang"]]
        agg["files"] += 1
        agg["file_lines"].append(len(lines))
        agg["comment_lines"] += one["comment_lines"]
        agg["code_lines"] += one["code_lines"]
        agg["lengths"].update(one["lengths"])
        if one["indent"]:
            agg["indent"][one["indent"]] += 1
        option = file_name_answer(f["path"])
        if option:
            answer(f, "NAM-05", option, 0, "")
        if f["role"] == "test":
            answer(f, "TST-01", test_location_answer(f["path"], src_dirs), 0, "")
        if f["lang"] == "python":
            measured = measure_python(text)
            if measured is None:
                agg["unparsed"] += 1
                continue
            for qid, opt, line, anchor in measured["answers"]:
                answer(f, qid, opt, line, anchor)
            agg["function_lines"] += measured["function_lines"]
            symbols[f["path"]], imports[f["path"]] = measured["symbols"], measured["imports"]
            py_imports[f["path"]] = measured["imports"]
        elif f["lang"] in ("c", "cpp"):
            measured = measure_c(text)
            for qid, opt, line, anchor in measured["answers"]:
                answer(f, qid, opt, line, anchor)
            symbols[f["path"]] = [f"{m.group(1)} {m.group(2)}" for m in map(SYMBOL.match, lines) if m]
            imports[f["path"]] = [m.group(1).strip() for m in map(IMPORT.match, lines) if m]
        else:
            symbols[f["path"]] = [f"{m.group(1)} {m.group(2)}" for m in map(SYMBOL.match, lines) if m]
            imports[f["path"]] = [m.group(1).strip() for m in map(IMPORT.match, lines) if m]

    if any(f["lang"] == "python" for f in code):
        pseudo = {"path": "", "lang": "python", "role": "src"}
        for name, option, line, anchor in pinning_answers(root):
            answer({**pseudo, "path": name}, "DEP-05", option, line, anchor)

    graph, graph_lines = {}, []
    if len(py_imports) > 1:
        edges, cycles = import_graph(py_imports)
        fan_in = Counter(dst for targets in edges.values() for dst in targets)
        graph = {
            "modules": len(edges),
            "edges": sum(len(t) for t in edges.values()),
            "cycles": cycles,
            "top_fan_in": fan_in.most_common(5),
        }
        graph_lines = [
            f"PYTHON IMPORT GRAPH: {graph['modules']} files, {graph['edges']} internal imports, "
            f"{len(cycles)} import cycles"
        ]
        graph_lines += [f"cycle: {' <-> '.join(group)}" for group in cycles[:10]]
        graph_lines += [f"most imported: {path} (by {n} files)" for path, n in graph["top_fan_in"]]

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
            "import_graph": graph,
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
    """True when stage 2 answers this question for this language, so no model call is needed."""
    if question["source"] != "script":
        return False
    from .lang_python import MEASURED as python_measured

    return question["id"] in MEASURED_ALL or (
        lang == "python" and question["id"] in python_measured
    ) or (lang in ("c", "cpp") and question["id"] in C_MEASURED)
