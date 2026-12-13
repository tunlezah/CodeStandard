"""Python language support, built on the standard library's ast and tokenize modules."""

import ast
import io
import tokenize
from collections import Counter

from .util import est_tokens, k_prefixed, name_case, split_lines, window_chunks

# question ids this module answers without a model
MEASURED = {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01", "TYP-01", "DEP-05"}


def _report(counter, min_share=0.9):
    """Options worth reporting: the dominant one alone, or every option with a 10% share."""
    total = sum(counter.values())
    if not total:
        return []
    top, count = counter.most_common(1)[0]
    if count / total >= min_share:
        return [top]
    return [option for option, n in counter.most_common() if n / total >= 0.1]


def _is_literal(node):
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.UnaryOp):
        return _is_literal(node.operand)
    if isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_literal(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(_is_literal(v) for v in node.values)
    return False


def _fully_annotated(func):
    args = func.args.posonlyargs + func.args.args + func.args.kwonlyargs
    named = [a for a in args if a.arg not in ("self", "cls")]
    if not all(a.annotation for a in named):
        return False
    return func.returns is not None or func.name == "__init__"


def measure_python(text):
    """Measure one Python file.

    Returns None when the file does not parse. Otherwise a dict with:
      answers  - [(question id, option, line, anchor)]
      function_lines, symbols, imports
    """
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return None
    counts = {q: Counter() for q in ("NAM-01", "NAM-02", "NAM-03", "NAM-04")}
    first = {}

    def see(qid, option, line, anchor):
        counts[qid][option] += 1
        first.setdefault((qid, option), (line, anchor))

    funcs = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    for func in funcs:
        if not (func.name.startswith("__") and func.name.endswith("__")):
            case = name_case(func.name)
            if case != "neutral":
                option = case if case in ("snake_case", "camelCase", "PascalCase") else "other"
                see("NAM-01", option, func.lineno, func.name)
        local_names = [(a.arg, func.lineno) for a in func.args.posonlyargs + func.args.args + func.args.kwonlyargs]
        local_names += [
            (n.id, n.lineno) for n in ast.walk(func) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
        ]
        for name, line in local_names:
            case = name_case(name)
            if name in ("self", "cls") or case == "neutral":
                continue
            see("NAM-02", case if case in ("snake_case", "camelCase") else "other", line, name)
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            case = name_case(node.name)
            option = {"PascalCase": "PascalCase", "snake_case": "snake_case", "neutral": "snake_case"}.get(
                case, "other"
            )
            see("NAM-03", option, node.lineno, node.name)
    for node in tree.body:
        targets = []
        if isinstance(node, ast.Assign) and _is_literal(node.value):
            targets = [t for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and node.value is not None and _is_literal(node.value):
            targets = [node.target] if isinstance(node.target, ast.Name) else []
        for target in targets:
            if target.id.startswith("__"):
                continue
            case = name_case(target.id)
            option = "UPPER_SNAKE" if case == "UPPER_SNAKE" else "other" if case == "other" else "same_as_variables"
            option = "kPascalCase" if k_prefixed(target.id) else option
            see("NAM-04", option, node.lineno, target.id)

    answers = []
    for qid, counter in counts.items():
        for option in _report(counter):
            answers.append((qid, option) + first[(qid, option)])

    public = [f for f in funcs if not f.name.startswith("_")]
    if public:
        documented = [f for f in public if ast.get_docstring(f)]
        share = len(documented) / len(public)
        if share >= 0.9:
            answers.append(("DOC-01", "all_or_nearly_all", documented[0].lineno, documented[0].name))
        elif share == 0:
            answers.append(("DOC-01", "none", 0, ""))
        else:
            answers.append(("DOC-01", "some", documented[0].lineno, documented[0].name))
    if funcs:
        full = [f for f in funcs if _fully_annotated(f)]
        public_full = [f for f in public if _fully_annotated(f)]
        if len(full) / len(funcs) >= 0.9:
            answers.append(("TYP-01", "all_signatures", full[0].lineno, full[0].name))
        elif public and len(public_full) / len(public) >= 0.9:
            answers.append(("TYP-01", "public_only", public_full[0].lineno, public_full[0].name))
        elif not full:
            answers.append(("TYP-01", "none", 0, ""))
        else:
            answers.append(("TYP-01", "sporadic", full[0].lineno, full[0].name))

    symbols, imports = [], []
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            symbols.append(f"class {node.name}({bases})" if bases else f"class {node.name}")
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            symbols.append(f"def {node.name}({', '.join(a.arg for a in node.args.args)})")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = "." * node.level + (node.module or "")
            imports.append(base)
            joiner = "" if base.endswith(".") or not base else "."
            imports += [f"{base}{joiner}{alias.name}" for alias in node.names if alias.name != "*"]
    return {
        "answers": answers,
        "function_lines": [f.end_lineno - f.lineno + 1 for f in funcs],
        "symbols": symbols,
        "imports": imports,
    }


def chunk_python(text, max_tokens):
    """Split a large file at top-level definitions.

    Returns (header_end, spans). The header is the leading docstring and imports, capped at
    60 lines; it is shown again above every later chunk so each chunk reads on its own.
    """
    lines = split_lines(text)
    try:
        body = ast.parse(text).body
    except (SyntaxError, ValueError):
        return 0, window_chunks(lines, max_tokens)
    header_end = 0
    for node in body:
        is_docstring = isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
        if isinstance(node, (ast.Import, ast.ImportFrom)) or is_docstring:
            header_end = node.end_lineno
        else:
            break
    header_end = min(header_end, 60)
    spans, start, acc = [], header_end + 1, 0
    for node in body:
        if node.end_lineno <= header_end:
            continue
        cost = sum(est_tokens(line) for line in lines[max(node.lineno, start) - 1 : node.end_lineno])
        if acc and acc + cost > max_tokens:
            end = getattr(node, "decorator_list", None) and min(d.lineno for d in node.decorator_list) or node.lineno
            spans.append((start, end - 1))
            start, acc = end, 0
        acc += cost
    if start <= len(lines):
        spans.append((start, len(lines)))
    # a single definition larger than the budget is cut into plain line windows
    final = []
    for first, last in spans:
        block = lines[first - 1 : last]
        if sum(est_tokens(line) for line in block) > max_tokens * 1.2:
            final += window_chunks(block, max_tokens, first=first)
        else:
            final.append((first, last))
    return header_end, final


def mask_python(text):
    """Return the file's lines with comments and string contents blanked out, same line count."""
    lines = split_lines(text)
    grid = [list(line) for line in lines]
    hidden = {tokenize.COMMENT, tokenize.STRING}
    for name in ("FSTRING_MIDDLE",):
        if hasattr(tokenize, name):
            hidden.add(getattr(tokenize, name))
    try:
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type not in hidden:
                continue
            (row1, col1), (row2, col2) = tok.start, tok.end
            for row in range(row1, row2 + 1):
                if row - 1 >= len(grid):
                    break
                begin = col1 if row == row1 else 0
                end = col2 if row == row2 else len(grid[row - 1])
                for col in range(begin, min(end, len(grid[row - 1]))):
                    grid[row - 1][col] = " "
    except (tokenize.TokenError, IndentationError, SyntaxError):
        return lines
    return ["".join(row) for row in grid]


def import_graph(file_imports):
    """Resolve imports between a repo's own Python files.

    file_imports maps path -> imported names. Returns (edges, cycles) where edges maps
    path -> set of imported paths and cycles is a list of groups of mutually importing files.
    """
    modules = {}
    for path in file_imports:
        parts = path[:-3].split("/")
        if parts[-1] == "__init__":
            parts = parts[:-1]
        if not parts:
            continue
        modules.setdefault(".".join(parts), path)
        if parts[0] in ("src", "lib", "python") and len(parts) > 1:
            modules.setdefault(".".join(parts[1:]), path)
    edges = {path: set() for path in file_imports}
    for path, names in file_imports.items():
        package = path.split("/")[:-1]
        for name in names:
            if name.startswith("."):
                level = len(name) - len(name.lstrip("."))
                base = package[: len(package) - (level - 1)] if level > 1 else package
                rest = name.lstrip(".")
                target = modules.get(".".join(base + ([rest] if rest else [])))
            else:
                target = modules.get(name)
            if target and target != path:
                edges[path].add(target)
    return edges, _cycles(edges)


def _cycles(edges):
    """Strongly connected components with more than one member (iterative Kosaraju)."""
    order, seen = [], set()
    for root in sorted(edges):
        if root in seen:
            continue
        stack = [(root, iter(sorted(edges[root])))]
        seen.add(root)
        while stack:
            node, children = stack[-1]
            for child in children:
                if child not in seen:
                    seen.add(child)
                    stack.append((child, iter(sorted(edges.get(child, ())))))
                    break
            else:
                order.append(node)
                stack.pop()
    reverse = {n: set() for n in edges}
    for src, targets in edges.items():
        for dst in targets:
            reverse.setdefault(dst, set()).add(src)
    groups, assigned = [], set()
    for root in reversed(order):
        if root in assigned:
            continue
        group, stack = [], [root]
        assigned.add(root)
        while stack:
            node = stack.pop()
            group.append(node)
            for nxt in reverse.get(node, ()):
                if nxt not in assigned:
                    assigned.add(nxt)
                    stack.append(nxt)
        if len(group) > 1:
            groups.append(sorted(group))
    return sorted(groups)
