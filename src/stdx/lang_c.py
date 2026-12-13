"""C support for the stages: measures a file from the declarations that lang_cfamily reads in it."""

import re

from . import cbuild, pack_c
from .lang_cfamily import include_edges, include_index, macros_in_reach, resolve_include, scan, shared_view
from .lang_common import chunk_at, coverage, tally
from .lang_python import _cycles
from .lexing import code_lines, comments, line_starts, mask
from .util import k_prefixed, name_case, regular_files, safe_read_text, split_lines

# what a node of the include graph is: a .c file with its header, or a file alone
GRAPH_UNIT = "modules"
# the endings that mark a header as the private part of the module of the same name: store_internal.h
PRIVATE_HEADERS = ("_internal", "_private", "_priv", "_impl", "_int", "_inl", "-inl")
# question ids this module answers without a model
MEASURED = {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01", "DEP-05"} | pack_c.MEASURED
# questions C itself settles: they are not asked, and no practice is reported for them
DECIDED = {
    "TYP-01": "C is statically typed: every parameter and result has a declared type.",
    "STR-01": "C has no classes; a file is organised as functions.",
    "STR-02": "C has no inheritance.",
    "ERR-02": "C has no exceptions, so there is no catch block.",
    "TYP-07": "C has no comprehensions and no map or filter; a collection is transformed in a loop.",
}
# the endings of the files whose macros and includes a C file may depend on
SOURCES = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh")
# files that are only ever included, and so are in no inventory
INCLUDED_ONLY = (".inc", ".def", ".inl")
NO_CONTEXT = {
    "repo": False, "edges": {}, "bodies": {}, "declared": set(), "documented": set(), "prototyped": {},
    "typedef_tags": set(), "type_names": set(), "constants": set(),
}
# a name followed by its parameters, in a declaration at the top level of a file
CALLED = re.compile(r"([A-Za-z_]\w*)\s*\(")
# a directive that opens a conditional group: what follows it directly belongs with it
OPENS_GROUP = re.compile(r"\s*#\s*if(?:n?def)?\b")


def trailing_comment_lines(text):
    """Return the lines on which a comment begins after code: 'int order_count(void); /* how many */'."""
    lines = split_lines(text)
    found = set()
    for _, first, _, body in comments(text, "c"):
        row = lines[first - 1]
        if row[: row.find(body[:2])].strip():
            found.add(first)
    return found


def is_documented(function, trailing):
    """True when a comment stands above a function, or behind a prototype on its line."""
    return function["doc"] or (function["body"] is None and function["end"] in trailing)


def prototyped_names(text):
    """Return the names that a C file's top level declares as functions without static or a body:
    'int helper(int);' and 'extern int helper(int);'. A macro called in such a declaration is
    named too, which does no harm: the names only tell where a function is declared."""
    code = pack_c.without_directives(mask(text, "c"))
    top, depth = [], 0
    for char in code:
        if char == "{":
            depth += 1
            if depth == 1:
                top.append("{}")
        elif char == "}":
            depth = max(0, depth - 1)
        elif not depth:
            top.append(char)
    names, parts = set(), re.split(r"(;|\{\})", "".join(top))
    for statement, ending in zip(parts[::2], parts[1::2]):
        statement = statement.strip()
        words = statement.split()
        if ending == ";" and words and words[0] not in ("static", "typedef") and statement.endswith(")"):
            names.update(match.group(1) for match in CALLED.finditer(statement) if match.start() > 0)
    return names


def repo_context(root, files):
    """Return what the reading of one C file needs from the repo's other files. files are the repo's
    in-scope code files as (path, language) pairs.

      repo          True: the context of a whole repo, which NO_CONTEXT is not
      edges         {file: [the repo files it includes]}
      bodies        {file: {macro: [the words of each of its definitions]}}
      declared      the names of the functions that a C header declares
      documented    those of them with a comment at the declaration
      prototyped    {name: the .c files that declare it as a function without static or a body}
      typedef_tags  the struct and union tags that a C header gives a typedef name
      type_names    the typedef names and tags that C headers declare
      constants     the enumerators that C headers declare

    Files that are only ever included (.inc, .def, .inl) are read for their macros although no
    inventory lists them.
    """
    languages = dict(files)
    listed = [path for path in languages if path.endswith(SOURCES)]
    listed += [path for path in regular_files(root) if path.endswith(INCLUDED_ONLY)]
    includes, bodies, declared, documented, prototyped = {}, {}, set(), set(), {}
    tags, type_names, constants = set(), set(), set()
    for path in listed:
        text = safe_read_text(root, path)
        if text is None:
            continue
        includes[path], bodies[path] = shared_view(text, "c")
        if languages.get(path) == "c" and path.endswith(".c"):
            for name in prototyped_names(text):
                prototyped.setdefault(name, set()).add(path)
        if languages.get(path) == "c" and path.endswith(".h"):
            trailing, found = trailing_comment_lines(text), scan(text, "c")
            for function in found["functions"]:
                if not function["static"] and not function["macro"]:
                    declared.add(function["name"])
                    if is_documented(function, trailing):
                        documented.add(function["name"])
            tags.update(pack_c.TYPEDEF_TAG.findall(found["code"]))
            type_names.update(alias["name"] for alias in found["typedefs"])
            type_names.update(kind["name"] for kind in found["types"] if kind["name"])
            constants.update(name for kind in found["types"] for name, _ in kind["enumerators"])
    return {
        "repo": True,
        "edges": include_edges(includes, list(includes)),
        "bodies": bodies,
        "declared": declared,
        "documented": documented,
        "prototyped": prototyped,
        "typedef_tags": tags,
        "type_names": type_names,
        "constants": constants,
    }


def unprefixed(name):
    """Return a name without its prefix, when the prefix is a library's capitals or a type's PascalCase name:
    compressBound for ZSTD_compressBound, init for ZstdCompressor_init. A lowercase head is part of the name."""
    head, _, tail = name.strip("_").partition("_")
    prefix = head.isupper() or name_case(head) == "PascalCase"
    return tail if tail and prefix and not tail.isupper() else name


def function_style(name):
    """Classify a function name as util.name_case does, a library or type prefix set aside."""
    case = name_case(name)
    return name_case(unprefixed(name)) if case == "other" else case


def type_style(name):
    """Classify a type name: PascalCase, snake_case, prefixed (ZSTD_CCtx, upb_Arena) or other."""
    case = name_case(name)
    if case in ("snake_case", "neutral"):
        return "snake_case"
    if case == "PascalCase":
        return "PascalCase"
    return "prefixed" if "_" in name.strip("_") and case == "other" else "other"


def constant_style(name):
    """Classify a constant's name: UPPER_SNAKE, kPascalCase (kMaxRows), same_as_variables or other."""
    case = name_case(name)
    if case == "UPPER_SNAKE":
        return "UPPER_SNAKE"
    if k_prefixed(name):
        return "kPascalCase"
    if name[:1] == "k" and name[1:2].isupper():  # kMax_rows: a constant's own mark, in no style the bank names
        return "other"
    return "same_as_variables" if case in ("snake_case", "camelCase", "neutral") else "other"


def first_by_name(items):
    """Return [(name, line)] with each name once, at the first line it stands on."""
    seen = {}
    for name, line in items:
        seen.setdefault(name, line)
    return list(seen.items())


def name_answers(found):
    """Answer NAM-01 to NAM-04 from one file's declarations."""
    see, answers = tally()
    functions = [f for f in found["functions"] if not f["macro"]]
    for name, line in first_by_name((f["name"], f["name_line"]) for f in functions):
        style = function_style(name)
        if style != "neutral" and name != "main":
            see("NAM-01", style if style in ("snake_case", "camelCase", "PascalCase") else "other", line, name)
    for name, line in (local for f in functions for local in f["locals"]):
        style = name_case(name)
        if len(name) > 1 and style != "neutral":
            see("NAM-02", style if style in ("snake_case", "camelCase") else "other", line, name)
    types = [(kind["name"], kind["line"]) for kind in found["types"] if kind["name"]]
    types += [(typedef["name"], typedef["line"]) for typedef in found["typedefs"]]
    for name, line in first_by_name(sorted(types, key=lambda item: item[1])):
        see("NAM-03", type_style(name), line, name)
    constants = [(macro["name"], macro["line"]) for macro in found["macros"] if macro["kind"] == "constant"]
    constants += [item for kind in found["types"] for item in kind["enumerators"]]
    constants += [(value["name"], value["line"]) for value in found["values"] if value["const"]]
    for name, line in first_by_name(sorted(constants, key=lambda item: item[1])):
        see("NAM-04", constant_style(name), line, name)
    return answers()


def doc_answers(found, text, path, context):
    """Answer DOC-01: how many of the file's public functions have a comment at their declaration.

    A header's public functions are the ones it declares without static. A source file's are the
    ones it defines without static; one of them is documented by the comment at its definition
    or at its declaration in a header of the repo.
    """
    trailing, is_header = trailing_comment_lines(text), path.endswith(".h")
    public, documented = {}, set()
    for function in found["functions"]:
        name = function["name"]
        if function["static"] or function["macro"] or name == "main" or not (is_header or function["body"]):
            continue
        public.setdefault(name, function["name_line"])
        if is_documented(function, trailing) or (not is_header and name in context["documented"]):
            documented.add(name)
    items = [(line, name) for name, line in public.items()]
    return coverage("DOC-01", items, [item for item in items if item[1] in documented])


def outline_symbols(found):
    """Return one short line per tagged type, typedef and function, spelled as C writes them, for the repo outline."""
    symbols = [f"{kind['kind']} {kind['name']}" for kind in found["types"] if kind["name"]]
    tagged = {kind["name"] for kind in found["types"]}
    symbols += [f"typedef {alias['name']}" for alias in found["typedefs"] if alias["name"] not in tagged]
    for function in found["functions"]:
        if not function["macro"]:
            storage = "static " if function["static"] else ""
            symbols.append(f"{storage}{function['name']}({', '.join(name for name, _ in function['params'])})")
    return list(dict.fromkeys(symbols))


def measure(text, path="", context=None):
    """Measure one C file. Returns None for a file in which a bracket has no partner, else a dict with:

      answers         [(question id, option, line, anchor)]
      function_lines  the length in lines of every function that has a body
      symbols         one line per declaration, for the repo outline
      imports         the include paths as written: <stdio.h> or "common.h"

    context is repo_context() for the file's repo; without it the file is read on its own.
    """
    context = context or NO_CONTEXT
    found = scan(text, "c", macros_in_reach(path, context["edges"], context["bodies"]))
    if not found["balanced"]:
        return None
    includes = [f"<{entry['path']}>" if entry["system"] else f'"{entry["path"]}"' for entry in found["includes"]]
    idioms = pack_c.measure(found, text, line_starts(text), path, context)
    return {
        "answers": name_answers(found) + doc_answers(found, text, path, context) + idioms,
        "function_lines": [f["end"] - f["line"] + 1 for f in found["functions"] if f["body"]],
        "symbols": outline_symbols(found),
        "imports": includes,
    }


def declaration_top(lines, code, line):
    """Return the line a chunk should start on for a declaration that begins on line: the top of the
    comment block directly above it, and of an #if, #ifdef or #ifndef that opens directly above it."""
    while line > 1 and lines[line - 2].strip() and (not code[line - 2].strip() or OPENS_GROUP.match(code[line - 2])):
        line -= 1
    return line


def chunk(text, max_tokens, lang="c"):
    """Split a large C or C++ file at its top-level declarations. Returns (header_end, spans), or None for
    a file in which a bracket has no partner; the caller then cuts it by line count.

    The header runs to the last #include above the first function body, capped at 60 lines; it is shown
    again above every later chunk. A chunk starts at a declaration, or at the macro call that leads one,
    together with the comment and the #if directly above it. It never starts inside a function unless
    one function is larger than a chunk. In C++ a namespace is not a declaration of its own: the
    declarations in it are, as they are in a file.
    """
    found = scan(text, lang)
    if not found["balanced"]:
        return None
    lines, code = split_lines(text), code_lines(text, lang)
    first_body = min((f["line"] for f in found["functions"] if f["body"]), default=len(lines) + 1)
    header_end = min(max((i["line"] for i in found["includes"] if i["line"] < first_body), default=0), 60)
    starts = [declaration_top(lines, code, line) for line in found["starts"]]
    return header_end, chunk_at(lines, header_end, starts, max_tokens)


def module_name(source, header):
    """Return the name of the module a source file and its header make: src/store.[ch] in C,
    src/store.{cc,h} in C++."""
    base, _, ending = source.rpartition(".")
    written = header.rpartition(".")[2]
    return f"{base}.[ch]" if (ending, written) == ("c", "h") else f"{base}.{{{ending},{written}}}"


def module_names(paths, sources=("c",), headers=("h",)):
    """Return {file: module name} for a repo's C files, or its C++ files with the endings C++ gives.

    A .c file and the .h file of the same name are one module, named src/store.[ch] after the .c
    file: when the two stand in one directory, or when the repo has no other .c or .h file of that
    name, as with src/store.c and include/store.h. A header beside the .c file whose name adds a
    private ending, src/store_internal.h, belongs to the module too. Every other file is a module of
    its own, named by its path.
    """
    names, stems = {path: path for path in paths}, {}
    for path in paths:
        base, _, ending = path.rpartition(".")
        if ending in sources + headers:
            kind = "source" if ending in sources else "header"
            stems.setdefault(base.rpartition("/")[2], {}).setdefault(kind, []).append(path)
    for kinds in stems.values():
        found, written = kinds.get("source", []), kinds.get("header", [])
        pairs = [(source, header) for source in found for header in written
                 if source.rpartition(".")[0] == header.rpartition(".")[0]]
        if not pairs and len(found) == len(written) == 1:
            pairs = [(found[0], written[0])]
        for source, header in pairs:
            names[source] = names[header] = module_name(source, header)
    for path in paths:
        base, _, ending = path.rpartition(".")
        if ending not in headers or names[path] != path:
            continue
        owners = [f"{base[: -len(end)]}.{kind}" for end in PRIVATE_HEADERS if base.endswith(end) for kind in sources]
        owner = next((name for name in owners if name in names), None)
        if owner:
            names[path] = module_name(owner, f"{owner.rpartition('.')[0]}.{ending}")
    return names


def repo_graph(root, file_imports):
    """Return (edges, cycles) between the modules of a repo's C files; see languages.import_graph.

    file_imports maps each C file to its includes as measure() reports them. An include is followed
    to a C file of the repo as resolve_include() finds it; a system header, a C++ header or a file
    outside the repo gives no edge. A module that includes another module's header depends on it,
    and a cycle is a group of modules that each depend on the others.
    """
    index, names = include_index(file_imports), module_names(sorted(file_imports))
    edges = {name: set() for name in names.values()}
    for path, includes in file_imports.items():
        for written in includes:
            target = resolve_include(path, written[1:-1], written.startswith('"'), index)
            if target in names and names[target] != names[path]:
                edges[names[path]].add(names[target])
    return edges, _cycles(edges)


def repo_answers(root, paths):
    """Answer DEP-05 from the build files of the repo's C code: [(path, 'DEP-05', option, line, anchor)].

    paths are the repo's in-scope C files; see cbuild.pinning_answers for the files read.
    """
    return cbuild.pinning_answers(root, {path.rpartition("/")[0] for path in paths})
