"""Small shared helpers. Standard library only."""

import functools
import hashlib
import html
import json
import os
import re
import sys
import time
from pathlib import Path

VERBOSE = False
MAX_BYTES = 1_000_000  # larger files are never read as evidence
SECRET_NAME = r"(?<![A-Za-z0-9])(?:password|passwd|secret|token|api[_-]?key|private[_-]?key|authorization)\b"
# a quoted value: API_TOKEN = "abc", {"password": "abc"}, headers["Authorization"] = "Bearer abc"
QUOTED_SECRET = re.compile(r"(?i)(" + SECRET_NAME + r"[\"']?\]?\s*[:=]\s*)([\"'])(?:Bearer\s+)?[^\"'\s]+\2")
# an unquoted value that reads as a credential, not as code: six or more token characters with a digit
BARE_SECRET = re.compile(
    r"(?i)(" + SECRET_NAME + r"\s*[:=]\s*)(?:Bearer\s+)?(?=[A-Za-z0-9+/_.~-]*\d)[A-Za-z0-9+/_.~-]{6,}=*(?=[\s,;]|$)"
)
SECRET_TOKEN = re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|gh[pousr]_[A-Za-z0-9]{20,}|AKIA[A-Z0-9]{16})\b")


def log(msg, verbose=False):
    """Print to stderr. Messages marked verbose only show with --verbose."""
    if verbose and not VERBOSE:
        return
    print(msg, file=sys.stderr)


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    path = Path(path)
    return sha256_bytes(path.read_bytes()) if path.exists() else ""


def short_hash(*parts):
    """Stable 12-character id from any printable parts."""
    joined = "\x1f".join(str(p) for p in parts)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]


def est_tokens(text):
    """Conservative token estimate for code: one token per three characters."""
    return len(text) // 3 + 1


# what ends a line of a file: a newline, a carriage return or both. Compilers, editors, git and Python's ast count
# lines so; str.splitlines() also ends one at a form feed, a vertical tab, \x1c to \x1e, \x85, \u2028 and \u2029,
# which would put every line after a page break of an old C file one off from what its reader sees
NEWLINE = re.compile(r"\r\n|\r|\n")


def split_lines(text):
    """Return the lines of text without their ends, as str.splitlines() does, a line ending only at NEWLINE."""
    lines = NEWLINE.split(text)
    if lines[-1] == "":
        lines.pop()
    return lines


def read_text(path):
    return Path(path).read_text(encoding="utf-8", errors="replace")


def repo_file(root, relative):
    """Return the path of a regular file inside root, or None when it must not be read.

    Refused: a path that leaves root, a symbolic link in any part of the path, and anything that
    is not a regular file. A link can point at a file outside the repo or at a device.
    """
    current = Path(root)
    for part in Path(relative).parts:
        if part in ("..", os.sep) or Path(part).is_absolute():
            return None
        current = current / part
        if current.is_symlink():
            return None
    return current if current.is_file() else None


def safe_read_text(root, relative, limit=MAX_BYTES):
    """Return the text of a regular file inside root, or None when it is refused or larger than limit."""
    path = repo_file(root, relative)
    if path is None or path.stat().st_size > limit:
        return None
    return read_text(path)


def regular_files(root):
    """Return the posix paths, relative to root, of the files under it, without following any link.

    Links are listed too, so that a caller can count them; the directories they point at are not entered.
    """
    out = []
    for folder, dirs, files in os.walk(root, followlinks=False):
        here = Path(folder)
        links = [name for name in dirs if (here / name).is_symlink()]
        dirs[:] = [name for name in dirs if name not in links and name != ".git"]
        out += [(here / name).relative_to(root).as_posix() for name in files + links]
    return sorted(out)


def write_text(path, text):
    """Write text to path through a temporary file moved into place, so a stopped run leaves no partial file."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(text, encoding="utf-8")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def read_json(path):
    return json.loads(read_text(path))


def write_json(path, obj):
    write_text(path, json.dumps(obj, indent=1, sort_keys=True) + "\n")


def read_jsonl(path):
    path = Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in read_text(path).splitlines() if line.strip()]


def write_jsonl(path, rows):
    write_text(path, "".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))


def percentile(values, p):
    """Nearest-rank percentile of a list of numbers; 0 for an empty list."""
    if not values:
        return 0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(p / 100 * (len(ordered) - 1))))]


@functools.lru_cache(maxsize=None)
def _glob_re(pattern):
    i, out = 0, []
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z")


def glob_match(path, pattern):
    """Match a posix path against a glob where ** crosses directories and * does not."""
    return _glob_re(pattern).match(path) is not None


def any_glob(path, patterns):
    return any(glob_match(path, p) for p in patterns)


def name_case(name):
    """Classify an identifier: snake_case, camelCase, PascalCase, UPPER_SNAKE, neutral or other.

    'neutral' is a single lowercase word, which fits both snake_case and camelCase
    and therefore says nothing about which the author prefers.
    """
    n = name.strip("_")
    if not n or not re.fullmatch(r"[A-Za-z0-9_]+", n):
        return "other"
    if n.isupper() and len(n) > 1:
        return "UPPER_SNAKE"
    if "_" in n:
        return "snake_case" if n.islower() else "other"
    if n.islower():
        return "neutral"
    return "PascalCase" if n[0].isupper() else "camelCase"


def k_prefixed(name):
    """Return True when a constant's name is a k before a capitalised name with no underscore, kMaxRows or
    kURL, as Google's C++ style names constants."""
    return name[:1] == "k" and "_" not in name and name_case(name[1:]) in ("PascalCase", "UPPER_SNAKE")


def window_chunks(lines, max_tokens, first=1):
    """Split lines into (start, end) line ranges of about max_tokens, cutting at blank lines when possible."""
    spans, start, acc = [], first, 0
    for offset, line in enumerate(lines):
        acc += est_tokens(line)
        number = first + offset
        at_soft_limit = acc >= max_tokens * 0.8 and not line.strip()
        if at_soft_limit or acc >= max_tokens:
            spans.append((start, number))
            start, acc = number + 1, 0
    if start <= first + len(lines) - 1:
        spans.append((start, first + len(lines) - 1))
    return spans


def fill(template, **values):
    """Replace {{name}} placeholders in one pass, so inserted code is never rescanned."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), m.group(0))), template)


def md_cell(text):
    """Make text safe for a Markdown table cell."""
    return html.escape(str(text), quote=False).replace("|", "\\|").replace("\n", " ")


def md_text(text):
    """Escape untrusted inline Markdown and HTML while retaining plain text."""
    return (
        html.escape(str(text), quote=False)
        .replace("`", "\\`")
        .replace("*", "\\*")
        .replace("_", "\\_")
        .replace("[", "\\[")
        .replace("]", "\\]")
    )


def csv_safe(value):
    """Prefix text that spreadsheet apps could otherwise interpret as a formula."""
    if isinstance(value, str) and value.lstrip(" \t\r\n").startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def redact_secrets(text):
    """Return text with literal credentials masked: values given to secret-like names, and known token formats.

    Only literal values are masked. An expression, a call or a type annotation after a name such as
    token or secret is code, not a credential, and is left as written.
    """
    text = QUOTED_SECRET.sub(r"\1\2[REDACTED]\2", text)
    text = BARE_SECRET.sub(r"\1[REDACTED]", text)
    text = SECRET_TOKEN.sub("[REDACTED]", text)
    return re.sub(
        r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
        "[REDACTED PRIVATE KEY]",
        text,
        flags=re.S,
    )
