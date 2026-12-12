"""Rust support: reads a file's items from its tokens, with the standard library alone.

An item begins with a keyword (fn, struct, enum, trait, impl, mod, use, const, static, type) and
its body is a balanced group, so scan() can walk a file without a grammar. It keeps a stack of the
groups it is inside, which tells a method from a free function and test code from the rest.
"""

import re

from .lexing import code_tokens, line_of, line_starts, tokens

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

      functions      [{name, line, end, vis, scope, params, doc, test, body, in_macro, returns, qualifiers}]
                     scope is 'impl T', 'trait T', 'mod m', 'fn f' or ''; body is (start, end) offsets or None
      types          [{name, kind, line, vis, doc, fields, variants, derives, test}]; kind is struct, enum,
                     union, trait or type; fields are [(name, type, line)]
      values         [{name, kind, line, vis, doc}]; kind is const or static
      mods           [{name, line, inline, test}]
      impls          [{target, trait, line}]
      uses           [(path, line)]
      macros         [(name, line)]
      crate_attrs    the text of each #![...] at the top of the file
      unsafe_blocks  [(line, says why)]
      test_spans     [(first line, last line)] of test modules and test functions
      starts         the first line of every item at the top level of the file
    """
    toks = code_tokens(text, "rust", CODE)
    forward, backward = pair_brackets(toks)
    starts = line_starts(text)
    lines, code_only = text.splitlines(), _blank_lines(text)
    doc_rows, safety_rows = _comment_rows(text, starts)
    found = {key: [] for key in ("functions", "types", "values", "mods", "impls", "uses", "macros")}
    found.update(crate_attrs=[], unsafe_blocks=[], test_spans=[], starts=[])
    stack = []  # (kind, name, close index, is test)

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
        params = []
        for part in split_top(toks[at + 1 : close]):
            part = strip_attributes(part)
            colon = next((i for i, tok in enumerate(part) if tok[0] == ":"), len(part))
            pattern = [tok[0] for tok in part[:colon] if tok[0] not in ("mut", "ref", "&")]
            lifetime_free = [word for word in pattern if not word.startswith("'")]
            if lifetime_free == ["self"] or (lifetime_free and lifetime_free[0] == "self"):
                params.append("self")
            elif len(lifetime_free) == 1 and is_name(lifetime_free[0]):
                params.append(lifetime_free[0])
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
                "doc": documented(first, attributes),
                "test": test,
                "body": (toks[end][1], toks[last][2]) if has_body else None,
                "in_macro": any(frame[0] == "macro" for frame in stack),
                "returns": returns,
                "qualifiers": qualifiers,
            }
        )
        if top_level():
            found["starts"].append(line(first))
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
                "test": in_test(),
            }
        )
        if top_level():
            found["starts"].append(line(first))
        if kind == "trait" and token(end) == "{" and end in forward:
            stack.append(("trait", name, forward[end], False))
            return end + 1
        if token(end) in ("{", "(") and end in forward:
            return forward[end] + 1
        return end + 1

    def read_impl(index):
        _, _, _, first = item_head(index)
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
            {"target": _last_segment(type_part), "trait": _last_segment(trait_part, plain=True), "line": line(index)}
        )
        if top_level():
            found["starts"].append(line(first))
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
                    }
                )
            if top_level():
                found["starts"].append(line(first))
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
                        "test": in_test(),
                    }
                )
                if top_level():
                    found["starts"].append(line(first))
            index += 2
        elif word == "impl" and before in ITEM_BEFORE and before not in (")", "const", "async", "extern", '"'):
            index = read_impl(index)
        elif word == "mod" and following and is_name(following) and token(index + 2) in ("{", ";"):
            _, _, attributes, first = item_head(index)
            inline, test = token(index + 2) == "{", is_test_config(attributes)
            found["mods"].append({"name": following, "line": line(index + 1), "inline": inline, "test": test})
            if top_level():
                found["starts"].append(line(first))
            if inline and index + 2 in forward:
                stack.append(("mod", following, forward[index + 2], test))
                if test:
                    found["test_spans"].append((line(first), line(forward[index + 2])))
            index += 3
        elif word == "use" and before in ITEM_BEFORE:
            end = index + 1
            while end < len(toks) and token(end) != ";":
                end += 1
            if top_level():
                found["starts"].append(line(item_head(index)[3]))
            found["uses"] += [(path, line(index)) for path in use_paths(toks[index + 1 : end])]
            index = end + 1
        elif word in ("const", "static") and before in ITEM_BEFORE and before not in ("const", "async"):
            index = read_value(index, word)
        elif word == "macro_rules" and following == "!" and is_name(token(index + 2) or ""):
            found["macros"].append((token(index + 2), line(index + 2)))
            if top_level():
                found["starts"].append(line(item_head(index)[3]))
            group = index + 3
            if group in forward:
                stack.append(("macro", token(index + 2), forward[group], False))
            index = group + 1
        elif word == "!" and WORD.match(before or "") and following in OPENERS and index + 1 in forward:
            stack.append(("macro", before, forward[index + 1], False))
            index += 2
        elif word == "unsafe" and following == "{":
            row = line(index)
            found["unsafe_blocks"].append((row, any(r in safety_rows for r in range(row - 3, row + 1))))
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
    return "".join(out).splitlines()


def _comment_rows(text, starts):
    """Return (lines covered by an outer documentation comment, lines of a comment that argues safety)."""
    doc_rows, safety_rows = set(), set()
    for kind, start, end in tokens(text, "rust"):
        body = text[start:end]
        rows = range(line_of(starts, start), line_of(starts, max(start, end - 1)) + 1)
        if kind == "doc" and not body.startswith(("//!", "/*!")):
            doc_rows.update(rows)
        if kind in ("comment", "doc") and re.search(r"(?i)\bsafety\b", body):
            safety_rows.update(rows)
    return doc_rows, safety_rows
