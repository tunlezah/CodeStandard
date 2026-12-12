#!/usr/bin/env python3
"""Check stdx's reading of declarations against the language's own parser.

    python3 tools/validate/check_structure.py go PATH...    needs the go command

For every source file under the paths it asks the toolchain's parser for the declarations
(functions with their receivers, parameters, results and lines, types with their fields and
methods, constants, variables, imports, and which of them are documented) and compares each
with what stdx reads from the same file. It prints how many agree in each category and the
first differences, and exits 1 if any differ. Nothing in the files is compiled or run.
"""

import json
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "src"))

from stdx import lang_go  # noqa: E402

SUFFIXES = {"go": (".go",)}


def source_files(paths, lang):
    """Return every file of the language under the given files and directories, sorted."""
    found = []
    for path in map(Path, paths):
        candidates = [path] if path.is_file() else sorted(p for p in path.rglob("*") if p.is_file())
        found += [p for p in candidates if p.suffix in SUFFIXES[lang] and not p.is_symlink()]
    return found


def go_facts_theirs(row):
    """Turn one row from the Go helper into {category: set of facts}."""
    return {
        "package": {row["package"]},
        "imports": {(i["path"], i["alias"], i["line"]) for i in row["imports"]},
        "functions": {(f["name"], f["receiver"], f["line"], f["end"], f["body"]) for f in row["functions"]},
        "receiver names": {(f["name"], f["line"], f["receiver_name"]) for f in row["functions"] if f["receiver"]},
        "parameters": {(f["name"], f["line"], tuple(f["params"])) for f in row["functions"]},
        "results": {(f["name"], f["line"], tuple(f["results"])) for f in row["functions"]},
        "documented functions": {(f["name"], f["line"]) for f in row["functions"] if f["doc"]},
        "types": {(t["name"], t["kind"], t["line"]) for t in row["types"]},
        "struct fields": {(t["name"], t["line"], tuple(t["fields"])) for t in row["types"] if t["kind"] == "struct"},
        "interface methods": {
            (t["name"], t["line"], tuple(t["methods"])) for t in row["types"] if t["kind"] == "interface"
        },
        "constants and variables": {(v["name"], v["kind"], v["line"]) for v in row["values"]},
    }


def go_facts_ours(text):
    """Turn stdx's reading of one Go file into the same {category: set of facts}."""
    found = lang_go.scan(text)
    functions, docs = found["functions"], found["docs"]
    names = lambda pairs: tuple(name for name, _ in pairs)  # noqa: E731
    return {
        "package": {found["package"]},
        "imports": {(i["path"], i["alias"], i["line"]) for i in found["imports"]},
        "functions": {(f["name"], f["receiver"], f["line"], f["end"], f["body"] is not None) for f in functions},
        "receiver names": {(f["name"], f["line"], f["receiver_name"]) for f in functions if f["receiver"]},
        "parameters": {(f["name"], f["line"], names(f["params"])) for f in functions},
        "results": {(f["name"], f["line"], names(f["results"])) for f in functions},
        "documented functions": {(f["name"], f["line"]) for f in functions if f["line"] in docs},
        "types": {(t["name"], t["kind"], t["line"]) for t in found["types"]},
        "struct fields": {
            (t["name"], t["line"], tuple(name for name, _, _ in t["fields"]))
            for t in found["types"]
            if t["kind"] == "struct"
        },
        "interface methods": {
            (t["name"], t["line"], tuple(t["methods"])) for t in found["types"] if t["kind"] == "interface"
        },
        "constants and variables": {(v["name"], v["kind"], v["line"]) for v in found["values"]},
    }


def go_rows(files):
    """Yield (path, their facts, our facts) for each Go file the Go parser accepts."""
    done = subprocess.run(
        ["go", "run", ".", "decls"], cwd=HERE / "go", input="\n".join(map(str, files)), capture_output=True, text=True
    )
    if done.returncode:
        raise SystemExit(f"could not run the Go helper in {HERE / 'go'}:\n{done.stderr.strip()}")
    for row in map(json.loads, done.stdout.splitlines()):
        if "error" in row:
            print(f"   skipped (the Go parser rejects it): {row['path']}")
            continue
        text = Path(row["path"]).read_text(encoding="utf-8", errors="replace")
        yield row["path"], go_facts_theirs(row), go_facts_ours(text)


def main(argv):
    """Run the check for one language and return the exit code."""
    checks = {"go": go_rows}
    if len(argv) < 2 or argv[0] not in checks:
        raise SystemExit(__doc__)
    files = source_files(argv[1:], argv[0])
    if not files:
        raise SystemExit(f"no {argv[0]} files under {', '.join(argv[1:])}")
    theirs_total, agreed, shown = Counter(), Counter(), Counter()
    for path, theirs, ours in checks[argv[0]](files):
        for category in theirs:
            theirs_total[category] += len(theirs[category])
            agreed[category] += len(theirs[category] & ours[category])
            extra = ours[category] - theirs[category]
            missing = theirs[category] - ours[category]
            if (extra or missing) and shown[category] < 3:
                shown[category] += 1
                print(f"   {category} differ in {path}")
                print(f"      only the toolchain: {sorted(missing, key=str)[:2]}")
                print(f"      only stdx:          {sorted(extra, key=str)[:2]}")
            agreed[category] -= 0 if not extra else 0
            theirs_total[category + " (extra in stdx)"] += len(extra)
    failed = False
    print(f"{argv[0]}: facts the toolchain reports, and how many stdx reads the same")
    for category, total in theirs_total.items():
        if category.endswith("(extra in stdx)"):
            continue
        extra = theirs_total[category + " (extra in stdx)"]
        failed = failed or agreed[category] != total or bool(extra)
        note = f", plus {extra} the toolchain does not report" if extra else ""
        print(f"   {category:26} {agreed[category]:>6,} of {total:>6,}{note}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
