#!/usr/bin/env python3
"""Check stdx's lexers against the real toolchains, on any code you point it at.

    python3 tools/validate/check_tokens.py go   PATH...    needs the go command
    python3 tools/validate/check_tokens.py c    PATH...    needs clang (reads C and C++)
    python3 tools/validate/check_tokens.py rust PATH...    needs cargo and the proc-macro2 crate

For every source file under the paths it asks the toolchain's own tokenizer where the comments,
strings, character literals and (for Rust) lifetimes are, and compares that with stdx.lexing,
token for token. It prints how many files agree and the first differences, and exits 1 if any
file differs. Nothing in the files is compiled or run. This is a maintainer's check, not a part
of stdx: stdx itself reads these languages with the Python standard library alone.
"""

import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "src"))

from stdx.lexing import KINDS, RUST_TOKEN, line_of, nested_end, tokens  # noqa: E402

SUFFIXES = {
    "go": (".go",),
    "c": (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh"),
    "rust": (".rs",),
}
# what ends a line for the toolchains: no other character, though str.splitlines() knows more
NEWLINE = re.compile(r"\r\n|\r|\n")
# clang prints one token per row; a token that touches a backslash-newline also carries
# [UnClean='...'], its text as written, which spans lines
CLANG_ROW = re.compile(
    r"^(\w+) '(.*?)'\t(?: ?\[(?:UnClean='(.*?)'|\w+)\])*\tLoc=<[^\n>]*?:(\d+):(\d+)>$", re.S | re.M
)


def source_files(paths, lang):
    """Return every file of the language under the given files and directories, sorted."""
    found = []
    for path in map(Path, paths):
        candidates = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        found += [p for p in candidates if p.suffix in SUFFIXES[lang] and not p.is_symlink()]
    return found


def newline_starts(text):
    """Return the offset at which each line of text begins, a line ending only at a newline, a carriage
    return or both, as the toolchains count lines. Read one character per byte, a UTF-8 character can hold
    a byte that str.splitlines() would also end a line at: the 0x85 in '\xe5\x85\xb7'."""
    return [0] + [match.end() for match in NEWLINE.finditer(text)]


def positions(text, spans):
    """Turn (kind, start, end) offsets into (kind, line, column, text), lines and columns 1-based."""
    starts = newline_starts(text)
    out = set()
    for kind, start, end in spans:
        line = line_of(starts, start)
        out.add((kind, line, start - starts[line - 1] + 1, text[start:end]))
    return out


def go_differences(files):
    """Yield (path, only in the Go scanner, only in stdx) for each Go file; the sets hold byte spans."""
    done = subprocess.run(
        ["go", "run", ".", "tokens"], cwd=HERE / "go", input="\n".join(map(str, files)), capture_output=True, text=True
    )
    if done.returncode:
        raise SystemExit(f"could not run the Go helper in {HERE / 'go'}:\n{done.stderr.strip()}")
    for row in map(json.loads, done.stdout.splitlines()):
        text = Path(row["path"]).read_bytes().decode("latin-1")  # one character per byte, as Go counts
        want = {(s["kind"], s["start"], s["end"]) for s in row["spans"]}
        got = {("comment" if kind == "doc" else kind, a, b) for kind, a, b in tokens(text, "go")}
        show = lambda spans: sorted((k, a, text[a : min(b, a + 60)]) for k, a, b in spans)  # noqa: E731
        yield row["path"], len(want), len(got), show(want - got), show(got - want)


def clang_tokens(path, cxx):
    """Return clang's comments and literals in one file as {(kind, line, column, text)}."""
    command = ["clang", "-cc1", "-x", "c++" if cxx else "c", "-std=c++17" if cxx else "-std=c11"]
    dump = subprocess.run([*command, "-dump-raw-tokens", str(path)], capture_output=True).stderr.decode("latin-1")
    out = set()
    for kind, clean, raw, line, column in CLANG_ROW.findall(dump):
        klass = "comment" if kind == "comment" else kind.rsplit("_", 2)[-2] if kind.endswith("_literal") else None
        klass = "char" if kind.endswith("char_constant") else klass
        if klass not in ("comment", "string", "char"):
            continue
        text, line, column = raw or clean, int(line), int(column)
        while text.startswith(("\\\n", "\\\r\n")):  # clang counts a line continuation just before a token as part of it
            text, line, column = text.split("\n", 1)[1], line + 1, 1
        out.add((klass, line, column, text))
    return out


def c_differences(files):
    """Yield (path, clang count, stdx count, only in clang, only in stdx) for each C or C++ file."""
    for path in files:
        cxx = path.suffix != ".c"
        text = path.read_bytes().decode("latin-1")
        want = clang_tokens(path, cxx)
        spans = [("comment" if kind == "doc" else kind, a, b) for kind, a, b in tokens(text, "cpp" if cxx else "c")]
        got = positions(text, spans)
        show = lambda rows: sorted((k, line, col, t[:60]) for k, line, col, t in rows)  # noqa: E731
        yield str(path), len(want), len(got), show(want - got), show(got - want)


def rust_ours(text):
    """Return our Rust literals, documentation comments and lifetimes as {(class, line, col, end line, end col)}."""
    starts = newline_starts(text)

    def at(offset):
        line = line_of(starts, offset)
        return line, offset - starts[line - 1]

    out, pos = set(), 0
    while True:
        match = RUST_TOKEN.search(text, pos)
        if match is None:
            return out
        end = nested_end(text, match.start()) if match.lastgroup in ("block", "docblock") else match.end()
        kind = KINDS.get(match.lastgroup, "life")
        klass = {"string": "lit", "char": "lit", "doc": "doc", "life": "life"}.get(kind)
        if klass:
            out.add((klass, *at(match.start()), *at(end)))
        pos = max(end, match.start() + 1)


def rust_differences(files):
    """Yield (path, tokenizer count, stdx count, only in the tokenizer, only in stdx) for each Rust file."""
    crate = HERE / "rust"
    built = subprocess.run(["cargo", "build", "--release", "--quiet"], cwd=crate, capture_output=True, text=True)
    if built.returncode:
        raise SystemExit(
            f"could not build the Rust helper in {crate}; it needs the proc-macro2 crate, from crates.io or "
            f"from a vendored source named in your cargo config:\n{built.stderr.strip()[-600:]}"
        )
    done = subprocess.run(
        [str(crate / "target" / "release" / "stdxvalidate")],
        input="\n".join(map(str, files)),
        capture_output=True,
        text=True,
    )
    truth, path = {}, None
    for row in done.stdout.splitlines():
        parts = row.split()
        if parts[0] == "FILE":
            path = parts[1]
            truth[path] = set() if parts[2] == "ok" else None
        elif truth[path] is not None:
            truth[path].add((parts[0], *map(int, parts[1:5])))
    for path, want in truth.items():
        if want is None:
            print(f"   skipped (the tokenizer could not read it): {path}")
            continue
        text = Path(path).read_text(encoding="utf-8")
        lines = text.splitlines()
        # the tokenizer hands a documentation comment over as a string literal; we must call it a doc comment
        docs = {t for t in want if t[0] == "lit" and lines[t[1] - 1][t[2] : t[2] + 2] in ("//", "/*")}
        want = (want - docs) | {("doc", *t[1:]) for t in docs}
        got = rust_ours(text)
        yield path, len(want), len(got), sorted(want - got), sorted(got - want)


def main(argv):
    """Run the check for one language and return the exit code."""
    checks = {"go": go_differences, "c": c_differences, "rust": rust_differences}
    if len(argv) < 2 or argv[0] not in checks:
        raise SystemExit(__doc__)
    files = source_files(argv[1:], argv[0])
    if not files:
        raise SystemExit(f"no {argv[0]} files under {', '.join(argv[1:])}")
    same = total = wanted = found = 0
    for path, n_want, n_got, only_theirs, only_ours in checks[argv[0]](files):
        total, wanted, found = total + 1, wanted + n_want, found + n_got
        if not only_theirs and not only_ours:
            same += 1
        elif total - same <= 10:
            print(f"   differs: {path}")
            print(f"      only the toolchain: {only_theirs[:3]}")
            print(f"      only stdx:          {only_ours[:3]}")
    print(f"{argv[0]}: {same} of {total} files identical; tokens: toolchain {wanted:,}, stdx {found:,}")
    return 0 if same == total else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
