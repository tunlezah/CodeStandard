"""Questions about C++ habits, answered from what lang_cfamily reads. No model is involved.

Each function looks at one habit that C++ teams differ on and records what the file does through
see(question id, option, line, anchor); measure() runs them all for one file. Most read the
declarations scan() found; the rest walk its tokens, in which comments, literals and preprocessor
lines play no part, so a word in a comment, a string or a macro definition is not counted.
"""

import re

from . import pack_c
from .inventory import file_role
from .lang_cfamily import ANGLE_CLOSE, ANGLE_OPEN, OPENERS, is_macro_name, is_word
from .lang_common import BOOLEAN_PREFIX, banner_answers, comment_rows, marker_answers, tally
from .lexing import comments, line_of
from .util import split_lines

MEASURED = {f"CPP-{number:02d}" for number in range(1, 16)} | {
    "STR-01", "STR-02", "ERR-02", "NAM-07", "DOC-02", "DOC-07", "DOC-09", "SEC-06", "ERR-08", "TYP-02", "TYP-06",
    "TYP-10", "DEP-04",
}
# what a file with function bodies is recorded as doing when the thing asked about is nowhere in it
ABSENT = {"CPP-14": "neither", "ERR-08": "not_used", "TYP-02": "absent"}
# the questions a test file answers; the others are about the code that ships
FOR_TESTS = {"CPP-01", "CPP-10", "CPP-11", "CPP-13", "DOC-07", "DOC-09", "SEC-06"}
# the calls that make an object owned by a smart pointer, and the words a raw 'new' is handed to for that
SMART_MAKERS = {
    "make_unique", "make_shared", "allocate_shared", "make_unique_for_overwrite", "make_shared_for_overwrite",
}
SMART_HOLDERS = {"unique_ptr", "shared_ptr", "reset", "WrapUnique", "QScopedPointer", "QSharedPointer"}
NAMED_CASTS = {"static_cast", "reinterpret_cast", "const_cast", "dynamic_cast", "bit_cast"}
# words that may open the operand of a cast, besides names and numbers: '(int)x', '(char *)&buffer'
OPERAND_STARTS = {"(", "&", "*", "-", "!", "~", "+", "this", "sizeof"}
# the words before '(' that make it a cast and not a call: 'return (int)x'
CAST_KEEPERS = {"return", "throw", "co_return", "co_yield", "case"}
# functions a program or a library loader calls by name, so no header declares them
ENTRY_POINTS = {"main", "wmain", "WinMain", "wWinMain", "DllMain", "LLVMFuzzerTestOneInput", "LLVMFuzzerInitialize"}
TEST_LIBRARIES = (
    ("gtest/", "googletest"), ("gmock/", "googletest"), ("catch2/", "catch2"), ("catch.hpp", "catch2"),
    ("doctest/", "doctest"), ("doctest.h", "doctest"), ("boost/test/", "boost_test"), ("QtTest", "other_library"),
    ("QTest", "other_library"), ("cppunit/", "other_library"), ("CppUTest/", "other_library"),
    ("UnitTest++", "other_library"), ("boost/ut.hpp", "other_library"), ("snitch/", "other_library"),
    ("cxxtest/", "other_library"), ("lest/", "other_library"), ("lest.hpp", "other_library"),
)
# macros only googletest defines, by which a test file that includes it through a header of its own is known
GOOGLETEST_MACROS = {"TEST_F", "TEST_P", "TYPED_TEST", "TYPED_TEST_P", "INSTANTIATE_TEST_SUITE_P"}
# the C standard headers that C++ also offers as <cname>
C_HEADERS = {
    "assert", "ctype", "errno", "fenv", "float", "inttypes", "limits", "locale", "math", "setjmp", "signal",
    "stdarg", "stddef", "stdint", "stdio", "stdlib", "string", "time", "uchar", "wchar", "wctype",
}
THREAD_HEADERS = {"thread", "future", "pthread.h", "threads.h"}
# a catch of the root of the standard exceptions: 'const std::exception& e'
ROOT_EXCEPTION = re.compile(r"(?:const\s+)?(?:::\s*)?(?:std\s*::\s*)?exception\b(?!\s*::)")
ACCESSOR = re.compile(r"(?:get|is|has)(?:_|[A-Z])|(?:Get|Is|Has)[A-Z]")
WORD = re.compile(r"[A-Za-z_]\w*")


def base_name(written):
    """Return the class a base names, without its template arguments or qualifier: 'Base' for 'ns::Base<T>'."""
    return written.split("<")[0].strip().rpartition("::")[2]


def plain_member(name):
    """Return a data member's name without the mark that says it is a member: count_, m_count, mCount, _count."""
    if name.startswith("m_"):
        name = name[2:]
    elif name[:1] == "m" and name[1:2].isupper():
        name = name[1].lower() + name[2:]
    return name.strip("_")


def class_table(found):
    """Return {class: (its bases' names, the names of its virtual methods)} for the classes and structs a
    file declares. A method is virtual when it says virtual, override or final."""
    table = {}
    for kind in found["types"]:
        if kind["kind"] in ("class", "struct") and kind["name"]:
            table[kind["name"]] = ([base_name(base) for base in kind["bases"]], set())
    for function in found["functions"]:
        owner = function["owner"].rpartition("::")[2]
        if owner in table and function["access"] is not None:
            if function["virtual"] or function["override"] or function["final"]:
                table[owner][1].add(function["name"])
    return table


def ancestors(name, table):
    """Return the classes of the table that name derives from, directly or through others."""
    seen, queue = set(), list(table.get(name, ((), ()))[0])
    while queue:
        base = queue.pop()
        if base in table and base not in seen and base != name:
            seen.add(base)
            queue.extend(table[base][0])
    return seen


def depth(name, table, seen=frozenset()):
    """Return how many classes stand above name: 1 for a class whose bases derive from nothing the table
    knows, 0 for one with no base."""
    bases = table.get(name, ((), ()))[0]
    if not bases or name in seen:
        return 0
    return 1 + max(depth(base, table, seen | {name}) for base in bases)


def token_index(toks, starts):
    """Return {(word, line): [token indexes]} for every word among the tokens."""
    index = {}
    for position, tok in enumerate(toks):
        if is_word(tok[0]):
            index.setdefault((tok[0], line_of(starts, tok[1])), []).append(position)
    return index


def group_end(toks, opening):
    """Return the index of the token that closes the bracket at opening, or len(toks) when none does."""
    depth_now = 0
    for position in range(opening, len(toks)):
        if toks[position][0] in OPENERS:
            depth_now += 1
        elif toks[position][0] in (")", "]", "}", ANGLE_CLOSE):
            depth_now -= 1
            if not depth_now:
                return position
    return len(toks)


def parameter_pieces(toks, words, function):
    """Return a function's parameters as lists of token texts, read at its name, or None when the
    name is not found: unnamed parameters and default values included, which scan() leaves out."""
    for position in words.get((function["name"].rpartition("::")[2], function["name_line"]), []):
        if position + 1 < len(toks) and toks[position + 1][0] == "(":
            end = group_end(toks, position + 1)
            pieces, piece, depth_now = [], [], 0
            for tok in toks[position + 2 : end]:
                if tok[0] == "," and not depth_now:
                    pieces.append(piece)
                    piece = []
                    continue
                depth_now += (tok[0] in OPENERS) - (tok[0] in (")", "]", "}", ANGLE_CLOSE))
                piece.append(tok[0])
            pieces.append(piece)
            return [] if pieces in ([[]], [["void"]]) else pieces
    return None


def header_guard(found, text, starts, header, see):
    """CPP-01: is a header guarded by #ifndef, by #pragma once, or not at all?"""
    if header:
        pack_c.header_guard(found, text, starts, see, "CPP-01")


def namespace_usings(found, lines, header, see):
    """CPP-02: does a header, or a source file, bring in a whole namespace with 'using namespace' outside a
    function? A namespace of literals, std::chrono_literals, is meant to be brought in and is not counted."""
    for using in found["usings"]:
        if using["owner"] or using["namespace"].rpartition("::")[2].endswith("literals"):
            continue
        anchor = pack_c.on_line(lines, using["line"], f"namespace {using['namespace']}", "using")
        see("CPP-02", "in_headers" if header else "in_source_files", using["line"], anchor)
        return
    if found["functions"] or found["types"]:
        see("CPP-02", "not_used", 0, "")


def ownership(toks, starts, see):
    """CPP-03: is an object made on the heap owned by a smart pointer, or by a raw new and a delete?

    A 'new' handed straight to a smart pointer, 'std::unique_ptr<T>(new T)' or 'p.reset(new T)', is
    owned by it. A placement new builds in memory that is already owned, and '= delete' deletes a
    function, so neither is counted.
    """
    for position, tok in enumerate(toks):
        word, before = tok[0], toks[position - 1][0] if position else ""
        after = toks[position + 1][0] if position + 1 < len(toks) else ""
        line = line_of(starts, tok[1])
        if word in SMART_MAKERS and after in ("(", ANGLE_OPEN):
            see("CPP-03", "smart_pointers", line, word)
        elif word == "delete" and before not in ("=", "operator"):
            see("CPP-03", "new_and_delete", line, word)
        elif word == "new" and before != "operator":
            placed = [t[0] for t in toks[position + 2 : group_end(toks, position + 1)]] if after == "(" else None
            if placed is not None and placed not in (["nothrow"], ["std", "::", "nothrow"]):
                continue
            see("CPP-03", "smart_pointers" if handed_to_holder(toks, position) else "new_and_delete", line, word)


def handed_to_holder(toks, position):
    """True when the 'new' at position is the argument of a smart pointer: 'unique_ptr<T>(new',
    'unique_ptr<T> p(new', 'p.reset(new' or 'WrapUnique(new'."""
    if position < 2 or toks[position - 1][0] not in ("(", "{"):
        return False
    back = position - 2
    if is_word(toks[back][0]) and toks[back][0] not in SMART_HOLDERS and back and toks[back - 1][0] == ANGLE_CLOSE:
        back -= 1  # the name a smart pointer is declared with
    if toks[back][0] == ANGLE_CLOSE:
        depth_now = 0
        while back >= 0:
            depth_now += (toks[back][0] == ANGLE_CLOSE) - (toks[back][0] == ANGLE_OPEN)
            if not depth_now:
                break
            back -= 1
        back -= 1
    return back >= 0 and toks[back][0] in SMART_HOLDERS


def overrides(found, table, see):
    """CPP-04: does a method that overrides one of a base class say so with override or final?

    A method marked so counts. One that is not counts when a base class the repo defines declares
    a virtual method of its name; without that a method cannot be known to override. Destructors
    are not counted.
    """
    for function in found["functions"]:
        if function["access"] is None or function["kind"] != "method" or function["static"]:
            continue
        if function["override"] or function["final"]:
            see("CPP-04", "marked", function["name_line"], function["name"])
            continue
        owner = function["owner"].rpartition("::")[2]
        if any(function["name"] in table[base][1] for base in ancestors(owner, table)):
            see("CPP-04", "not_marked", function["name_line"], function["name"])


def converting(pieces, owner):
    """True when a constructor with these parameters converts one value into its class: it takes one
    argument, the others having defaults, and is neither a copy or move constructor nor one that takes
    a list or any number of arguments."""
    if not pieces or any("=" not in piece for piece in pieces[1:]):
        return False
    first = pieces[0]
    if "..." in first or "initializer_list" in first:
        return False
    return not (owner in first and ("&" in first or "&&" in first))


def explicit_constructors(found, toks, words, excused, see):
    """CPP-05: is a constructor that converts one value into its class marked explicit?

    An implicit one with a NOLINT comment on its line, as in 'Arg(int value)  // NOLINT', is an
    exception its author made to a rule a linter keeps, and is not counted. excused holds those lines.
    """
    for function in found["functions"]:
        if function["kind"] != "constructor" or function["access"] is None or function["special"] == "delete":
            continue
        pieces = parameter_pieces(toks, words, function)
        if pieces is None or not converting(pieces, function["name"]):
            continue
        if function["explicit"] or function["name_line"] not in excused:
            see("CPP-05", "explicit" if function["explicit"] else "implicit", function["name_line"], function["name"])


def enum_kinds(found, see):
    """CPP-06: is a named enumeration an enum class, or a plain enum? An unnamed enum holds constants and is
    not counted."""
    for kind in found["types"]:
        if kind["kind"] == "enum" and kind["name"]:
            see("CPP-06", "enum_class" if kind["scoped"] else "plain_enum", kind["name_line"], kind["name"])


def internal_functions(found, path, header, context, see):
    """CPP-07: is a function that only its own source file uses in an unnamed namespace, static, or neither?

    A function that a file of the repo declares, other than its own, is used elsewhere and is not
    counted, nor is one whose declaration carries a macro of the project's, which may give it its
    linkage, nor an entry point such as main.
    """
    if header:
        return
    for function in found["functions"]:
        name = function["name"]
        if not function["body"] or function["owner"] or function["macro"] or name in ENTRY_POINTS:
            continue
        if function["kind"] not in ("function", "operator") or function["friend"]:
            continue
        if function["internal"]:
            see("CPP-07", "anonymous_namespace", function["name_line"], name)
        elif function["static"]:
            see("CPP-07", "static", function["name_line"], name)
        elif context["repo"] and not context["declared"].get(name, set()) - {path}:
            if not any(map(is_macro_name, WORD.findall(function["returns"]))):
                see("CPP-07", "not_internal", function["name_line"], name)


def null_pointers(toks, starts, see):
    """CPP-08: is a null pointer written nullptr or NULL?"""
    for tok in toks:
        if tok[0] in ("nullptr", "NULL"):
            see("CPP-08", tok[0], line_of(starts, tok[1]), tok[0])


def casts(toks, starts, see):
    """CPP-09: is a cast written static_cast<T>(x) and its kin, or as in C, (T)x?

    A C cast is a type in brackets, builtin words such as '(unsigned char)' or a type that ends in
    a star such as '(const Node *)', before what it casts, where no call can stand: not after a name
    or a closing bracket. '(void)x', which only says that x is not used, is not counted.
    """
    for position, tok in enumerate(toks):
        if tok[0] in NAMED_CASTS and position + 1 < len(toks) and toks[position + 1][0] == ANGLE_OPEN:
            see("CPP-09", "named_casts", line_of(starts, tok[1]), tok[0])
        elif tok[0] == "(" and c_cast(toks, position):
            see("CPP-09", "c_style_casts", line_of(starts, tok[1]), "(")


def c_cast(toks, position):
    """True when the '(' at position opens a C cast; see casts()."""
    before = toks[position - 1][0] if position else ";"
    if before in (")", "]", ANGLE_CLOSE) or (is_word(before) and before not in CAST_KEEPERS):
        return False
    end = group_end(toks, position)
    inner = [tok[0] for tok in toks[position + 1 : end]]
    if end + 1 >= len(toks) or not inner or inner == ["void"]:
        return False
    after = toks[end + 1][0]
    if not (after in OPERAND_STARTS or after[:1].isdigit() or (is_word(after) and after not in CAST_KEEPERS)):
        return False
    builtin = {"void", "char", "short", "int", "long", "float", "double", "signed", "unsigned", "bool", "const"}
    if all(word in builtin for word in inner):
        return True
    words = [word for word in inner if word not in ("const", "volatile", "::", "*", "struct", "class")]
    shaped = len(words) == 1 and is_word(words[0]) or all(word in builtin for word in words)
    return inner[-1] == "*" and bool(words) and shaped


def aliases(found, see):
    """CPP-10: is a type alias written 'using Name = type;' or with typedef?"""
    for alias in found["typedefs"]:
        see("CPP-10", "using" if alias.get("using") else "typedef", alias["line"], alias["name"])


def test_library(found, path, context, see):
    """CPP-11: which test framework does a test file use? It is known by what the file includes, itself
    or through a header of the repo, or by a macro only googletest defines."""
    for entry in found["includes"]:
        option = library_of([entry])
        if option:
            see("CPP-11", option, entry["line"], entry["path"])
            return
    queue, seen = list(context["edges"].get(path, [])), {path}
    while queue:
        current = queue.pop(0)
        if context["libraries"].get(current):
            see("CPP-11", context["libraries"][current], 0, "")
            return
        for target in context["edges"].get(current, []):
            if target not in seen:
                seen.add(target)
                queue.append(target)
    marked = next((f for f in found["functions"] if f["macro"] and f["name"] in GOOGLETEST_MACROS), None)
    if marked:
        see("CPP-11", "googletest", marked["name_line"], marked["name"])
    elif any(function["body"] for function in found["functions"]):
        see("CPP-11", "own_macros_or_assert", 0, "")


def library_of(includes):
    """Return the test framework that one of the includes names, or None. includes are scan()'s records."""
    for entry in includes:
        option = next((option for prefix, option in TEST_LIBRARIES if entry["path"].startswith(prefix)), None)
        if option:
            return option
    return None


def accessors(found, toks, words, see):
    """CPP-12: is a method that reads a member, and changes nothing, marked const?

    An accessor takes no parameter and returns a value: its name starts with get, is or has, or is
    the name of one of its class's data members without the mark (count() for count_). One that
    hands out a reference or a pointer that is not const is meant to change the object, and is not
    counted.
    """
    members = {}
    for kind in found["types"]:
        members.setdefault(kind["name"], set()).update(plain_member(name) for name, _, _ in kind["fields"])
    for function in found["functions"]:
        if function["access"] is None or function["kind"] != "method" or function["static"] or function["params"]:
            continue
        returns = function["returns"]
        handed_out = ("&" in returns or "*" in returns) and "const" not in returns
        if not returns or returns.split() == ["void"] or handed_out:
            continue
        name = function["name"]
        owner = function["owner"].rpartition("::")[2]
        if not (ACCESSOR.match(name) or name in members.get(owner, ())):
            continue
        if parameter_pieces(toks, words, function) == []:
            see("CPP-12", "const" if function["const"] else "not_const", function["name_line"], name)


def c_headers(found, see):
    """CPP-13: is a C standard header included by its C++ name, <cstdio>, or its C name, <stdio.h>?"""
    for entry in found["includes"]:
        if not entry["system"]:
            continue
        if entry["path"].endswith(".h") and entry["path"][:-2] in C_HEADERS:
            see("CPP-13", "c_names", entry["line"], entry["path"])
        elif entry["path"][:1] == "c" and entry["path"][1:] in C_HEADERS:
            see("CPP-13", "cpp_names", entry["line"], entry["path"])


def constants(found, see):
    """CPP-15: is a constant a #define, or a const or constexpr variable?"""
    for macro in found["macros"]:
        if macro["kind"] == "constant":
            see("CPP-15", "define_macros", macro["line"], macro["name"])
    for value in found["values"]:
        if value["const"]:
            see("CPP-15", "constexpr_or_const", value["line"], value["name"])
    for kind in found["types"]:
        for name, written, line in kind["statics"]:
            if {"const", "constexpr"} & set(written.split()):
                see("CPP-15", "constexpr_or_const", line, name)


def organising_unit(found, see):
    """STR-01: is code written as methods of classes, or as free functions? Each function with a body counts."""
    for function in found["functions"]:
        if function["body"] and not function["macro"] and function["name"] not in ENTRY_POINTS:
            option = "classes" if function["owner"] else "free_functions"
            see("STR-01", option, function["name_line"], function["name"])


def inheritance(found, table, see):
    """STR-02: how many classes stand above each class the file defines? A class with methods or a base
    counts; a plain struct of data does not. Only bases the repo defines are followed."""
    owners = {function["owner"].rpartition("::")[2] for function in found["functions"]}
    for kind in found["types"]:
        if kind["kind"] not in ("class", "struct") or not kind["name"]:
            continue
        if not kind["bases"] and kind["name"] not in owners:
            continue
        levels = depth(kind["name"], table)
        option = "none" if not levels else "one_level" if levels == 1 else "two_or_more"
        see("STR-02", option, kind["name_line"], kind["name"])


def catches(toks, starts, see):
    """ERR-02: does a catch block name the exceptions it handles, or catch all of them? 'catch (...)' and a
    catch of std::exception, the root of the standard ones, catch all."""
    for position, tok in enumerate(toks):
        if tok[0] == "catch" and position + 1 < len(toks) and toks[position + 1][0] == "(":
            inner = " ".join(t[0] for t in toks[position + 2 : group_end(toks, position + 1)])
            broad = inner == "..." or ROOT_EXCEPTION.match(inner)
            see("ERR-02", "catch_all" if broad else "specific_types", line_of(starts, tok[1]), "catch")


def concurrency(found, toks, code, starts, see):
    """TYP-10: are threads or processes started, or coroutines awaited?"""
    for entry in found["includes"]:
        if entry["system"] and entry["path"] in THREAD_HEADERS:
            see("TYP-10", "threads", entry["line"], entry["path"])
    for position, tok in enumerate(toks):
        if tok[0] in ("co_await", "co_yield", "co_return"):
            see("TYP-10", "async_await", line_of(starts, tok[1]), tok[0])
        elif tok[0] in ("thread", "jthread", "async") and position >= 2 and toks[position - 2][0] == "std":
            if toks[position - 1][0] == "::":
                see("TYP-10", "threads", line_of(starts, tok[1]), tok[0])
    for names, option in ((pack_c.THREADS, "threads"), (pack_c.PROCESSES, "processes")):
        for name, offset, _ in pack_c.calls(code, names):
            see("TYP-10", option, line_of(starts, offset), name)


def booleans(found, see):
    """NAM-07: do boolean parameters and data members have names that start with is, has, can and the like?
    A member is judged without the mark that says it is one: m_isReady as isReady."""
    typed = [(name, name, kind, at) for f in found["functions"]
             for (name, kind), at in zip(f["params"], f["param_lines"])]
    typed += [(name, plain_member(name), kind, at) for record in found["types"] for name, kind, at in record["fields"]]
    for name, judged, kind, line in sorted(typed, key=lambda item: item[3]):
        if len(judged) > 1 and "*" not in kind and pack_c.BOOL_TYPES & set(WORD.findall(kind)):
            see("NAM-07", "prefixed" if BOOLEAN_PREFIX.match(judged) else "not_prefixed", line, name)


def measure(found, text, starts, path, context, header):
    """Answer the C++ pack for one file. Returns [(question id, option, line, anchor)].

    found is lang_cfamily.scan's result, starts the line offsets of text, context what the repo's
    other files say (lang_cpp.repo_context), and header whether the file is a header.
    """
    see, answers = tally()
    toks = found["toks"]
    code = pack_c.without_directives(found["code"])
    lines = split_lines(text)
    words = token_index(toks, starts)
    found_comments = comments(text, "cpp")
    first_code_line = next((n for n, row in enumerate(split_lines(found["code"]), 1) if row.strip()), 1)
    table = {**context["classes"], **class_table(found)}
    header_guard(found, text, starts, header, see)
    aliases(found, see)
    c_headers(found, see)
    pack_c.suppressions(found_comments, text, starts, see)
    if file_role(path, "cpp") == "test":
        test_library(found, path, context, see)
        return (
            [answer for answer in answers() if answer[0] in FOR_TESTS]
            + marker_answers(found_comments)
            + banner_answers(found_comments, first_code_line)
        )
    namespace_usings(found, lines, header, see)
    ownership(toks, starts, see)
    overrides(found, table, see)
    excused = {line for line, row in comment_rows(found_comments) if "NOLINT" in row}
    explicit_constructors(found, toks, words, excused, see)
    enum_kinds(found, see)
    internal_functions(found, path, header, context, see)
    null_pointers(toks, starts, see)
    casts(toks, starts, see)
    accessors(found, toks, words, see)
    pack_c.string_copies(code, starts, see, "CPP-14")
    constants(found, see)
    organising_unit(found, see)
    inheritance(found, table, see)
    catches(toks, starts, see)
    booleans(found, see)
    pack_c.doc_formats(found, found_comments, see)
    pack_c.fixed_sets(found, lines, see)
    pack_c.commands(code, text, starts, see)
    concurrency(found, toks, code, starts, see)
    for match in pack_c.ASSERT_CALL.finditer(code):
        if not pack_c.COMPILE_TIME.search(match.group(1)):
            see("ERR-08", "used", line_of(starts, match.start()), match.group(1))
            break
    for value in found["values"]:
        if not value["const"] and not value["extern"]:
            see("TYP-02", "present", value["line"], value["name"])
            break
    given = answers()
    seen = {qid for qid, *_ in given}
    if any(function["body"] for function in found["functions"]):
        given += [(qid, option, 0, "") for qid, option in ABSENT.items() if qid not in seen]
    elif found["values"] and "TYP-02" not in seen:
        given.append(("TYP-02", "absent", 0, ""))
    return given + marker_answers(found_comments) + banner_answers(found_comments, first_code_line)
