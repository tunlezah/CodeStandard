"""Small, conservative C++ name measurements using regular expressions, and the C++ build files.

C has a reader of its own in lang_c.py; C++ is measured here until it has one too. Its build files are
read as C's are, by cbuild.py.
"""

import re
from collections import Counter

from . import cbuild
from .util import name_case

MEASURED = {"NAM-01", "NAM-03", "NAM-04", "DEP-05"}
FUNCTION = re.compile(
    r"(?m)^[ \t]*(?:(?:static|inline|extern|constexpr|virtual|friend|explicit|inline)\s+)*"
    r"(?:[A-Za-z_]\w*(?:::\w+)?(?:\s*[*&])?\s+)+([A-Za-z_]\w*)\s*\("
)
TYPE = re.compile(r"\b(?:struct|class|enum|union)\s+([A-Za-z_]\w*)")
TYPEDEF = re.compile(r"\btypedef\s+[^;{}]+?\s+([A-Za-z_]\w*)\s*;", re.S)
DEFINE = re.compile(r"(?m)^\s*#\s*define\s+([A-Za-z_]\w*)")
# words that can stand before a call, so "return compute(x)" is not read as a definition of compute
NOT_A_TYPE = re.compile(r"\b(?:return|else|case|goto|throw|new|delete|sizeof|do|co_return|co_yield|co_await)\b")
COMMENT_OR_STRING = re.compile(
    r"/\*.*?\*/|//[^\n]*|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'", re.S
)


def _mask(text):
    """Blank comments and literals while preserving line breaks and offsets."""
    return COMMENT_OR_STRING.sub(lambda match: "".join("\n" if char == "\n" else " " for char in match.group()), text)


def measure_names(text):
    """Return conservative script answers for C++ function, type and macro names."""
    code = _mask(text)
    observations = {"NAM-01": Counter(), "NAM-03": Counter(), "NAM-04": Counter()}
    first = {}

    def record(qid, option, match):
        observations[qid][option] += 1
        first.setdefault((qid, option), (code.count("\n", 0, match.start()) + 1, match.group(1)))

    for match in FUNCTION.finditer(code):
        case = name_case(match.group(1))
        if case != "neutral" and not NOT_A_TYPE.search(code, match.start(), match.start(1)):
            record("NAM-01", case if case in ("snake_case", "camelCase", "PascalCase") else "other", match)
    for regex in (TYPE, TYPEDEF):
        for match in regex.finditer(code):
            case = name_case(match.group(1))
            if case == "PascalCase":
                option = "PascalCase"
            elif case in ("snake_case", "neutral"):
                option = "snake_case"
            else:
                option = "other"
            record("NAM-03", option, match)
    for match in DEFINE.finditer(code):
        case = name_case(match.group(1))
        option = "UPPER_SNAKE" if case == "UPPER_SNAKE" else "other"
        record("NAM-04", option, match)

    answers = []
    for qid, counts in observations.items():
        total = sum(counts.values())
        if not total:
            continue
        for option, count in counts.items():
            if count / total >= 0.1:
                line, anchor = first[(qid, option)]
                answers.append((qid, option, line, anchor))
    return {"answers": answers, "function_lines": [], "symbols": [], "imports": []}


def repo_answers(root, paths):
    """Answer DEP-05 from the build files of the repo's C++ code: [(path, 'DEP-05', option, line, anchor)].

    C and C++ are built with the same tools, so the build files are read as for C; see cbuild.pinning_answers.
    """
    return cbuild.pinning_answers(root, {path.rpartition("/")[0] for path in paths})
