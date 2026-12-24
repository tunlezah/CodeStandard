"""C and C++ support: reads a file's declarations from its tokens, with the standard library alone.

No preprocessor is run. scan() reads the file as its author wrote it: the directives are set
aside, one branch of an #if is kept where the branches cannot stand together (a function header
written twice), and the declarations are then walked at the top level, where each one ends at a
semicolon or at the brace that closes its body.
"""

import posixpath
import re
from bisect import bisect_left, bisect_right

from .lexing import code_tokens, comments, line_of, line_starts, mask, skip_group, tokens
from .util import split_lines

CODE = re.compile(r"[^\W\d]\w*|\d(?:'?[\w.])*|::|->|\.\.\.|[-+*/%&|^!=<>]=|[^\s\w]")
WORD = re.compile(r"[^\W\d]\w*\Z")
# the angle brackets of a template's arguments are marked as these two tokens, so that they pair as brackets do
ANGLE_OPEN, ANGLE_CLOSE = "‹", "›"
OPENERS = {"(": ")", "[": "]", "{": "}", ANGLE_OPEN: ANGLE_CLOSE}
CLOSERS = set(OPENERS.values())
TYPE_WORDS = {
    "void", "char", "short", "int", "long", "float", "double", "signed", "unsigned", "bool", "_Bool", "_Complex",
    "__int128", "auto", "wchar_t", "char8_t", "char16_t", "char32_t",
}
QUALIFIERS = {
    "const", "volatile", "restrict", "__restrict", "__restrict__", "__const", "__volatile__", "_Atomic",
    "register", "mutable",
}
STORAGE = {
    "static", "extern", "typedef", "inline", "__inline", "__inline__", "__forceinline", "thread_local",
    "_Thread_local", "__thread", "constexpr", "consteval", "constinit", "virtual", "explicit", "friend",
}
INLINE_WORDS = ("inline", "__inline", "__inline__", "__forceinline")
TAGS = {"struct", "union", "enum", "class"}
# words that are names in C and keywords in C++: a C file may call a parameter 'new' or 'class'
CPP_ONLY = {
    "class", "namespace", "template", "typename", "public", "private", "protected", "operator", "new", "delete",
    "this", "throw", "try", "catch", "using", "noexcept", "nullptr", "true", "false",
    "decltype", "concept", "requires", "co_await", "co_return", "co_yield", "mutable", "virtual", "explicit",
    "friend", "consteval", "constinit", "wchar_t", "char8_t", "char16_t", "char32_t",
}
KEYWORDS = {
    "cpp": TYPE_WORDS | QUALIFIERS | STORAGE | TAGS | CPP_ONLY | {
        "if", "else", "for", "while", "do", "switch", "case", "default", "break", "continue", "return", "goto",
        "sizeof", "_Alignof", "alignof", "_Generic", "_Static_assert", "static_assert", "typeof", "__typeof__",
        "__typeof",
    }
}
KEYWORDS["c"] = KEYWORDS["cpp"] - CPP_ONLY
# words that stand before a bracket group which is not part of the declaration: __attribute__((packed))
ATTRIBUTE_WORDS = {
    "__attribute__", "__attribute", "__declspec", "__asm__", "__asm", "asm", "_Alignas", "alignas", "__pragma",
    "noexcept", "throw",
}
# attributes that may begin a declaration in a body
ALIGNMENT_WORDS = {"__attribute__", "__attribute", "__declspec", "_Alignas", "alignas"}
# words that give a type when they are called: typeof(x), _Atomic(int)
TYPE_CALLS = {"typeof", "__typeof__", "__typeof", "typeof_unqual", "decltype", "_Atomic", "_BitInt"}
# words that say how a function is called or warn the compiler, and name nothing
DROPPED_WORDS = {
    "__extension__", "_Noreturn", "__cdecl", "__stdcall", "__fastcall", "__vectorcall", "__thiscall", "__unused",
    "_Nonnull", "_Nullable", "_Null_unspecified", "absl_nonnull", "absl_nullable", "absl_nullability_unknown",
}
# 'namespace a::b {', 'namespace fs = ...' and 'using namespace a::b'
NAMESPACE_WORDS = re.compile(
    r"\bnamespace\s+((?:[A-Za-z_]\w*\s*::\s*)*[A-Za-z_]\w*)\s*[{=]|\busing\s+namespace\s+:?:?\s*([\w:\s]+?)\s*;"
)
NAMESPACES = "namespace"  # the key under which shared_view() lists the namespaces a C++ file names
CLASSES = "class"  # and the classes
# 'class Store {', 'struct Shelf;' and 'class EXPORT Store final : Base'; not 'enum class', and not the absl
# of 'friend class absl::Mutex;'
CLASS_WORDS = re.compile(
    r"(?<!\S)(?<!enum\s)(?:class|struct|union)\s+(?:[A-Z][A-Z0-9_]+\s+)?([A-Za-z_]\w*)\s*(?:final\s*)?(?::(?!:)|[{;])"
)
DIRECTIVE = re.compile(r"^[ \t]*#[ \t]*([A-Za-z_]\w*)?", re.M)
# a condition that tests one macro: FOO, !FOO, defined(FOO), !defined FOO
ONE_TEST = re.compile(r"(!?)\s*(?:defined\b\s*)?\(?\s*(\w+)\s*\)?\Z")
INCLUDE = re.compile(r"#\s*(?:include|include_next|import)\s*(?:<([^>\n]+)>|\"([^\"\n]+)\")")
DEFINE = re.compile(r"[ \t]*#[ \t]*define[ \t]+([^\W\d]\w*)(\()?")
# what the body of a macro may hold and still be a plain value: numbers, other constants, casts, arithmetic
CONSTANT_WORDS = TYPE_WORDS | {"sizeof", "const", "struct", "u", "U", "L", "UL", "ULL", "LL"}
NEUTRAL = (0, 0, 0, 0)
ACCESS = ("public", "private", "protected")
# tokens that cannot stand among a template's arguments outside brackets: a < before them compares
TEMPLATE_STOPS = {";", "{", "}", ")", "]", ">=", "<=", "+=", "-=", "*=", "/=", "%=", "&=", "|=", "^=", "->"}
# what may follow the > that closes a template's arguments, besides a name
AFTER_TEMPLATE = {"::", "(", ")", "{", "}", ",", ";", ">", "&", "*", "...", "[", "]", "=", ":"}
# words that begin a C++ declaration no macro on the line above can be part of
LEADING_WORDS = {"using", "namespace", "template", "static_assert", "typedef"}
# what may stand after a function's parameter list in C++ and still belong to its header
TRAILING_WORDS = {"const", "volatile", "override", "final", "noexcept", "&", "->", "try"}


def is_word(token):
    """True for a name or a keyword: a token made of letters, digits and underscores that is not a number."""
    return WORD.match(token) is not None


def is_name(token, words):
    """True for an identifier that is not one of words, the keywords of the file's language."""
    return WORD.match(token) is not None and token not in words


def is_macro_name(token):
    """True for a name written the way macros are: capitals, digits and underscores."""
    return WORD.match(token) is not None and token.upper() == token and token.lower() != token


def opens_template(toks, index):
    """True when the < at toks[index] may open a template's arguments: it follows 'template', or a name
    that is not 'operator'."""
    before = toks[index - 1][0] if index else ""
    return before == "template" or (is_word(before) and before != "operator" and not before[0].isdigit())


def template_angles(toks, forward):
    """Return {index of '<': index of '>'} for the angle brackets around the arguments of C++ templates.

    forward pairs the other brackets. A '<' that may open arguments is closed by a '>' found
    before anything that cannot stand among them (TEMPLATE_STOPS, '||', '&&' between two
    conditions, or a '<' that cannot open), with groups in round and square brackets read over
    whole. What follows the '>' must be able to follow a type or a template's name. Anything else,
    as in 'i < n;', is a comparison. A template's own parameter list, 'template <...>', and the
    arguments of a specialisation, 'struct hash<...>', may hold assignments and conditions, and the
    arguments of a template of the standard library, 'std::enable_if_t<...>', conditions. A '&&'
    after a template's arguments or a qualified name, as in 'is_same<T, U>::value && ...', joins two
    conditions inside them, and so does one after a value made in them, 'is_enum<T>{} && ...'.
    """
    pairs, index, count = {}, 0, len(toks)
    while index < count:
        if toks[index][0] != "<" or not opens_template(toks, index):
            index += 1
            continue
        stack, found, position, close = [index], {}, index + 1, None
        specialises = index > 1 and toks[index - 2][0] in ("struct", "class", "union")
        parameters = toks[index - 1][0] == "template" or specialises
        # 'x < std::max(a, b)' compares, but no '<' after 'std::name' can
        conditions = parameters or (index > 2 and toks[index - 2][0] == "::" and toks[index - 3][0] == "std")
        while position < count:
            token = toks[position][0]
            if token in ("(", "["):
                position = forward.get(position, position) + 1
                continue
            made = token == "{" and toks[position + 1 : position + 2] and toks[position + 1][0] == "}"
            if made and (toks[position - 1][0] == ">" or is_word(toks[position - 1][0])):
                position += 2  # 'std::is_enum<T>{}', a value made among the arguments
                continue
            if token == "<":
                if not opens_template(toks, position):
                    break
                stack.append(position)
            elif token == ">":
                found[stack.pop()] = position
                if not stack:
                    close = position
                    break
            elif token == "|" and not conditions and position + 1 < count and toks[position + 1][0] == "|":
                if not (toks[position - 1][0] == ">" or toks[position - 2][0] == "::"):
                    break  # || between two conditions; 'flags::a | flags::b' is one value
                position += 1
            elif token in TEMPLATE_STOPS or (token == "=" and not parameters):
                break
            elif token == "&" and position + 2 < count and toks[position + 1][0] == "&" and not conditions:
                joins = toks[position - 1][0] in (">", "}") or toks[position - 2][0] == "::"
                if toks[position + 2][0] not in (",", ">", "...", ")") and not joins:
                    break  # && between two conditions
            position += 1
        following = toks[close + 1][0] if close is not None and close + 1 < count else ""
        if close is not None and (parameters or not following or following in AFTER_TEMPLATE or is_word(following)):
            pairs.update(found)
            index = close + 1
        else:
            index += 1
    return pairs


def mark_angles(toks):
    """Return the tokens of a C++ file with the angle brackets of template arguments as '‹' and '›'."""
    forward, _ = pair_brackets(toks)
    marked = list(toks)
    for opened, closed in template_angles(toks, forward).items():
        marked[opened] = (ANGLE_OPEN, *toks[opened][1:])
        marked[closed] = (ANGLE_CLOSE, *toks[closed][1:])
    return marked


def spell(words):
    """Return the words of a type or a name as one text. C++ names and template arguments are written
    close, 'std::map<int, Order *>', and the marks of template brackets become < and > again."""
    text = " ".join(words)
    if ANGLE_OPEN in text or "::" in text:
        text = re.sub(r"\s*::\s*", "::", text)
        text = re.sub(rf"\s*{ANGLE_OPEN}\s*", ANGLE_OPEN, text)
        text = re.sub(rf"\s+{ANGLE_CLOSE}", ANGLE_CLOSE, text).replace(" , ", ", ")
    return text.replace(ANGLE_OPEN, "<").replace(ANGLE_CLOSE, ">")


def pair_brackets(toks):
    """Return ({open index: close index}, True when every bracket has a partner of its own kind)."""
    forward, stack, sound = {}, [], True
    for index, tok in enumerate(toks):
        if tok[0] in OPENERS:
            stack.append(index)
        elif tok[0] in CLOSERS:
            if not stack:
                sound = False
                continue
            sound = sound and OPENERS[toks[stack[-1]][0]] == tok[0]
            forward[stack.pop()] = index
    for opened in stack:  # a group the file never closes runs to its end
        forward[opened] = len(toks) - 1
    return forward, sound and not stack


def directives(text, code, lang):
    """Return [(word, start, end)] for every preprocessor directive, in order.

    A directive runs on over a backslash at the end of a line, and over a block comment that
    begins on one of its lines. word is 'include', 'define', 'if' and so on, '' for a lone #.
    """
    inside = [(start, end) for kind, start, end in tokens(text, lang) if kind in ("comment", "doc")]
    begins = [start for start, _ in inside]
    out, pos = [], 0
    for match in DIRECTIVE.finditer(code):
        if match.start() < pos:
            continue
        end = match.end()
        while True:
            newline = code.find("\n", end)
            if newline < 0:
                end = len(code)
                break
            last = newline - 2 if code[newline - 1 : newline] == "\r" else newline - 1
            place = bisect_right(begins, newline) - 1
            in_comment = place >= 0 and inside[place][1] > newline
            if in_comment or (last >= match.start() and code[last] == "\\"):
                end = newline + 1
            else:
                end = newline
                break
        out.append((match.group(1) or "", match.start(), end))
        pos = end
    return out


def conditional_groups(found, code):
    """Arrange the conditional directives as a tree of #if groups.

    Returns the groups at the top level. A group is {branches}; a branch is {word, condition,
    body, stop, groups, error}: the directive that opens it, the offsets its text lies between,
    the groups nested in it, and whether an #error stands in it.
    """
    top, stack = [], []
    for word, start, end in found:
        if word in ("if", "ifdef", "ifndef"):
            group = {"branches": []}
            (stack[-1]["branches"][-1]["groups"] if stack else top).append(group)
            stack.append(group)
        elif word in ("elif", "else", "elifdef", "elifndef", "endif") and stack:
            stack[-1]["branches"][-1]["stop"] = start
            if word == "endif":
                stack.pop()
                continue
        else:
            if word == "error" and stack:
                stack[-1]["branches"][-1]["error"] = True
            continue
        condition = " ".join(code[start:end].replace("\\", " ").split()).partition(word)[2].strip()
        branch = {"word": word, "condition": condition, "body": end, "stop": len(code), "groups": [], "error": False}
        stack[-1]["branches"].append(branch)
    return top


def one_test(branch):
    """Return (macro, True when the branch stands if the macro is set) for a branch that tests one macro."""
    word, condition = branch["word"], branch["condition"]
    if word in ("ifdef", "ifndef", "elifdef", "elifndef"):
        return (condition, "ndef" not in word) if WORD.match(condition) or condition.isdigit() else None
    match = ONE_TEST.fullmatch(condition) if word in ("if", "elif") else None
    return (match.group(2), not match.group(1)) if match else None


def truth(branch, known):
    """Return True, False or None for whether a branch's condition holds, given what is known of the macros."""
    test = one_test(branch)
    if test is None or not (test[0].isdigit() or test[0] in known):
        return None
    value = int(test[0]) != 0 if test[0].isdigit() else known[test[0]]
    return value == test[1]


def effect(toks, begins, lo, hi, dead):
    """Return what the tokens between two offsets do to the nesting, the dead spans among them left out.

    The answer is (net braces, lowest point, net parentheses, lowest point). NEUTRAL means the
    text opens and closes nothing that it does not close and open itself.
    """
    braces = parens = low_braces = low_parens = 0
    skip, at = sorted(dead), 0
    for index in range(bisect_left(begins, lo), bisect_left(begins, hi)):
        token, start = toks[index][0], toks[index][1]
        while at < len(skip) and skip[at][1] <= start:
            at += 1
        if at < len(skip) and skip[at][0] <= start:
            continue
        if token == "{":
            braces += 1
        elif token == "}":
            braces -= 1
            low_braces = min(low_braces, braces)
        elif token == "(":
            parens += 1
        elif token == ")":
            parens -= 1
            low_parens = min(low_parens, parens)
    return braces, low_braces, parens, low_parens


def plainly_dead(groups, fixed):
    """Return the (start, stop) spans of the branches that cannot hold whatever the build: #if 0, a test
    of a macro that fixed settles, a branch after one that always holds, and a branch that ends in #error."""
    spans = []
    for group in groups:
        closed = False
        for branch in group["branches"]:
            refused = closed or branch["error"]
            value = False if refused else None if branch["word"] == "else" else truth(branch, fixed)
            closed = closed or value is True
            if value is False:
                spans.append((branch["body"], branch["stop"]))
            else:
                spans += plainly_dead(branch["groups"], fixed)
    return spans


def header_twice(live, toks, begins):
    """True when each branch writes the header of one function and its body follows the #endif."""
    after = bisect_left(begins, live[-1]["stop"]) if len(live) > 1 else len(toks)
    if after >= len(toks) or toks[after][0] != "{":
        return False
    last = [bisect_left(begins, branch["stop"]) - 1 for branch in live]
    return all(at >= 0 and begins[at] >= branch["body"] and toks[at][0] == ")" for at, branch in zip(last, live))


def resolve(group, toks, begins, fixed, assume):
    """Decide which branches of one #if group to read. Returns the (start, stop) spans to leave out.

    A branch that is plainly false (#if 0, or __cplusplus in a C file) is left out, and so is one
    that stops the build with #error. Of the rest,
    all are read when each stands on its own: two definitions for two platforms are both code the
    team wrote. When a branch opens a brace or a parenthesis that another part of the file
    closes, or each branch is a function's header with the one body below the group, the
    branches are alternatives that cannot be read together; the first one that fits what was
    chosen before is read, and assume remembers the choice for the groups that follow.
    """
    live, dead, closed = [], [], False
    for branch in group["branches"]:
        refused = closed or branch["error"]
        value = False if refused else None if branch["word"] == "else" else truth(branch, fixed)
        closed = closed or value is True
        (dead if value is False else live).append(branch)
    spans, trials = [(branch["body"], branch["stop"]) for branch in dead], []
    for branch in live:
        trial = dict(assume)
        inner = [span for nested in branch["groups"] for span in resolve(nested, toks, begins, fixed, trial)]
        trials.append((inner, trial, effect(toks, begins, branch["body"], branch["stop"], inner)))
    kept = list(range(len(live)))
    if any(result != NEUTRAL for _, _, result in trials) or header_twice(live, toks, begins):
        kept = []
        for index, branch in enumerate(live):
            value = True if branch["word"] == "else" else truth(branch, assume)
            if value is not False:
                kept = [index]
                if value is None and one_test(branch):
                    assume[one_test(branch)[0]] = one_test(branch)[1]
                break
        spans += [(branch["body"], branch["stop"]) for index, branch in enumerate(live) if index not in kept]
    for index in kept:
        spans += trials[index][0]
        assume.update(trials[index][1])
    return spans


def code_in_use(text, code, lang):
    """Return (tokens, directives, spans left out) for a file: the code tokens that are read, every
    directive, and the (start, stop) offsets of the #if branches that resolve() leaves out.

    The tokens of the directives themselves and of those branches are dropped.
    """
    found = directives(text, code, lang)
    starts_of = [start for _, start, _ in found]
    toks = []
    for tok in code_tokens(text, lang, CODE):
        place = bisect_right(starts_of, tok[1]) - 1
        if place < 0 or found[place][2] <= tok[1]:
            toks.append(tok)
    begins = [tok[1] for tok in toks]
    fixed = {"__cplusplus": lang == "cpp"}
    assume, dead = dict(fixed), []
    for group in conditional_groups(found, code):
        dead += resolve(group, toks, begins, fixed, assume)
    dead.sort()
    ends = [stop for _, stop in dead]
    kept = []
    for tok in toks:
        place = bisect_right(ends, tok[1])
        if place >= len(dead) or dead[place][0] > tok[1]:
            kept.append(tok)
    return kept, found, dead


def closing(part):
    """Return {position of an opening bracket: position of its partner} within one token list."""
    pairs, stack = {}, []
    for position, tok in enumerate(part):
        if tok[0] in OPENERS:
            stack.append(position)
        elif tok[0] in CLOSERS and stack:
            pairs[stack.pop()] = position
    for opened in stack:
        pairs[opened] = len(part) - 1
    return pairs


def top_level(part, pairs):
    """Return the positions of the tokens of part that stand outside every bracket group.

    An opening bracket counts; what it encloses, and its partner, do not.
    """
    positions, position = [], 0
    while position < len(part):
        positions.append(position)
        position = pairs[position] + 1 if position in pairs else position + 1
    return positions


def decorates(part, after):
    """True when the token at position after carries a declaration on: a word or a pointer star. Words
    that only end a method's header, as in 'TYPE() const noexcept', carry nothing on."""
    if after >= len(part):
        return False
    token = part[after][0]
    rest = [tok[0] for tok in part[after:]]
    trailing = rest[: next((place for place, word in enumerate(rest) if word in ("(", "->", "=")), len(rest))]
    if trailing and all(word in TRAILING_WORDS for word in trailing):
        return False
    return token == "*" or (is_word(token) and token not in ATTRIBUTE_WORDS | DROPPED_WORDS)


def names_declarator(out):
    """True when the tokens out end in a declarator's name with its type before it, as 'Mutex *mu',
    'std::string name_', 'char *const label', 'Args... args' and 'bool ready : 1' do: a macro written
    after them can only annotate it. 'const size_t' and 'struct stat' end in a type."""
    if len(out) > 3 and out[-2][0] == ":":
        out = out[:-2]  # the width of a bit-field
    if len(out) < 2 or not is_name(out[-1][0], KEYWORDS["c"]) or is_macro_name(out[-1][0]):
        return False
    back = len(out) - 2
    while back >= 0 and out[back][0] in QUALIFIERS:
        back -= 1
    if back < 0:
        return False
    carrier = out[back][0]
    if carrier in ("*", "&", "...", ANGLE_CLOSE) or carrier in TYPE_WORDS:
        return True
    return is_name(carrier, KEYWORDS["cpp"]) and (not is_macro_name(carrier) or len(carrier) == 1)  # 'T value'


def annotates(part, position, out):
    """Return the position after a macro at part[position] that annotates the declarator before it, as
    ABSL_GUARDED_BY(mu_) does in 'int count_ ABSL_GUARDED_BY(mu_);' and UNUSED in 'Order *order UNUSED',
    else None. Nothing that carries the declaration on may follow it but another such macro."""
    if not names_declarator(out):
        return None
    after = position
    while after < len(part) and is_macro_name(part[after][0]) and len(part[after][0]) >= 4:
        after += 1
        if after < len(part) and part[after][0] == "(":
            after = skip_group(part, after)
    ends = after >= len(part) or part[after][0] in ("=", "{", ",", ";", ":")
    return after if after > position and ends else None


def after_parameters(out):
    """True when the tokens out end with a parameter list, and the words that may follow one: a macro
    called there, as in 'void f() LOCKS(a) EXCLUDED(b)', instructs the compiler about the function."""
    back = len(out) - 1
    while back >= 0 and out[back][0] in TRAILING_WORDS - {"->"}:
        back -= 1
    return back >= 0 and out[back][0] == ")"


def type_macro(part, position):
    """True when the name at part[position] is a macro that is handed one word and gives a type, as
    ElfW does in 'const ElfW(Sym) *symbol': a pointer or a name that is not a macro follows it."""
    if not is_name(part[position][0], KEYWORDS["cpp"]) or position + 3 >= len(part):
        return False
    if part[position + 1][0] != "(" or part[position + 3][0] != ")" or not is_word(part[position + 2][0]):
        return False
    after = part[position + 4][0] if position + 4 < len(part) else ""
    if after in ("*", "&"):
        return True
    return is_name(after, KEYWORDS["cpp"]) and not is_macro_name(after) and after not in TRAILING_WORDS


def strip_attributes(part):
    """Return a token list without what only instructs the compiler: __attribute__((...)),
    __declspec(...), alignas(...), [[...]], calling conventions and a macro that annotates a declarator
    (see annotates()).

    A macro called in the middle of a declaration, as BROTLI_MODEL("small") is in
    'static const BROTLI_MODEL("small") Dictionary kDictionary', keeps its name and loses its
    arguments, and so does typeof(x): what follows is then read as the rest of the declaration.
    """
    out, position = [], 0
    while position < len(part):
        token = part[position][0]
        following = part[position + 1][0] if position + 1 < len(part) else ""
        annotated = annotates(part, position, out)
        if annotated is not None:
            position = annotated
        elif token in ATTRIBUTE_WORDS:
            position = skip_group(part, position + 1) if following == "(" else position + 1
        elif token == "[" and following == "[":
            position = skip_group(part, position)
        elif token in DROPPED_WORDS:
            position += 1
        elif following == "(" and (token in TYPE_CALLS or is_macro_name(token) or type_macro(part, position)):
            after = skip_group(part, position + 1)
            out.append(part[position])
            carries = decorates(part, after) and not after_parameters(out[:-1])
            position = after if token in TYPE_CALLS or carries else position + 1
        else:
            out.append(part[position])
            position += 1
    return out


def strip_declaration(part):
    """Return a declaration's tokens with strip_attributes() applied outside the body of the struct, union
    or enum it defines: the body keeps its tokens for read_fields() and read_enumerators()."""
    pairs = closing(part)
    for position in top_level(part, pairs):
        if part[position][0] == "=":
            break
        if part[position][0] == "{":
            close = pairs[position]
            return strip_attributes(part[:position]) + part[position : close + 1] + strip_attributes(part[close + 1 :])
    return strip_attributes(part)


def split_commas(part):
    """Split a token list at the commas that stand outside every bracket group."""
    pairs, pieces, current, position = closing(part), [], [], 0
    while position < len(part):
        if part[position][0] == ",":
            pieces.append(current)
            current = []
            position += 1
        else:
            stop = pairs.get(position, position) + 1
            current += part[position:stop]
            position = stop
    return pieces + [current] if current else pieces


def type_text(part):
    """Return the source text of a type from its tokens, close enough to read and to compare."""
    return spell(token for token, _, _ in part)


def declarator_name(part, typed, words, wrapped=True, valued=False):
    """Return the token that names what one declarator declares, or None when it names nothing.

    part is 'char *names[4]', '(*handler)(int)', 'count : 3' or, for a later declarator of the
    same declaration, '*next'. typed says that part begins with the type: a name then needs a
    type before it, so that 'size_t' alone, or 'struct stat', is a type and not a name. With
    wrapped, a name handed to a macro, as in 'PyObject *Py_UNUSED(self)', is the name. With
    valued, the brackets after a name hold the values it is made with, as in 'Hook hook(&on_load)'.
    """
    pairs = closing(part)
    top = top_level(part, pairs)
    for place, position in enumerate(top):  # an array size, a bit width or an initialiser ends the declarator
        if part[position][0] in ("[", ":", "=", "{"):
            top = top[:place]
            break
    groups = [position for position in top if part[position][0] == "("]
    if groups:
        first = groups[0]
        inner = strip_attributes(part[first + 1 : pairs[first]])
        outer = top_level(inner, closing(inner))
        # '(*name)', '(&name)', '(CALLBACK *name)(int)' and, to a member, '(Store::*name)': the name follows the star
        stars = [position for position in outer if inner[position][0] in ("*", "^", "&")]
        pointer = bool(stars) and (stars[0] == 0 or inner[stars[0] - 1][0] == "::" or len(groups) > 1)
        if typed and first == 1 and len(groups) > 1 and not pointer and is_macro_name(part[0][0]):
            return None  # 'BENCHMARK(name)->Arg(1)' has no type before it to declare name with
        if valued and first and is_name(part[first - 1][0], words):
            return part[first - 1]
        if pointer or len(groups) > 1:
            after = [position for position in outer if not pointer or position > stars[-1]]
            names = [inner[position] for position in after if is_name(inner[position][0], words)]
            return names[-1] if names else None
        before = part[first - 1] if first else None
        if not before or not is_name(before[0], words) or (typed and first < 2):
            return None
        if not typed and first == 1 and len(inner) == 1 and is_macro_name(before[0]) and is_macro_name(inner[0][0]):
            return None  # 'struct Shard {...} ALIGN(CACHELINE_SIZE);' aligns the type and names nothing
        built = wrapped and len(inner) == 1 and is_name(inner[0][0], words) and before[0].lower() != before[0]
        return inner[0] if built else before
    if not top:
        return None
    last, start = part[top[-1]], len(top) - 1
    while start >= 2 and part[top[start - 1]][0] == "::":  # 'std::true_type' and 'Box<T>::item' are one type
        start -= 3 if part[top[start - 2]][0] == ANGLE_OPEN and start >= 3 else 2
    carriers = [part[position][0] for position in top[:start] if part[position][0] not in QUALIFIERS | STORAGE | {"::"}]
    if not is_name(last[0], words) or (typed and not carriers):
        return None
    # 'struct stat', 'struct EXPORT Store' and 'enum class Level : int' name a type alone; 'const struct KV kv' cannot
    alone = all(word in TAGS or is_macro_name(word) for word in carriers[1:])
    qualified = any(part[position][0] in QUALIFIERS for position in top[:start])
    return None if typed and carriers[0] in TAGS and alone and not qualified else last


def read_params(part, words):
    """Read a parameter list into [(name, type, name token)]; a parameter that has no name is left out."""
    params = []
    for piece in split_commas(strip_attributes(part)):
        name = declarator_name(piece, True, words)
        if name is not None:
            params.append((name[0], type_text([tok for tok in piece if tok is not name]), name))
    return params


def declared(part, typed, words, wrapped=True, valued=False):
    """Yield (name token, type) for each declarator in 'int a = 1, *b, c[3]': a declaration without its
    semicolon.

    typed says whether part begins with the type, as it does unless a struct body stood there. The
    type is the declaration's own words with the declarator's around them: 'int *' for b. See
    declarator_name for wrapped and valued.
    """
    pairs, current, position, base = closing(part), [], 0, None
    while position <= len(part):
        token = part[position][0] if position < len(part) else ","
        if token == ",":
            name = declarator_name(current, typed, words, wrapped, valued)
            if name is not None:
                around = [tok[0] for tok in current if tok is not name]
                if base is None:
                    base = [tok[0] for tok in current[: current.index(name)] if is_word(tok[0])] if typed else []
                    yield name, spell(around)
                else:
                    yield name, spell(base + around)
            current, typed = [], False
            position += 1
        elif token == "=" or (token == "{" and current):  # an initialiser: 'int a = 1' or 'int a{1}'
            while position < len(part) and part[position][0] != ",":
                position = pairs.get(position, position) + 1
        else:
            stop = pairs.get(position, position) + 1
            current += part[position:stop]
            position = stop


def parameter_group(part, pairs):
    """Return the position of the bracket that opens a function's parameter list, or None.

    It is the last group at the top level, unless a macro or an attribute stands after the list
    with a group of its own, as in 'foo(void) NONNULL(1)' and 'size() const LOCKS_REQUIRED(mu_)'.
    """
    groups = [position for position in top_level(part, pairs) if part[position][0] == "("]
    while len(groups) > 1:
        before, back = part[groups[-1] - 1][0], groups[-1] - 2
        while back > 0 and part[back][0] in TRAILING_WORDS - {"->"}:
            back -= 1
        after_a_group = back >= 0 and part[back][0] == ")"
        if after_a_group and (before.startswith("__") or is_macro_name(before)):
            groups.pop()
        else:
            break
    return groups[-1] if groups else None


def function_header(part, pairs):
    """Return (name token, position where the declarator begins, parameter tokens) when part declares a
    function, else None.

    The name stands before the parameter list. It may be handed to a macro that builds the real
    name, as in 'int FN(Count)(int a)', or stand inside the declarator of the function pointer
    that is returned, as in 'void (*signal(int sig))(int)'.
    """
    opened = parameter_group(part, pairs)
    if opened is None or opened == 0:
        return None
    if part[opened - 1][0] != ")":
        return part[opened - 1], opened - 1, part[opened + 1 : pairs[opened]]
    start = next((position for position, partner in pairs.items() if partner == opened - 1), None)
    if start is None:
        return None
    inner = part[start + 1 : opened - 1]
    if start and is_word(part[start - 1][0]) and len(inner) == 1 and is_word(inner[0][0]):
        return inner[0], start - 1, part[opened + 1 : pairs[opened]]
    if inner and inner[0][0] == "*":
        within = closing(inner)
        nested = parameter_group(inner, within)
        if nested:
            return inner[nested - 1], start, inner[nested + 1 : within[nested]]
    return None


def operator_name(symbol):
    """Return the name of an operator function from the tokens after 'operator': 'operator==',
    'operator()', 'operator new[]', 'operator bool', 'operator const char *'."""
    words = [tok[0] for tok in symbol]
    if words and is_word(words[0]):
        return "operator " + spell(words).replace(" [ ]", "[]")
    return "operator" + "".join(words).replace('"', '""')


def qualifier(part, cut, pairs):
    """Return (position where a qualified name begins, owner) for the name at part[cut].

    In 'Store<T>::Shelf::load' the owner of load is 'Store::Shelf': template arguments are left
    out. A name with no qualifier has the owner ''. A leading '::' belongs to the name.
    """
    opener = {closed: opened for opened, closed in pairs.items()}
    owners = []
    while cut >= 2 and part[cut - 1][0] == "::":
        before = cut - 2
        if part[before][0] == ANGLE_CLOSE:
            before = opener.get(before, 0) - 1
        if before < 0 or not is_word(part[before][0]):
            return cut - 1, "::".join(owners)
        owners.insert(0, part[before][0])
        cut = before
    return cut, "::".join(owners)


def cpp_function_header(part, pairs):
    """Return (name token, name, position where the declarator begins, parameter tokens, owner, position of
    the bracket that closes the parameters) when part declares a C++ function, else None.

    The name may be an operator, 'operator==' or 'operator()', a destructor, '~Store', or a
    qualified name, 'Store::load', whose qualifier is the owner. Template arguments after the
    name, as in 'max<int>(a, b)', are not part of it, and neither is a return type written after
    the parameters, as in 'auto size(const T (&)[N]) -> char (&)[N]', or a requires clause.
    """
    top = top_level(part, pairs)
    words = {part[position][0] for position in top}
    arrows = [position for position in top if part[position][0] == "->" and position and (
        part[position - 1][0] == ")" or part[position - 1][0] in TRAILING_WORDS - {"->"})]
    opened = [position for position in top if part[position][0] == "("]
    # 'size_t width : sizeof(T) * 8' is a bit-field, and 'f(T a) requires C<T>' ends at requires
    cuts = [position for position in top if part[position][0] == ":" or (
        part[position][0] == "requires" and opened and position > opened[0])]
    if arrows and "auto" in words:
        cuts.append(arrows[0])
    if cuts:
        return cpp_function_header(part[: min(cuts)], closing(part[: min(cuts)]))
    marks = [position for position in top if part[position][0] == "operator"]
    if marks:
        mark = marks[-1]
        symbol = mark + 1
        if symbol + 1 < len(part) and part[symbol][0] == "(" and part[symbol + 1][0] == ")":
            symbol += 2  # operator()
        elif symbol < len(part) and not is_word(part[symbol][0]):
            # 'operator<< <T>(' names operator<<, its template's arguments apart; 'operator "" _km(' names
            # operator""_km, the suffix apart or not
            while symbol + 1 < len(part) and part[symbol + 1][0] != "(" and (
                part[symbol + 1][1] == part[symbol][2] or part[symbol][0] == '"'
            ):
                symbol += 1
            symbol += 1
        opened = next((position for position in top if position >= symbol and part[position][0] == "("), None)
        if opened is None:
            return None
        cut, owner = qualifier(part, mark, pairs)
        name = operator_name(part[mark + 1 : symbol] if not is_word(part[mark + 1][0]) else part[mark + 1 : opened])
        return part[mark], name, cut, part[opened + 1 : pairs[opened]], owner, pairs[opened]
    opened = parameter_group(part, pairs)
    if opened is None or opened == 0:
        return None
    end = opened
    if part[end - 1][0] == ANGLE_CLOSE:
        end = next((position for position, partner in pairs.items() if partner == end - 1), 0)
    if end == 0:
        return None
    if part[end - 1][0] == ")":
        wrapped = wrapped_name(part, pairs, end - 1)
        if wrapped is not None:
            return (*wrapped[:3], part[opened + 1 : pairs[opened]], wrapped[3], pairs[opened])
        header = function_header(part, pairs)
        return (header[0], header[0][0], header[1], header[2], "", pairs[opened]) if header else None
    name, cut = part[end - 1], end - 1
    spelled = name[0]
    if cut and part[cut - 1][0] == "~":
        spelled, cut = "~" + spelled, cut - 1
    cut, owner = qualifier(part, cut, pairs)
    return name, spelled, cut, part[opened + 1 : pairs[opened]], owner, pairs[opened]


def wrapped_name(part, pairs, closed):
    """Return (name token, name, position of the macro, owner) when the group that closes at part[closed]
    hands a qualified name to a macro, as 'NOINLINE(Store::load)' does, else None."""
    opened = next((position for position, partner in pairs.items() if partner == closed), None)
    if not opened or not is_macro_name(part[opened - 1][0]):
        return None
    inner = part[opened + 1 : closed]
    if len(inner) < 3 or inner[-2][0] not in ("::", "~") or not is_word(inner[-1][0]):
        return None
    words = [tok[0] for tok in inner if tok[0] not in (ANGLE_OPEN, ANGLE_CLOSE)]
    if not all(is_word(word) or word in ("::", "~") for word in words):
        return None
    cut = len(inner) - 1
    spelled = inner[cut][0]
    if inner[cut - 1][0] == "~":
        spelled, cut = "~" + spelled, cut - 1
    return inner[-1], spelled, opened - 1, qualifier(inner, cut, closing(inner))[1]


def looks_like_arguments(params):
    """True when what stands in the brackets after a name are values handed to a constructor, as in
    'Store store(4, "a");' and 'Mutex guard(absl::kConstInit);', and not the parameters of a function.
    A name such as kConstInit is a constant's, and so is a qualified one in capitals; no type is
    named so."""
    for piece in split_commas(params):
        first = piece[0][0] if piece else ""
        if first[:1].isdigit() or first in ('"', "-", "!", "&", "*", "(", "{", "[", "this", "nullptr", "true", "false"):
            return True
        words = [tok[0] for tok in piece]
        if words and all(is_word(word) or word == "::" for word in words) and (
            re.match(r"k[A-Z0-9]", words[-1]) or ("::" in words and is_macro_name(words[-1]) and "_" in words[-1])
        ):
            return True  # 'kConstInit' and 'base::SCHEDULE_KERNEL_ONLY' are constants
    return False


def namespace_name(spelled):
    """Return the name a namespace head gives, '' for an unnamed one, or None when the words are not one.

    'namespace store', 'namespace store::detail', 'inline namespace v1' and 'namespace' are heads.
    """
    if "namespace" not in spelled[:2] or spelled[: spelled.index("namespace")] not in ([], ["inline"]):
        return None
    rest = [word for word in spelled[spelled.index("namespace") + 1 :] if word != "inline"]
    if not all(is_word(word) or word == "::" for word in rest):
        return None
    return "".join(rest)


def tag_keyword(head):
    """Return the position in head of the struct, union or enum keyword whose body opens right after
    head, or None when the brace after head opens something else.

    'struct order', 'typedef enum', 'struct PACKED order', 'struct FN(Slot)' and 'struct order :
    base' are followed by a body, and in C++ 'class Store::Shelf'. 'struct order *load(void)' is
    followed by the body of a function, and 'enum level current' by the value of a variable.
    """
    top = top_level(head, closing(head))
    place = next((place for place in range(len(top) - 1, -1, -1) if head[top[place]][0] in TAGS), None)
    if place is None:
        return None
    if place and head[top[place - 1]][0] == "enum" and head[top[place]][0] in ("class", "struct"):
        place -= 1  # enum class
    rest = [head[position][0] for position in top[place + 1 :]]
    rest = rest[: rest.index(":")] if ":" in rest else rest
    rest = [word for word in rest if word not in ("class", "struct")] if head[top[place]][0] == "enum" else rest
    built = rest[1:] == ["("]
    words = [word for word in rest if word not in (ANGLE_OPEN, "::")]  # 'struct hash<Order>', 'class Outer::Inner'
    plain = [word for word in words if not is_macro_name(word) and word != "final"]
    if len(plain) > 1 and "::" not in rest:
        return None  # 'enum level current {INFO};' gives a variable its value
    return top[place] if built or all(is_word(word) and word not in STORAGE for word in words) else None


def tag_name(between):
    """Return the tag from the tokens between struct, union or enum and the brace of its body, '' when
    it has none.

    'FN(Slot)' gives Slot: a macro builds the tag from it. 'PACKED order' and 'order ENUM_INT'
    give order: a word in capitals beside another name is a macro that decorates it.
    """
    spelled = qualified_words([tok[0] for tok in between])
    spelled = spelled[: spelled.index(":")] if ":" in spelled else spelled
    spelled = spelled[: spelled.index(ANGLE_OPEN)] if ANGLE_OPEN in spelled else spelled
    spelled = [word for word in spelled if word not in ("class", "struct", "::")]
    if spelled[1:2] == ["("]:
        return spelled[2] if len(spelled) == 4 and is_word(spelled[2]) else ""
    names = [word for word in spelled if is_word(word) and word != "final"]
    plain = [word for word in names if not is_macro_name(word)]
    return (plain or names or [""])[-1]


def qualified_words(spelled):
    """Return C++ words without the template arguments of a qualifier: 'Box<T>::Item' gives 'Box::Item'
    and leaves the arguments of 'hash<Order>' as they are."""
    out, index = [], 0
    while index < len(spelled):
        if spelled[index] == ANGLE_OPEN:
            depth, close = 0, index
            for close in range(index, len(spelled)):
                depth += {ANGLE_OPEN: 1, ANGLE_CLOSE: -1}.get(spelled[close], 0)
                if depth == 0:
                    break
            if close + 1 < len(spelled) and spelled[close + 1] == "::":
                index = close + 1
                continue
        out.append(spelled[index])
        index += 1
    return out


def tag_body(part, pairs):
    """Return (position of the keyword, position of the brace) for the first struct, union or enum body
    in a declaration, or None when it has none."""
    for position in top_level(part, pairs):
        if part[position][0] == "=":
            return None
        if part[position][0] == "{":
            keyword = tag_keyword(part[:position])
            return (keyword, position) if keyword is not None else None
    return None


def read_fields(body, words):
    """Return [(name, type, name token)] for the members of a struct or union body.

    The members of a struct defined inside it are not listed; the member that holds that struct is.
    """
    fields, pairs, current, position = [], closing(body), [], 0
    while position <= len(body):
        token = body[position][0] if position < len(body) else ";"
        if token == ";":
            part = strip_attributes(current)
            inner = tag_body(part, closing(part))
            rest = part[closing(part)[inner[1]] + 1 :] if inner else part
            for name, kind in declared(rest, inner is None, words):
                fields.append((name[0], kind if inner is None else f"{part[inner[0]][0]} {kind}".strip(), name))
            current = []
            position += 1
        else:
            stop = pairs.get(position, position) + 1
            current += body[position:stop]
            position = stop
    return fields


def read_enumerators(body, words):
    """Return the name tokens of the constants an enum body lists.

    A macro call in the list, one that writes constants of its own, names none; a macro in
    capitals that is handed one name, as in 'PRIVATE(kGuardSize) = 32', builds a name from it.
    Handed another macro and given no value, as in 'COLOURS(AS_ENUM)', it writes the constants.
    """
    names = []
    for piece in split_commas(body):
        while len(piece) > 1 and piece[1][0] == "(" and is_macro_name(piece[0][0]):  # a call before a constant
            after = skip_group(piece, 1)
            if after >= len(piece) or piece[after][0] == "=":
                break
            piece = piece[after:]
        piece = strip_attributes(piece)
        spelled = [tok[0] for tok in piece[:5]]
        if spelled[1:2] != ["("]:
            names += [piece[0]] if piece and is_name(spelled[0], words) else []
        elif is_macro_name(spelled[0]) and spelled[3:4] == [")"] and spelled[4:5] in ([], ["="]):
            listed = spelled[4:5] == ["="] or not is_macro_name(spelled[2])
            names += [piece[2]] if listed and is_name(spelled[2], words) else []
    return names


def macro_kind(body, literals, function_like):
    """Classify what a #define gives its name: 'function', 'flag', 'constant', 'alias' or 'code'.

    body is the text after the name with comments and literals blanked; literals says whether a
    string or a character stood in it. A flag has no value. A constant is a number, a literal or
    arithmetic on other constants; an alias is another name or a type; everything else is code.
    """
    if function_like:
        return "function"
    words = CODE.findall(body.replace("\\", " "))
    if not words:
        return "constant" if literals else "flag"
    if len(words) == 1 and is_name(words[0], KEYWORDS["cpp"]) and not is_macro_name(words[0]):
        return "alias"
    if len(words) == 3 and words[1:] == ["(", ")"]:  # HASHER(): the value of a call is not seen
        return "code"
    plain = all(
        word[0].isdigit() or word in CONSTANT_WORDS or is_macro_name(word) or word in "()+-*/%<>&|^~!?:,"
        or word.endswith("_t")
        for word in words
    )
    valued = literals or any(word[0].isdigit() or word == "sizeof" or is_macro_name(word) for word in words)
    if plain and not valued:  # void, unsigned int: a type, not a value
        return "alias"
    return "constant" if plain else "code"


def read_macros(text, code, found, starts, dead):
    """Return ([{name, line, kind}], {name: [the words of each of its definitions]}) for the #define
    directives of a file. See macro_kind for kind. A definition inside one of the dead spans, the
    #if branches that are not read, is listed but gives the macro no meaning."""
    macros, bodies = [], {}
    for word, start, end in found:
        match = DEFINE.match(code, start, end) if word == "define" else None
        if match:
            body = code[match.end() : end] if not match.group(2) else ""
            literals = any(char in "\"'" for char in text[match.end() : end]) and not body.strip(" \t\\\r\n")
            kind = macro_kind(body, literals, bool(match.group(2)))
            macros.append({"name": match.group(1), "line": line_of(starts, match.start(1)), "kind": kind})
            if not any(lo <= start < hi for lo, hi in dead):
                bodies.setdefault(match.group(1), []).append(set(CODE.findall(body)))
    return macros, bodies


def shared_view(text, lang):
    """Return ([(include path, True when quoted)], {macro: [the words of each of its definitions]}): what
    one file tells the files that include it, read as lang reads it.

    The first feeds include_edges(), the second macros_in_reach(). For C++ the second also holds,
    under NAMESPACES and CLASSES, words no macro is named, the namespaces and the classes the file
    names (namespace_words(), class_words()).
    """
    code = mask(text, lang)
    found = directives(text, code, lang)
    dead = plainly_dead(conditional_groups(found, code), {"__cplusplus": lang == "cpp"})
    starts = line_starts(text)
    includes = [(include["path"], not include["system"]) for include in read_includes(text, found, starts)]
    shared = read_macros(text, code, found, starts, dead)[1]
    if lang != "cpp":
        return includes, shared
    return includes, {**shared, NAMESPACES: [namespace_words(code)], CLASSES: [class_words(code)]}


def class_words(code):
    """Return the names a C++ file gives classes, structs and unions it declares or defines."""
    return {match.group(1) for match in CLASS_WORDS.finditer(code)}


def namespace_words(code):
    """Return the names a C++ file gives namespaces: those it opens, 'namespace a::b {', names an alias
    of, 'namespace fs = ...;', or uses, 'using namespace a;'. A qualifier made of them names no class."""
    names = set()
    for match in NAMESPACE_WORDS.finditer(code):
        names.update(word.strip() for word in (match.group(1) or match.group(2)).split("::") if word.strip())
    return names


def include_index(files):
    """Return {file name: [the repo paths that end in it]}, the index resolve_include() looks names up in."""
    index = {}
    for path in files:
        index.setdefault(path.rpartition("/")[2], []).append(path)
    return index


def resolve_include(path, include, quoted, index):
    """Return the repo file that an #include in the file at path names, None when it is not the repo's.

    A quoted include is looked for beside the including file first. Then, for both kinds, the
    path from the repo's root is tried, and then the files whose path ends with the include's:
    'upb/port/def.inc' is 'third_party/upb/upb/port/def.inc' when that is the only such file,
    or the one that shares the most leading directories with the including file. Last, a file
    whose whole path ends the include's is taken when there is one: read from its folder 'absl',
    a repo names 'absl/base/config.h' for its file 'base/config.h'.
    """
    folder = path.rpartition("/")[0]
    candidates = index.get(include.rpartition("/")[2], [])
    beside = posixpath.normpath(posixpath.join(folder, include))
    if quoted and beside in candidates:
        return beside
    plain = posixpath.normpath(include)
    if plain in candidates:
        return plain
    ending = [found for found in candidates if found.endswith("/" + plain)]
    if len(ending) > 1:
        shared = [len(posixpath.commonpath([folder, found.rpartition("/")[0]])) if folder else 0 for found in ending]
        ending = [found for found, size in zip(ending, shared) if size == max(shared)]
    if not ending:  # the repo is a folder of the include path's root: 'absl/base/config.h' is 'base/config.h'
        ending = [found for found in candidates if plain.endswith("/" + found)]
    return ending[0] if len(ending) == 1 else None


def include_edges(includes, files):
    """Return {file: [the repo files it includes]} from {file: [(path, quoted)]}, the includes of each."""
    index = include_index(files)
    edges = {}
    for path, listed in includes.items():
        found = [resolve_include(path, include, quoted, index) for include, quoted in listed]
        edges[path] = sorted({target for target in found if target and target != path})
    return edges


def macros_in_reach(path, edges, bodies):
    """Return {macro: [the words of each definition]} for the macros of every file that path includes,
    itself or through another file: what scan() takes as shared. bodies holds macro_bodies() of each file."""
    seen, queue, reach = {path}, [path], {}
    while queue:
        for target in edges.get(queue.pop(), []):
            if target not in seen:
                seen.add(target)
                queue.append(target)
                for name, definitions in bodies.get(target, {}).items():
                    reach.setdefault(name, []).extend(definitions)
    return reach


def carrying(bodies, word):
    """Return word and the macros that stand for it among others in every definition the file has of them.

    '#define FORCE_INLINE static inline' makes FORCE_INLINE carry static, and a macro defined as
    FORCE_INLINE carries it too. A macro that is static under one #if and not under another
    carries nothing: which of the two holds is the build's choice.
    """
    names, grown = {word}, True
    while grown:
        more = {name for name, definitions in bodies.items() if all(names & words for words in definitions)}
        grown = not more <= names
        names |= more
    return names


def read_includes(text, found, starts):
    """Return [{path, system, line}] for the #include directives of a file; system is True for <...>."""
    includes = []
    for word, start, end in found:
        match = INCLUDE.search(text, start, end) if word in ("include", "include_next", "import") else None
        if match:
            path = match.group(1) or match.group(2)
            includes.append({"path": path.strip(), "system": bool(match.group(1)), "line": line_of(starts, start)})
    return includes


def header_guard(code, found):
    """Return how a header guards against being read twice: 'pragma_once', 'ifndef' or ''.

    The #ifndef guard is the first directive of the file, with a #define of the same name next
    and the #endif that closes it last.
    """
    rows = [(word, code[start:end].replace("#", " ", 1).split()) for word, start, end in found]
    if any(word == "pragma" and row[1:2] == ["once"] for word, row in rows):
        return "pragma_once"
    if len(rows) >= 3 and [word for word, _ in rows[:2]] == ["ifndef", "define"] and rows[-1][0] == "endif":
        return "ifndef" if rows[0][1][1:2] == rows[1][1][1:2] else ""
    return ""


def doc_lines(text, lang):
    """Return {line: first line of the comment} for every line that has a comment ending just above it.

    Only a comment that has its lines to itself counts; one that trails a statement describes
    that statement. Comments on adjoining lines are one comment.
    """
    lines = split_lines(text)
    owned = {}
    for _, first, last, body in comments(text, lang):
        if not lines[first - 1][: lines[first - 1].find(body[:2])].strip():
            owned[last] = first
    docs = {}
    for last, first in owned.items():
        while first - 1 in owned:
            first = owned[first - 1]
        docs[last + 1] = first
    return docs


def scan(text, lang="c", shared=None):
    """Read one C or C++ file. shared holds the macros of the files it includes, as macros_in_reach()
    gives them: a function declared with one that means static is static. Returns a dict:

      functions    [{name, line, lead, name_line, end, body, static, inline, params, param_lines, returns,
                   macro, kr, doc, locals, placed}]
                   line is where the declaration begins, lead the first of the macro calls that stand
                   directly above it (line itself when there are none), name_line where its name
                   stands; body is (start, end) offsets, None for a prototype; params are
                   [(name, type)], and param_lines the line of each name; macro is True when a
                   macro call stands where the name should, as in TEST(a, b) { }; locals are
                   [(name, line)] for the variables declared in the body;
                   placed is [(name, line, where)] for them, where being 'top' of its block,
                   'after_statement' or 'for' (in a for header)
      types        [{kind, name, line, end, fields, enumerators, aliases}]; kind is struct, union or
                   enum; name is the tag, '' without one; fields are [(name, type, line)];
                   enumerators [(name, line)]; aliases the typedef names given with the body
      typedefs     [{name, line, kind}]; kind is struct, union, enum, function or other
      values       [{name, line, static, extern, const}] for the variables at file level
      macros       [{name, line, kind}]; kind is function, flag, constant, alias or code
      includes     [{path, system, line}]
      macro_calls  [(name, line)] for macro calls that stand as declarations: DEFINE_MUTEX(lock);
      guard        how a header keeps from being read twice: 'pragma_once', 'ifndef' or ''
      docs         {line: first line of the comment that ends just above it}
      toks         the code tokens that were read, without directives and #if branches left out
      code         the text with comments and literals blanked
      macro_bodies {macro: [the words of each of its definitions]}, as shared_view() gives them
      left_out     [(first line, last line)] of the #if branches that were not read
      starts       the first line of every declaration at the top level
      balanced     False when a bracket has no partner: the file cannot be read without its build

    C++ adds what C does not have. A function also has owner, the class it belongs to ('' for
    none; out of its class, the qualifier of its name without the namespaces the file opens),
    space (the namespaces around it, '(anonymous)' for an unnamed one), kind (function, method,
    constructor, destructor, operator or conversion), access (public, private, protected, None
    outside a class and for a friend, unknown below a macro call in the class), template, internal
    (in an unnamed namespace), virtual, override, final,
    const, special ('default', 'delete' or '0' after '='), friend and explicit; its name is
    'operator==' or '~Store' where it is one. A type also has name_line, owner, space, template,
    access, bases, scoped (enum class) and statics, [(name, type, line)] for its static members;
    its fields are its other data members, and its methods are in functions; field_access and
    static_access give the access of each field and static member in turn. Typedefs include
    'using Name = type;' with using True.

      namespaces   [{name, line, end}]; name is '' for an unnamed namespace
      usings       [{namespace, line, space, owner}] for 'using namespace name;'
    """
    code, starts, words = mask(text, lang), line_starts(text), KEYWORDS[lang]
    toks, found_directives, dead = code_in_use(text, code, lang)
    cpp = lang == "cpp"
    toks = mark_angles(toks) if cpp else toks
    forward, sound = pair_brackets(toks)
    place = {tok[1]: index for index, tok in enumerate(toks)}
    docs = doc_lines(text, lang)
    keys = ("functions", "types", "typedefs", "values", "macro_calls", "starts", "namespaces", "usings")
    found = {key: [] for key in keys}
    root = {"owner": None, "path": "", "space": "", "access": None, "template": False, "internal": False}
    # the names of the namespaces the file and those it includes name: a qualifier made of them names no class
    function_types = set()  # the typedefs that name a function's type: 'typedef void handler(int);'
    vexing = []  # (function, words, variable) for 'Hook hook(on_load);' while on_load is not yet known
    spaces = {word for words in (shared or {}).get(NAMESPACES, []) for word in words}
    spaces |= {"std"} | namespace_words(code) if cpp else set()
    classes = {word for words in (shared or {}).get(CLASSES, []) for word in words}
    classes |= class_words(code) if cpp else set()
    macros, bodies = read_macros(text, code, found_directives, starts, dead)
    known = {**(shared or {}), **bodies}
    static_words, extern_words = carrying(known, "static"), carrying(known, "extern")
    inline_words = set().union(*(carrying(known, word) for word in INLINE_WORDS))
    found.update(
        macros=macros,
        includes=read_includes(text, found_directives, starts),
        guard=header_guard(code, found_directives),
        docs=docs,
        toks=toks,
        left_out=[(line_of(starts, start), line_of(starts, max(start, stop - 1))) for start, stop in dead],
        balanced=sound,
        code=code,
        macro_bodies=bodies,
    )

    def line(tok):
        return line_of(starts, tok[1])

    def named(token):
        return is_name(token, words)

    def read_locals(lo, hi, known):
        """Return ([(name, line)], [(name, line, where)]) for the variables declared between two token
        indexes of a body. where is 'for' for one declared in a for header, 'after_statement' for one
        declared after a statement of its own block, and 'top' for the rest.

        known holds the names of the parameters: 'total * count;' multiplies when total is one.
        A macro that begins a statement may be one by itself: a declaration may follow it, and it
        does not count as a statement. In C++ a declaration may follow a label, 'case Kind::kHeap:',
        and the variables of a lambda written in a declaration's initialiser,
        'auto check = [](int n) { int left = n; ... };', are read too.
        """
        names, placed, index, opens, known = [], [], lo, True, set(known)
        stated = [False]  # for each open block: has a statement begun in it
        case = False  # a 'case' label has begun and its ':' is still to come
        while index < hi:
            token = toks[index][0]
            if opens:
                stop, declared_here = local_declaration(index, hi) if token not in known else (index, [])
                if stop > index:
                    in_for = toks[index - 1][0] == "(" and toks[index - 2][0] in ("for", "if", "switch", "while")
                    where = "for" if in_for else "after_statement" if stated[-1] else "top"
                    names += declared_here
                    placed += [(name, number, where) for name, number in declared_here]
                    known.update(name for name, _ in declared_here)
                    for opened in lambda_bodies(index, stop) if cpp else ():
                        inner_names, inner_placed = read_locals(opened + 1, forward[opened], known)
                        names, placed = names + inner_names, placed + inner_placed
                    index, opens = stop, False
                    continue
                if token not in ("{", "}", ";") and not is_macro_name(token):
                    stated[-1] = True
            if token == "{":
                stated.append(False)
            elif token == "}" and len(stated) > 1:
                stated.pop()
            opens = opens and is_macro_name(token)
            heads = ("for", "if", "switch", "while", "catch") if cpp else ("for",)
            block = token == "{" and (not cpp or opens_block(index))
            label = cpp and token == ":" and is_word(toks[index - 1][0]) and toks[index - 2][0] in (";", "{", "}", ":")
            label = label or (cpp and token == ":" and (toks[index - 1][0] == "default" or case))
            case = (case or token == "case") and token != ":"
            opens = opens or block or label or token in ("}", ";") or (token == "(" and toks[index - 1][0] in heads)
            index += 1
        return names, placed

    def opens_block(index):
        """True when the C++ brace at index opens statements: a compound statement or a lambda's body, not
        a list of values, as in 'resize({rows, cols})'."""
        before = toks[index - 1][0]
        if before in (")", ";", "{", "}", "else", "do", "try", ":", "]", "mutable", "noexcept"):
            return True
        back = index - 1
        while back > 0 and (is_word(toks[back][0]) or toks[back][0] in ("::", "*", "&", ANGLE_CLOSE)):
            if toks[back][0] == ANGLE_CLOSE:
                back = next((opened for opened, closed in forward.items() if closed == back), 1)
            back -= 1
        return toks[back][0] == "->" and back < index - 1

    def lambda_bodies(lo, hi):
        """Yield the index of the brace that opens each lambda's body between two token indexes, outside
        the bodies of others: a brace after the parameters, '](...) {', the captures, '[&] {', the words
        'mutable' or 'noexcept', or a return type after '->'. The braces of a list of values are
        looked into; the body of a class is not."""
        index = lo
        while index < hi:
            if toks[index][0] != "{":
                index += 1
                continue
            back = index - 1
            while back > lo and (is_word(toks[back][0]) or toks[back][0] in ("::", "*", "&", ANGLE_CLOSE)):
                if toks[back][0] == ANGLE_CLOSE:
                    back = next((opened for opened, closed in forward.items() if closed == back), lo)
                back -= 1
            head = {tok[0] for tok in toks[lo:index]}
            if toks[index - 1][0] in (")", "]", "mutable", "noexcept") or (back < index - 1 and toks[back][0] == "->"):
                yield index
                index = forward[index] + 1
            elif head & TAGS and "=" not in head:
                index = forward[index] + 1  # the body of a class the declaration defines: its methods are its own
            else:
                index += 1  # a list of values may hold lambdas: 'Table table = {[](int n) { ... }};'

    def qualifies(index):
        """Return the index after a macro that stands where a qualifier does, None when there is none.

        RESTRICT in 'char *RESTRICT const out' is one, FAR in 'char FAR *next' another, and so
        is MODEL("small") in 'static const MODEL("small") uint8_t order[4]'.
        """
        if not is_macro_name(toks[index][0]):
            return None
        after = forward[index + 1] + 1 if toks[index + 1][0] == "(" else index + 1
        return after if after < len(toks) and (is_word(toks[after][0]) or toks[after][0] == "*") else None

    def instructs(index, hi):
        """True when the macro at index only instructs the compiler, as CONSTINIT does in 'CONSTINIT static T
        cache' and UNUSED in 'UNUSED const size_t n': a storage word follows it, or a type follows the
        qualifiers after it. In 'U32 const current' the macro is the type."""
        if toks[index + 1][0] in STORAGE - {"typedef"}:
            return True
        after = index + 1
        while after + 1 < hi and toks[after][0] in QUALIFIERS:
            after += 1
        if toks[after][0] in TYPE_WORDS:
            return True
        return after + 1 < hi and named(toks[after][0]) and (
            named(toks[after + 1][0]) or toks[after + 1][0] in ("*", "&", "::", ANGLE_OPEN))

    def type_words(index, hi, lo):
        """Read the keywords of a declaration's type from index on. Returns (index after them, True when a
        type keyword was among them, True when typedef was).

        A macro call among them, after the first word of the statement, is read over, and so are
        attributes: alignas(8), __attribute__((unused)) and [[maybe_unused]].
        """
        typed = typedef = False
        while index + 1 < hi:
            if toks[index][0] in ALIGNMENT_WORDS and toks[index + 1][0] == "(":
                index = forward[index + 1] + 1  # 'alignas(8) static char buffer[64];'
            elif toks[index][0] == "[" and toks[index + 1][0] == "[":
                index = forward[index] + 1  # '[[maybe_unused]] int count;'
            elif toks[index][0] in TYPE_WORDS | QUALIFIERS | STORAGE:
                typed, typedef = typed or toks[index][0] in TYPE_WORDS, typedef or toks[index][0] == "typedef"
                index += 1
            elif index == lo and is_macro_name(toks[index][0]) and instructs(index, hi):
                index += 1  # 'CONSTINIT static T cache;', 'UNUSED const int n': the macro instructs the compiler
            elif index > lo and toks[index + 1][0] == "(" and qualifies(index):
                index, typed = qualifies(index), True
            else:
                break
        return index, typed, typedef

    def local_declaration(lo, hi):
        """Read a declaration that begins at token lo. Returns (index after what was read, [(name, line)]).

        A declaration is a type and then a name that is followed by '=', ';', ',' '[' or ')', or
        a pointer to a function or an array: '(*name)(' and '(*name)[', in C++ also
        '(Class::*name)('. The type is keywords, 'struct tag' with or without a body (in C++ a class
        defined in the body, whose members are not the body's variables), one name, or
        a macro that is called for it: 'order_t *next' and 'PRIVATE(order) next' at the start of a
        statement can only declare next. A type that is one name alone stands on the line of what
        it declares; a macro on the line above a statement is not its type. A typedef declares no
        variable.
        """
        index, typed, typedef = type_words(lo, hi, lo)
        alone = None
        if index < hi and toks[index][0] in TAGS:
            index, typed = index + 1, True
            index += index < hi and named(toks[index][0])
            if cpp and index < hi and toks[index][0] in ("::", ANGLE_OPEN):
                index = cpp_type_end(index - 1, hi)  # "struct Meta::Info info"
            if cpp and index < hi and toks[index][0] in ("final", ":"):
                index = class_body(index, hi)  # 'class Impl final : public Base {', a class of the body's own
            if index < hi and toks[index][0] == "{":
                index = forward[index] + 1
        elif cpp and index + 1 < hi and toks[index][0] in TYPE_CALLS and toks[index + 1][0] == "(":
            index, typed = forward[index + 1] + 1, True  # decltype(x) y
        elif cpp and index + 1 < hi and (toks[index][0] in ("::", "typename") or (
            named(toks[index][0]) and toks[index + 1][0] in ("::", ANGLE_OPEN)
        )):
            index = cpp_type_end(index, hi)
            index, _, late_typedef = type_words(index, hi, lo)
            typed, typedef = True, typedef or late_typedef
        elif index + 1 < hi and named(toks[index][0]) and (not typed or named(toks[index + 1][0])):
            called = toks[index + 1][0] == "(" and (is_macro_name(toks[index][0]) or type_macro(toks, index))
            start = forward[index + 1] + 1 if called else index + 1
            after_name, _, late_typedef = type_words(start, hi, lo)
            alone = toks[index] if index == lo and after_name == start else None
            index, typed, typedef = after_name, True, typedef or late_typedef
        names, after_type = [], index
        while typed and index + 1 < hi:
            while index + 1 < hi and (toks[index][0] in QUALIFIERS | {"*", "&"} or qualifies(index)):
                index = qualifies(index) or index + 1
            if index + 1 >= hi:
                break
            after, star, opened = toks[index + 1][0], index + 1, toks[index][0] == "("
            while cpp and opened and star + 2 < hi and toks[star + 1][0] == "::" and is_word(toks[star][0]):
                star += 2  # 'bool (Store::*check)(int)' points to a method
            if toks[index][0] == "(" and toks[star][0] == "*" and star + 2 < hi and named(toks[star + 1][0]):
                name, behind = toks[star + 1], toks[min(forward[index] + 1, hi - 1)][0]
                if toks[star + 2][0] not in (")", "[") or behind not in ("(", "["):
                    break
                index = forward[index]
            elif named(toks[index][0]):
                name = toks[index]
                after = toks[annotated_end(index + 1, hi)][0] if cpp else after
                follows = ("=", ";", ",", "[", ")", ":", "(", "{") if cpp else ("=", ";", ",", "[", ")", ":")
                if after not in follows or (after in (")", ":") and toks[lo - 1][0] != "("):
                    break
                condition = toks[lo - 1][0] == "(" and toks[lo - 2][0] in ("if", "while", "switch")
                if condition and after not in ("=", "{", ";"):
                    break  # 'if (ready && done(x))' tests; 'if (auto *found = find(key))' declares
                if cpp and after == "(" and is_macro_name(name[0]):
                    break  # 'ADD(a) ADD(b)', macro calls with no semicolon
            else:
                break
            if alone is not None and not names and line(alone) != line(name):
                break
            names.append((name[0], line(name)))
            index, asked = index + 1, 0
            while index < hi and (toks[index][0] not in (",", ";", ")", ":") or (toks[index][0] == ":" and asked)):
                asked += {"?": 1, ":": -1}.get(toks[index][0], 0)  # the ':' of 'ready ? a : b' is the value's
                index = forward[index] + 1 if toks[index][0] in OPENERS else index + 1
            if index >= hi or toks[index][0] != ",":
                break
            index += 1
        if typedef or not names:
            return (after_type if after_type > lo + 1 else lo), []
        return index, names

    def class_body(index, hi):
        """Return the index of the brace that opens a class's body after its name, reading past 'final' and
        its bases from index on; index itself when no body follows."""
        at = index
        while at < hi and toks[at][0] not in ("{", ";", "=", "(", ")"):
            at = forward[at] + 1 if toks[at][0] in OPENERS else at + 1
        return at if at < hi and toks[at][0] == "{" else index

    def annotated_end(index, hi):
        """Return the index after the macros and attributes that annotate a C++ declarator from index on,
        as ABSL_GUARDED_BY(mu) does in 'static Mutex *lock ABSL_GUARDED_BY(mu) = nullptr;' and
        __attribute__((unused)) in 'int count __attribute__((unused)) = 0;'."""
        while index + 1 < hi:
            word = toks[index][0]
            if word in ("__attribute__", "__attribute", "__declspec") and toks[index + 1][0] == "(":
                index = forward[index + 1] + 1
            elif is_macro_name(word) and len(word) >= 4:
                index = forward[index + 1] + 1 if toks[index + 1][0] == "(" else index + 1
            else:
                break
        return min(index, hi - 1)

    def cpp_type_end(index, hi):
        """Return the index after a C++ type name that begins at index: 'std::map<K, V>::iterator',
        '::size_t' or 'typename T::type'."""
        index += toks[index][0] == "typename"
        index += index < hi and toks[index][0] == "::"
        while index < hi and is_word(toks[index][0]):
            index += 1
            if index < hi and toks[index][0] == ANGLE_OPEN:
                index = forward[index] + 1
            if index + 1 < hi and toks[index][0] == "::" and is_word(toks[index + 1][0]):
                index += 1 + (toks[index + 1][0] == "template")
                continue
            break
        return index

    def cpp_facts(part, header, scope, special):
        """Return what a C++ function's header says beyond C: see the docstring of scan()."""
        _, spelled, cut, _, written, closed = header
        before = {tok[0] for tok in part[:cut]}
        trailing = [tok[0] for tok in part[closed + 1 :]]
        # in namespace store, 'store::' names the class store::store if there is one
        inside = set(scope["space"].split("::")) & classes
        qualifiers = [word for word in written.split("::") if word and (word not in spaces or word in inside)]
        owner = "::".join(qualifiers) if written or "friend" in before else scope["path"]
        short = owner.rpartition("::")[2]
        if spelled.startswith("~"):
            kind = "destructor"
        elif short and spelled == short:
            kind = "constructor"
        elif spelled.startswith("operator ") and spelled.split()[1] not in ("new", "delete", "co_await"):
            kind = "conversion"
        elif spelled.startswith("operator"):
            kind = "operator"
        else:
            kind = "method" if owner else "function"
        return {
            "name": spelled,
            "owner": owner,
            "space": scope["space"],
            "kind": kind,
            "access": scope["access"] if scope["owner"] is not None and "friend" not in before else None,
            "template": scope["template"],
            "internal": scope["internal"],
            "virtual": "virtual" in before,
            "override": "override" in trailing,
            "final": "final" in trailing,
            "const": "const" in trailing[: trailing.index("->")] if "->" in trailing else "const" in trailing,
            "special": special,
            "friend": "friend" in before,
            "explicit": "explicit" in before,
        }

    def add_function(first, lead, part, header, brace, close, old_style, scope=None, special=None, last=None):
        """Record a function from its header tokens and what function_header found in them; brace and close
        are token indexes, None for a prototype, and last the final token of a prototype when part
        does not end with it. For C++, scope is where the function stands (see read_items) and special
        the word after '=' in a header that ends '= default', '= delete' or '= 0'."""
        name, cut, listed = (header[0], header[2], header[3]) if cpp else header
        if not named(name[0]) and not (cpp and name[0] == "operator"):
            return
        before = [tok[0] for tok in part[:cut]]
        params = [(tok[0], "", tok) for tok in listed if named(tok[0])] if old_style else read_params(listed, words)
        local_names, placed = ([], []) if brace is None else read_locals(brace + 1, close, [p[0] for p in params])
        found["functions"].append(
            {
                "name": name[0],
                "line": line(first),
                "lead": lead,
                "name_line": line(name),
                "end": line(toks[close]) if close is not None else line(last or part[-1]),
                "body": (toks[brace][1], toks[close][2]) if brace is not None else None,
                "static": bool(static_words & set(before)),
                "inline": bool(inline_words & set(before)),
                "params": [(param, kind) for param, kind, _ in params],
                "param_lines": [line(tok) for _, _, tok in params],
                "returns": type_text([tok for tok in part[:cut] if tok[0] not in STORAGE]),
                "macro": not [word for word in before if word not in STORAGE] and is_macro_name(name[0]),
                "kr": old_style,
                "doc": lead in docs or line(first) in docs,
                "locals": local_names,
                "placed": placed,
                **(cpp_facts(part, header, scope or root, special) if cpp else {}),
            }
        )
        if cpp and found["functions"][-1]["kind"] not in ("function", "method"):
            found["functions"][-1]["macro"] = False

    def add_type(part, pairs, keyword, brace, typedef, scope=None):
        """Record the struct, union or enum whose body opens at part[brace]; return the declarators after it.

        In C++ the body of a class, struct or union is read member by member, as read_items() reads a
        file: its data members are its fields, and its functions are recorded with it as their owner.
        """
        body = part[brace + 1 : pairs[brace]]
        kind = part[keyword][0]
        rest = part[pairs[brace] + 1 :]
        reads_members = cpp and kind != "enum"
        fields = [] if kind == "enum" or reads_members else read_fields(body, words)
        between = part[keyword + 1 : brace]
        record = {
            "kind": kind,
            "name": tag_name(between),
            "line": line(part[keyword]),
            "end": line(part[pairs[brace]]),
            "fields": [(name, kind_of, line(tok)) for name, kind_of, tok in fields],
            "enumerators": [(tok[0], line(tok)) for tok in read_enumerators(body, words)] if kind == "enum" else [],
            "aliases": [tok[0] for tok, _ in declared(rest, False, words)] if typedef else [],
        }
        found["types"].append(record)
        if cpp:
            scope = scope or root
            named_at = [tok for tok in between if tok[0] == record["name"]]
            spelled = qualified_words([tok[0] for tok in between])
            colon = spelled.index(":") if ":" in spelled else None
            written, at = [], spelled.index(record["name"]) if record["name"] in spelled[:colon] else 0
            while at >= 2 and spelled[at - 1] == "::" and is_word(spelled[at - 2]):  # 'class Store::Shelf {'
                written, at = [spelled[at - 2], *written], at - 2
            raw = [tok[0] for tok in between]
            bases = split_commas(between[raw.index(":") + 1 :]) if ":" in raw and kind != "enum" else []
            record.update(
                name_line=line(named_at[0]) if named_at else record["line"],
                owner="::".join(word for word in written if word not in spaces) if written else scope["path"],
                space=scope["space"],
                template=scope["template"],
                access=scope["access"] if scope["owner"] is not None else None,
                bases=[type_text([tok for tok in base if tok[0] not in ACCESS + ("virtual",)]) for base in bases],
                scoped=kind == "enum" and spelled[:1] in (["class"], ["struct"]),
                statics=[],
                field_access=[],
                static_access=[],
            )
        if reads_members:
            path = "::".join(word for word in (record["owner"], record["name"]) if word)
            inner = {**scope, "owner": record, "path": path, "template": False, "internal": scope["internal"]}
            opened = place[part[brace][1]]
            read_items(opened + 1, forward[opened], {**inner, "access": "private" if kind == "class" else "public"})
        return rest, kind

    def add_using(part, scope):
        """Record 'using namespace name;' and 'using Name = type;'. A using declaration, 'using std::move;',
        names nothing new."""
        spelled = [tok[0] for tok in part]
        if spelled[1:2] == ["namespace"]:
            name = "".join(word for word in spelled[2:] if is_word(word) or word == "::")
            found["usings"].append({"namespace": name, "line": line(part[0]), "space": scope["space"],
                                    "owner": scope["path"]})
        elif len(spelled) > 3 and "=" in spelled and is_word(spelled[1]) and (
            spelled[2] == "=" or is_macro_name(spelled[2])  # 'using traits ABSL_DEPRECATE_AND_INLINE() = ...'
        ):
            shape = "function" if "(" in spelled[spelled.index("=") :] else "other"
            found["typedefs"].append({"name": spelled[1], "line": line(part[1]), "kind": shape, "using": True})

    def handed_words(header, part, scope):
        """Return the words in the brackets after the name of a C++ declaration outside a class when each
        thing there is one word, as in 'Hook hook(on_load);' and 'void store(Shelf);', else [].

        The declaration makes a variable when the words name functions or variables of the file,
        and declares a function when they name types. A constructor's own parameters, as in
        'Store(Shelf);', are not looked at.
        """
        pieces = split_commas(header[3])
        if not pieces or any(len(piece) != 1 or not named(piece[0][0]) for piece in pieces):
            return []
        if scope["owner"] is not None or header[4] or not part[: header[2]]:
            return []
        return [piece[0][0] for piece in pieces]

    def names_values(handed, besides=""):
        """True when every word handed names a function or a variable the file has declared, besides one,
        or a macro that stands for a number."""
        declared_so_far = {record["name"] for key in ("functions", "values") for record in found[key]}
        return bool(handed) and all(word in declared_so_far - {besides} or numeric_macro(word) for word in handed)

    def numeric_macro(word):
        """True for a macro in capitals that every definition in reach gives a number, as '#define LIMIT 0' and
        '#define DEFAULT -1' do; '#define WORD unsigned long' names a type."""
        definitions = known.get(word) if is_macro_name(word) else None
        return bool(definitions) and all(
            any(piece[0].isdigit() for piece in words)
            and all(piece[0].isdigit() or piece in "()+-*/%<>&|^~!?:," or is_macro_name(piece) for piece in words)
            for words in definitions
        )

    def value_record(name, specifiers):
        """Return the record of a variable at file level: see the docstring of scan()."""
        return {
            "name": name[0],
            "line": line(name),
            "static": bool(static_words & specifiers),
            "extern": bool(extern_words & specifiers),
            "const": bool({"const", "constexpr"} & specifiers),
        }

    def add_declaration(first, lead, part, scope=None):
        """Record what a declaration that ends in a semicolon declares: a type, typedef names, a prototype
        or variables.

        'extern const table *PRIVATE(name);' declares a variable: a macro in capitals that is
        handed one name builds the real name from it. 'handler on_read;' declares a function when
        the file has 'typedef void handler(int);'. In C++, scope is where the declaration stands
        (see read_items): inside a class, what it declares are members.
        """
        scope, last = scope or root, part[-1] if part else None
        part = strip_declaration(part)
        if not part:
            return
        spelled = [tok[0] for tok in part[:2]]
        if cpp and spelled[0] == "using":
            add_using(part, scope)
            return
        if cpp and (spelled[0] in ("static_assert", "namespace", "concept", "friend", "template", "export")
                    or spelled == ["extern", "template"]):
            return  # a friend is not a member; the rest declare no name of the file's own
        pairs = closing(part)
        top = top_level(part, pairs)
        tops = [part[position][0] for position in top]
        if cpp and is_macro_name(tops[0]) and tops[1:2] == ["("] and tops[2:3] in (["->"], ["."]):
            found["macro_calls"].append((tops[0], line(part[0])))  # 'BENCHMARK(BM_Load)->Arg(8);'
            return
        special = None
        if cpp and len(tops) > 2 and tops[-2] == "=" and tops[-1] in ("default", "delete", "0") and "(" in tops:
            special, part = tops[-1], part[: top[-2]]
            pairs = closing(part)
            top = top_level(part, pairs)
            tops = tops[:-2]
        assigns = any(word == "=" and (place == 0 or tops[place - 1] != "operator") for place, word in enumerate(tops))
        typedef = "typedef" in tops[:3]
        body = tag_body(part, pairs)
        rest, typed, kind = part, True, "other"
        if body:
            rest, kind = add_type(part, pairs, body[0], body[1], typedef, scope)
            typed = False
        elif typedef:
            rest = part[top[tops.index("typedef")] + 1 :]
            kind = next((word for word in tops if word in TAGS), "other")
        if typedef:
            for name, around in declared(rest, typed, words, wrapped=not typed):
                shape = "function" if "(" in around else kind
                found["typedefs"].append({"name": name[0], "line": line(name), "kind": shape})
                if toks[place[name[1]] + 1][0] == "(":
                    function_types.add(name[0])  # a function's type itself, not a pointer to one
            return
        header, specifiers = None, set(tops)
        if not body and not assigns:
            header = cpp_function_header(part, pairs) if cpp else function_header(part, pairs)
        handed = handed_words(header, part, scope) if cpp and header is not None and special is None else []
        # a qualified name declares no function outside its class without a body: 'T Store::count_(0);'; an
        # explicit specialization, 'template <> void Store<int>::load();', may
        specialized = first[0] == "template" and toks[place[first[1]] + 2][0] == ANGLE_CLOSE
        defines = cpp and header is not None and bool(header[4]) and scope["owner"] is None and not specialized
        leading = []
        if header is not None:
            leading = [tok for tok in part[: header[2 if cpp else 1]] if tok[0] not in STORAGE and tok[0] != '"']
        # with no type before it, 'CHECK(1);' calls a macro
        valued = cpp and bool(leading) and special is None and (
            looks_like_arguments(header[3]) or names_values(handed) or defines
        )
        if valued:
            header = None  # 'Store store(4);' and 'Hook hook(on_load);' make one
        if header is not None and is_word(header[0][0]):
            builds = is_macro_name(header[0][0]) and len(header[-3 if cpp else 2]) == 1
            builds = builds and named(header[-3 if cpp else 2][0][0])
            member = cpp and (header[1] in (scope["path"].rpartition("::")[2], "~" + scope["path"].rpartition("::")[2])
                              or header[0][0] == "operator" or header[4])
            if not leading and not member:
                found["macro_calls"].append((header[0][0], line(header[0])))
            elif not builds or member:
                add_function(first, lead, part, header, None, None, False, scope, special, last)
                if handed:  # on_load may be defined below 'Hook hook(on_load);'
                    vexing.append((found["functions"][-1], handed, value_record(header[0], specifiers)))
            if not (leading and builds) or member:
                return
        declarators = list(declared(rest, typed, words, not valued, valued))
        written_type = [word for word in tops if word not in STORAGE | QUALIFIERS][:1]
        if typed and written_type and written_type[0] in function_types:
            for name, around in declarators:  # 'handler on_read;' declares a function
                if around.split()[-1:] == written_type and not set(around) & set("*&[("):
                    base = part[: part.index(declarators[0][0])]
                    header = (name, name[0], len(base), [], "", len(base)) if cpp else (name, len(base), [])
                    add_function(first, lead, base + [name], header, None, None, False, scope, None)
            declarators = [(name, around) for name, around in declarators if set(around) & set("*&[(")]
        if cpp and scope["owner"] is not None:
            listed = "statics" if "static" in specifiers else "fields"
            scope["owner"][listed] += [(name[0], kind_of, line(name)) for name, kind_of in declarators]
            scope["owner"][listed[:-1] + "_access"] += [scope["access"]] * len(declarators)
            return
        found["values"] += [value_record(name, specifiers) for name, _ in declarators]

    def old_style_body(lo, semi, hi):
        """Return (index after the parameter list, index of the body's brace) for an old-style definition
        whose first parameter declaration ends at token semi, or None.

        In 'int add(a, b) int a; long b; {' the list holds names alone and their declarations
        follow, one name in each at least, before the brace.
        """
        opened = next((index for index in range(lo, semi) if toks[index][0] == "("), None)
        if opened is None or opened == lo or not named(toks[opened - 1][0]) or is_macro_name(toks[opened - 1][0]):
            return None
        listed = [tok[0] for tok in toks[opened + 1 : forward[opened]]]
        names = set(listed[::2])
        if not names or forward[opened] + 1 >= semi or listed[1::2] != [","] * (len(listed) // 2):
            return None
        if not all(named(word) for word in names) or len(listed) % 2 == 0:
            return None
        index, left, seen = semi + 1, len(names) - 1, {tok[0] for tok in toks[forward[opened] + 1 : semi]}
        while index < hi:
            token = toks[index][0]
            if token == "{":
                return (forward[opened] + 1, index) if names <= seen else None
            if token in CLOSERS or token == "=" or (token == ";" and left == 0):
                return None
            left -= token == ";"
            seen.add(token)
            index = forward[index] + 1 if token in OPENERS else index + 1
        return None

    def macro_alone(lo, hi):
        """Return the index after a macro call that stands at lo as a statement of its own, or None.

        'G_DEFINE_TYPE(Order, order, G_TYPE_OBJECT)' on its line, with a declaration below it,
        is one. 'EXPORT(int)' above 'order_count(void) {' is not: it gives that function its
        type. Neither is 'add(a, b)' above 'int a, b;', the head of an old-style definition.
        Above 'TEST_CASE(order) {', a function a macro writes, a macro call stands alone; above
        'PRIVATE(load)(void)' it gives that function its type.
        """
        if lo + 1 >= hi or not named(toks[lo][0]) or toks[lo][0] in ATTRIBUTE_WORDS or toks[lo + 1][0] != "(":
            return None
        after = forward[lo + 1] + 1
        if after >= hi or line(toks[after]) == line(toks[after - 1]) or not is_word(toks[after][0]):
            return None
        if cpp and not is_macro_name(toks[lo][0]):
            end = annotated_end(after, hi)
            if toks[after][0] in TRAILING_WORDS or end > after and toks[end][0] in (";", "{", "=", ":"):
                return None  # 'Quiet(int line)' above 'const;', 'ABSL_ATTRIBUTE_COLD;' or 'LOCKS(mu) : count_(0)'
        if named(toks[after][0]) and after + 1 < hi and toks[after + 1][0] == "(":
            behind = forward[after + 1] + 1
            ends = ("(",) if is_macro_name(toks[after][0]) else ("{", ";", "(")  # 'PRIVATE(Read)(...)' or a body
            if behind < hi and toks[behind][0] in ends:
                return None
        semi = after
        while semi < hi and toks[semi][0] not in (";", "{"):
            semi = forward[semi] + 1 if toks[semi][0] in OPENERS else semi + 1
        if semi < hi and toks[semi][0] == ";" and old_style_body(lo, semi, hi) is not None:
            return None
        return after

    def mem_initializers(index, hi):
        """Return the index of the brace that opens a constructor's body, reading past the initialisers
        'count_(0), name_{name}' that begin at index."""
        while index < hi:
            while index < hi and (is_word(toks[index][0]) or toks[index][0] in ("::", ANGLE_OPEN)):
                index = forward[index] + 1 if toks[index][0] == ANGLE_OPEN else index + 1
            if index >= hi or toks[index][0] not in ("(", "{"):
                return index
            index = forward[index] + 1
            index += index < hi and toks[index][0] == "..."
            if index >= hi or toks[index][0] != ",":
                return index
            index += 1
        return index

    def open_namespace(head, index, close, scope):
        """Read the body of a namespace whose head is given, when it is one. Returns True when it was."""
        name = namespace_name([tok[0] for tok in head])
        if name is None:
            return False
        found["namespaces"].append({"name": name, "line": line(head[0]), "end": line(toks[close])})
        spaces.update(name.split("::"))
        space = "::".join(word for word in (scope["space"], name or "(anonymous)") if word)
        read_items(index + 1, close, {**scope, "space": space, "internal": scope["internal"] or not name})
        return True

    def read_item(lo, hi, lead, scope=None, first=None):
        """Read the declaration that begins at token lo; return the index after it.

        For C++, scope is where it stands (see read_items) and first the index of the token the
        declaration begins with, 'template' when one comes before lo.
        """
        scope, first = scope or root, toks[lo] if first is None else toks[first]
        index, assigned, header_end, init_end = lo, False, None, None
        while index < hi:
            token = toks[index][0]
            if token == "{" and index == lo:
                return forward[index] + 1  # a block left over from an #if branch, as in '#else {} #endif'
            if token == "{" and not assigned:
                close = forward[index]
                head = strip_attributes(toks[lo : header_end or init_end or index])
                spelled = [tok[0] for tok in head]
                if spelled == ["extern", '"']:
                    read_items(index + 1, close, scope)
                elif cpp and open_namespace(head, index, close, scope):
                    pass
                elif not cpp and spelled[:1] == ["namespace"] and len(spelled) <= 2:
                    read_items(index + 1, close)
                elif header_end is None and init_end is None and tag_keyword(head) is not None:
                    index = close + 1
                    continue
                else:
                    header = cpp_function_header(head, closing(head)) if cpp else function_header(head, closing(head))
                    if header is not None:
                        add_function(first, lead, head, header, index, close, header_end is not None, scope)
                        for opened in lambda_bodies(init_end, index) if init_end is not None else ():
                            more, placed = read_locals(opened + 1, forward[opened], [])  # 'func_([](int n) { ... })'
                            found["functions"][-1]["locals"] += more
                            found["functions"][-1]["placed"] += placed
                    elif cpp and head and (is_word(head[-1][0]) or head[-1][0] in ("]", ANGLE_CLOSE)):
                        # 'Store store{4};' makes a store
                        assigned, index = True, close + 1
                        continue
                return close + 1
            if token == ";" and header_end is None:
                old_style = None if assigned or cpp else old_style_body(lo, index, hi)
                if old_style is None:
                    add_declaration(first, lead, toks[lo:index], scope)
                    return index + 1
                header_end, index = old_style
                continue
            if cpp and token == ":" and not assigned and init_end is None and toks[index - 1][0] in (")", "noexcept"):
                if tag_keyword(strip_attributes(toks[lo:index])) is None:
                    init_end, index = index, mem_initializers(index + 1, hi)
                    continue
            assigned = assigned or (token == "=" and toks[index - 1][0] != "operator")
            index = forward[index] + 1 if token in OPENERS else index + 1
        return hi

    def constraint_end(index, hi):
        """Return the index after the constraint of a requires clause that begins at index: names such as
        'std::integral<T>' and bracketed expressions, joined by '&&' or '||'."""
        while index < hi:
            index = forward[index] + 1 if toks[index][0] == "(" else cpp_type_end(index, hi)
            joined = index + 1 < hi and toks[index][0] == toks[index + 1][0] and toks[index][0] in ("&", "|")
            if not joined:
                return index
            index += 2
        return index

    def apart(index):
        """True when a blank line or a directive stands between the token at index and the next one: a
        macro written so stands alone, as ABSL_NAMESPACE_BEGIN does above an empty line."""
        between = code[toks[index][2] : toks[index + 1][1]].split("\n")[1:-1]
        return any(not row.strip() or row.lstrip().startswith("#") for row in between)

    def access_label(index, hi):
        """Return (access, index after the label) for a C++ access label at index, else None: 'public:',
        and Qt's 'public slots:' and 'signals:'."""
        words = []
        while index < hi and is_word(toks[index][0]) and len(words) < 3:
            words.append(toks[index][0])
            index += 1
        if not words or index >= hi or toks[index][0] != ":" or (index + 1 < hi and toks[index + 1][0] == ":"):
            return None
        if words[0] in ACCESS and all(word in ACCESS or word in ("slots", "Q_SLOTS") for word in words):
            return words[0], index + 1
        return ("public", index + 1) if words in (["signals"], ["Q_SIGNALS"]) else None

    def read_items(lo, hi, scope=None):
        """Read every declaration between two token indexes.

        A macro call that stands alone directly above a declaration leads it: a comment above
        the macro documents the declaration, and the two stay together when a file is cut.

        In C++, scope says where the declarations stand: owner, the record of the class they are
        members of (None outside one) and path its qualified name; space, the namespaces around
        them; access, the access they have in their class, 'unknown' below a macro call that may
        write a label of its own; template, whether 'template <...>' stands before one; internal,
        whether they are in an unnamed namespace.
        """
        scope = scope or root
        index, lead, below, access = lo, None, 0, scope["access"]
        while index < hi:
            if toks[index][0] == ";":
                index += 1
                continue
            label = access_label(index, hi) if cpp and scope["owner"] is not None else None
            if label is not None:
                access, index = label
                continue
            if cpp and is_macro_name(toks[index][0]) and index + 1 < hi and toks[index + 1][0] not in ("(", "::"):
                following = toks[index + 1]
                later = line(following) > line(toks[index])
                opens = following[0] in LEADING_WORDS | TAGS or macro_alone(index + 1, hi) is not None
                in_class = scope["owner"] is not None
                alone = following[0] in ACCESS + ("}",) or (in_class and following[0] == ";") or apart(index)
                if alone or later and (in_class or opens):
                    found["macro_calls"].append((toks[index][0], line(toks[index])))  # Q_OBJECT, WARNING_POP
                    index, access = index + 1, "unknown" if scope["owner"] is not None else access
                    continue
            first = line(toks[index])
            if lead is not None and first > below:
                found["starts"].append(lead)
                lead = None
            alone = macro_alone(index, hi)
            if alone is not None:
                found["macro_calls"].append((toks[index][0], first))
                access = "unknown" if cpp and scope["owner"] is not None else access
                lead, below, index = first if lead is None else lead, line(toks[alone - 1]) + 1, alone
                continue
            found["starts"].append(first if lead is None else lead)
            item_scope, start = {**scope, "access": access, "template": False}, index
            while cpp and toks[index][0] == "template" and index + 1 < hi and toks[index + 1][0] == ANGLE_OPEN:
                item_scope["template"], index = True, forward[index + 1] + 1
            if cpp and item_scope["template"] and toks[index][0] == "requires":
                index = constraint_end(index + 1, hi)  # 'template <typename T> requires Small<T> void f(T);'
            if cpp and toks[start][0] in ("template", "extern") and toks[index][0] == "template":
                while index < hi and toks[index][0] != ";":  # an explicit instantiation: 'template class X<int>;'
                    index = forward[index] + 1 if toks[index][0] in OPENERS else index + 1
                index, lead = index + 1, None
                continue
            index, lead = read_item(index, hi, first if lead is None else lead, item_scope, start), None
        if lead is not None:
            found["starts"].append(lead)

    read_items(0, len(toks))
    made = [(function, value) for function, handed, value in vexing if names_values(handed, function["name"])]
    if made:  # 'Hook hook(on_load);' above the definition of on_load
        gone = {id(function) for function, _ in made}
        found["functions"] = [function for function in found["functions"] if id(function) not in gone]
        found["values"] = sorted(found["values"] + [value for _, value in made], key=lambda value: value["line"])
    return found
