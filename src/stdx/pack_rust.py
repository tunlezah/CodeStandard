"""Questions about Rust idioms, answered from what lang_rust reads. No model is involved.

Each function looks at one habit that Rust teams differ on and records what the file does through
see(question id, option, line, anchor). measure() runs them all for one file; repo_answers()
answers the questions that a crate's root file, its manifest or its layout settles.

Code under test and the tests themselves are kept apart: a question about source code never counts
a line of a #[cfg(test)] module or of a file under tests/, and a question about tests counts only
those.
"""

import re
from bisect import bisect_left
from collections import defaultdict

from .inventory import file_role
from .lang_common import BOOLEAN_PREFIX, banner_answers, coverage, in_spans, marker_answers, tally
from .lexing import comments, line_of, skip_group
from .util import split_lines

MEASURED = {f"RS-{number:02d}" for number in range(1, 26)} | {
    "NAM-07", "DOC-07", "DOC-09", "DOC-10", "SEC-06", "ERR-08", "TYP-02", "TYP-10", "DEP-01", "TST-06",
}
# what a file with code in it is recorded as doing when the thing asked about is nowhere in it
ABSENT = {"RS-01": "neither", "RS-02": "none", "RS-06": "neither", "ERR-08": "not_used", "TYP-02": "absent"}
NUMBERS = {"u8", "u16", "u32", "u64", "u128", "usize", "i8", "i16", "i32", "i64", "i128", "isize", "f32", "f64"}
PANICS = {"panic": "panic", "unreachable": "unreachable", "todo": "todo_or_unimplemented"}
PANICS["unimplemented"] = "todo_or_unimplemented"
ASSERTS = {"assert", "assert_eq", "assert_ne", "debug_assert", "debug_assert_eq", "debug_assert_ne"}
# the crate a path starts with, and the answer it stands for
LOGGERS = dict.fromkeys(("log", "env_logger", "fern", "log4rs", "flexi_logger", "simple_logger"), "log")
LOGGERS.update(dict.fromkeys(("tracing", "tracing_subscriber"), "tracing"))
LOGGERS.update({"slog": "slog", "defmt": "other_library", "emit": "other_library"})
RUNTIMES = {"tokio": "tokio", "async_std": "async_std", "smol": "smol"}
RUNTIMES.update(dict.fromkeys(("actix_rt", "embassy_executor", "glommio", "monoio", "async_executor"), "other_runtime"))
TEST_LIBRARIES = dict.fromkeys(("proptest", "quickcheck", "quickcheck_macros"), "proptest_or_quickcheck")
TEST_LIBRARIES.update(dict.fromkeys(("rstest", "test_case", "yare", "parameterized"), "rstest_or_test_case"))
TEST_LIBRARIES.update(
    dict.fromkeys(
        (
            "insta", "mockall", "pretty_assertions", "assert_cmd", "assert_fs", "predicates", "serial_test",
            "wiremock", "mockito", "trybuild", "similar_asserts", "googletest", "assert_matches", "claims",
            "expect_test", "httpmock",
        ),
        "other_library",
    )
)
# attributes that make a function a test, and those that run it once for each of several cases
TEST_ATTRIBUTES = {"test", "rstest", "test_case", "quickcheck", "wasm_bindgen_test"}
CASE_ATTRIBUTES = {"rstest", "test_case", "case", "values", "parameterized", "test_matrix"}
# crates whose error type hides what went wrong behind one type for every failure
OPAQUE_ERRORS = ("anyhow", "eyre", "color_eyre", "miette")
STANDARD_CRATES = ("std", "core", "alloc")
OWN_PATHS = ("crate", "self", "super")
ERROR_DERIVES = {"Error", "Snafu", "Fail"}
CRATE_PATH = re.compile(r"(?<![\w:])(\w+)::")
THREADS = re.compile(r"\bthread::(?:spawn|scope|Builder)\b|\brayon::|\bcrossbeam(?:_utils)?::thread\b")
# a static, and the types that let its value change behind a shared reference
STATIC = re.compile(r"(?<!')\bstatic\s+(mut\s+|ref\s+)?((?:r#)?[^\W\d]\w*)\s*:\s*([^=;]+)")
INTERIOR = re.compile(r"\b(?:Mutex|RwLock|Atomic\w+|RefCell|Cell|UnsafeCell)\b")
BOOL_LET = re.compile(r"\blet\s+(?:mut\s+)?((?:r#)?[^\W\d]\w*)\s*:\s*bool\b")
SUPPRESSION = re.compile(r"#!?\[\s*(?:cfg_attr\s*\([^\]\n]*?,\s*)?(?:allow|expect)\s*\(")
SECTION = re.compile(r"^[\s/*!]*#+\s*(Safety|Errors|Examples?)\b", re.M | re.I)
RESULT = re.compile(r"(?:::)?((?:\w+::)*)Result(?:<(.*)>)?\Z")
NO_ERROR_TYPE = re.compile(r"String|\(\)|&(?:'\w+?)?str")
# what stands in the error's place when a function hands back what it could not use: not an error type
GIVEN_BACK = {"Self", "Vec", "Option", "Arc", "Rc", "Cow", "bool", "char"}
STD_ERROR_IMPL = re.compile(r"(?<![\w:])((?:(?:std|core)::)?error::)?(?:Error|StdError)\s+for\b")
LEVELS = ("allow", "warn", "deny", "forbid")
LINT_SETTING = re.compile(r"\b(forbid|deny|warn|allow)\(([^()]*)\)")
EDITIONS = ("2015", "2018", "2021", "2024")
# directories whose crates serve the package beside them and are not what the team ships
AUXILIARY = ("tests", "examples", "benches", "fuzz")


def token_places(toks):
    """Return {token: [index, ...]} so that a sequence can be looked up by its first token."""
    places = defaultdict(list)
    for index, tok in enumerate(toks):
        places[tok[0]].append(index)
    return places


def positions(toks, places, *pattern):
    """Return, in order, the indexes at which the token sequence pattern begins.

    An element of pattern is one token, or a set or dict of tokens any of which may stand there.
    """
    first = [pattern[0]] if isinstance(pattern[0], str) else pattern[0]
    out = []
    for index in sorted(index for word in first for index in places.get(word, ())):
        rest = toks[index + 1 : index + len(pattern)]
        if len(rest) == len(pattern) - 1 and all(
            tok[0] == want if isinstance(want, str) else tok[0] in want for want, tok in zip(pattern[1:], rest)
        ):
            out.append(index)
    return out


def is_string(text, tok):
    """True when a literal token is a string and not a character: "x", r"x", b"x" or r#"x"#."""
    return text[tok[1] : tok[2]].lstrip("brc")[:1] in ('"', "#")


def any_between(offsets, span):
    """True when one of the sorted offsets lies inside the (start, end) span."""
    place = bisect_left(offsets, span[0])
    return place < len(offsets) and offsets[place] < span[1]


def split_arguments(text):
    """Split the text between the angle brackets of a type at its top-level commas."""
    parts, depth, current = [], 0, ""
    for char in text.replace("->", "- "):
        depth += {"<": 1, "(": 1, "[": 1, ">": -1, ")": -1, "]": -1}.get(char, 0)
        if char == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    return parts + [current] if current else parts


def home(path, imported, local):
    """Say where a type path leads, as an answer to RS-03.

    imported maps a name to the path a use declaration brought it in by, and local holds the
    modules and types the file declares. A bare name that nothing in the file explains came from
    a glob import or the file's parent, which is the crate's own code far more often than not.
    """
    head, sep, rest = path.removeprefix("::").partition("::")
    resolved = imported.get(head.split("<")[0], head) + sep + rest
    first = resolved.split("::")[0].split("<")[0]
    if first in OPAQUE_ERRORS:
        return "anyhow_or_eyre"
    if first in STANDARD_CRATES:
        return "std_error"
    if first in OWN_PATHS or first in local or "::" not in resolved:
        return "own_error_type"
    return "library_error"


def error_kind(returns, imported, local):
    """Classify the error a function's return type carries, or None when the function did not choose it.

    returns is the type without spaces. An error type that is a type parameter or an associated
    type (E, Self::Err, S::Error) was chosen by the caller or by a trait, and fmt::Result by the
    formatting traits.
    """
    match = RESULT.match(returns)
    if not match:
        return None
    arguments = split_arguments(match.group(2) or "")
    if len(arguments) < 2:
        alias = match.group(1) + "Result"
        resolved = imported.get(alias.split("::")[0], alias.split("::")[0]) + alias.partition("::")[1]
        return None if resolved.endswith("fmt::") or "fmt::Result" in resolved else home(alias, imported, local)
    error = arguments[1]
    if error.startswith("Box<dyn"):
        return "boxed_dyn_error"
    if NO_ERROR_TYPE.fullmatch(error):
        return "string_or_unit"
    boxed = re.fullmatch(r"Box<(.*)>", error)
    error = boxed.group(1) if boxed else error
    head = re.split(r"::|<", error)[0]
    if error.startswith(("<", "&", "(", "[", "Self::", "!")) or re.fullmatch(r"[A-Z]\d?", head):
        return None
    return None if head in GIVEN_BACK or head in NUMBERS else home(error, imported, local)


def in_trait_impl(function, impls):
    """True for a method of an 'impl Trait for Type' block: the trait wrote its signature."""
    kind, _, target = function["scope"].partition(" ")
    if kind != "impl":
        return False
    before = [block for block in impls if block["line"] <= function["line"] and block["target"] == target]
    return bool(before) and bool(max(before, key=lambda block: block["line"])["trait"])


def doc_text(lines, function):
    """Return the documentation comment of a function as text, or '' when it has none."""
    span = function["doc_span"]
    return "\n".join(lines[span[0] - 1 : span[1]]) if span else ""


def unwinding(toks, places, text, line, live, see):
    """RS-01, RS-02 and ERR-08: unwrap and expect, the macros that panic, and assertions, outside tests.

    expect counts when it is given a message and its value is used as it is: a parser's own
    expect("(")? is a different method.
    """
    hits = [(index + 1, "unwrap") for index in positions(toks, places, ".", "unwrap", "(", ")")]
    for index in positions(toks, places, ".", "expect", "(", '"'):
        after = skip_group(toks, index + 2)
        if is_string(text, toks[index + 3]) and (after >= len(toks) or toks[after][0] != "?"):
            hits.append((index + 1, "expect"))
    for index, option in sorted(hits):
        if live(line(index)):
            see("RS-01", option, line(index), option)
    for index in positions(toks, places, PANICS, "!"):
        if live(line(index)):
            see("RS-02", PANICS[toks[index][0]], line(index), toks[index][0] + "!")
    for index in positions(toks, places, ASSERTS, "!"):
        if live(line(index)):
            see("ERR-08", "used", line(index), toks[index][0] + "!")


def errors(found, rows, imported, local, see):
    """RS-03 and RS-04: the error type a fallible function returns, and how an error type is implemented.

    rows are the lines of the masked code. A method of a trait implementation is left out of
    RS-03: FromStr, TryFrom, Read and the like fix the return type.
    """
    for function in found["functions"]:
        if function["test"] or function["in_macro"] or in_trait_impl(function, found["impls"]):
            continue
        kind = error_kind(function["returns"], imported, local)
        if kind:
            see("RS-03", kind, function["line"], function["name"])
    for kind in found["types"]:
        if ERROR_DERIVES & set(kind["derives"]) and not kind["test"]:
            see("RS-04", "derive_macro", kind["line"], kind["name"])
    for block in found["impls"]:
        if block["trait"] not in ("Error", "StdError") or in_spans(block["line"], found["test_spans"]):
            continue
        header = " ".join(rows[block["line"] - 1 : block["line"] + 2])
        match = STD_ERROR_IMPL.search(header)
        origin = imported.get(block["trait"], "std")
        if match and (match.group(1) or origin.split("::")[0] in STANDARD_CRATES):
            anchor = block["target"] if block["target"] in rows[block["line"] - 1] else "impl"
            see("RS-04", "manual_impl", block["line"], anchor)


def crates_used(found, code, starts, table, wanted, local):
    """Yield (option, line, crate) for each use or path that begins with a crate in table, where wanted(line).

    A name in local is a module of this file, not a crate.
    """
    used = [(path.split("::")[0], line) for path, line in found["uses"]]
    used += [(match.group(1), line_of(starts, match.start())) for match in CRATE_PATH.finditer(code)]
    for crate, line in sorted(used, key=lambda use: use[1]):
        if crate in table and crate not in local and wanted(line):
            yield table[crate], line, crate


def unsafe_code(found, foreign, live, see):
    """RS-06 and DOC-10: does a file hold unsafe code or foreign functions, and is each unsafe block explained?"""
    explained = {"marked": "marked", "explained": "explained_unmarked", "bare": "not_explained"}
    hits = [(block["line"], "unsafe_code", "unsafe") for block in found["impls"] if block["unsafe"]]
    for line, how in found["unsafe_blocks"]:
        hits.append((line, "unsafe_code", "unsafe"))
        if live(line):
            see("DOC-10", explained[how], line, "unsafe")
    for function in found["functions"]:
        if function["in_macro"]:
            continue
        if (function["line"], function["name"]) in foreign:
            hits.append((function["line"], "ffi", function["name"]))
        elif "unsafe" in function["qualifiers"]:
            hits.append((function["line"], "unsafe_code", function["name"]))
    for line, option, anchor in sorted(hits):
        if live(line):
            see("RS-06", option, line, anchor)


def documentation(found, lines, public, see):
    """RS-08 to RS-10: the Safety, Errors and Examples sections in the documentation of public functions.

    Returns the RS-10 answer, which is a share and not a tally.
    """
    documented, with_example = [], []
    for function in found["functions"]:
        place = (function["line"], function["name"])
        if place not in public or function["in_macro"]:
            continue
        text = doc_text(lines, function)
        sections = {name.lower().rstrip("s") for name in SECTION.findall(text)}
        if "unsafe" in function["qualifiers"]:
            see("RS-08", "safety_section" if "safety" in sections else "no_safety_section", *place)
        if text and RESULT.match(function["returns"]):
            see("RS-09", "errors_section" if "error" in sections else "no_errors_section", *place)
        if text:
            documented.append(place)
            if "example" in sections or "```" in text:
                with_example.append(place)
    return coverage("RS-10", documented, with_example)


def shapes(found, see):
    """RS-14 and RS-15: Self or the type's name in the return type of a method, and Debug on public types.

    A name that is given type arguments is not counted: Own<U> returned from a method of Own<T> is
    another type, which Self could not have named. Returns the RS-15 answer, which is a share and
    not a tally.
    """
    for function in found["functions"]:
        owner = function["scope"].partition(" ")
        if function["test"] or owner[0] != "impl" or not owner[2][:1].isupper():
            continue
        if re.search(r"\bSelf\b(?!::)", function["returns"]):
            see("RS-14", "self_keyword", function["line"], function["name"])
        elif re.search(rf"\b{re.escape(owner[2])}\b(?!::|<)", function["returns"]):
            see("RS-14", "type_name", function["line"], function["name"])
    by_hand = {block["target"] for block in found["impls"] if block["trait"] == "Debug"}
    public = [
        kind for kind in found["types"]
        if kind["vis"] == "pub" and kind["kind"] in ("struct", "enum", "union") and not kind["test"]
    ]
    shown = [(k["line"], k["name"]) for k in public if "Debug" in k["derives"] or k["name"] in by_hand]
    return coverage("RS-15", [(k["line"], k["name"]) for k in public], shown)


def conversions(toks, places, text, line, live, see):
    """RS-16 and RS-17: numbers converted with 'as' or with from, and how a string literal becomes a String."""
    hits = [(index + 1, "as_cast") for index in positions(toks, places, "as", NUMBERS)]
    hits += [(index, "from_or_try_from") for index in positions(toks, places, NUMBERS, "::", {"from", "try_from"})]
    hits += [(index + 1, "from_or_try_from") for index in positions(toks, places, ".", "try_into", "(")]
    for index, option in sorted(hits):
        if live(line(index)):
            see("RS-16", option, line(index), toks[index][0])
    hits = [
        (index + 2, toks[index + 2][0])
        for index in positions(toks, places, '"', ".", {"to_string", "to_owned", "into"}, "(", ")")
        if is_string(text, toks[index])
    ]
    hits += [
        (index, "string_from")
        for index in positions(toks, places, "String", "::", "from", "(", '"')
        if is_string(text, toks[index + 4])
    ]
    for index, option in sorted(hits):
        if live(line(index)):
            see("RS-17", option, line(index), toks[index][0])


def imports(found, rows, local, live, see):
    """DEP-01 and RS-19: paths into the crate written from its root or from here, wildcards, and grouped uses.

    A path into another crate is neither absolute nor relative: there is one way to write it. For
    RS-19 what is compared is how two types or traits of one module are brought in: in one
    declaration with braces, or in a declaration each. Modules and functions are left out, because
    many teams that group types still give each module a line of its own. Only the private
    declarations at the top of the file are compared, so that a use inside a function or a
    re-export is not set against them, and one under an attribute such as #[cfg] is left out
    because it could not have been merged.
    """
    nested = [(m["line"], m["end"]) for m in found["mods"] if m["inline"]]
    nested += [(f["line"], f["end"]) for f in found["functions"]]
    by_line = defaultdict(lambda: defaultdict(int))
    for path, line in found["uses"]:
        if not live(line):
            continue
        first = path.split("::")[0]
        if path.endswith("*"):
            see("DEP-01", "wildcard", line, "use")
        elif first == "crate":
            see("DEP-01", "absolute", line, "use")
        elif first in ("super", "self") or first in local:
            see("DEP-01", "relative", line, "use")
        parent, _, leaf = path.rpartition("::")
        apart = rows[line - 1].lstrip().startswith("pub") or (line > 1 and rows[line - 2].lstrip().startswith("#"))
        if parent and leaf[:1].isupper() and not apart and not in_spans(line, nested):
            by_line[line][parent] += 1
    parents, hits = defaultdict(list), []
    for line, counts in by_line.items():
        if max(counts.values()) > 1:
            hits.append((line, "nested_braces"))
        else:
            for parent in counts:
                parents[parent].append(line)
    hits += [(line, "one_use_per_item") for lines in parents.values() for line in sorted(lines)[1:]]
    for line, option in sorted(hits):
        see("RS-19", option, line, "use")


def globals_and_tasks(found, toks, places, code, starts, line, live, see):
    """TYP-02 and TYP-10: state that outlives a call and can change, and how work runs side by side.

    A static counts when it is 'static mut' or its type can change behind a shared reference: a
    Mutex, an atomic, a RefCell. One that is only filled in once (OnceLock, Lazy) does not.
    """
    shared = sorted(
        (line_of(starts, match.start(2)), match.group(2))
        for match in STATIC.finditer(code)
        if (match.group(1) or "").strip() == "mut" or INTERIOR.search(match.group(3))
    )
    for place in shared:
        if live(place[0]):
            see("TYP-02", "present", *place)
            break
    waits = [(line(index + 1), "await") for index in positions(toks, places, ".", "await")]
    waits += [(f["line"], f["name"]) for f in found["functions"] if "async" in f["qualifiers"] and not f["test"]]
    for place in sorted(waits):
        if live(place[0]):
            see("TYP-10", "async_await", *place)
            break
    for match in THREADS.finditer(code):
        if live(line_of(starts, match.start())):
            see("TYP-10", "threads", line_of(starts, match.start()), match.group().rstrip(":"))
            break


def booleans(found, foreign, code, starts, live, see):
    """NAM-07: do the names of boolean parameters, fields and variables start with is, has, can and the like?"""
    typed = [
        parameter
        for function in found["functions"]
        if not function["test"] and (function["line"], function["name"]) not in foreign
        for parameter in function["typed_params"]
    ]
    typed += [field for kind in found["types"] if not kind["test"] for field in kind["fields"]]
    typed += [(m.group(1), "bool", line_of(starts, m.start(1))) for m in BOOL_LET.finditer(code)]
    for name, kind, line in sorted(typed, key=lambda item: item[2]):
        bare = name.removeprefix("r#").lstrip("_")
        if kind == "bool" and len(bare) > 1 and live(line):
            see("NAM-07", "prefixed" if BOOLEAN_PREFIX.match(bare) else "not_prefixed", line, name)


def suppressions(found, code, rows, text, starts, found_comments, live, see):
    """SEC-06: does an #[allow], an #[expect] or an unsafe block say why?

    A reason is the attribute's own reason = "...", a comment after it on its lines, or a comment
    that fills the line above. A documentation comment above belongs to the item, not to the
    attribute. An unsafe block is explained as DOC-10 reads it.
    """
    plain = {line for kind, first, last, _ in found_comments if kind == "comment" for line in range(first, last + 1)}
    hits = [
        (line, "with_reason" if how != "bare" else "without_reason", "unsafe")
        for line, how in found["unsafe_blocks"]
        if live(line)
    ]
    for match in SUPPRESSION.finditer(code):
        depth, end = 0, code.index("[", match.start())
        while end < len(code):
            depth += {"[": 1, "]": -1}.get(code[end], 0)
            end += 1
            if depth == 0:
                break
        first, last = line_of(starts, match.start()), line_of(starts, end - 1)
        above = first >= 2 and first - 1 in plain and not rows[first - 2].strip()
        reasoned = above or "reason" in code[match.end() : end] or any(n in plain for n in range(first, last + 1))
        anchor = text[match.start() : match.end()].split("\n")[0].strip()
        hits.append((first, "with_reason" if reasoned else "without_reason", anchor))
    for line, option, anchor in sorted(hits):
        see("SEC-06", option, line, anchor)
    if not hits:
        see("SEC-06", "no_suppressions", 0, "")


def attribute_names(function, segment):
    """Return one path segment (0 for the first, -1 for the last) of each of a function's attributes."""
    return {attribute.split("(")[0].split("::")[segment] for attribute in function["attributes"]}


def tests(found, toks, places, code, starts, tested, local, see):
    """RS-23 to RS-25 and TST-06: how tests are named, how they meet a Result, and what they are built with."""
    checks = [f for f in found["functions"] if attribute_names(f, -1) & TEST_ATTRIBUTES and tested(f["line"])]
    if not checks:
        return
    unwraps = [toks[index][1] for index in positions(toks, places, ".", {"unwrap", "expect"}, "(")]
    loops = [toks[index][1] for index in places.get("for", ())]
    asserts = [toks[index][1] for index in positions(toks, places, ASSERTS, "!")]
    table_driven = None
    for function in checks:
        place = (function["line"], function["name"])
        see("RS-23", "test_prefix" if function["name"].startswith("test_") else "no_prefix", *place)
        body = function["body"] or (0, 0)
        if "Result" in function["returns"]:
            see("RS-24", "returns_result", *place)
        elif any_between(unwraps, body):
            see("RS-24", "unwrap_or_expect", *place)
        looped = any_between(loops, body) and any_between(asserts, body)
        if table_driven is None and (attribute_names(function, -1) & CASE_ATTRIBUTES or looped):
            table_driven = place
    libraries = list(crates_used(found, code, starts, TEST_LIBRARIES, tested, local))
    libraries += [
        (TEST_LIBRARIES[name], function["line"], function["name"])
        for function in checks
        for name in sorted(attribute_names(function, 0) & set(TEST_LIBRARIES))
    ]
    for option, line, anchor in sorted(libraries, key=lambda use: use[1]) or [("built_in_only", 0, "")]:
        see("RS-25", option, line, anchor)
    if table_driven:
        see("TST-06", "used", *table_driven)
    else:
        see("TST-06", "not_used", 0, "")


def measure(found, code, text, starts, path, public, foreign):
    """Answer the Rust pack for one file. Returns [(question id, option, line, anchor)].

    found is lang_rust.scan's result, code the text with comments and literals blanked and starts
    the line offsets. public and foreign hold the (line, name) of the functions a user of the
    crate can call and of those declared for another language's interface.
    """
    record, answers = tally()
    toks, lines, rows = found["toks"], split_lines(text), split_lines(code)
    places, seen = token_places(toks), set()
    test_file = file_role(path, "rust") == "test"
    found_comments = comments(text, "rust")
    first_code_line = next((number for number, row in enumerate(rows, 1) if row.strip()), 1)
    local = {m["name"] for m in found["mods"]}

    def see(qid, option, row, anchor):
        seen.add(qid)
        record(qid, option, row, anchor)

    def line(index):
        return line_of(starts, toks[index][1])

    def tested(row):
        return test_file or in_spans(row, found["test_spans"])

    def live(row):
        return not tested(row)

    shares = []
    if not test_file:
        imported = {use.rsplit("::", 1)[-1]: use for use, _ in found["uses"]}
        unwinding(toks, places, text, line, live, see)
        errors(found, rows, imported, local | {kind["name"] for kind in found["types"]}, see)
        for option, row, crate in crates_used(found, code, starts, LOGGERS, live, local):
            see("RS-05", option, row, crate)
        unsafe_code(found, foreign, live, see)
        shares += documentation(found, lines, public, see) + shapes(found, see)
        conversions(toks, places, text, line, live, see)
        imports(found, rows, local, live, see)
        globals_and_tasks(found, toks, places, code, starts, line, live, see)
        booleans(found, foreign, code, starts, live, see)
        if any(function["body"] and not function["test"] for function in found["functions"]):
            for qid in sorted(set(ABSENT) - seen):
                see(qid, ABSENT[qid], 0, "")
    for option, row, crate in crates_used(found, code, starts, RUNTIMES, lambda row: True, local):
        see("RS-18", option, row, crate)
    suppressions(found, code, rows, text, starts, found_comments, live, see)
    tests(found, toks, places, code, starts, tested, local, see)
    return answers() + shares + marker_answers(found_comments) + banner_answers(found_comments, first_code_line)


def table(value, *keys):
    """Return the table at value[key][key]..., or {} when a step is missing or is not a table."""
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, dict) else {}


def setting_line(text, key):
    """Return the number of the first line of a manifest that sets key, or 0."""
    match = re.search(rf"^[ \t]*(?:[\w-]+\.)*{re.escape(key)}(?:\.[\w-]+)?[ \t]*=", text, re.M)
    return text.count("\n", 0, match.start()) + 1 if match else 0


def auxiliary(path):
    """True for a path under tests, examples, benches or fuzz: code that serves the package beside it."""
    return any(part in AUXILIARY for part in path.split("/")[:-1])


def is_above(upper, lower):
    """True when the manifest at path upper sits in a directory above the one at path lower."""
    folder = upper.rpartition("/")[0]
    return upper != lower and (not folder or lower.startswith(folder + "/"))


def owners(path, manifests):
    """Return (the manifest a file belongs to, the manifest of its workspace) as paths; either may be None.

    The first is the nearest Cargo.toml at or above the file; the second the nearest one from
    there upwards that has a [workspace] table.
    """
    parts = path.split("/")[:-1]
    above = [f"{'/'.join(parts[:depth])}/Cargo.toml".lstrip("/") for depth in range(len(parts), -1, -1)]
    known = [name for name in above if name in manifests]
    workspace = next((name for name in known if "workspace" in manifests[name][1]), None)
    return (known[0] if known else None), workspace


def crate_roots(paths):
    """Return the root file of each crate among paths: its lib.rs, or its main.rs when it has no lib.rs."""
    known = set(paths)
    roots = [path for path in paths if path.rpartition("/")[2] == "lib.rs"]
    roots += [
        path for path in paths
        if path.rpartition("/")[2] == "main.rs" and f"{path[: -len('main.rs')]}lib.rs" not in known
    ]
    return sorted(path for path in roots if not auxiliary(path))


def lint_settings(attributes):
    """Return {lint: (level, index of the attribute)} from a crate's #![...] attributes; the strictest level wins."""
    found = {}
    for index, attribute in enumerate(attributes):
        for level, lints in LINT_SETTING.findall(attribute):
            for lint in lints.split(","):
                if lint and LEVELS.index(level) >= LEVELS.index(found.get(lint, ("allow", 0))[0]):
                    found[lint] = (level, index)
    return found


def manifest_lint(path, manifests, tool, lint):
    """Return (level, manifest path) for a lint set in the [lints] table of a file's manifest, or (None, None).

    A member that says 'lints.workspace = true' takes the table of its workspace's manifest.
    """
    own, workspace = owners(path, manifests)
    if own is None:
        return None, None
    lints = table(manifests[own][1], "lints")
    if lints.get("workspace") is True and workspace:
        own, lints = workspace, table(manifests[workspace][1], "workspace", "lints")
    setting = table(lints, tool).get(lint)
    level = setting.get("level") if isinstance(setting, dict) else setting
    return (level, own) if level in LEVELS else (None, None)


def crate_lints(path, text, found, manifests):
    """RS-07, RS-11 and RS-12 for one crate: the lint levels it sets in its root file or in its manifest.

    Returns [(path, question id, option, line, anchor)], the path being the file the level was read from.
    """
    lines, settings = split_lines(text), lint_settings(found["crate_attrs"])

    def level(tool, lint):
        """Return (level, file, line, anchor) for one lint: the root file's attribute first, then the manifest."""
        name = lint if tool == "rust" else f"{tool}::{lint}"
        if name in settings:
            start = found["crate_attr_lines"][settings[name][1]]
            row = next((n for n in range(start, min(start + 40, len(lines)) + 1) if name in lines[n - 1]), start)
            return settings[name][0], path, row, name if name in lines[row - 1] else ""
        declared, manifest = manifest_lint(path, manifests, tool, lint)
        if declared:
            row = setting_line(manifests[manifest][0], lint)
            return declared, manifest, row, lint if row else ""
        return None, path, 0, ""

    out = []
    for qid, lint, options in (
        ("RS-07", "unsafe_code", {"forbid": "forbid", "deny": "deny"}),
        ("RS-11", "missing_docs", {"forbid": "deny_or_forbid", "deny": "deny_or_forbid", "warn": "warn"}),
    ):
        found_level, where, row, anchor = level("rust", lint)
        if found_level in options:
            out.append((where, qid, options[found_level], row, anchor))
        else:
            out.append((path, qid, "not_set", 0, ""))
    for group in ("pedantic", "all"):
        found_level, where, row, anchor = level("clippy", group)
        if found_level in ("warn", "deny", "forbid"):
            out.append((where, "RS-12", group, row, anchor))
            break
    else:
        out.append((path, "RS-12", "not_set", 0, ""))
    return out


def layout_answers(paths):
    """RS-13: is a module with children kept in name/mod.rs, or in name.rs beside a name/ directory?

    A directory directly under tests, examples or benches is left out: there cargo would build
    name.rs as a program of its own, so mod.rs is the only way to write a shared module.
    """
    known, out = set(paths), []
    for directory in sorted({path.rpartition("/")[0] for path in paths} - {""}):
        if directory.rpartition("/")[0].rpartition("/")[2] in AUXILIARY:
            continue
        if f"{directory}/mod.rs" in known:
            out.append((f"{directory}/mod.rs", "RS-13", "mod_rs", 0, ""))
        elif f"{directory}.rs" in known:
            out.append((f"{directory}.rs", "RS-13", "named_file", 0, ""))
    return out


def manifest_answers(manifests, locks):
    """RS-20 to RS-22: is Cargo.lock kept, which edition a package declares, and does it name a minimum Rust?

    locks holds the paths of the Cargo.lock files the repo keeps. The lock question is answered
    once for each manifest that has none above it, which is where cargo writes the lock file.
    """
    out = []
    for path in sorted(name for name in manifests if not auxiliary(name)):
        text, manifest = manifests[path]
        folder = path.rpartition("/")[0]
        if not any(is_above(name, path) for name in manifests):
            lock = f"{folder}/Cargo.lock".lstrip("/")
            out.append((path, "RS-20", "committed" if lock in locks else "not_committed", 0, ""))
        package = table(manifest, "package")
        if not package:
            continue
        workspace = owners(path, manifests)[1]
        shared = table(manifests[workspace][1], "workspace", "package") if workspace else {}
        edition = package.get("edition", "2015")
        edition = str(shared.get("edition", "2015") if isinstance(edition, dict) else edition)
        if edition in EDITIONS:
            row = setting_line(text, "edition")
            out.append((path, "RS-21", f"edition_{edition}", row, "edition" if row else ""))
        row = setting_line(text, "rust-version")
        declared = "declared" if "rust-version" in package else "not_declared"
        out.append((path, "RS-22", declared, row if declared == "declared" else 0, "rust-version" if row else ""))
    return out


def repo_answers(paths, roots, manifests, locks):
    """Answer the questions a crate settles in one place. Returns [(path, question id, option, line, anchor)].

    paths are the repo's Rust files, roots maps the root file of each crate to (text, scan
    result), manifests is cargo.manifests' result and locks the Cargo.lock files the repo keeps.
    """
    out = []
    for path, (text, found) in sorted(roots.items()):
        out += crate_lints(path, text, found, manifests)
    return out + layout_answers(paths) + manifest_answers(manifests, locks)
