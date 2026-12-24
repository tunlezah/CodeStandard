"""Lexers for C, C++, Go and Rust: find every comment and literal exactly.

Everything else that reads these languages works on the result: code with comments and literals
blanked out, column for column, so that a brace in a string or a name in a comment is never
mistaken for code. Standard library only: one regular expression per language family, plus a
depth count for Rust's nested block comments.
"""

import re
from bisect import bisect_right

from .util import NEWLINE, split_lines

# characters that end a line (util.NEWLINE); blanking keeps them, so line numbers stay true
LINE_ENDS = "\n\r"

# C and C++. A line comment runs on over a backslash-newline. A raw string R"tag( ... )tag" ends
# only at its own tag, which may hold a quote: R"""( ... )""". A number is matched so that the digit
# separator in 1'000'000 does not open a character literal.
C_PATTERN = r"""
      (?P<doc>/\*[*!](?![*/]).*?(?:\*/|\Z) | //[/!](?!/)(?:\\\r?\n|[^\n])*)
    | (?P<comment>/\*.*?(?:\*/|\Z) | //(?:\\\r?\n|[^\n])*)
    | (?P<string>(?:u8|[uUL])?R"(?P<tag>[^()\\\s]{0,16})\(.*?\)(?P=tag)"STRING_SUFFIX
               | (?:u8|[uUL])?"(?:\\.|[^"\\\n])*"STRING_SUFFIX)
    | (?P<char>(?:u8|[uUL])?'(?:\\.|[^'\\\n])+'CHAR_SUFFIX)
    | (?P<keep>\b[0-9](?:'?[0-9a-zA-Z_.])*)
    """
C_TOKEN = re.compile(C_PATTERN.replace("STRING_SUFFIX", "").replace("CHAR_SUFFIX", ""), re.S | re.X)
# C++ lets a literal end in the name of a literal operator, "x"_a or 'c'_ch, or in a standard one, "text"s or
# "text"sv, as clang reads them; any other word just after the quote is a token of its own: "%"PRIu64
CPP_TOKEN = re.compile(
    C_PATTERN.replace("STRING_SUFFIX", r"(?:_\w*|sv?(?!\w))?").replace("CHAR_SUFFIX", r"(?:_\w*)?"), re.S | re.X
)

# Go. A raw string between back quotes may span lines and has no escapes.
GO_TOKEN = re.compile(
    r"""
      (?P<comment>/\*.*?(?:\*/|\Z) | //[^\n]*)
    | (?P<string>`[^`]*(?:`|\Z) | "(?:\\.|[^"\\\n])*")
    | (?P<char>'(?:\\.|[^'\\\n])+')
    """,
    re.S | re.X,
)

# Rust. Block comments nest, so only their opening is matched here and nested_end() finds the
# close. A raw string r#"..."# ends at a quote followed by the same number of hashes. 'a is a
# lifetime or a loop label, not an unfinished character literal, and is kept as code.
RUST_TOKEN = re.compile(
    r"""
      (?P<docblock>/\*[*!](?![*/]))
    | (?P<block>/\*)
    | (?P<doc>//[/!](?!/)[^\n]*)
    | (?P<comment>//[^\n]*)
    | (?P<string>(?<![A-Za-z0-9_])(?:br|cr|r)(?P<hashes>\#*)".*?"(?P=hashes)
               | (?<![A-Za-z0-9_])[bc]?"(?:\\.|[^"\\])*")
    | (?P<char>(?<![A-Za-z0-9_])b?'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F_]{1,8}\}|[^\n])|[^'\\\n])')
    | (?P<keep>'(?:r\#)?[A-Za-z_][A-Za-z0-9_]*)
    """,
    re.S | re.X,
)
NESTING = re.compile(r"/\*|\*/")

TOKENS = {"c": C_TOKEN, "cpp": CPP_TOKEN, "go": GO_TOKEN, "rust": RUST_TOKEN}
KINDS = {"doc": "doc", "docblock": "doc", "comment": "comment", "block": "comment", "string": "string", "char": "char"}


def nested_end(text, start):
    """Return the offset just past the Rust block comment that opens at start, counting nested ones."""
    depth = 0
    for match in NESTING.finditer(text, start):
        depth += 1 if match.group() == "/*" else -1
        if depth == 0:
            return match.end()
    return len(text)


def tokens(text, lang):
    """Return [(kind, start, end)] for every comment and literal, in order.

    kind is 'comment', 'doc' (a documentation comment), 'string' or 'char'. Offsets index text.
    """
    pattern, out, pos = TOKENS[lang], [], 0
    while True:
        match = pattern.search(text, pos)
        if match is None:
            return out
        end = nested_end(text, match.start()) if match.lastgroup in ("block", "docblock") else match.end()
        if match.lastgroup in KINDS:
            out.append((KINDS[match.lastgroup], match.start(), end))
        pos = max(end, match.start() + 1)


def blank(text):
    """Return text with every character replaced by a space, except the ones that end a line."""
    return "".join(char if char in LINE_ENDS else " " for char in text)


def mask(text, lang):
    """Return text with comments and literals blanked. Same length, same lines, same columns."""
    out, pos = [], 0
    for _, start, end in tokens(text, lang):
        out.append(text[pos:start])
        out.append(blank(text[start:end]))
        pos = end
    out.append(text[pos:])
    return "".join(out)


def code_tokens(text, lang, pattern):
    """Return [(token, start, end)] for the code alone, in order.

    pattern splits code into tokens. Comments are left out, and each string or character literal
    comes back as the single token '"', with its span, so a reader of structure sees that a value
    stands there without reading what it says. A C++ literal's suffix follows it as a word of its own,
    '"' and '_km', so a literal operator is named as clang names it, operator""_km.
    """
    out, pos = [], 0
    for kind, start, end in tokens(text, lang) + [("end", len(text), len(text))]:
        out += [(match.group(), match.start(), match.end()) for match in pattern.finditer(text, pos, start)]
        if kind in ("string", "char"):
            literal = text[start:end]
            cut = start + max(literal.rfind('"'), literal.rfind("'")) + 1 if lang == "cpp" else end
            out.append(('"', start, cut))
            if cut < end:
                out.append((text[cut:end], cut, end))
        pos = end
    return out


def skip_group(toks, index):
    """Return the index just past the bracket group that opens at toks[index], whatever is nested in it.

    The C++ reader marks the angle brackets of a template's arguments as '‹' and '›'; they pair too.
    """
    depth = 0
    while index < len(toks):
        token = toks[index][0]
        if token in ("(", "[", "{", "‹"):
            depth += 1
        elif token in (")", "]", "}", "›"):
            depth -= 1
            if depth <= 0:
                return index + 1
        index += 1
    return index


def code_lines(text, lang):
    """Return the file's lines with comments and literals blanked, one for each of split_lines(text)."""
    return split_lines(mask(text, lang))


def line_starts(text):
    """Return the offset at which each line of split_lines(text) begins."""
    return [0] + [match.end() for match in NEWLINE.finditer(text) if match.end() < len(text)]


def line_of(starts, offset):
    """Return the 1-based line number that holds offset, given line_starts(text)."""
    return bisect_right(starts, offset)


def comments(text, lang):
    """Return [(kind, first line, last line, text)] for every comment, kind being 'comment' or 'doc'."""
    starts = line_starts(text)
    return [
        (kind, line_of(starts, start), line_of(starts, max(start, end - 1)), text[start:end])
        for kind, start, end in tokens(text, lang)
        if kind in ("comment", "doc")
    ]
