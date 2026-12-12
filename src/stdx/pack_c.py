"""Questions about C habits, answered from what lang_cfamily reads. No model is involved.

Each function looks at one habit that C teams differ on and records what the file does through
see(question id, option, line, anchor). measure() runs them all for one file. Most read the
declarations scan() found; the rest search the code with comments, literals and preprocessor
lines blanked, so a call named in a comment, a string or a macro definition is not counted.
"""

import re
from bisect import bisect_right

from .inventory import file_role
from .lang_cfamily import TYPE_WORDS, is_macro_name
from .lang_common import BOOLEAN_PREFIX, banner_answers, comment_rows, marker_answers, tally
from .lexing import comments, line_of
from .util import split_lines

MEASURED = {f"C-{number:02d}" for number in range(1, 25)} | {
    "NAM-07", "DOC-02", "DOC-07", "DOC-09", "SEC-06", "ERR-08", "TYP-02", "TYP-06", "TYP-08", "TYP-10", "DEP-04",
}
# what a file with function bodies is recorded as doing when the thing asked about is nowhere in it
ABSENT = {"C-02": "not_used", "C-03": "neither", "C-23": "not_used", "ERR-08": "not_used", "TYP-02": "absent"}
# the questions a test file answers; the others are about the code that ships
FOR_TESTS = {"C-01", "C-12", "C-18", "C-22", "DOC-07", "DOC-09", "SEC-06"}

UNBOUNDED = ("strcpy", "strcat", "sprintf", "vsprintf", "gets", "wcscpy", "wcscat", "stpcpy", "lstrcpy", "lstrcat")
BOUNDED = (
    "strncpy", "strncat", "snprintf", "vsnprintf", "strlcpy", "strlcat", "fgets", "wcsncpy", "wcsncat", "stpncpy",
    "strcpy_s", "strcat_s", "sprintf_s", "gets_s",
)
ALLOCATORS = ("malloc", "calloc", "realloc", "reallocarray", "strdup", "strndup", "aligned_alloc")
# which argument of each allocator holds the size; the result of strdup has no size to read
SIZE_ARGUMENTS = {"malloc": (0,), "calloc": (0, 1), "realloc": (1,), "reallocarray": (1, 2), "aligned_alloc": (1,)}
# the position of the format among the arguments of each printf-style function
FORMATS = {
    "printf": 0, "fprintf": 1, "dprintf": 1, "sprintf": 1, "snprintf": 2, "asprintf": 1, "syslog": 1, "err": 1,
    "errx": 1, "warn": 0, "warnx": 0, "wprintf": 0, "fwprintf": 1, "swprintf": 2,
}
NUMBER_PARSERS = {
    **dict.fromkeys(("strtol", "strtoll", "strtoul", "strtoull", "strtod", "strtof", "strtold"), "strtol_family"),
    **dict.fromkeys(("strtoimax", "strtoumax"), "strtol_family"),
    **dict.fromkeys(("atoi", "atol", "atoll", "atof"), "atoi_family"),
    "sscanf": "sscanf",
}
STRING_BUILDERS = {
    **dict.fromkeys(("sprintf", "snprintf", "vsprintf", "vsnprintf", "asprintf", "vasprintf"), "format_call"),
    **dict.fromkeys(("strcat", "strncat", "strlcat", "wcscat", "wcsncat"), "concatenation"),
}
COMMANDS = {
    **dict.fromkeys(("system", "popen", "_popen", "_wsystem"), "shell_string"),
    **dict.fromkeys(("execl", "execlp", "execle", "execv", "execvp", "execve", "execvpe"), "argument_list"),
    **dict.fromkeys(("posix_spawn", "posix_spawnp"), "argument_list"),
    **dict.fromkeys(("CreateProcess", "CreateProcessA", "CreateProcessW"), "argument_list"),
}
THREADS = ("pthread_create", "thrd_create", "CreateThread", "_beginthreadex", "_beginthread", "g_thread_new")
PROCESSES = ("fork", "vfork")
TEST_LIBRARIES = (
    ("unity.h", "unity"), ("unity_fixture.h", "unity"), ("cmocka.h", "cmocka"), ("check.h", "check"),
    ("criterion/", "criterion"), ("CUnit/", "cunit"), ("greatest.h", "other_library"), ("acutest.h", "other_library"),
    ("munit.h", "other_library"), ("utest.h", "other_library"), ("minunit.h", "other_library"),
    ("tap.h", "other_library"), ("ctest.h", "other_library"), ("cester.h", "other_library"),
)
BOOL_TYPES = {"bool", "_Bool", "gboolean", "BOOL", "boolean", "BOOLEAN"}
STDINT = re.compile(r"u?int(?:_least|_fast)?(?:8|16|32|64)_t\Z")
OWN_SIZED = re.compile(r"\w*?(?:[uUsSiI](?:8|16|32|64)|[iI]nt(?:8|16|32|64)|INT(?:8|16|32|64))(?:_t)?\Z")
WINDOWS_SIZED = {"BYTE", "WORD", "DWORD", "QWORD", "DWORD64", "UINT", "ULONG", "USHORT", "UCHAR", "LONG", "SHORT"}
SIZE_NAME = re.compile(
    r"(?i:(?:\A|_)(?:len|length|size|sz|count|cnt|nbytes|bytes|capacity|nmemb|num))\Z|\An\Z"
    r"|[a-z0-9](?:Len|Length|Size|Count|Bytes|Capacity)\Z"
)
GOTO = re.compile(r"\bgoto\s+([A-Za-z_]\w*)\s*;")
LOOPING_LABEL = re.compile(r"(?i)retry|again|loop|restart|redo|repeat|next|top|start|begin|continue|resume")
CLEANUP_LABEL = re.compile(
    r"(?i)clean|out|fail|err|exit|done|end|free|bail|finish|abort|undo|unwind|release|leave|ret|fin|close|drop|unlock"
)
ASSERT_CALL = re.compile(
    r"(?<![\w.>])(assert|[A-Za-z_]\w*_assert|[A-Za-z_]\w*_ASSERT|ASSERT\w*|DCHECK\w*|g_assert\w*|assert_\w+)\s*\("
)
COMPILE_TIME = re.compile(r"(?i)static|BUILD_BUG")
GUARD_LINE = re.compile(r"^[ \t]*#[ \t]*(?:ifndef|if[ \t]+!?[ \t]*defined|pragma[ \t]+once)\b[^\n]*", re.M)
SUPPRESSION = re.compile(
    r"(?:\bNOLINT(?:NEXTLINE|BEGIN)?(?:\([^)\n]*\))?|\bcppcheck-suppress(?:-macro)?[ \t]+[\w\-]+|\bcoverity\[[^\]\n]+\]"
    r"|\bNOSONAR\b|\bflawfinder:[ \t]*ignore\b|\blgtm\[[^\]\n]*\]|\bcodeql\[[^\]\n]*\]|\bLINTED\b)(?P<rest>[^\n]*)"
)
WARNING_OFF = re.compile(
    r"^[ \t]*#[ \t]*pragma[ \t]+(?:(?:GCC|clang)[ \t]+diagnostic[ \t]+ignored|warning[ \t]*\([ \t]*disable)[^\n]*", re.M
)
DOXYGEN = re.compile(r"[@\\](?:param|returns?|retval|brief|note|see|pre|post)\b")
TYPEDEF_TAG = re.compile(r"\btypedef\s+(?:const\s+)?(?:struct|union)\s+([A-Za-z_]\w*)\s+(?!\{)")
STAR_DECLARATION = re.compile(
    r"\b(?:char|short|int|long|float|double|void|bool|_Bool|unsigned|signed|FILE|[A-Za-z_]\w*_t"
    r"|(?:struct|union|enum)\s+[A-Za-z_]\w*)([ \t]*)\*+([ \t]*)(?:const\s+)?[A-Za-z_]\w*\s*[;,=)(\[]"
)
ARRAY_DECLARATION = re.compile(
    r"\b(?:char|short|int|long|float|double|unsigned|signed|bool|_Bool|[A-Za-z_]\w*_t|(?:struct|union)\s+\w+)"
    r"\s+\**\s*[A-Za-z_]\w*\s*\[([^\]\[\n;]+)\]\s*[;=,\[]"
)
ALLOCA = re.compile(r"(?<![\w.>])(?:alloca|_alloca|_malloca|__builtin_alloca)\s*\(")
SIZEOF = re.compile(r"\bsizeof\s*(?:\(\s*)?")
CAST = re.compile(r"\(\s*(?:const\s+)?[A-Za-z_][\w\s]*\*+\s*\)\s*\Z")
# what an assignment stores into, at the end of the text before the value: 'p = ', 's->rows[i] = '
ASSIGNED = re.compile(r"([A-Za-z_]\w*(?:\s*(?:->|\.)\s*[A-Za-z_]\w*|\s*\[[^\]]*\])*)\s*(?<![=!<>+\-*/%&|^])=\s*\Z")
# a constant that names an error: REDIS_ERR, kErrorBadArg, or a macro in capitals called for one, ERROR(memory)
FAILURE_RETURN = re.compile(
    r"\breturn\s+(?:(-\s*(?:E[A-Z0-9]+|errno))|(-\s*1)|(NULL|\(\s*void\s*\*\s*\)\s*0)"
    r"|([A-Z][A-Z0-9_]*(?:ERR|FAIL)[A-Z0-9_]*\s*\([^;]*\)|(?:[A-Za-z_]\w*?)?(?:ERR|FAIL|Err|Fail)\w*))\s*;"
)
WORD = re.compile(r"[A-Za-z_]\w*")
# a macro whose name says it checks what it is handed: CHECK_ALLOC(p), RETURN_IF_NULL(p)
CHECKING_MACRO = re.compile(r"CHECK|ASSERT|NULL|RETURN|FAIL|ERR|VERIFY|ENSURE|EXPECT|REQUIRE|OOM|GUARD")
UNSIGNED_WINDOWS = {"BYTE", "WORD", "DWORD", "QWORD", "DWORD64", "UINT", "ULONG", "USHORT", "UCHAR"}


def on_line(lines, line, anchor, fallback):
    """Return anchor when it stands on the line, else fallback: what an answer cites must be found there."""
    return anchor if 0 < line <= len(lines) and anchor in lines[line - 1] else fallback


def written(text, starts, offset, end):
    """Return what the text holds from offset to end or to the end of its line, stripped and short."""
    line = line_of(starts, offset)
    stop = min(end, starts[line] if line < len(starts) else len(text))
    return text[offset:stop].strip()[:40]


def calls(code, names):
    """Yield (name, offset of the name, offset of its '(') for each call of one of the named functions."""
    pattern = re.compile(r"(?<![\w.>])(" + "|".join(map(re.escape, names)) + r")\s*\(")
    for match in pattern.finditer(code):
        yield match.group(1), match.start(), match.end() - 1


def arguments(code, opening):
    """Return ([(start, end)] of each argument, offset of the ')') for the call whose '(' is at opening."""
    depth, start, spans = 0, opening + 1, []
    for index in range(opening + 1, len(code)):
        char = code[index]
        if char in "([{":
            depth += 1
        elif char in ")]}":
            if not depth:
                spans.append((start, index))
                return spans, index
            depth -= 1
        elif char == "," and not depth:
            spans.append((start, index))
            start = index + 1
    return spans, len(code)


def without_directives(code):
    """Return the code with every preprocessor line, continuation lines included, blanked."""
    rows, inside = [], False
    for row in code.split("\n"):
        directive = inside or row.lstrip().startswith("#")
        rows.append(" " * len(row) if directive else row)
        inside = directive and row.rstrip().endswith("\\")
    return "\n".join(rows)


def statement_start(code, offset):
    """Return the offset just after the ';', '{' or '}' that ends the statement before the one at offset."""
    return max(code.rfind(mark, 0, offset) for mark in ";{}") + 1


def statement_end(code, offset):
    """Return the offset of the ';' that ends the statement holding offset, brackets skipped."""
    depth = 0
    for index in range(offset, len(code)):
        char = code[index]
        if char in "([":
            depth += 1
        elif char in ")]":
            depth -= 1
        elif (char == ";" and depth <= 0) or (char == "}" and depth <= 0):
            return index
    return len(code)


def multiplies(text):
    """True when an expression multiplies at its top level: 'n * sizeof(int)', not 'sizeof *p'."""
    tokens = re.findall(r"[A-Za-z_]\w*|\d\w*|->|\S", text)
    for index, token in enumerate(tokens[1:], 1):
        before = tokens[index - 1]
        if token == "*" and before != "sizeof" and (before[0].isalnum() or before[0] == "_" or before in ")]"):
            return True
    return False


def header_guard(found, text, starts, see, qid="C-01"):
    """C-01: is a header guarded by #ifndef, by #pragma once, or not at all? qid names the question asked."""
    guard = GUARD_LINE.search(text) if found["guard"] else None
    option = {"ifndef": "ifndef_guard", "pragma_once": "pragma_once"}.get(found["guard"], "no_guard")
    see(qid, option, line_of(starts, guard.start()) if guard else 0, guard.group().strip() if guard else "")


def gotos(code, starts, see):
    """C-02: does goto jump to a cleanup label, or elsewhere?"""
    for match in GOTO.finditer(code):
        label = match.group(1)
        cleanup = not LOOPING_LABEL.search(label) and CLEANUP_LABEL.search(label)
        see("C-02", "cleanup_label" if cleanup else "other_jumps", line_of(starts, match.start()), f"goto {label}")


def string_copies(code, starts, see, qid="C-03"):
    """C-03: is an unbounded string function called, or only the bounded ones? qid names the question asked."""
    for names, option in ((UNBOUNDED, "unbounded"), (BOUNDED, "bounded_only")):
        first = next(calls(code, names), None)
        if first:
            see(qid, option, line_of(starts, first[1]), first[0])
            return


def target_of(code, offset):
    """Return (what the call at offset is assigned to, True when it is cast first), or ('', cast) when it is
    not assigned: 'p' in 'char *p = malloc(n)', 's->buf' in 's->buf = (char *)realloc(...)'."""
    before = code[statement_start(code, offset) : offset]
    cast = CAST.search(before)
    if cast:
        before = before[: cast.start()]
    match = ASSIGNED.search(before)
    return (re.sub(r"\s+", "", match.group(1)) if match else ""), bool(cast)


def first_use(code, target, start, stop):
    """Return the offset where target is next named between start and stop, None when it is not."""
    parts = re.split(r"(->|\.|\[|\])", target)
    pattern = r"(?<![\w.>])" + r"\s*".join(re.escape(part) for part in parts if part) + r"(?![\w])"
    match = re.compile(pattern).search(code, start, stop)
    return match.start() if match else None


def is_check(code, offset):
    """True when what stands at offset is tested: in an if or while condition, an assertion or a macro
    that checks it, a comparison or a conditional expression."""
    before = code[statement_start(code, offset) : offset].strip()
    after = code[offset : statement_end(code, offset)]
    head = WORD.match(before)
    if head and head.group() in ("if", "while", "assert"):
        return True
    if head and is_macro_name(head.group()) and CHECKING_MACRO.search(head.group()):
        return True
    return re.match(r"[\w\s.>\-\[\]]*(?:[!=]=|\?)", after) is not None


def type_names_in(text, known):
    """Return 'the_type' when a sizeof names a type, 'the_object' when it names an object, '' when unsure."""
    inner = text.strip().lstrip("(").strip()
    if inner.startswith(("*", "(*")) or re.match(r"[A-Za-z_]\w*\s*(?:->|\.|\[)", inner):
        return "the_object"
    word = WORD.match(inner)
    if not word:
        return ""
    name = word.group()
    if name in ("struct", "union", "enum", "const") or name in TYPE_WORDS or name.endswith("_t") or name in known:
        return "the_type"
    return ""


def allocations(found, code, text, starts, function_at, known_types, see):
    """C-04, C-05, C-06, C-19 and C-20: how memory is asked for and how the answer is handled."""
    for name, offset, opening in calls(code, ALLOCATORS):
        spans, closing = arguments(code, opening)
        values = [code[start:end].strip() for start, end in spans]
        sizes = [index for index in SIZE_ARGUMENTS.get(name, ()) if index < len(values)]
        line = line_of(starts, offset)
        target, cast = target_of(code, offset)
        if name in ("malloc", "calloc", "realloc"):
            see("C-20", "cast" if cast else "not_cast", line, name)
        if name in ("calloc", "reallocarray"):
            see("C-06", "calloc_or_reallocarray", line, name)
        elif name in ("malloc", "realloc") and any(multiplies(values[i]) for i in sizes):
            see("C-06", "multiplied_in_malloc", line, name)
        for index in sizes:
            start, end = spans[index]
            for match in SIZEOF.finditer(code, start, end):
                option = type_names_in(code[match.end() : end], known_types)
                if option:
                    see("C-19", option, line_of(starts, match.start()), "sizeof")
        if name == "realloc" and target and values:
            see("C-05", "same_pointer" if re.sub(r"\s+", "", values[0]) == target else "temporary", line, target)
        function = function_at(offset)
        before = code[statement_start(code, offset) : offset].lstrip()
        if re.match(r"(?:if|while)\s*\(", before):
            see("C-04", "checked", line, target or name)
        elif target and function:
            use = first_use(code, target, statement_end(code, closing) + 1, function["body"][1])
            if use is not None and not code[statement_start(code, use) : use].lstrip().startswith("return"):
                see("C-04", "checked" if is_check(code, use) else "not_checked", line, target)


def integer_types(typed, lines, see):
    """C-07 and C-08: which types carry sized integers, and which carry sizes and counts."""
    for name, kind, line in typed:
        words = WORD.findall(kind)
        stdint = [word for word in words if STDINT.match(word)]
        own = [word for word in words if OWN_SIZED.match(word) or word in WINDOWS_SIZED]
        plain = [word for word in words if word in ("short", "long")] if "double" not in words else []
        plain += [word for word in words if word in ("signed", "unsigned")] if "char" in words else []
        for found, option in ((stdint, "stdint"), (own, "own_typedefs"), (plain, "plain_types")):
            if found:
                see("C-07", option, line, on_line(lines, line, found[0], name))
                break
        if not name or "*" in kind or not SIZE_NAME.search(name):
            continue
        if any(word.endswith("size_t") for word in words):
            see("C-08", "size_t", line, name)
        elif "unsigned" in words or UNSIGNED_WINDOWS & set(words) or any(
            word.lower().startswith("u") and OWN_SIZED.match(word) for word in words
        ):
            see("C-08", "unsigned_int", line, name)
        elif {"int", "long", "short", "signed", "LONG", "SHORT"} & set(words) or any(map(OWN_SIZED.match, words)):
            see("C-08", "signed_int", line, name)


def linkage(found, path, context, see):
    """C-09: is a function that no header declares, and no other file names, marked static?

    A function whose declaration carries a macro of the project's (an export macro such as
    PyMODINIT_FUNC) is not judged: the macro may give it its linkage.
    """
    if not context["repo"] or not path.endswith(".c"):
        return
    for function in found["functions"]:
        name = function["name"]
        if not function["body"] or function["macro"] or name == "main" or name in context["declared"]:
            continue
        elsewhere = context["prototyped"].get(name, {path}) - {path}
        if elsewhere or any(map(is_macro_name, WORD.findall(function["returns"]))):
            continue
        see("C-09", "static" if function["static"] else "not_static", function["name_line"], name)


def struct_names(found, context, lines, see):
    """C-10: is a struct or union with a body given a typedef name, or used by its tag alone?"""
    tags = set(TYPEDEF_TAG.findall(found["code"])) | context["typedef_tags"]
    for kind in found["types"]:
        if kind["kind"] in ("struct", "union") and kind["fields"]:
            named = kind["aliases"] or kind["name"] in tags
            anchor = on_line(lines, kind["line"], kind["name"] or kind["kind"], kind["kind"])
            see("C-10", "typedef" if named else "tag_only", kind["line"], anchor)


def helpers(found, see):
    """C-11: are small helpers function-like macros or static inline functions?

    A macro that pastes or quotes tokens, takes variable arguments, names the file or line, or
    jumps cannot be written as a function, and is not counted.
    """
    unable = {"#", "##", "__VA_ARGS__", "__FILE__", "__LINE__", "__func__", "__FUNCTION__", "return", "goto", "break"}
    unable |= {"continue", "case", "default", "typeof", "__typeof__", "_Generic"}
    for macro in found["macros"]:
        definitions = found["macro_bodies"].get(macro["name"], [])
        if macro["kind"] == "function" and definitions and not any(unable & set(words) for words in definitions):
            see("C-11", "function_like_macros", macro["line"], macro["name"])
    for function in found["functions"]:
        if function["body"] and function["static"] and function["inline"]:
            see("C-11", "static_inline", function["name_line"], function["name"])


def comment_forms(found_comments, see):
    """C-12: are comments written /* */ or //?"""
    for _, first, _, body in found_comments:
        see("C-12", "line_comments" if body.startswith("//") else "block_comments", first, body[:2])


def called(table, qid, code, starts, see):
    """Record table[name] for every call of a function the table names."""
    for name, offset, _ in calls(code, list(table)):
        see(qid, table[name], line_of(starts, offset), name)


def format_strings(code, text, starts, see):
    """C-14: is the format of every printf-style call a literal? A format macro and a translated
    literal, _("...") or gettext("..."), count as literals; a choice between two is not judged."""
    variable = literal = None
    for name, offset, opening in calls(code, list(FORMATS)):
        spans, _ = arguments(code, opening)
        if len(spans) <= FORMATS[name]:
            continue
        start, end = spans[FORMATS[name]]
        written = text[start:end].strip()
        if not written or "?" in code[start:end]:
            continue
        head = WORD.match(written)
        constant = written.startswith(('"', 'L"', 'u8"', 'u"', 'U"')) or (head and is_macro_name(head.group()))
        constant = constant or re.match(r"(?:N?_|gettext|dgettext|ngettext)\s*\(", written)
        if constant:
            literal = literal or (offset, name)
        else:
            variable = variable or (offset, f"{name}({written[:30]}")
    if variable or literal:
        offset, anchor = variable or literal
        see("C-14", "variable_format" if variable else "literal_only", line_of(starts, offset), anchor)


def switches(code, starts, see):
    """C-15: does each switch statement have a default label of its own?"""
    bodies = []
    for match in re.finditer(r"\bswitch\s*\(", code):
        _, closing = arguments(code, match.end() - 1)
        opening = code.find("{", closing)
        if opening < 0 or code[closing + 1 : opening].strip():
            continue
        _, end = arguments(code, opening)
        bodies.append((match.start(), opening, end))
    owned = set()
    for match in re.finditer(r"\bdefault\s*:", code):
        holders = [body for body in bodies if body[1] < match.start() < body[2]]
        if holders:
            owned.add(max(holders)[0])
    for start, _, _ in bodies:
        see("C-15", "default_present" if start in owned else "default_missing", line_of(starts, start), "switch")


def braces(code, starts, see):
    """C-16: are the bodies of if, else, for and while in braces? A do-while's closing while is not a body."""
    for match in re.finditer(r"\b(if|for|while)\s*\(|\belse\b", code):
        if match.group(1):
            _, closing = arguments(code, match.end() - 1)
            rest = code[closing + 1 : closing + 80].lstrip()
        else:
            rest = code[match.end() : match.end() + 80].lstrip()
            if rest.startswith("if"):
                continue
        if not rest or rest[0] == ";":
            continue
        keyword = match.group(1) or "else"
        see("C-16", "braced" if rest[0] == "{" else "unbraced", line_of(starts, match.start()), keyword)


def function_braces(found, text, starts, see):
    """C-17: does the brace that opens a function body stand on its own line? One-line functions are not counted."""
    for function in found["functions"]:
        if function["body"] and function["end"] > function["name_line"]:
            opening = function["body"][0]
            line = line_of(starts, opening)
            own = not text[starts[line - 1] : opening].strip()
            see("C-17", "own_line" if own else "same_line", line, "{")


def pointer_stars(code, starts, see):
    """C-18: in a pointer declaration, does the * stand by the name, by the type, or apart from both?"""
    for match in STAR_DECLARATION.finditer(code):
        before, after = match.group(1), match.group(2)
        if before and not after:
            option = "next_to_name"
        elif after and not before:
            option = "next_to_type"
        elif before and after:
            option = "spaced"
        else:
            continue
        see("C-18", option, line_of(starts, match.start()), match.group().rstrip(";,=)([ \t"))


def placements(found, see):
    """C-21: are local variables declared at the top of their block, after statements, or in a for header?"""
    options = {"top": "top_of_block", "after_statement": "after_statements", "for": "in_for_header"}
    for function in found["functions"]:
        for name, line, where in function.get("placed", []):
            see("C-21", options[where], line, name)


def test_library(found, see):
    """C-22: which test framework does a test file include?"""
    for entry in found["includes"]:
        option = next((option for prefix, option in TEST_LIBRARIES if entry["path"].startswith(prefix)), None)
        if option:
            see("C-22", option, entry["line"], entry["path"])
            return
    if any(function["body"] for function in found["functions"]):
        see("C-22", "own_macros_or_assert", 0, "")


def stack_arrays(found, code, starts, constants, see):
    """C-23: is alloca called, or an array declared in a function with a size known only at run time?"""
    match = ALLOCA.search(code)
    if match:
        see("C-23", "used", line_of(starts, match.start()), match.group().rstrip("( "))
        return
    for function in found["functions"]:
        if not function["body"]:
            continue
        for match in ARRAY_DECLARATION.finditer(code, *function["body"]):
            size = re.sub(r"\bsizeof\s*(?:\([^()]*\)|[\w.>\-]+)", "", match.group(1))
            if any(not is_macro_name(word) and word not in constants for word in WORD.findall(size)):
                see("C-23", "used", line_of(starts, match.start()), match.group().strip()[:40])
                return


def failure_returns(code, text, starts, see):
    """C-24: what a function returns when it fails: -1, a negative errno, an error constant or NULL."""
    options = ("negative_errno", "minus_one", "null_pointer", "error_code_constant")
    for match in FAILURE_RETURN.finditer(code):
        index = next(i for i, group in enumerate(match.groups()) if group)
        see("C-24", options[index], line_of(starts, match.start()), written(text, starts, match.start(), match.end()))


def booleans(typed, see):
    """NAM-07: do boolean parameters and fields have names that start with is, has, can and the like?"""
    for name, kind, line in typed:
        words = WORD.findall(kind)
        if name and len(name) > 1 and "*" not in kind and BOOL_TYPES & set(words):
            see("NAM-07", "prefixed" if BOOLEAN_PREFIX.match(name) else "not_prefixed", line, name)


def enum_sets(found, lines, see):
    """TYP-06, first half: an enum of two or more values is a fixed set written as an enum."""
    for kind in found["types"]:
        if kind["kind"] == "enum" and len(kind["enumerators"]) >= 2:
            see("TYP-06", "enums", kind["line"], on_line(lines, kind["line"], kind["name"] or "enum", "enum"))


def doc_formats(found, found_comments, see):
    """DOC-02: is a function's comment written for Doxygen (/**, ///, @param) or as plain prose?"""
    by_first = {first: body for _, first, _, body in found_comments}
    for function in found["functions"]:
        first = found["docs"].get(function["lead"]) or found["docs"].get(function["line"])
        body = by_first.get(first, "")
        if not body:
            continue
        marked = body.startswith(("/*!", "///", "//!")) or (body.startswith("/**") and not body.startswith("/***"))
        option = "javadoc_doxygen" if marked or DOXYGEN.search(body) else "plain_prose"
        see("DOC-02", option, first, split_lines(body)[0].strip()[:40])


def suppressions(found_comments, text, starts, see):
    """SEC-06: does a lint suppression, or a pragma that turns a warning off, say why?

    A suppression in a comment needs two words after its marker. A pragma needs them in a
    comment behind it on its line or in the comment that ends on the line above.
    """
    for line, row in comment_rows(found_comments):
        for match in SUPPRESSION.finditer(row):
            reason = match.group("rest").strip(" \t/-:*")
            see("SEC-06", "with_reason" if len(reason.split()) >= 2 else "without_reason", line, match.group()[:40])
    rows = {}
    for line, row in comment_rows(found_comments):
        rows.setdefault(line, []).append(row)
    for match in WARNING_OFF.finditer(text):
        line = line_of(starts, match.start())
        said = " ".join(rows.get(line, []) + rows.get(line - 1, []))
        reason = re.sub(r"[/*]", " ", said).split()
        see("SEC-06", "with_reason" if len(reason) >= 2 else "without_reason", line, match.group().strip()[:40])


def fixed_sets(found, lines, see):
    """TYP-06: is a set of related values an enum, or a run of #define constants that share a prefix?"""
    enum_sets(found, lines, see)
    run = []
    for macro in found["macros"] + [{"name": "", "line": -9, "kind": ""}]:
        prefix = macro["name"].rpartition("_")[0]
        if run and (macro["kind"] != "constant" or macro["line"] > run[-1]["line"] + 2 or prefix != run[0]["prefix"]):
            if len(run) >= 3 and run[0]["prefix"]:
                see("TYP-06", "string_or_int_literals", run[0]["line"], run[0]["name"])
            run = []
        if macro["kind"] == "constant":
            run.append({**macro, "prefix": prefix})


def commands(code, text, starts, see):
    """DEP-04: is another program run through a shell string, or with a list of arguments? An exec of a shell with
    -c runs a string."""
    for name, offset, opening in calls(code, list(COMMANDS)):
        spans, _ = arguments(code, opening)
        option = COMMANDS[name]
        if option == "argument_list" and any(text[start:end].strip() == '"-c"' for start, end in spans):
            option = "shell_string"
        see("DEP-04", option, line_of(starts, offset), name)


def concurrency(found, code, starts, see):
    """TYP-10: are threads or processes started?"""
    for entry in found["includes"]:
        if entry["system"] and entry["path"] in ("pthread.h", "threads.h"):
            see("TYP-10", "threads", entry["line"], entry["path"])
    for names, option in ((THREADS, "threads"), (PROCESSES, "processes")):
        for name, offset, _ in calls(code, names):
            see("TYP-10", option, line_of(starts, offset), name)


def measure(found, text, starts, path, context):
    """Answer the C pack for one file. Returns [(question id, option, line, anchor)].

    found is lang_cfamily.scan's result, starts the line offsets of text, and context what the
    repo's other files say (lang_c.repo_context).
    """
    see, answers = tally()
    code = without_directives(found["code"])
    found_comments = comments(text, "c")
    first_code_line = next((n for n, row in enumerate(split_lines(found["code"]), 1) if row.strip()), 1)
    bodies = sorted((f["body"][0], f) for f in found["functions"] if f["body"])
    openings = [opening for opening, _ in bodies]

    def function_at(offset):
        """Return the function whose body holds offset, None when it is outside every body."""
        index = bisect_right(openings, offset) - 1
        return bodies[index][1] if index >= 0 and offset < bodies[index][1]["body"][1] else None

    lines = split_lines(text)
    typed = [(name, kind, at) for f in found["functions"] for (name, kind), at in zip(f["params"], f["param_lines"])]
    typed = sorted(typed + [field for kind in found["types"] for field in kind["fields"]], key=lambda item: item[2])
    constants = {name for kind in found["types"] for name, _ in kind["enumerators"]} | context["constants"]
    known_types = {alias["name"] for alias in found["typedefs"]} | context["type_names"]
    if path.endswith(".h"):
        header_guard(found, text, starts, see)
    comment_forms(found_comments, see)
    pointer_stars(code, starts, see)
    suppressions(found_comments, text, starts, see)
    if file_role(path, "c") == "test":
        test_library(found, see)
        return (
            [answer for answer in answers() if answer[0] in FOR_TESTS]
            + marker_answers(found_comments)
            + banner_answers(found_comments, first_code_line)
        )
    gotos(code, starts, see)
    string_copies(code, starts, see)
    allocations(found, code, text, starts, function_at, known_types, see)
    integer_types(typed, lines, see)
    linkage(found, path, context, see)
    struct_names(found, context, lines, see)
    helpers(found, see)
    called(NUMBER_PARSERS, "C-13", code, starts, see)
    format_strings(code, text, starts, see)
    switches(code, starts, see)
    braces(code, starts, see)
    function_braces(found, text, starts, see)
    placements(found, see)
    stack_arrays(found, code, starts, constants, see)
    failure_returns(code, text, starts, see)
    booleans(typed, see)
    doc_formats(found, found_comments, see)
    fixed_sets(found, lines, see)
    called(STRING_BUILDERS, "TYP-08", code, starts, see)
    commands(code, text, starts, see)
    concurrency(found, code, starts, see)
    for match in ASSERT_CALL.finditer(code):
        if not COMPILE_TIME.search(match.group(1)):
            see("ERR-08", "used", line_of(starts, match.start()), match.group(1))
            break
    for value in found["values"]:
        if not value["const"] and not value["extern"]:
            see("TYP-02", "present", value["line"], value["name"])
            break
    given = answers()
    seen = {qid for qid, *_ in given}
    if bodies:
        given += [(qid, option, 0, "") for qid, option in ABSENT.items() if qid not in seen]
    elif found["values"] and "TYP-02" not in seen:
        given.append(("TYP-02", "absent", 0, ""))
    return given + marker_answers(found_comments) + banner_answers(found_comments, first_code_line)
