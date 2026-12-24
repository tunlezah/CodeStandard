"""Helpers that every language reader shares: counting observations and turning them into answers."""

import re
from collections import Counter, defaultdict

from .util import est_tokens, split_lines, window_chunks

MARKER = re.compile(r"\b(?:TODO|FIXME|HACK)\b|\bXXX(?=[:(\s])")
# what makes a marker traceable: a name in brackets, a handle, an issue number, a ticket key or a link
OWNED = re.compile(
    r"\b(?:TODO|FIXME|HACK|XXX)\([^)\n]+\)|@\w+|#\d+|https?://"
    r"|\b(?!(?:UTF|SHA|ISO|MD|AES|RSA|TLS|HTTP|RFC)-)[A-Z]{2,10}-\d{1,6}\b"
)
# a comment line that is only a rule, or a title between two rules: ==========, ---- Section ----
BANNER = re.compile(r"([=\-*#~_+])\1{7,}\Z|[=\-*#~]{3,}\s+\w.*?\s+[=\-*#~]{3,}\Z")
# is, has and the like as the first word of a name: isPaid, HasPrefix, can_retry, but not island
BOOLEAN_PREFIX = re.compile(
    r"(?i:is|has|have|can|should|was|will|did|does|allow|enable|disable|use|need|must)(?![a-z])"
)


def in_spans(line, spans):
    """True when the line lies inside one of the (first line, last line) spans."""
    return any(first <= line <= last for first, last in spans)


def report(counter, min_share=0.9):
    """Options worth reporting: the dominant one alone, or every option with a 10% share."""
    total = sum(counter.values())
    if not total:
        return []
    top, count = counter.most_common(1)[0]
    if count / total >= min_share:
        return [top]
    return [option for option, n in counter.most_common() if n / total >= 0.1]


def tally():
    """Return (see, answers) for collecting one file's observations.

    see(qid, option, line, anchor) records one observation. answers() returns
    [(qid, option, line, anchor)]: for each question the options worth reporting, each with the
    first line it was seen on.
    """
    counts, first = defaultdict(Counter), {}

    def see(qid, option, line, anchor):
        counts[qid][option] += 1
        first.setdefault((qid, option), (line, anchor))

    def answers():
        return [
            (qid, option) + first[(qid, option)] for qid, counter in counts.items() for option in report(counter)
        ]

    return see, answers


def coverage(qid, items, covered, options=("all_or_nearly_all", "some", "none")):
    """Answer a 'how many of them have it' question as [(qid, option, line, anchor)], or [] with no items.

    items and covered are [(line, name)]. Ninety percent counts as nearly all; the answer cites
    the first covered item, and 'none' cites no line.
    """
    if not items:
        return []
    share = len(covered) / len(items)
    if not covered:
        return [(qid, options[2], 0, "")]
    return [(qid, options[0] if share >= 0.9 else options[1], covered[0][0], covered[0][1])]


def chunk_at(lines, header_end, starts, max_tokens, hard=()):
    """Split a large file into (first line, last line) spans that begin at declarations.

    starts are the lines on which declarations begin, documentation included. Lines up to
    header_end are the file's header and are shown again above every later chunk. Declarations are
    packed into a chunk until it would pass max_tokens; one that is larger on its own is cut into
    plain line windows. A chunk always ends before a line in hard, whatever room is left in it:
    that keeps code of two kinds, such as a test module and the code it tests, in separate chunks.
    """
    cuts = sorted({line for line in starts if line > header_end + 1})
    spans, start, used = [], header_end + 1, 0
    for index, cut in enumerate([header_end + 1] + cuts):
        end = cuts[index] - 1 if index < len(cuts) else len(lines)
        cost = sum(est_tokens(line) for line in lines[cut - 1 : end])
        if used and (used + cost > max_tokens or cut in hard):
            spans.append((start, cut - 1))
            start, used = cut, 0
        used += cost
    if start <= len(lines):
        spans.append((start, len(lines)))
    final = []
    for first, last in spans:
        block = lines[first - 1 : last]
        if sum(est_tokens(line) for line in block) > max_tokens * 1.2:
            final += window_chunks(block, max_tokens, first=first)
        else:
            final.append((first, last))
    return final


def comment_rows(found_comments):
    """Yield (line number, text) for every line of every comment; found_comments is lexing.comments()."""
    for _, first, _, body in found_comments:
        for offset, row in enumerate(split_lines(body)):
            yield first + offset, row


def marker_answers(found_comments):
    """Answer DOC-07 from a file's comments: are TODO and FIXME markers traceable to someone or something?"""
    see, answers = tally()
    for line, row in comment_rows(found_comments):
        marker = MARKER.search(row)
        if marker:
            option = "with_owner_or_ticket" if OWNED.search(row, marker.start()) else "bare"
            see("DOC-07", option, line, row[marker.start() :].strip()[:40])
    return answers() or [("DOC-07", "none_present", 0, "")]


def banner_answers(found_comments, first_code_line):
    """Answer DOC-09 from a file's comments: do banner comments split the file into sections?

    A boxed licence above the first line of code is a header, not a section break, and is not counted.
    """
    for line, row in comment_rows(found_comments):
        words = row.strip().lstrip("/").strip()
        if words.startswith("*") and not BANNER.match(words):
            words = words.lstrip("*").strip()  # the star that leads a line of a block comment
        if line > first_code_line and BANNER.match(words.rstrip("/").strip()):
            return [("DOC-09", "used", line, row.strip()[:40])]
    return [("DOC-09", "not_used", 0, "")]


def suppression_answers(found_comments, pattern):
    """Answer SEC-06 from a file's comments: does a lint or safety suppression say why?

    pattern matches one suppression marker and names the text after it 'rest'. Two words of
    explanation after the marker count as a reason.
    """
    see, answers = tally()
    for line, row in comment_rows(found_comments):
        for match in pattern.finditer(row):
            reason = match.group("rest").strip(" \t/-:*")
            see("SEC-06", "with_reason" if len(reason.split()) >= 2 else "without_reason", line, match.group()[:40])
    return answers() or [("SEC-06", "no_suppressions", 0, "")]
