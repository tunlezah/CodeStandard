"""Questions about Go idioms, answered from what lang_go reads. No model is involved.

Each function looks at one habit that Go teams differ on and records what the file does through
see(question id, option, line, anchor). measure() runs them all for one file; repo_answers()
answers the questions that have one answer for a whole module.
"""

import re

from .lang_common import banner_answers, marker_answers, suppression_answers, tally
from .lexing import comments, line_of
from .util import safe_read_text

MEASURED = {
    "GO-01", "GO-02", "GO-03", "GO-04", "GO-05", "GO-06", "GO-07", "GO-08", "GO-09", "GO-10", "GO-11", "GO-12",
    "GO-13", "GO-14", "GO-15", "GO-16", "GO-17", "NAM-07", "TST-06", "DOC-07", "DOC-09", "SEC-06",
}
NAME_WORDS = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
INITIALISMS = {
    "ACL", "API", "ASCII", "CPU", "CSS", "CSRF", "DB", "DNS", "EOF", "GUID", "HTML", "HTTP", "HTTPS", "ID", "IP",
    "JSON", "JWT", "QPS", "RAM", "RPC", "SMTP", "SQL", "SSH", "SSL", "TCP", "TLS", "TTL", "UDP", "UI", "UID",
    "URI", "URL", "UTF", "UUID", "VM", "XML", "XSRF", "XSS",
}
# is, has and the like as the first word of a name: isPaid, HasPrefix, can_retry, but not island
BOOLEAN_PREFIX = re.compile(
    r"(?i:is|has|have|can|should|was|will|did|does|allow|enable|disable|use|need|must)(?![a-z])"
)
LOGGERS = (
    ("log/slog", "slog"),
    ("log", "standard_log"),
    ("go.uber.org/zap", "zap"),
    ("github.com/sirupsen/logrus", "logrus"),
    ("github.com/rs/zerolog", "zerolog"),
    ("k8s.io/klog", "klog"),
    ("github.com/go-kit/log", "other_library"),
    ("github.com/go-logr/logr", "other_library"),
    ("github.com/golang/glog", "other_library"),
    ("github.com/hashicorp/go-hclog", "other_library"),
)
ASSERTERS = (
    ("github.com/stretchr/testify", "testify"),
    ("github.com/google/go-cmp", "go_cmp"),
    ("gotest.tools", "other_library"),
    ("github.com/onsi/gomega", "other_library"),
    ("github.com/matryer/is", "other_library"),
    ("github.com/frankban/quicktest", "other_library"),
)
ERRORF = re.compile(r"\bfmt\.Errorf\(")
WRAPPERS = re.compile(r"\berrors\.(?:Wrap|Wrapf|WithMessage|WithMessagef|WithStack|Join)\(")
BARE_RETURN = re.compile(r"\breturn\b[^\n]*\berr\s*$", re.M)
ERRORS_IS = re.compile(r"\berrors\.(?:Is|As)\(")
DIRECT_COMPARISON = re.compile(r"\berr\w*\s*[!=]=\s*(?!nil\b)[\w.]+|\berr\w*\.\((?!type\))")
PANIC = re.compile(r"(?<![\w.])panic\(")
EMPTY_INTERFACE = re.compile(r"\binterface\s*\{\s*\}")
ANY = re.compile(r"(?<![\w.])any\b(?!\s*(?:\(|:?=|\.))")
GO_STATEMENT = re.compile(r"(?<![\w.])go\s+(?:func\b|[\w.]+\()")
RANGE_LOOP = re.compile(r"\bfor\b[^{\n]*\brange\b")
SUBTEST = re.compile(r"\.Run\(")
TEST_NAME = re.compile(r"Test[A-Z0-9_]\w*\Z")
# golangci-lint, gosec and staticcheck markers; what follows on the line is the reason, if any
SUPPRESSION = re.compile(
    r"(?:\bnolint\b(?::[\w,\-]+)?|#nosec\b(?:[ \t]+G\d+)*|\blint:(?:file-)?ignore[ \t]+[\w,*]+)(?P<rest>[^\n]*)"
)


def imported(found, table):
    """Yield (option, line, path) for each import that begins with a path in table; the first match wins."""
    for entry in found["imports"]:
        for prefix, option in table:
            if entry["path"] == prefix or entry["path"].startswith(prefix + "/"):
                yield option, entry["line"], entry["path"]
                break


def shown(text, match):
    """Return what a match in the blanked code looks like in the file itself, short enough for an anchor."""
    return text[match.start() : match.end()].strip()[:40]


def call_end(code, start):
    """Return the offset just past the bracket that closes the call whose '(' ends at start."""
    depth, index = 1, start
    while index < len(code) and depth:
        depth += {"(": 1, ")": -1}.get(code[index], 0)
        index += 1
    return index


def initialisms(found, names, see):
    """GO-01: inside a name, is an initialism written ID and URL, or Id and Url?"""
    for name, line in names:
        for word in NAME_WORDS.findall(name)[1:] if name[:1].islower() else NAME_WORDS.findall(name):
            if word in INITIALISMS:
                see("GO-01", "all_capitals", line, name)
            elif word.upper() in INITIALISMS and word[:1].isupper() and word[1:].islower():
                see("GO-01", "title_case", line, name)


def receivers(found, see):
    """GO-02: is a method's receiver one or two letters, a longer word, or self or this?"""
    for function in found["functions"]:
        name = function["receiver_name"]
        if name and name != "_":
            style = "self_or_this" if name in ("self", "this", "me") else "longer_word"
            see("GO-02", "one_or_two_letters" if len(name) <= 2 else style, function["line"], name)


def error_passing(code, text, starts, see):
    """GO-03: an error handed to the caller: wrapped with %w, formatted into a new one, or returned as it is?"""
    for match in ERRORF.finditer(code):
        end = call_end(code, match.end())
        if re.search(r"\berr\w*\b", code[match.end() : end]):
            option = "wrapped_with_w" if "%w" in text[match.end() : end] else "formatted_without_w"
            see("GO-03", option, line_of(starts, match.start()), "fmt.Errorf(")
    for match in WRAPPERS.finditer(code):
        see("GO-03", "wrapped_with_w", line_of(starts, match.start()), match.group())
    for match in BARE_RETURN.finditer(code):
        see("GO-03", "returned_as_is", line_of(starts, match.start()), shown(text, match))


def error_comparing(code, text, starts, see):
    """GO-04: is an error tested with errors.Is and errors.As, or compared and type-asserted directly?"""
    for pattern, option in ((ERRORS_IS, "errors_is_or_as"), (DIRECT_COMPARISON, "direct_comparison")):
        for match in pattern.finditer(code):
            see("GO-04", option, line_of(starts, match.start()), shown(text, match))


def presence(qid, pattern, code, text, starts, options, see):
    """Record options[0] at the first match of pattern in the code, or options[1] when there is none."""
    match = pattern.search(code)
    if match:
        see(qid, options[0], line_of(starts, match.start()), shown(text, match))
    else:
        see(qid, options[1], 0, "")


def contexts(found, see):
    """GO-06: is a context.Context the first parameter, a later one, or kept in a struct?"""
    for function in found["functions"]:
        kinds = [kind for _, kind in function["params"]]
        if "context.Context" in kinds:
            option = "first_parameter" if kinds[0] == "context.Context" else "later_parameter"
            see("GO-06", option, function["line"], function["name"])
    for kind in found["types"]:
        for name, field_type, line in kind["fields"]:
            if field_type == "context.Context":
                see("GO-06", "stored_in_struct", line, name)


def results(found, see):
    """GO-07: does a function name its results?"""
    for function in found["functions"]:
        if function["results"]:
            named = any(name and name != "_" for name, _ in function["results"])
            see("GO-07", "named_results" if named else "unnamed_results", function["line"], function["name"])


def empty_interfaces(code, starts, see):
    """GO-09: is the empty interface written any or interface{}?"""
    for pattern, option in ((ANY, "any"), (EMPTY_INTERFACE, "interface_braces")):
        for match in pattern.finditer(code):
            see("GO-09", option, line_of(starts, match.start()), match.group())


def goroutines(code, starts, see):
    """GO-11: a file that starts goroutines: does it wait with an errgroup, a WaitGroup, or not here?"""
    match = GO_STATEMENT.search(code)
    if match:
        option = "errgroup" if "errgroup." in code else "wait_group" if "WaitGroup" in code else "not_waited_in_file"
        see("GO-11", option, line_of(starts, match.start()), match.group().strip())


def booleans(found, see):
    """NAM-07: do names of boolean parameters, results and fields start with is, has, can and the like?"""
    typed = [(name, kind, f["line"]) for f in found["functions"] for name, kind in f["params"] + f["results"]]
    typed += [field for kind in found["types"] for field in kind["fields"]]
    for name, kind, line in typed:
        if kind == "bool" and len(name) > 1:
            see("NAM-07", "prefixed" if BOOLEAN_PREFIX.match(name) else "not_prefixed", line, name)


def tests(found, code, starts, see):
    """GO-13 to GO-15 and TST-06: the package, the assertion library, the names and the shape of tests."""
    external = found["package"].endswith("_test")
    see("GO-13", "external_test_package" if external else "same_package", found["package_line"], found["package"])
    for option, line, path in list(imported(found, ASSERTERS)) or [("testing_only", 0, "")]:
        see("GO-14", option, line, path)
    for function in found["functions"]:
        if not function["receiver"] and TEST_NAME.match(function["name"]):
            option = "TestName_Case" if "_" in function["name"] else "TestName"
            see("GO-15", option, function["line"], function["name"])
    loop = RANGE_LOOP.search(code)
    if loop and SUBTEST.search(code):
        see("TST-06", "used", line_of(starts, loop.start()), "range")
    elif any(TEST_NAME.match(f["name"]) for f in found["functions"]):
        see("TST-06", "not_used", 0, "")


def measure(found, code, text, starts, path, names):
    """Answer the Go pack for one file. Returns [(question id, option, line, anchor)].

    found is lang_go.scan's result, code the text with comments and literals blanked, starts the
    line offsets, and names every declared name with its line.
    """
    see, answers = tally()
    found_comments = comments(text, "go")
    first_code_line = next((n for n, row in enumerate(code.splitlines(), 1) if row.strip()), 1)
    initialisms(found, names, see)
    receivers(found, see)
    contexts(found, see)
    results(found, see)
    empty_interfaces(code, starts, see)
    booleans(found, see)
    if path.endswith("_test.go"):
        tests(found, code, starts, see)
    else:
        error_passing(code, text, starts, see)
        error_comparing(code, text, starts, see)
        presence("GO-05", PANIC, code, text, starts, ("panics", "no_panic"), see)
        init = next((f for f in found["functions"] if f["name"] == "init" and not f["receiver"]), None)
        see("GO-08", "init_function" if init else "no_init", init["line"] if init else 0, "init" if init else "")
        for option, line, logger in imported(found, LOGGERS):
            see("GO-10", option, line, logger)
        goroutines(code, starts, see)
        risky = list(imported(found, (("unsafe", "unsafe"), ("C", "cgo"))))
        for option, line, package in risky or [("neither", 0, "")]:
            see("GO-12", option, line, package)
    return (
        answers()
        + marker_answers(found_comments)
        + banner_answers(found_comments, first_code_line)
        + suppression_answers(found_comments, SUPPRESSION)
    )


def repo_answers(root, modules):
    """Answer the questions that have one answer for a module: GO-16 vendoring and GO-17 replace directives.

    modules is {directory: module path}. Returns [(path, question id, option, line, anchor)], the
    path being the module's go.mod.
    """
    out = []
    for directory in sorted(modules):
        manifest = f"{directory}/go.mod".lstrip("/")
        vendored = safe_read_text(root, f"{directory}/vendor/modules.txt".lstrip("/")) is not None
        out.append((manifest, "GO-16", "vendored" if vendored else "not_vendored", 0, ""))
        lines = (safe_read_text(root, manifest) or "").splitlines()
        replace = next((n for n, row in enumerate(lines, 1) if re.match(r"\s*replace\b", row)), 0)
        option, anchor = ("replace_used", "replace") if replace else ("no_replace", "")
        out.append((manifest, "GO-17", option, replace, anchor))
    return out
