"""Helpers that every language reader shares: counting observations and turning them into answers."""

from collections import Counter, defaultdict

from .util import est_tokens, window_chunks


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


def chunk_at(lines, header_end, starts, max_tokens):
    """Split a large file into (first line, last line) spans that begin at declarations.

    starts are the lines on which declarations begin, documentation included. Lines up to
    header_end are the file's header and are shown again above every later chunk. Declarations are
    packed into a chunk until it would pass max_tokens; one that is larger on its own is cut into
    plain line windows.
    """
    cuts = sorted({line for line in starts if line > header_end + 1})
    spans, start, used = [], header_end + 1, 0
    for index, cut in enumerate([header_end + 1] + cuts):
        end = cuts[index] - 1 if index < len(cuts) else len(lines)
        cost = sum(est_tokens(line) for line in lines[cut - 1 : end])
        if used and used + cost > max_tokens:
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
