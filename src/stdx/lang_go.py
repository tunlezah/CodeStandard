"""Go support: reads a file's declarations from its tokens, with the standard library alone.

Go's top level is regular: every declaration starts with package, import, const, var, type or
func, and a body is a balanced group of braces. scan() walks that structure over the code that
stdx.lexing leaves once comments and literals are set aside.
"""

import re

from . import pack_go
from .lang_common import chunk_at, coverage, tally
from .lang_python import _cycles
from .lexing import code_lines, code_tokens, comments, line_of, line_starts, mask, skip_group
from .util import k_prefixed, safe_read_text, split_lines

# question ids this module answers without a model
MEASURED = {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01"} | pack_go.MEASURED
# questions Go itself settles: they are not asked, and no practice is reported for them
DECIDED = {
    "TYP-01": "Go is statically typed: every parameter and result has a declared type.",
    "TST-01": "Go builds a package's tests from the _test.go files in the package's own directory.",
    "DEP-05": "go.mod records one exact version for every module it requires.",
    "NAM-08": "A Go name is exported when it starts with a capital letter; there is no other marker.",
    "STR-02": "Go has no inheritance; types are built by embedding.",
    "ERR-08": "Go has no assert statement.",
}
# what one node of the import graph is: Go imports packages, which are directories
GRAPH_UNIT = "packages"
MODULE_LINE = re.compile(r"^\s*module\s+\"?([^\s\"]+)", re.M)
# file-name endings the go tool gives a meaning to; they say nothing about how the team names files
FORCED_ENDINGS = re.compile(
    r"(_test)?(_(aix|android|darwin|dragonfly|freebsd|illumos|ios|js|linux|netbsd|openbsd|plan9|solaris|wasip1"
    r"|windows|unix|386|amd64|arm|arm64|loong64|mips|mips64|mips64le|mipsle|ppc64|ppc64le|riscv64|s390x|wasm))*"
    r"(_test)?\Z"
)
# functions the testing package finds by name, so the name follows its rule and not the team's
TEST_FUNCTION = re.compile(r"(Test|Benchmark|Example|Fuzz)(?![a-z])")
# where one word ends and the next begins inside a MixedCaps name: serveOne, HTTPServer, sha256Sum
WORD_BREAK = re.compile(r"[a-z0-9][A-Z]|[A-Z][A-Z][a-z]")
SHORT_DECLARATION = re.compile(r"(?<![\w.\])])((?:[^\W\d]\w*\s*,\s*)*[^\W\d]\w*)\s*:=")
VAR_DECLARATION = re.compile(r"\bvar\s+((?:[^\W\d]\w*\s*,\s*)*[^\W\d]\w*)")

CODE = re.compile(r"[^\W\d]\w*|\d[\w.]*|:=|\.\.\.|<-|\n|[^\s\w]")
WORD = re.compile(r"[^\W\d]\w*\Z")
# a newline ends a statement only after one of these, or after a name or a number
CLOSERS = {")", "]", "}", '"'}
# the tokens that can begin a type, used to tell "name Type" from a bare type
TYPE_STARTS = {"*", "[", "...", "<-", "("}
# keywords that begin a type, so the word is not a parameter name
TYPE_WORDS = {"func", "map", "chan", "struct", "interface"}
# the keywords of the Go specification
KEYWORDS = TYPE_WORDS | {
    "break", "case", "const", "continue", "default", "defer", "else", "fallthrough", "for", "go", "goto", "if",
    "import", "package", "range", "return", "select", "switch", "type", "var",
}
# comment lines that are instructions to a tool, not documentation
DIRECTIVE = re.compile(r"//(?:line |extern |export |[a-z0-9]+:[a-z0-9])")


def is_word(token):
    """True for a name, a keyword or a number: a token made of letters, digits and underscores."""
    return WORD.match(token) is not None or token[:1].isdigit()


def statement_end(toks, index):
    """Return the index of the newline or semicolon that ends the statement beginning at toks[index]."""
    previous = None
    while index < len(toks):
        token = toks[index][0]
        if token in ("(", "[", "{"):
            index, previous = skip_group(toks, index), ")"
            continue
        if token in (")", "]", "}"):
            return index  # the end of an enclosing group
        if token == ";" or (token == "\n" and previous and (previous in CLOSERS or is_word(previous[0]))):
            return index
        if token != "\n":
            previous = token
        index += 1
    return index


def skip_blank(toks, index):
    """Return the index of the first token at or after index that is not a newline or a semicolon."""
    while index < len(toks) and toks[index][0] in ("\n", ";"):
        index += 1
    return index


def split_commas(toks):
    """Split a token list at the commas that are not inside brackets."""
    parts, current, depth = [], [], 0
    for tok in toks:
        token = tok[0]
        if token in ("(", "[", "{"):
            depth += 1
        elif token in (")", "]", "}"):
            depth -= 1
        if token == "," and depth == 0:
            parts.append(current)
            current = []
        elif token != "\n":
            current.append(tok)
    if current:
        parts.append(current)
    return parts


def has_name(part):
    """True when a parameter or field reads 'name Type' and not just 'Type'."""
    if len(part) < 2 or not is_word(part[0][0]) or part[0][0] in TYPE_WORDS:
        return False
    second = part[1][0]
    if second == "[":  # 'xs []T' and 'm [4]T' go on after the bracket; a generic type 'List[T]' ends there
        return skip_group(part, 1) < len(part)
    return is_word(second) or second in TYPE_STARTS


def type_text(part):
    """Return the source text of a type from its tokens, close enough to read and to compare."""
    out = ""
    for token, _, _ in part:
        out += (" " if out and is_word(out[-1]) and is_word(token[0]) else "") + token
    return out


def named_list(toks):
    """Read a parameter or result list into [(name, type)]; name is '' where the list gives only types.

    Go allows 'a, b int': a bare name takes the type of the next named entry.
    """
    parts = [part for part in split_commas(toks) if part]
    if not any(has_name(part) for part in parts):
        return [("", type_text(part)) for part in parts]
    out, waiting = [], []
    for part in parts:
        if has_name(part):
            kind = type_text(part[1:])
            out += [(name, kind) for name in waiting] + [(part[0][0], kind)]
            waiting = []
        else:
            waiting.append(part[0][0])
    return out + [(name, "") for name in waiting]


def read_receiver(toks):
    """Return (receiver name, receiver type name) from the tokens between a method's first brackets."""
    before = toks[: next((i for i, tok in enumerate(toks) if tok[0] == "["), len(toks))]
    words = [tok[0] for tok in before if is_word(tok[0])]
    if not words:
        return "", ""
    return (words[0] if len(words) > 1 else ""), words[-1]


def read_fields(toks):
    """Return [(name, type, offset)] for the named fields of a struct body; embedded types are skipped."""
    fields, index = [], skip_blank(toks, 0)
    while index < len(toks):
        end = statement_end(toks, index)
        statement = [tok for tok in toks[index:end] if tok[0] not in ("\n", '"')]
        for name, kind in named_list(statement) if statement else []:
            if name:
                fields.append((name, kind, toks[index][1]))
        index = skip_blank(toks, end + 1)
    return fields


def read_methods(toks):
    """Return the method names an interface body declares."""
    names, index = [], skip_blank(toks, 0)
    while index < len(toks):
        end = statement_end(toks, index)
        if end - index >= 2 and is_word(toks[index][0]) and toks[index + 1][0] == "(":
            names.append(toks[index][0])
        index = skip_blank(toks, end + 1)
    return names


def scan(text):
    """Read one Go file. Returns a dict:

      package    the package name
      imports    [{path, alias, line}]
      functions  [{name, receiver, receiver_name, params, results, line, end, body, exported}]
                 params and results are [(name, type)]; body is (start, end) offsets or None
      types      [{name, kind, line, end, exported, fields, methods}]; kind is struct, interface or other;
                 fields are [(name, type, line)]
      values     [{name, kind, line, exported}]; kind is const or var
      docs       {line: text} for each declaration line that has a comment directly above it
      starts     the line of every top-level func, type, const and var keyword
      header_end the last line of the package clause and the imports
    """
    toks = code_tokens(text, "go", CODE)
    starts = line_starts(text)
    found = {"package": "", "package_line": 1, "imports": [], "functions": [], "types": [], "values": []}
    found.update(starts=[], header_end=0)

    def line(index):
        return line_of(starts, toks[min(index, len(toks) - 1)][1]) if toks else 1

    def specs(index):
        """Yield (first, last) token indexes of each spec after a keyword: one spec, or each line of a group."""
        if index < len(toks) and toks[index][0] == "(":
            close = skip_group(toks, index) - 1
            index = skip_blank(toks, index + 1)
            while index < close:
                end = min(statement_end(toks, index), close)
                if end > index:
                    yield index, end
                index = skip_blank(toks, end + 1)
        else:
            yield index, statement_end(toks, index)

    def after(index):
        """Return the index just past whatever the keyword at toks[index] declares."""
        if index + 1 < len(toks) and toks[index + 1][0] == "(":
            return skip_group(toks, index + 1)
        return statement_end(toks, index + 1)

    def read_import(first, last):
        literal = next((tok for tok in toks[first:last] if tok[0] == '"'), None)
        if literal:
            alias = toks[first][0] if toks[first][0] != '"' else ""
            found["imports"].append(
                {"path": text[literal[1] + 1 : literal[2] - 1], "alias": alias, "line": line(first)}
            )

    def read_type(first, last):
        name, index = toks[first][0], first + 1
        if index < last and toks[index][0] == "[" and skip_group(toks, index) - index > 3:
            index = skip_group(toks, index)  # type parameters; '[N]T' and '[]T' are part of the type itself
        if index < last and toks[index][0] == "=":
            index += 1
        kind = toks[index][0] if index < last and toks[index][0] in ("struct", "interface") else "other"
        body, struct = [], kind == "struct"
        if kind != "other" and index + 1 < len(toks) and toks[index + 1][0] == "{":
            body = toks[index + 2 : skip_group(toks, index + 1) - 1]
        found["types"].append(
            {
                "name": name,
                "kind": kind,
                "line": line(first),
                "end": line(last - 1),
                "exported": name[:1].isupper(),
                "fields": [(n, k, line_of(starts, offset)) for n, k, offset in read_fields(body)] if struct else [],
                "methods": read_methods(body) if kind == "interface" else [],
            }
        )

    def read_values(kind, first, last):
        """Record the names a const or var spec declares: 'a, b' up to the type or the '='."""
        expect_name = True
        for index in range(first, last):
            token = toks[index][0]
            if token == "\n":
                continue  # a list of names may run over several lines
            if token == ",":
                expect_name = True
            elif is_word(token) and expect_name:
                found["values"].append(
                    {"name": token, "kind": kind, "line": line(index), "exported": token[:1].isupper()}
                )
                expect_name = False
            else:
                break

    def read_function(index):
        """Read the func declaration at toks[index] and return the index just past it."""
        start, index = index, index + 1
        receiver = ("", "")
        if index < len(toks) and toks[index][0] == "(":
            close = skip_group(toks, index)
            receiver, index = read_receiver(toks[index + 1 : close - 1]), close
        if index >= len(toks) or not is_word(toks[index][0]):
            return statement_end(toks, index)
        name, index = toks[index][0], index + 1
        if index < len(toks) and toks[index][0] == "[":
            index = skip_group(toks, index)
        params = results = []
        if index < len(toks) and toks[index][0] == "(":
            close = skip_group(toks, index)
            params, index = named_list(toks[index + 1 : close - 1]), close
        result_start = index
        while index < len(toks) and toks[index][0] not in ("{", "\n", ";"):
            token = toks[index][0]
            if token in ("(", "["):
                index = skip_group(toks, index)
            elif token in ("struct", "interface") and index + 1 < len(toks) and toks[index + 1][0] == "{":
                index = skip_group(toks, index + 1)
            else:
                index += 1
        result = toks[result_start:index]
        if result and result[0][0] == "(":
            results = named_list(result[1:-1])
        elif result:
            results = [("", type_text(result))]
        body, last = None, max(index - 1, start)
        if index < len(toks) and toks[index][0] == "{":
            close = skip_group(toks, index)
            body, last, index = (toks[index][1], toks[close - 1][2]), close - 1, close
        found["functions"].append(
            {
                "name": name,
                "receiver": receiver[1],
                "receiver_name": receiver[0],
                "params": params,
                "results": results,
                "line": line(start),
                "end": line(last),
                "body": body,
                "exported": name[:1].isupper(),
            }
        )
        return index

    index = 0
    while index < len(toks):
        token = toks[index][0]
        if token == "package" and index + 1 < len(toks):
            found["package"], found["package_line"] = toks[index + 1][0], line(index + 1)
            found["header_end"], index = line(index + 1), index + 2
        elif token == "func":
            found["starts"].append(line(index))
            index = read_function(index)
        elif token in ("import", "type", "const", "var"):
            for first, last in specs(index + 1):
                if token == "import":
                    read_import(first, last)
                elif token == "type" and is_word(toks[first][0]):
                    read_type(first, last)
                elif token in ("const", "var"):
                    read_values(token, first, last)
            end = after(index)
            if token == "import":
                found["header_end"] = line(end - 1)
            else:
                found["starts"].append(line(index))
            index = end
        else:
            index += 1
    found["docs"] = doc_lines(text)
    return found


def doc_lines(text):
    """Return {line: comment text} for every line that has a documentation comment ending just above it.

    Lines that only instruct a tool, such as //go:generate, are not documentation.
    """
    lines = split_lines(text)
    owned = {}
    for _, first, last, body in comments(text, "go"):
        whole_lines = not lines[first - 1][: lines[first - 1].find(body[:2])].strip()
        if whole_lines:
            owned[last] = (first, body)
    docs = {}
    for last, (first, body) in owned.items():
        group, top = [body], first
        while top - 1 in owned:
            top, above = owned[top - 1]
            group.insert(0, above)
        prose = [part for part in group if not DIRECTIVE.match(part)]
        if prose:
            docs[last + 1] = "\n".join(prose)
    return docs


def name_style(name):
    """Classify a Go name: mixed_caps, snake_case, upper_snake, other, or neutral for a single word.

    MixedCaps covers both userID and UserID: in Go the first letter says whether the name is
    exported, so it is not a choice of style. A single word (conn, Server, URL) is neutral: it
    reads the same under every convention.
    """
    bare = name.strip("_")
    if "_" in bare:
        return "snake_case" if bare.islower() else "upper_snake" if bare.isupper() else "other"
    return "mixed_caps" if WORD_BREAK.search(bare) else "neutral"


def local_names(code, function, starts):
    """Yield (name, line) for the parameters, named results and local variables of one function."""
    signature_end = function["body"][0] if function["body"] else len(code)
    for name, _ in function["params"] + function["results"]:
        # a signature may run over several lines: cite the one the name is on
        where = re.compile(rf"(?<![\w.]){re.escape(name)}\b").search(code, starts[function["line"] - 1], signature_end)
        if name and where:
            yield name, line_of(starts, where.start())
    if function["body"]:
        first, last = function["body"]
        for pattern in (SHORT_DECLARATION, VAR_DECLARATION):
            for match in pattern.finditer(code, first, last):
                for name in match.group(1).replace(" ", "").split(","):
                    yield name.strip(), line_of(starts, match.start(1))


def measure(text, path=""):
    """Measure one Go file. Returns a dict with:

      answers         [(question id, option, line, anchor)]
      function_lines  the length in lines of every function that has a body
      symbols         one line per declaration, for the repo outline
      imports         the import paths
    """
    found, code, starts = scan(text), mask(text, "go"), line_starts(text)
    is_test = path.endswith("_test.go")
    see, answers = tally()
    judged = [f for f in found["functions"] if not (is_test and TEST_FUNCTION.match(f["name"]))]
    names = [(item["name"], item["line"]) for item in judged + found["types"] + found["values"]]
    names += [(name, line) for kind in found["types"] for name, _, line in kind["fields"]]
    for function in judged:
        style = name_style(function["name"])
        if style != "neutral":
            option = {"mixed_caps": "camelCase", "snake_case": "snake_case"}.get(style, "other")
            see("NAM-01", option, function["line"], function["name"])
    for function in found["functions"]:
        for name, line in local_names(code, function, starts):
            names.append((name, line))
            style = name_style(name)
            if len(name) > 1 and style != "neutral":
                option = {"mixed_caps": "camelCase", "snake_case": "snake_case"}.get(style, "other")
                see("NAM-02", option, line, name)
    for kind in found["types"]:
        style = name_style(kind["name"])
        if style != "neutral":
            option = {"mixed_caps": "PascalCase", "snake_case": "snake_case"}.get(style, "other")
            see("NAM-03", option, kind["line"], kind["name"])
    for value in found["values"]:
        if value["kind"] == "const" and value["name"] != "_":
            style = name_style(value["name"])
            if style != "neutral":
                option = {"upper_snake": "UPPER_SNAKE", "mixed_caps": "same_as_variables"}.get(style, "other")
                see("NAM-04", "kPascalCase" if k_prefixed(value["name"]) else option, value["line"], value["name"])
    public = [(f["line"], f["name"]) for f in judged if f["exported"]]
    documented = [item for item in public if item[0] in found["docs"]]
    idioms = pack_go.measure(found, code, text, starts, path, names)
    return {
        "answers": answers() + coverage("DOC-01", public, documented) + idioms,
        "function_lines": [f["end"] - f["line"] + 1 for f in found["functions"] if f["body"]],
        "symbols": outline_symbols(found),
        "imports": [entry["path"] for entry in found["imports"]],
    }


def outline_symbols(found):
    """Return one short line per type and function, for the repo outline the architecture lens reads."""
    symbols = [f"type {kind['name']} {kind['kind']}" for kind in found["types"] if kind["kind"] != "other"]
    for function in found["functions"]:
        receiver = f"({function['receiver']}) " if function["receiver"] else ""
        params = ", ".join(name or kind for name, kind in function["params"])
        symbols.append(f"func {receiver}{function['name']}({params})")
    return symbols


def plain_file_name(path):
    """Return the path without the endings the go tool reads, such as _test and _linux_amd64."""
    folder, _, name = path.rpartition("/")
    stem, dot, extension = name.partition(".")
    return f"{folder}/{FORCED_ENDINGS.sub('', stem)}{dot}{extension}".lstrip("/")


def chunk(text, max_tokens):
    """Split a large Go file at its top-level declarations.

    Returns (header_end, spans). The header is everything up to the end of the imports, capped at
    60 lines; it is shown again above every later chunk so each chunk reads on its own. A chunk
    starts at a declaration's documentation comment, never inside a function.
    """
    found, lines, code = scan(text), split_lines(text), code_lines(text, "go")

    def with_comment(line):
        """Return the first line of the comment block that sits directly above a declaration line."""
        while line > 1 and lines[line - 2].strip() and not code[line - 2].strip():
            line -= 1
        return line

    header_end = min(found["header_end"], 60)
    return header_end, chunk_at(lines, header_end, [with_comment(line) for line in found["starts"]], max_tokens)


def module_paths(root, directories):
    """Return {directory: module path} for every go.mod at or above the given repo directories."""
    found, checked = {}, set()
    for directory in directories:
        parts = directory.split("/") if directory else []
        for depth in range(len(parts), -1, -1):
            folder = "/".join(parts[:depth])
            if folder in checked:
                break
            checked.add(folder)
            match = MODULE_LINE.search(safe_read_text(root, f"{folder}/go.mod".lstrip("/")) or "")
            if match:
                found[folder] = match.group(1)
    return found


def import_graph(file_imports, modules):
    """Resolve imports between a repo's own Go packages.

    file_imports maps a file path to the import paths it names; modules maps a directory to the
    module path its go.mod declares. Returns (edges, cycles): edges maps each package directory to
    the package directories it imports. Without a go.mod nothing can be resolved, and no edge is
    guessed. The compiler refuses import cycles, so a cycle here means code that does not build.
    """
    packages = {path.rpartition("/")[0] for path in file_imports}
    longest_first = sorted(modules.items(), key=lambda item: -len(item[1]))
    edges = {package: set() for package in packages}
    for path, imports in file_imports.items():
        here = path.rpartition("/")[0]
        for imported in imports:
            home = next((item for item in longest_first if (imported + "/").startswith(item[1] + "/")), None)
            if home is None:
                continue
            target = "/".join(part for part in (home[0], imported[len(home[1]) + 1 :]) if part)
            if target in packages and target != here:
                edges[here].add(target)
    return edges, _cycles(edges)


def repo_graph(root, file_imports):
    """Return (edges, cycles) for the Go packages of the repo at root, or None when it has no go.mod.

    See import_graph. Without a module path an import cannot be told from a standard library one.
    """
    modules = module_paths(root, {path.rpartition("/")[0] for path in file_imports})
    return import_graph(file_imports, modules) if modules else None


def repo_answers(root, paths):
    """Answer the questions with one answer per module. Returns [(path, question id, option, line, anchor)]."""
    return pack_go.repo_answers(root, module_paths(root, {path.rpartition("/")[0] for path in paths}))
