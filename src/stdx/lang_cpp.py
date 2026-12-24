"""C++ support for the stages: measures a file from the declarations that lang_cfamily reads in it.

The reading is the one C has, with what C++ adds: classes and their members, namespaces and
templates. Names are judged as lang_c judges them, and the build files are read as C's are, by
cbuild.py.
"""

from . import cbuild, pack_cpp
from .lang_c import (
    INCLUDED_ONLY, chunk as chunk_c, constant_style, first_by_name, function_style, is_documented, module_names,
    trailing_comment_lines, type_style,
)
from .lang_cfamily import include_edges, include_index, macros_in_reach, resolve_include, scan, shared_view
from .lang_common import coverage, tally
from .lang_python import _cycles
from .lexing import line_starts
from .util import name_case, regular_files, safe_read_text

# what a node of the include graph is: a source file with its header, or a file alone
GRAPH_UNIT = "modules"
# question ids this module answers without a model
MEASURED = {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "NAM-08", "DOC-01", "DEP-05"} | pack_cpp.MEASURED
# questions C++ itself settles: they are not asked, and no practice is reported for them
DECIDED = {"TYP-01": "C++ is statically typed: every parameter and result has a type the compiler checks."}
SOURCE_ENDINGS = ("cc", "cpp", "cxx")
HEADER_ENDINGS = ("h", "hh", "hpp", "hxx")
# the endings of the files whose macros, namespaces and classes a C++ file may depend on
SOURCES = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx")
# the endings of namespaces whose names say that what is in them is no part of a library's interface
HIDDEN_SPACES = ("detail", "internal", "impl")
NO_CONTEXT = {
    "repo": False, "edges": {}, "bodies": {}, "public": set(), "documented": set(), "classes": {}, "declared": {},
    "libraries": {},
}


def is_header(path):
    """True for a path that ends as a C++ header does."""
    return path.rpartition(".")[2] in HEADER_ENDINGS


def hidden(function):
    """True when a function is no part of a library's interface: static at file level, in an unnamed
    namespace or one whose name ends in detail, internal or impl, or a member that is not public."""
    if function["internal"] or (function["static"] and not function["owner"]):
        return True
    if any(word.endswith(HIDDEN_SPACES) for word in function["space"].split("::")):
        return True
    return function["access"] in ("private", "protected")


def interface(function):
    """True for a function whose documentation DOC-01 looks for: not one a macro writes, not main, an
    operator or a destructor, not a method that a base class names (override, final), and neither
    defaulted nor deleted."""
    if function["macro"] or function["name"] == "main" or function["kind"] in ("operator", "conversion", "destructor"):
        return False
    return not (function["override"] or function["final"] or function["special"] in ("default", "delete"))


def key(function):
    """Return the name a function is known by across files: 'Store::load', or 'load' for a free function."""
    return f"{function['owner']}::{function['name']}" if function["owner"] else function["name"]


def repo_context(root, files):
    """Return what the reading of one C++ file needs from the repo's other files. files are the repo's
    in-scope code files as (path, language) pairs.

      repo        True: the context of a whole repo, which NO_CONTEXT is not
      edges       {file: [the repo files it includes]}
      bodies      {file: {macro: [the words of each of its definitions]}}, with the namespaces and
                  classes the file names, as shared_view() gives them
      public      the functions that a C++ header declares as part of its interface, by key()
      documented  those of them with a comment at the declaration
      classes     {class: (its bases, its virtual methods)} for every class of the repo's C++ files
      declared    {free function: the files that declare it without a body}
      libraries   {file: the test framework it includes by name}
    """
    languages = dict(files)
    listed = [path for path in languages if path.endswith(SOURCES)]
    listed += [path for path in regular_files(root) if path.endswith(INCLUDED_ONLY)]
    includes, bodies, public, documented = {}, {}, set(), set()
    classes, declared, libraries = {}, {}, {}
    for path in listed:
        text = safe_read_text(root, path)
        if text is None:
            continue
        includes[path], bodies[path] = shared_view(text, "cpp")
        if languages.get(path) != "cpp":
            continue
        found = scan(text, "cpp")
        classes.update(pack_cpp.class_table(found))
        option = pack_cpp.library_of(found["includes"])
        if option:
            libraries[path] = option
        for function in found["functions"]:
            if not function["owner"] and function["body"] is None:
                declared.setdefault(function["name"], set()).add(path)
        if is_header(path):
            trailing = trailing_comment_lines(text)
            for function in found["functions"]:
                if interface(function) and not hidden(function):
                    public.add(key(function))
                    if is_documented(function, trailing):
                        documented.add(key(function))
    edges = include_edges(includes, list(includes))
    return {
        "repo": True, "edges": edges, "bodies": bodies, "public": public, "documented": documented,
        "classes": classes, "declared": declared, "libraries": libraries,
    }


def named_by_author(function):
    """True for a function whose name its author chose: not a constructor, a destructor or an operator,
    which the language names; not a method that overrides one of a base class, which the base
    names; not main, and not one a macro writes."""
    if function["macro"] or function["name"] == "main" or function["kind"] not in ("function", "method"):
        return False
    return not (function["override"] or function["final"])


def member_marker(name):
    """Classify how the name of a data member that is not public marks it: leading_underscore (_count),
    other_marker (count_, m_count, mCount) or access_keyword, when only the access label says so."""
    if name.startswith("_"):
        return "leading_underscore"
    if name.endswith("_") or name.startswith("m_") or (name[:1] == "m" and name[1:2].isupper()):
        return "other_marker"
    return "access_keyword"


def name_answers(found):
    """Answer NAM-01 to NAM-04 and NAM-08 from one file's declarations."""
    see, answers = tally()
    functions = [f for f in found["functions"] if named_by_author(f)]
    for name, line in first_by_name((f["name"], f["name_line"]) for f in functions):
        style = function_style(name)
        if style != "neutral":
            see("NAM-01", style if style in ("snake_case", "camelCase", "PascalCase") else "other", line, name)
    for name, line in (local for f in found["functions"] if not f["macro"] for local in f["locals"]):
        style = name_case(name)
        if len(name) > 1 and style != "neutral":
            see("NAM-02", style if style in ("snake_case", "camelCase") else "other", line, name)
    types = [(kind["name"], kind["name_line"]) for kind in found["types"] if kind["name"]]
    types += [(typedef["name"], typedef["line"]) for typedef in found["typedefs"]]
    for name, line in first_by_name(sorted(types, key=lambda item: item[1])):
        see("NAM-03", type_style(name), line, name)
    constants = [(macro["name"], macro["line"]) for macro in found["macros"] if macro["kind"] == "constant"]
    constants += [item for kind in found["types"] for item in kind["enumerators"]]
    constants += [(value["name"], value["line"]) for value in found["values"] if value["const"]]
    constants += [(name, line) for kind in found["types"] for name, written, line in kind["statics"]
                  if {"const", "constexpr"} & set(written.split())]
    for name, line in first_by_name(sorted(constants, key=lambda item: item[1])):
        see("NAM-04", constant_style(name), line, name)
    for kind in found["types"]:
        for (name, _, line), access in zip(kind["fields"], kind["field_access"]):
            if access in ("private", "protected"):
                see("NAM-08", member_marker(name), line, name)
    return answers()


def doc_answers(found, text, path, context):
    """Answer DOC-01: how many of the file's interface functions have a comment at their declaration.

    A header's interface is the functions and public methods it declares outside a hidden namespace
    (see hidden() and interface()). A source file's is the free functions it defines outside one,
    and the methods it defines that a header of the repo declares; one of them is documented by the
    comment at its definition or at its declaration in the header.
    """
    trailing, header = trailing_comment_lines(text), is_header(path)
    listed, documented = {}, set()
    for function in found["functions"]:
        if not interface(function) or hidden(function):
            continue
        name = key(function)
        if not header and (function["body"] is None or (function["owner"] and name not in context["public"])):
            continue
        listed.setdefault(name, (function["name_line"], function["name"]))
        if is_documented(function, trailing) or (not header and name in context["documented"]):
            documented.add(name)
    covered = [item for name, item in listed.items() if name in documented]
    return coverage("DOC-01", list(listed.values()), covered)


def outline_symbols(found):
    """Return one short line per class, alias and function that is not private, spelled as C++ writes
    them, for the repo outline."""
    symbols = []
    for kind in found["types"]:
        if kind["name"] and kind["access"] not in ("private", "protected"):
            owner = f"{kind['owner']}::" if kind["owner"] else ""
            bases = f" : {', '.join(kind['bases'])}" if kind["bases"] else ""
            symbols.append(f"{kind['kind']} {owner}{kind['name']}{bases}")
    tagged = {kind["name"] for kind in found["types"]}
    symbols += [f"using {alias['name']}" for alias in found["typedefs"] if alias["name"] not in tagged]
    for function in found["functions"]:
        if not function["macro"] and function["access"] not in ("private", "protected"):
            storage = "static " if function["static"] else ""
            symbols.append(f"{storage}{key(function)}({', '.join(name for name, _ in function['params'])})")
    return list(dict.fromkeys(symbols))


def measure(text, path="", context=None):
    """Measure one C++ file. Returns None for a file in which a bracket has no partner, else a dict with:

      answers         [(question id, option, line, anchor)]
      function_lines  the length in lines of every function that has a body
      symbols         one line per declaration, for the repo outline
      imports         the include paths as written: <vector> or "store.h"

    context is repo_context() for the file's repo; without it the file is read on its own.
    """
    context = context or NO_CONTEXT
    found = scan(text, "cpp", macros_in_reach(path, context["edges"], context["bodies"]))
    if not found["balanced"]:
        return None
    includes = [f"<{entry['path']}>" if entry["system"] else f'"{entry["path"]}"' for entry in found["includes"]]
    idioms = pack_cpp.measure(found, text, line_starts(text), path, context, is_header(path))
    return {
        "answers": name_answers(found) + doc_answers(found, text, path, context) + idioms,
        "function_lines": [f["end"] - f["line"] + 1 for f in found["functions"] if f["body"]],
        "symbols": outline_symbols(found),
        "imports": includes,
    }


def chunk(text, max_tokens):
    """Split a large C++ file at its declarations; see lang_c.chunk."""
    return chunk_c(text, max_tokens, "cpp")


def repo_graph(root, file_imports):
    """Return (edges, cycles) between the modules of a repo's C++ files; see languages.import_graph.

    file_imports maps each C++ file to its includes as measure() reports them. A source file and the
    header of the same name, src/store.cc and src/store.h, are one module, src/store.{cc,h}. An
    include is followed to a C++ file of the repo as resolve_include() finds it; a system header, a
    C header or a file outside the repo gives no edge.
    """
    index, names = include_index(file_imports), module_names(sorted(file_imports), SOURCE_ENDINGS, HEADER_ENDINGS)
    edges = {name: set() for name in names.values()}
    for path, includes in file_imports.items():
        for written in includes:
            target = resolve_include(path, written[1:-1], written.startswith('"'), index)
            if target in names and names[target] != names[path]:
                edges[names[path]].add(names[target])
    return edges, _cycles(edges)


def repo_answers(root, paths):
    """Answer DEP-05 from the build files of the repo's C++ code: [(path, 'DEP-05', option, line, anchor)].

    C and C++ are built with the same tools, so the build files are read as for C; see cbuild.pinning_answers.
    """
    return cbuild.pinning_answers(root, {path.rpartition("/")[0] for path in paths})
