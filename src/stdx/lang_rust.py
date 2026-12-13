"""Rust support: reads a file's items from its tokens, with the standard library alone.

An item begins with a keyword (fn, struct, enum, trait, impl, mod, use, const, static, type) and
its body is a balanced group, so scan() can walk a file without a grammar. It keeps a stack of the
groups it is inside, which tells a method from a free function and test code from the rest.
"""

import re
import tomllib
from collections import defaultdict

from . import cargo, pack_rust
from .inventory import file_role
from .lang_common import chunk_at, coverage, in_spans, tally
from .lang_python import _cycles
from .lexing import code_lines, code_tokens, line_of, line_starts, mask, tokens
from .util import est_tokens, k_prefixed, name_case, safe_read_text, split_lines

# question ids this module answers without a model
MEASURED = {"NAM-01", "NAM-02", "NAM-03", "NAM-04", "DOC-01", "DEP-05"} | pack_rust.MEASURED
# questions Rust itself settles: they are not asked, and no practice is reported for them
DECIDED = {
    "TYP-01": "Rust is statically typed: every parameter and return value has a declared type.",
    "TYP-05": "A Rust binding cannot be changed unless it is marked mut; immutability is the default.",
    "NAM-08": "A Rust item is private unless it is marked pub; there is no other marker.",
    "DEP-03": "A Rust module exports only the items it marks pub.",
    "STR-02": "Rust has no inheritance; behaviour is shared through traits.",
    "ERR-09": "Rust releases a value when its owner goes out of scope; there is no other way to write it.",
}
# a let or for that binds one plain name; a pattern (Some(x), Point { x }, path::CONST) is left alone
LET = re.compile(r"\blet\s+(?:mut\s+)?((?:r#)?[^\W\d]\w*)\b(?!\s*(?:::|[({!]))")
LET_TUPLE = re.compile(r"\blet\s*\(([^()=;]*)\)\s*(?::[^=;]*)?=")
FOR = re.compile(r"\bfor\s+(?:mut\s+)?((?:r#)?[^\W\d]\w*)\s+in\b")
# the first segments of a path that names something in the crate itself
OWN_PATHS = ("crate", "self", "super")
# a path into the crate written out where it is used, with no use declaration: crate::util::clamp(x)
OWN_PATH = re.compile(r"(?<![\w:])(?:crate|super)(?:::(?:r#)?[^\W\d]\w*)+")
# crates every Rust program has; which of their modules a file uses says nothing about the repo's design
STANDARD_CRATES = ("std", "core", "alloc")
# what one node of the import graph is: a module kept in a file of its own
GRAPH_UNIT = "files"
# the files a crate's module tree starts from, and the directories in which cargo builds every file as a crate
ROOT_FILES = ("lib.rs", "main.rs")
TARGET_DIRS = ("tests", "examples", "benches")

# a lifetime or a raw identifier is one token; -> and => are kept whole so their '>' closes nothing
CODE = re.compile(
    r"'(?:r#)?[^\W\d]\w*|r#[^\W\d]\w*|[^\W\d]\w*|\d[\w.]*|::|->|=>|!=|==|\.\.=|\.\.\.|\.\.|[^\s\w]"
)
WORD = re.compile(r"(?:r#)?[^\W\d]\w*\Z")
KEYWORDS = {
    "as", "async", "await", "break", "const", "continue", "crate", "dyn", "else", "enum", "extern", "false",
    "fn", "for", "if", "impl", "in", "let", "loop", "match", "mod", "move", "mut", "pub", "ref", "return",
    "self", "Self", "static", "struct", "super", "trait", "true", "type", "unsafe", "use", "where", "while",
}
# what may stand just before a keyword that begins an item; elsewhere 'impl' and 'const' are part of a type
ITEM_BEFORE = {None, ";", "}", "{", "]", ")", "pub", "unsafe", "default", "async", "const", "extern", '"'}
OPENERS = {"(": ")", "[": "]", "{": "}"}


def is_name(token):
    """True for an identifier that is not a keyword."""
    return WORD.match(token) is not None and token not in KEYWORDS


def pair_brackets(toks):
    """Return ({open index: close index}, {close index: open index}) for every bracket group."""
    forward, backward, stack = {}, {}, []
    for index, (token, _, _) in enumerate(toks):
        if token in OPENERS:
            stack.append(index)
        elif token in (")", "]", "}") and stack:
            opened = stack.pop()
            forward[opened], backward[index] = index, opened
    for opened in stack:  # a group the file never closes runs to its end
        forward[opened] = len(toks) - 1
    return forward, backward


def skip_angles(toks, index, forward):
    """Return the index just past the generics that open with '<' at toks[index]."""
    depth = 0
    while index < len(toks):
        token = toks[index][0]
        if token in OPENERS:
            index = forward.get(index, index)
        elif token == "<":
            depth += 1
        elif token == ">":
            depth -= 1
            if depth == 0:
                return index + 1
        elif token in (";", "{") and depth:
            return index  # not generics after all
        index += 1
    return index


def split_top(toks, angles=True):
    """Split a token list at the commas that are outside every bracket.

    With angles, a comma between '<' and '>' does not split either: that is right for types, where
    they hold generics, and wrong for expressions, where they compare and shift.
    """
    parts, current, angle, outer = [], [], 0, []
    for tok in toks:
        token = tok[0]
        if token in ("(", "[", "{"):
            outer.append(angle)  # inside brackets '<' may be an operator again, as in [u8; 1 << 4]
            angle = 0
        elif token in (")", "]", "}"):
            angle = outer.pop() if outer else 0
        elif angles and token == "<":
            angle += 1
        elif angles and token == ">":
            angle = max(0, angle - 1)
        if token == "," and not outer and angle == 0:
            parts.append(current)
            current = []
        else:
            current.append(tok)
    if current:
        parts.append(current)
    return parts


def join(toks):
    """Return the text of a token run without spaces, a literal standing as a pair of quotes."""
    return "".join('""' if token == '"' else token for token, _, _ in toks)


def strip_attributes(part):
    """Return a field, variant or parameter without its leading #[...] attributes and visibility."""
    index = 0
    while index < len(part):
        token = part[index][0]
        if token == "#":
            depth, index = 0, index + 1
            while index < len(part):
                depth += {"[": 1, "]": -1}.get(part[index][0], 0)
                index += 1
                if depth == 0:
                    break
        elif token == "pub":
            index += 1
            if index < len(part) and part[index][0] == "(":
                while index < len(part) and part[index][0] != ")":
                    index += 1
                index += 1
        else:
            break
    return part[index:]


def use_paths(toks, prefix=""):
    """Flatten the tree of a use declaration into its full paths; 'a::{b, c::*}' gives a::b and a::c::*."""
    paths = []
    for part in split_top(toks):
        names, index = [], 0
        while index < len(part) and part[index][0] != "{":
            token = part[index][0]
            if token == "as":
                break
            if token not in ("::",):
                names.append(token)
            index += 1
        head = "::".join([prefix] * bool(prefix) + names)
        if index < len(part) and part[index][0] == "{":
            depth, end = 0, index
            for end in range(index, len(part)):
                depth += {"{": 1, "}": -1}.get(part[end][0], 0)
                if depth == 0:
                    break
            paths += use_paths(part[index + 1 : end], head)
        elif names and names[-1] == "self":
            paths.append("::".join([prefix] * bool(prefix) + names[:-1]))
        elif names:
            paths.append(head)
    return paths


def scan(text):
    """Read one Rust file. Returns a dict:

      functions      [{name, line, end, vis, scope, params, typed_params, doc, doc_span, test, body, in_macro,
                     returns, qualifiers, attributes}]
                     scope is 'impl T', 'trait T', 'mod m', 'fn f' or ''; body is (start, end) offsets or None;
                     typed_params are [(name, type, line)] for the parameters that bind one name; doc_span is
                     the (first line, last line) of the documentation comments, or None
      types          [{name, kind, line, vis, doc, fields, variants, derives, attributes, test}]; kind is
                     struct, enum, union, trait or type; fields are [(name, type, line)]
      values         [{name, kind, line, vis, doc, test, mutable}]; kind is const or static
      mods           [{name, line, end, inline, test}]
      impls          [{target, trait, line, unsafe}]
      uses           [(path, line)]
      macros         [(name, line)]
      crate_attrs    the text of each #![...] at the top of the file; crate_attr_lines are their lines
      unsafe_blocks  [(line, how it is explained)]: 'marked' by a comment that says SAFETY within three
                     lines above, 'explained' by another comment on the line or the one above, or 'bare'
      toks           the code tokens the rest was read from, as stdx.lexing.code_tokens returns them
      test_spans     [(first line, last line)] of test modules and test functions
      starts         the first line of every item at the top level of the file
      inner_starts   the first line of every item inside an impl, a trait or a module
      header_end     the last line of the use declarations, external modules and crate attributes that
                     open the file; 0 when it opens with something else
      balanced       False when a bracket is never closed or closes nothing: the file is not valid Rust
    """
    toks = code_tokens(text, "rust", CODE)
    forward, backward = pair_brackets(toks)
    brackets = sum(1 for tok in toks if tok[0] in OPENERS or tok[0] in OPENERS.values())
    starts = line_starts(text)
    lines, code_only = split_lines(text), _blank_lines(text)
    doc_rows, safety_rows, comment_rows = _comment_rows(text, starts)
    found = {key: [] for key in ("functions", "types", "values", "mods", "impls", "uses", "macros")}
    found.update(crate_attrs=[], unsafe_blocks=[], test_spans=[], starts=[], balanced=brackets == 2 * len(backward))
    found.update(inner_starts=[], header_end=0, crate_attr_lines=[], toks=toks)
    stack = []  # (kind, name, close index, is test)
    header = {"open": True}  # until the first item that is not a use, an external module or a crate attribute

    def line(index):
        return line_of(starts, toks[min(index, len(toks) - 1)][1]) if toks else 1

    def token(index):
        return toks[index][0] if 0 <= index < len(toks) else None

    def item_head(index):
        """Return (visibility, qualifiers, attributes, first index) for the item whose keyword is at index."""
        qualifiers, at = set(), index - 1
        while token(at) in ("const", "async", "unsafe", "extern", '"', "default"):
            qualifiers.add(token(at))
            at -= 1
        vis = "private"
        if token(at) == ")" and token(backward.get(at, 0) - 1) == "pub":
            vis, at = "restricted", backward[at] - 2
        elif token(at) == "pub":
            vis, at = "pub", at - 1
        attributes = []
        while token(at) == "]" and token(backward.get(at, 0) - 1) == "#":
            attributes.insert(0, join(toks[backward[at] + 1 : at]))
            at = backward[at] - 2
        return vis, qualifiers, attributes, at + 1

    def documented(first, attributes):
        """True when a documentation comment sits directly above the item that starts at token first."""
        top = line(first)
        if any(row in doc_rows for row in range(top, line(first) + 1)) or any(a.startswith("doc") for a in attributes):
            return True
        while top > 1 and lines[top - 2].strip() and not code_only[top - 2].strip():
            top -= 1
            if top in doc_rows:
                return True
        return False

    def doc_span(first, index):
        """Return (first line, last line) of the documentation comments of the item whose keyword is at index."""
        top = line(first)
        while top > 1 and lines[top - 2].strip() and not code_only[top - 2].strip():
            top -= 1
        rows = [row for row in range(top, line(index) + 1) if row in doc_rows]
        return (rows[0], rows[-1]) if rows else None

    def is_test_attribute(attributes):
        return any(a.split("(")[0].split("::")[-1] == "test" for a in attributes)

    def is_test_config(attributes):
        return any(a.startswith("cfg(") and "test" in a and "not(test)" not in a for a in attributes)

    def in_test():
        return any(frame[3] for frame in stack)

    def scope():
        named = [frame for frame in stack if frame[0] in ("impl", "trait", "mod", "fn")]
        return f"{named[-1][0]} {named[-1][1]}" if named else ""

    def top_level():
        return not stack

    def note_start(first, header_last=None):
        """Record where an item begins: at the top level of the file, or inside an impl, a trait or a module.

        header_last is the last token of an item that belongs to the file's header, which is the
        run of use declarations, modules kept in other files and crate attributes at its top.
        """
        if stack:
            if all(frame[0] in ("impl", "trait", "mod") for frame in stack):
                found["inner_starts"].append(line(first))
            return
        found["starts"].append(line(first))
        if header_last is None:
            header["open"] = False
        elif header["open"]:
            found["header_end"] = line(header_last)

    def body_after(index):
        """Return the index of the '{' or ';' that follows an item's header starting at index."""
        while index < len(toks) and token(index) not in ("{", ";"):
            index = forward[index] + 1 if token(index) in ("(", "[") and index in forward else index + 1
        return index

    def read_fields(first, last):
        fields = []
        for part in split_top(toks[first:last]):
            part = strip_attributes(part)
            if len(part) >= 3 and is_name(part[0][0]) and part[1][0] == ":":
                fields.append((part[0][0], join(part[2:]), line_of(starts, part[0][1])))
        return fields

    def read_function(index):
        """Record the function whose 'fn' is at toks[index]; return the index to go on from."""
        vis, qualifiers, attributes, first = item_head(index)
        name, at = token(index + 1), index + 2
        if token(at) == "<":
            at = skip_angles(toks, at, forward)
        if token(at) != "(" or at not in forward:
            return index + 1
        close = forward[at]
        params, typed_params = [], []
        for part in split_top(toks[at + 1 : close]):
            part = strip_attributes(part)
            colon = next((i for i, tok in enumerate(part) if tok[0] == ":"), len(part))
            pattern = [tok for tok in part[:colon] if tok[0] not in ("mut", "ref", "&") and tok[0][:1] != "'"]
            if pattern and pattern[0][0] == "self":
                params.append("self")
            elif len(pattern) == 1 and is_name(pattern[0][0]):
                params.append(pattern[0][0])
                typed_params.append((pattern[0][0], join(part[colon + 1 :]), line_of(starts, pattern[0][1])))
            elif part:
                params.append("_")
        end = body_after(close + 1)
        returns = join(toks[close + 1 : end])
        returns = returns[2:].split("where")[0] if returns.startswith("->") else ""
        test = is_test_attribute(attributes) or in_test()
        has_body = token(end) == "{" and end in forward
        last = forward[end] if has_body else end
        found["functions"].append(
            {
                "name": name,
                "line": line(index),
                "end": line(last),
                "vis": vis,
                "scope": scope(),
                "params": params,
                "typed_params": typed_params,
                "doc": documented(first, attributes),
                "doc_span": doc_span(first, index),
                "test": test,
                "body": (toks[end][1], toks[last][2]) if has_body else None,
                "in_macro": any(frame[0] == "macro" for frame in stack),
                "returns": returns,
                "qualifiers": qualifiers,
                "attributes": attributes,
            }
        )
        note_start(first)
        if is_test_attribute(attributes) and has_body:
            found["test_spans"].append((line(first), line(last)))
        if has_body:
            stack.append(("fn", name, last, is_test_attribute(attributes)))
            return end + 1
        return end + 1

    def read_type(index, kind):
        vis, _, attributes, first = item_head(index)
        name, at = token(index + 1), index + 2
        if token(at) == "<":
            at = skip_angles(toks, at, forward)
        fields, variants = [], []
        end = at if token(at) == "(" else body_after(at)
        if kind in ("struct", "union") and token(end) == "{" and end in forward:
            fields = read_fields(end + 1, forward[end])
        elif kind == "enum" and token(end) == "{" and end in forward:
            for part in split_top(toks[end + 1 : forward[end]], angles=False):  # a variant may be 'A = 1 << 2'
                part = strip_attributes(part)
                if part and is_name(part[0][0]):
                    variants.append(part[0][0])
        derives = [name_ for a in attributes if a.startswith("derive(") for name_ in a[7:-1].split(",") if name_]
        found["types"].append(
            {
                "name": name,
                "kind": kind,
                "line": line(index + 1),
                "vis": vis,
                "doc": documented(first, attributes),
                "fields": fields,
                "variants": variants,
                "derives": [d.split("::")[-1] for d in derives],
                "derive_attributes": sum(1 for a in attributes if a.startswith("derive(")),
                "attributes": attributes,
                "test": in_test(),
            }
        )
        note_start(first)
        if kind == "trait" and token(end) == "{" and end in forward:
            stack.append(("trait", name, forward[end], False))
            return end + 1
        if token(end) in ("{", "(") and end in forward:
            return forward[end] + 1
        return end + 1

    def read_impl(index):
        _, qualifiers, _, first = item_head(index)
        at = index + 1
        if token(at) == "<":
            at = skip_angles(toks, at, forward)
        end, depth, split_at = at, 0, None
        while end < len(toks) and not (token(end) in ("{", ";") and depth <= 0):
            if token(end) in ("(", "[", "{") and end in forward:  # a '{' here is a const argument: Foo<{ N }>
                end = forward[end]
            elif token(end) == "<":
                depth += 1
            elif token(end) == ">":
                depth -= 1
            elif token(end) == "for" and depth == 0 and split_at is None and token(end + 1) != "<":
                split_at = end
            elif token(end) == "where" and depth == 0:
                depth = -99  # the where clause may hold 'for<...>'; nothing after it names the type
                where = end
                end = body_after(end)
                header = toks[at:where]
                break
            end += 1
        else:
            header = toks[at:end]
        trait_part = header[: split_at - at] if split_at is not None else []
        type_part = header[split_at - at + 1 :] if split_at is not None else header
        found["impls"].append(
            {
                "target": _last_segment(type_part),
                "trait": _last_segment(trait_part, plain=True),
                "line": line(index),
                "unsafe": "unsafe" in qualifiers,
            }
        )
        note_start(first)
        if token(end) == "{" and end in forward:
            stack.append(("impl", found["impls"][-1]["target"], forward[end], False))
        return end + 1

    def read_value(index, kind):
        vis, _, attributes, first = item_head(index)
        at = index + 2 if token(index + 1) == "mut" else index + 1
        if (is_name(token(at)) or token(at) == "_") and token(at + 1) == ":":
            if token(at) != "_":
                found["values"].append(
                    {
                        "name": token(at),
                        "kind": kind,
                        "line": line(at),
                        "vis": vis,
                        "doc": documented(first, attributes),
                        "test": in_test(),
                        "mutable": token(index + 1) == "mut",
                    }
                )
            note_start(first)
        return index + 1

    index = 0
    while index < len(toks):
        while stack and index > stack[-1][2]:
            stack.pop()
        word, before, following = token(index), token(index - 1), token(index + 1)
        if any(frame[0] == "macro" for frame in stack) and word not in ("fn", "{", "!"):
            # the tokens handed to a macro need not be Rust: 'struct enum identifier' is a list of words
            # to serde. Only a function, whose shape is unmistakable, is read inside a macro call.
            index += 1
        elif word == "#" and following == "!" and token(index + 2) == "[" and index + 2 in forward:
            if top_level():
                found["crate_attrs"].append(join(toks[index + 3 : forward[index + 2]]))
                found["crate_attr_lines"].append(line(index))
                if header["open"]:
                    found["header_end"] = line(forward[index + 2])
            index = forward[index + 2] + 1
        elif word == "fn" and following is not None and (is_name(following) or following.startswith("r#")):
            index = read_function(index)
        elif word in ("struct", "enum", "trait") and before != "::" and following and is_name(following):
            index = read_type(index, word)
        elif word == "union" and following and is_name(following) and token(index + 2) in ("{", "<", "where"):
            index = read_type(index, "union")
        elif word == "type" and following and is_name(following) and before in ITEM_BEFORE:
            if not any(frame[0] in ("impl", "trait") for frame in stack[-1:]):
                vis, _, attributes, first = item_head(index)
                found["types"].append(
                    {
                        "name": following,
                        "kind": "type",
                        "line": line(index + 1),
                        "vis": vis,
                        "doc": documented(first, attributes),
                        "fields": [],
                        "variants": [],
                        "derives": [],
                        "derive_attributes": 0,
                        "attributes": attributes,
                        "test": in_test(),
                    }
                )
                note_start(first)
            index += 2
        elif word == "impl" and before in ITEM_BEFORE and before not in (")", "const", "async", "extern", '"'):
            index = read_impl(index)
        elif word == "mod" and following and is_name(following) and token(index + 2) in ("{", ";"):
            _, _, attributes, first = item_head(index)
            inline, test = token(index + 2) == "{", is_test_config(attributes)
            end = line(forward[index + 2]) if inline and index + 2 in forward else line(index + 2)
            found["mods"].append(
                {"name": following, "line": line(index + 1), "end": end, "inline": inline, "test": test}
            )
            note_start(first, None if inline else index + 2)
            if inline and index + 2 in forward:
                stack.append(("mod", following, forward[index + 2], test))
                if test:
                    found["test_spans"].append((line(first), line(forward[index + 2])))
            index += 3
        elif word == "use" and before in ITEM_BEFORE:
            end = index + 1
            while end < len(toks) and token(end) != ";":
                end += 1
            note_start(item_head(index)[3], end)
            found["uses"] += [(path, line(index)) for path in use_paths(toks[index + 1 : end])]
            index = end + 1
        elif word == "extern" and following == "crate" and before in ITEM_BEFORE:
            end = index + 2
            while end < len(toks) and token(end) != ";":
                end += 1
            note_start(item_head(index)[3], end)
            index = end + 1
        elif word in ("const", "static") and before in ITEM_BEFORE and before not in ("const", "async"):
            index = read_value(index, word)
        elif word == "macro_rules" and following == "!" and is_name(token(index + 2) or ""):
            found["macros"].append((token(index + 2), line(index + 2)))
            note_start(item_head(index)[3])
            group = index + 3
            if group in forward:
                stack.append(("macro", token(index + 2), forward[group], False))
            index = group + 1
        elif word == "!" and WORD.match(before or "") and following in OPENERS and index + 1 in forward:
            stack.append(("macro", before, forward[index + 1], False))
            index += 2
        elif word == "unsafe" and following == "{":
            row = line(index)
            marked = any(r in safety_rows for r in range(row - 3, row + 1))
            explained = row in comment_rows or row - 1 in comment_rows
            found["unsafe_blocks"].append((row, "marked" if marked else "explained" if explained else "bare"))
            index += 1
        elif word == "{" and index in forward:
            stack.append(("block", "", forward[index], False))
            index += 1
        else:
            index += 1
    return found


def _last_segment(toks, plain=False):
    """Return the name a type path ends in: Foo for a::b::Foo<T> and for &mut Foo, '' for a slice or tuple.

    plain is for a trait path, which is always a path.
    """
    words = [tok[0] for tok in toks if tok[0] not in ("&", "mut", "!", "?") and not tok[0].startswith("'")]
    if not words or (not plain and words[0] in ("[", "(", "dyn", "fn", "*", "impl", "<")):
        return ""
    name = ""
    for word in words:
        if word == "<":
            break
        if WORD.match(word) and word not in ("dyn", "const", "unsafe", "for"):
            name = word
    return name


def _blank_lines(text):
    """Return the file's lines with comments and literals blanked."""
    out, pos = [], 0
    for _, start, end in tokens(text, "rust"):
        out.append(text[pos:start])
        out.append("".join(char if char in "\n\r" else " " for char in text[start:end]))
        pos = end
    out.append(text[pos:])
    return split_lines("".join(out))


def _comment_rows(text, starts):
    """Return three sets of line numbers: those an outer documentation comment covers, those of a
    comment that argues safety, and those of any comment."""
    doc_rows, safety_rows, comment_rows = set(), set(), set()
    for kind, start, end in tokens(text, "rust"):
        body = text[start:end]
        rows = range(line_of(starts, start), line_of(starts, max(start, end - 1)) + 1)
        if kind == "doc" and not body.startswith(("//!", "/*!")):
            doc_rows.update(rows)
        if kind in ("comment", "doc"):
            comment_rows.update(rows)
            if re.search(r"(?i)\bsafety\b", body):
                safety_rows.update(rows)
    return doc_rows, safety_rows, comment_rows


def name_style(name):
    """Classify a Rust name as util.name_case does, reading a raw identifier (r#type) as its bare word."""
    return name_case(name.removeprefix("r#"))


def is_foreign(function):
    """True for a function whose name another language's interface decides: declared in an extern
    block, or exported with extern or #[no_mangle]."""
    declared_only = function["body"] is None and not function["scope"].startswith("trait ")
    return declared_only or "extern" in function["qualifiers"] or "no_mangle" in function["attributes"]


def local_names(code, starts, found):
    """Yield (name, line) for the parameters and the let and for bindings outside test code.

    A capitalised word after let is read as a pattern that names a constant or a variant, not as a
    new variable, because that is what it nearly always is.
    """
    spans = found["test_spans"]
    for function in found["functions"]:
        if not function["test"] and not is_foreign(function):
            for name, _, line in function["typed_params"]:
                yield name, line
    for pattern in (LET, FOR):
        for match in pattern.finditer(code):
            name, line = match.group(1), line_of(starts, match.start(1))
            if is_name(name) and not name[:1].isupper() and not in_spans(line, spans):
                yield name, line
    for match in LET_TUPLE.finditer(code):
        line = line_of(starts, match.start(1))
        for part in match.group(1).split(","):
            name = part.replace("mut ", "").replace("ref ", "").strip()
            if is_name(name) and not name[:1].isupper() and not in_spans(line, spans):
                yield name, line


def type_style(name):
    """Classify a type name: PascalCase, snake_case or other. A lone capitalised word is PascalCase."""
    bare = name.removeprefix("r#").strip("_")
    if "_" in bare:
        return "snake_case" if bare.islower() else "other"
    return "snake_case" if bare.islower() else "PascalCase" if bare[:1].isupper() else "other"


def constant_style(name):
    """Classify a constant's name: UPPER_SNAKE, kPascalCase (kMaxRows), same_as_variables or other."""
    bare = name.removeprefix("r#").strip("_")
    if bare.upper() == bare and bare.lower() != bare:
        return "UPPER_SNAKE"
    if k_prefixed(bare):
        return "kPascalCase"
    return "same_as_variables" if bare.lower() == bare else "other"


def public_functions(found):
    """Return the functions a crate's users can call: those marked pub and the methods of a pub trait."""
    traits = [kind for kind in found["types"] if kind["kind"] == "trait" and kind["vis"] == "pub"]
    public_traits = {f"trait {kind['name']}" for kind in traits}
    return [
        function
        for function in found["functions"]
        if not function["test"] and (function["vis"] == "pub" or function["scope"] in public_traits)
    ]


def relative_to_file(path, line, found):
    """Return a use path as the file's own module would write it, or '' for one that stays in the file.

    A use inside an inline module is rewritten so that self and super count from the file: in
    'mod tests { use super::helper; }' the path names something in this file, not in its parent.
    A first segment that is a module declared in this file is a path through self.
    """
    inside = [m["name"] for m in found["mods"] if m["inline"] and m["line"] <= line <= m["end"]]
    parts = path.split("::")
    if parts[0] == "self":
        parts = ["self"] + inside + parts[1:]
    elif parts[0] == "super":
        while parts and parts[0] == "super" and inside:
            parts, inside = parts[1:], inside[:-1]
        if not parts or parts[0] != "super":
            parts = ["self"] + inside + parts
    elif parts[0] in {m["name"] for m in found["mods"]} | {kind["name"] for kind in found["types"]}:
        parts = ["self"] + parts  # 'use Kind::*' brings in the variants of an enum of this file
    elsewhere = {m["name"] for m in found["mods"] if not m["inline"]}
    if parts[0] == "self" and (len(parts) < 2 or parts[1] not in elsewhere):
        return ""  # everything self names, other than a module kept in its own file, is in this file
    return "::".join(parts)


def module_of(path):
    """Return a use path cut down to the module it reaches into: crate::read for crate::read::Fused.

    Modules are written in lower case and types with a capital, so the path ends before the first
    capitalised segment or '*'. A path that ends in a function keeps the function; the module
    graph looks for the longest module it can find at the front of the path, so that is harmless.
    """
    parts = path.split("::")
    kept = next((i for i, part in enumerate(parts) if part[:1].isupper() or part == "*"), len(parts))
    return "::".join(parts[: max(kept, 1)])


def imports(found, code, starts):
    """Return the modules a file uses, test code left out.

    A path is cut down to its module and written as the file's own module would write it. Paths
    into the crate that are spelled out in the code, with no use declaration, count as well. The
    standard crates are cut to their name.
    """
    used = [(path, line) for path, line in found["uses"]]
    used += [(match.group(), line_of(starts, match.start())) for match in OWN_PATH.finditer(code)]
    out = set()
    for path, line in used:
        own = "" if in_spans(line, found["test_spans"]) else relative_to_file(path, line, found)
        if own:
            out.add(own.split("::")[0] if own.split("::")[0] in STANDARD_CRATES else module_of(own))
    return sorted(out)


def outline_symbols(found):
    """Return one short line per module, type, trait implementation and function, for the repo outline.

    What draws a module's boundary comes first: its traits, then its other types.
    """
    live = [kind for kind in found["types"] if not kind["test"]]
    symbols = [f"mod {m['name']}" for m in found["mods"] if not m["test"]]
    for wanted in (True, False):
        for kind in live:
            if (kind["kind"] == "trait") == wanted:
                symbols.append(f"{'pub ' if kind['vis'] == 'pub' else ''}{kind['kind']} {kind['name']}")
    spans = found["test_spans"]
    symbols += [
        f"impl {block['trait']} for {block['target']}"
        for block in found["impls"]
        if block["trait"] and block["target"] and not in_spans(block["line"], spans)
    ]
    for function in found["functions"]:
        if function["test"] or function["in_macro"]:
            continue
        owner = function["scope"].partition(" ")
        if owner[0] in ("", "mod"):
            symbols.append(f"fn {function['name']}({', '.join(function['params'])})")
        elif owner[0] == "impl" and function["vis"] == "pub":
            symbols.append(f"fn {owner[2]}::{function['name']}({', '.join(function['params'])})")
    return list(dict.fromkeys(symbols))


def measure(text, path=""):
    """Measure one Rust file. Returns None for a file whose brackets do not pair, else a dict with:

      answers         [(question id, option, line, anchor)]
      function_lines  the length in lines of every function that has a body
      symbols         one line per declaration, for the repo outline
      imports         what the file uses from other modules and crates

    Names are judged in code that is not test code and whose names the team chose: a function
    declared for another language's interface keeps that interface's name.
    """
    found = scan(text)
    if not found["balanced"]:
        return None
    code, starts = mask(text, "rust"), line_starts(text)
    see, answers = tally()
    for function in found["functions"]:
        style = name_style(function["name"])
        if not function["test"] and not is_foreign(function) and style != "neutral":
            option = style if style in ("snake_case", "camelCase", "PascalCase") else "other"
            see("NAM-01", option, function["line"], function["name"])
    for name, line in local_names(code, starts, found):
        style = name_style(name)
        if len(name.strip("_")) > 1 and style != "neutral":
            see("NAM-02", style if style in ("snake_case", "camelCase") else "other", line, name)
    for kind in found["types"]:
        if not kind["test"] and "repr(C)" not in kind["attributes"]:
            see("NAM-03", type_style(kind["name"]), kind["line"], kind["name"])
    for value in found["values"]:
        if not value["test"]:
            see("NAM-04", constant_style(value["name"]), value["line"], value["name"])
    public = public_functions(found)
    documented = [(f["line"], f["name"]) for f in public if f["doc"]]
    found_answers = answers() + coverage("DOC-01", [(f["line"], f["name"]) for f in public], documented)
    tests_here = [m for m in found["mods"] if m["test"] and m["inline"]]
    if tests_here and file_role(path, "rust") != "test":
        found_answers.append(("TST-01", "in_source_file", tests_here[0]["line"], f"mod {tests_here[0]['name']}"))
    foreign = {(f["line"], f["name"]) for f in found["functions"] if is_foreign(f)}
    idioms = pack_rust.measure(found, code, text, starts, path, {(f["line"], f["name"]) for f in public}, foreign)
    return {
        "answers": found_answers + idioms,
        "function_lines": [f["end"] - f["line"] + 1 for f in found["functions"] if f["body"]],
        "symbols": outline_symbols(found),
        "imports": imports(found, code, starts),
    }


def plain_file_name(path):
    """Return the path as it is: cargo gives no file-name ending a meaning that hides a team's choice."""
    return path


def comment_top(lines, code, line):
    """Return the first line of the comment block that sits directly above an item's first line."""
    while line > 1 and lines[line - 2].strip() and not code[line - 2].strip():
        line -= 1
    return line


def module_spans(found, lines, code):
    """Return the (first line, last line) of each test module at the top level of a file, comment included."""
    tops = set(found["starts"])
    spans = [(first, last) for first, last in found["test_spans"] if first in tops]
    modules = {m["end"] for m in found["mods"] if m["test"] and m["inline"]}
    return [(comment_top(lines, code, first), last) for first, last in spans if last in modules]


def test_spans(text):
    """Return the (first line, last line) spans of the test modules written inside a source file.

    Only a #[cfg(test)] module at the top level of the file counts. A lone #[test] function among
    other code stays with that code: cutting it out would leave a unit of a few lines.
    """
    return module_spans(scan(text), split_lines(text), code_lines(text, "rust"))


def chunk(text, max_tokens):
    """Split a large Rust file at its items.

    Returns (header_end, spans). The header is the use declarations, external modules and crate
    attributes that open the file, capped at 60 lines; it is shown again above every later chunk.
    A chunk starts at an item's documentation comment or first attribute. An impl, trait or module
    too large for one chunk is cut at the items inside it, so a chunk never starts inside a function
    unless one function is larger than a chunk. A test module never shares a chunk with other code.
    """
    found, lines, code = scan(text), split_lines(text), code_lines(text, "rust")
    header_end = min(found["header_end"], 60)
    tops = sorted({comment_top(lines, code, line) for line in found["starts"]})
    cuts, hard = set(tops), set()
    for index, first in enumerate(tops):
        last = tops[index + 1] - 1 if index + 1 < len(tops) else len(lines)
        if sum(est_tokens(row) for row in lines[first - 1 : last]) > max_tokens:
            cuts.update(comment_top(lines, code, line) for line in found["inner_starts"] if first < line <= last)
    for first, last in module_spans(found, lines, code):
        hard.add(first)
        hard.update(top for top in tops if top > last)
    return header_end, chunk_at(lines, header_end, sorted(cuts), max_tokens, hard)


def module_trees(paths):
    """Return {path: (tree root, module path)} for the repo's Rust files.

    The tree root is the directory a crate's modules are counted from: the nearest directory above
    the file that holds lib.rs or main.rs. In src/bin and in a tests, examples or benches directory
    outside any such tree, cargo builds each file as a crate of its own; those files get the empty
    module path, and the modules below them are counted from that directory. The module path is a
    tuple of names: ('hir', 'print') for src/hir/print.rs and for src/hir/print/mod.rs.
    """
    by_dir = defaultdict(set)
    for path in paths:
        folder, _, name = path.rpartition("/")
        by_dir[folder].add(name)
    placed = {}
    for path in paths:
        folder, _, name = path.rpartition("/")
        parts = folder.split("/") if folder else []
        depths = range(len(parts), -1, -1)
        binaries = next((d for d in depths if d >= 2 and parts[d - 2 : d] == ["src", "bin"]), None)
        crate = next((d for d in depths if by_dir["/".join(parts[:d])] & set(ROOT_FILES)), None)
        target = next((d for d in depths if d and parts[d - 1] in TARGET_DIRS), None)
        if binaries is not None and (crate is None or crate < binaries):
            crate, target = None, binaries
        root = crate if crate is not None else target if target is not None else len(parts)
        own_crate = crate is None and target is not None and root == len(parts)
        named = [] if name in ("mod.rs",) + ROOT_FILES or own_crate else [name[:-3]]
        placed[path] = ("/".join(parts[:root]), tuple(parts[root:] + named))
    return placed


def crate_names(root, paths):
    """Return {crate name: tree root} for the library crates of the repo, read from their Cargo.toml.

    A library crate is a directory with a lib.rs; its manifest lies beside it or one directory up.
    The name is the one other crates write in a path: the package name with '-' turned into '_',
    or the name the [lib] table gives.
    """
    names = {}
    for tree in sorted(path.rpartition("/")[0] for path in paths if path.rpartition("/")[2] == "lib.rs"):
        for folder in dict.fromkeys((tree, tree.rpartition("/")[0])):
            text = safe_read_text(root, f"{folder}/Cargo.toml".lstrip("/"))
            if text is None:
                continue
            try:
                manifest = tomllib.loads(text)
            except tomllib.TOMLDecodeError:
                break
            name = manifest.get("lib", {}).get("name") or manifest.get("package", {}).get("name")
            if isinstance(name, str):
                names.setdefault(name.replace("-", "_"), tree)
            break
    return names


def import_graph(file_imports, crates):
    """Resolve what each Rust file uses to the repo's own module files.

    file_imports maps a file to the paths measure() reports; crates maps a library crate's name to
    its tree root. Returns (edges, cycles): edges maps each file to the files it uses. A path is
    followed to the longest module that has a file of its own, so crate::hir::print::Printer leads
    to src/hir/print.rs, and crate::Error to the crate's root file. Rust allows modules to use each
    other in a circle; a cycle here is a fact about the design, not an error.
    """
    trees = module_trees(sorted(file_imports))
    modules = {}
    for path, place in sorted(trees.items()):
        own_crate = not place[1] and not path.endswith(("/mod.rs", "/lib.rs", "/main.rs", "lib.rs", "main.rs"))
        if not own_crate:
            modules.setdefault(place, path)
    edges = {path: set() for path in file_imports}
    for path, used in file_imports.items():
        tree, here = trees[path]
        for name in used:
            parts = name.split("::")
            if parts[0] == "crate":
                home, wanted, least = tree, parts[1:], 0
            elif parts[0] == "self":
                home, wanted, least = tree, list(here) + parts[1:], len(here) + 1
            elif parts[0] == "super":
                ups = next((i for i, part in enumerate(parts) if part != "super"), len(parts))
                if ups > len(here):
                    continue
                home, wanted, least = tree, list(here[: len(here) - ups]) + parts[ups:], len(here) - ups
            elif parts[0] in crates:
                home, wanted, least = crates[parts[0]], parts[1:], 0
            else:
                continue
            for length in range(len(wanted), least - 1, -1):
                target = modules.get((home, tuple(wanted[:length])))
                if target:
                    if target != path:
                        edges[path].add(target)
                    break
    return edges, _cycles(edges)


def repo_graph(root, file_imports):
    """Return (edges, cycles) for the Rust files of the repo at root. See import_graph."""
    return import_graph(file_imports, crate_names(root, sorted(file_imports)))


def repo_answers(root, paths):
    """Answer the questions with one answer per crate. Returns [(path, question id, option, line, anchor)].

    The path is the file the answer was read from: a Cargo.toml, a crate's root file, or the file
    that holds a module. A member of a workspace that takes its versions from the workspace gives
    no pinning answer of its own; the workspace's manifest does.
    """
    out = []
    manifests = cargo.manifests(root, {p.rpartition("/")[0] for p in paths})
    for path, (text, manifest) in sorted(manifests.items()):
        out += cargo.pinning_answers(path, text, manifest)
    roots = {}
    for path in pack_rust.crate_roots(paths):
        text = safe_read_text(root, path)
        if text is not None:
            roots[path] = (text, scan(text))
    return out + pack_rust.repo_answers(paths, roots, manifests, cargo.lock_files(root))
