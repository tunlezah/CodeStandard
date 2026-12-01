"""Parsers and validators for model output. Nothing a model writes is used before it passes here."""

import keyword
import re
from collections import Counter

NOTE_KINDS = {"practice", "avoid", "declared", "odd"}
JUDGEMENT = re.compile(
    r"\b(good|bad|clean|messy|nice|ugly|poor|great|well[- ]written|excellent|terrible|sloppy|elegant)\b", re.I
)
STANDALONE_NUMBER = re.compile(r"(?<![A-Za-z_\d])\d+(?![A-Za-z_\d])|%")
IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
STOP = set(keyword.kwlist) | {
    "this",
    "that",
    "with",
    "from",
    "such",
    "uses",
    "used",
    "code",
    "function",
    "functions",
    "self",
    "none",
    "true",
    "false",
    "return",
    "import",
    "class",
    "have",
    "each",
    "they",
    "them",
    "then",
    "when",
    "where",
    "which",
    "while",
    "into",
    "only",
    "also",
    "name",
    "names",
    "example",
    "cited",
}
BULLET = "-*\u2022 \t"
MIN_ANCHOR = 3
# words that appear on most lines of some language, so finding one proves nothing about the line
KEYWORDS = set(keyword.kwlist) | {
    "auto", "bool", "case", "catch", "char", "const", "default", "delete", "double", "enum", "extends", "extern",
    "false", "float", "func", "function", "goto", "impl", "implements", "inline", "int", "interface", "let", "long",
    "namespace", "new", "nil", "null", "package", "private", "protected", "pub", "public", "self", "short", "signed",
    "sizeof", "static", "struct", "switch", "template", "this", "throw", "throws", "true", "typedef", "union",
    "unsigned", "use", "var", "virtual", "void",
}


THINK_BLOCK = re.compile(r"<(think|thinking)>.*?</\1>", re.S | re.I)
THINK_CLOSE = re.compile(r".*</(?:think|thinking)>", re.S | re.I)
THINK_OPEN = re.compile(r"<(?:think|thinking)>.*", re.S | re.I)


def strip_reasoning(raw):
    """Return model output without its thinking text.

    Removes think blocks, anything before a closing think tag that has no opening tag (some servers
    drop the opening tag), and anything after an opening tag that is never closed (a cut-off answer).
    Lines that look like findings inside thinking text are drafts, not answers.
    """
    text = THINK_BLOCK.sub("", raw)
    text = THINK_CLOSE.sub("", text, count=1)
    return THINK_OPEN.sub("", text, count=1)


def _norm(text):
    return " ".join(text.split())


def meaningful_idents(text):
    """Identifier-like words that are specific enough to show a sentence refers to the code."""
    return {w for w in IDENT.findall(text) if w.lower() not in STOP}


def weak_anchor(anchor):
    """Why an anchor is too weak to tie an answer to a line, or None when it is worth checking."""
    wanted = _norm(anchor)
    if len(wanted) < MIN_ANCHOR:
        return "anchor too short"
    if not any(char.isalnum() for char in wanted):
        return "anchor has no letter or digit"
    if wanted in KEYWORDS:
        return "anchor is only a keyword"
    return None


def find_anchor(linemap, line, anchor):
    """Return the line where the anchor really is (the cited line or one either side), else None."""
    wanted = _norm(anchor)
    if weak_anchor(anchor):
        return None
    for candidate in (line, line - 1, line + 1):
        if candidate in linemap and wanted in _norm(linemap[candidate]):
            return candidate
    return None


def anchor_place(anchor, line, code_only_line):
    """Return where an anchor lies on its line: 'code', 'comment_or_string', or '' when it cannot be placed.

    code_only_line is the same line with comments and strings blanked, column for column. An anchor
    is 'comment_or_string' only when every place it occurs holds no code at all: then the answer
    rests on what a comment or a string says. An anchor that covers code and a string is 'code'.
    """
    pattern = r"\s*".join(re.escape(part) for part in anchor.split())
    spans = [match.span() for match in re.finditer(pattern, line)] if pattern else []
    if not spans:
        return ""
    in_code = any(code_only_line[start:end].strip() for start, end in spans)
    return "code" if in_code else "comment_or_string"


def parse_observe(raw, tags, questions, linemaps, max_notes=5):
    """Parse A and N lines from one observe call.

    tags      {"U1": unit}        the units shown in this call
    questions {question id: row}  the questions asked in this call
    linemaps  {"U1": {line: text}}

    Returns (answers, notes, rejects, missing). 'missing' lists (tag, question id) pairs that
    got no accepted answer; the caller retries those.
    """
    answers, notes, rejects = [], [], []
    seen, note_count = set(), Counter()
    for raw_line in strip_reasoning(raw).splitlines():
        line = raw_line.strip().lstrip(BULLET)
        if not line or line.startswith("```"):
            continue

        def reject(reason):
            rejects.append({"line": line[:300], "reason": reason})

        if line.startswith("A|"):
            fields = [f.strip() for f in line.split("|", 5)]
            if len(fields) < 4:
                reject("field count")
                continue
            fields += ["-"] * (6 - len(fields))
            _, tag, qid, option, where, anchor = fields
            tag, option = tag.upper(), option.rstrip("*")
            question = questions.get(qid)
            if tag not in tags:
                reject("unknown unit")
            elif question is None:
                reject("unknown question")
            elif option != "NA" and option not in question["options"]:
                reject("unknown option")
            else:
                found = 0
                if option != "NA" and option not in question["absent"]:
                    if not where.isdigit():
                        reject("missing line")
                        continue
                    if weak_anchor(anchor):
                        reject(weak_anchor(anchor))
                        continue
                    found = find_anchor(linemaps[tag], int(where), anchor)
                    if found is None:
                        reject("anchor not on line")
                        continue
                if (tag, qid, option) not in seen:
                    seen.add((tag, qid, option))
                    answers.append(
                        {"tag": tag, "qid": qid, "option": option, "line": found, "anchor": anchor if found else ""}
                    )
        elif line.startswith("N|"):
            fields = [f.strip() for f in line.split("|", 5)]
            if len(fields) != 6:
                reject("field count")
                continue
            _, tag, kind, where, text, anchor = fields
            tag, kind = tag.upper(), kind.lower()
            if tag not in tags:
                reject("unknown unit")
            elif kind not in NOTE_KINDS:
                reject("unknown note kind")
            elif not text or len(text.split()) > 40:
                reject("note text empty or too long")
            elif JUDGEMENT.search(text):
                reject("judgement word")
            elif weak_anchor(anchor):
                reject(weak_anchor(anchor))
            elif not where.isdigit() or find_anchor(linemaps[tag], int(where), anchor) is None:
                reject("anchor not on line")
            elif note_count[tag] >= max_notes:
                reject("too many notes")
            else:
                note_count[tag] += 1
                notes.append(
                    {
                        "tag": tag,
                        "kind": kind,
                        "line": find_anchor(linemaps[tag], int(where), anchor),
                        "text": text,
                        "anchor": anchor,
                    }
                )
        else:
            reject("not a finding line")
    covered = {(a["tag"], a["qid"]) for a in answers}
    missing = [(tag, qid) for tag in tags for qid in questions if (tag, qid) not in covered]
    return answers, notes, rejects, missing


def parse_cluster(raw, ids):
    """Parse C lines. Every id ends up in exactly one group; leftovers are put in MISC.

    Returns (groups, repaired) where groups is [(statement, [ids])] and repaired counts ids
    the model dropped or repeated.
    """
    known, used, groups, misc = set(ids), set(), [], []
    for raw_line in strip_reasoning(raw).splitlines():
        line = raw_line.strip().lstrip(BULLET)
        if not line.startswith("C|"):
            continue
        fields = line.split("|", 3)
        if len(fields) != 4:
            continue
        statement = fields[2].strip()
        members = [m.strip() for m in fields[3].replace(";", ",").split(",")]
        members = [m for m in members if m in known and m not in used]
        if not statement or not members:
            continue
        used.update(members)
        if statement.upper() == "MISC":
            misc += members
        else:
            groups.append((statement, members))
    dropped = [i for i in ids if i not in used]
    if misc or dropped:
        groups.append(("MISC", misc + dropped))
    return groups, len(dropped)


def parse_avoid_blocks(raw):
    """Parse CANDIDATE / BASIS / PATTERN / EXAMPLE blocks into dicts."""
    blocks, current = [], {}
    for raw_line in strip_reasoning(raw).splitlines() + [""]:
        match = re.match(r"\s*(CANDIDATE|BASIS|PATTERN|EXAMPLE):\s?(.*)", raw_line)
        if match:
            key = match.group(1).lower()
            if key == "candidate" and current:
                blocks.append(current)
                current = {}
            current[key] = match.group(2).rstrip()
        elif not raw_line.strip() and current:
            blocks.append(current)
            current = {}
    return [b for b in blocks if b.get("candidate") and b.get("pattern") and b.get("example")]


def pattern_problem(pattern, example):
    """Why a search pattern cannot be trusted, or None if it passes its self-test."""
    if len(pattern) > 256:
        return "pattern exceeds 256 characters"
    if re.search(r"\([^)]*[+*][^)]*\)[+*{]", pattern) or re.search(r"\([^)]*\|[^)]*\)[+*{]", pattern):
        return "nested or ambiguous repetition is blocked to limit regex runtime"
    if re.search(r"(?:\.\*|\.\+){2,}", pattern):
        return "repeated unbounded wildcards are blocked to limit regex runtime"
    try:
        regex = re.compile(pattern)
    except re.error as error:
        return f"does not compile: {error}"
    if regex.search(""):
        return "matches an empty line"
    if not regex.search(example):
        return "does not match its own example"
    return None


def parse_draft(raw, items, openings=None):
    """Parse R lines. items maps item id -> list of code lines shown for that item.

    openings optionally maps item id -> the words the rule sentence must start with. The words
    come from the rule's standing, so a majority practice cannot be worded as a universal one.

    Returns (rules, rejects) with rules = {item id: {"title", "rule", "detail"}}.
    """
    openings = openings or {}
    rules, rejects = {}, []
    for raw_line in strip_reasoning(raw).splitlines():
        line = raw_line.strip().lstrip(BULLET)
        if not line.startswith("R|"):
            continue

        def reject(reason):
            rejects.append({"line": line[:300], "reason": reason})

        fields = [f.strip() for f in line.split("|", 4)]
        if len(fields) != 5:
            reject("field count")
            continue
        _, item, title, rule, detail = fields
        if item not in items:
            reject("unknown item")
        elif item in rules:
            continue
        elif not title or not rule:
            reject("empty title or rule")
        elif len(title.split()) > 10 or len(rule.split()) > 45 or len(detail.split()) > 75:
            reject("too long")
        elif STANDALONE_NUMBER.search(rule) or STANDALONE_NUMBER.search(detail):
            reject("number in text")
        elif not rule.lower().startswith(openings.get(item, "").lower()):
            reject("rule does not open as told")
        else:
            code_words = meaningful_idents(" ".join(items[item]))
            if code_words and not (meaningful_idents(detail) & code_words):
                reject("detail does not refer to the code")
            else:
                rules[item] = {"title": title, "rule": rule, "detail": detail}
    return rules, rejects
