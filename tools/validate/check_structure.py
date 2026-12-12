#!/usr/bin/env python3
"""Check stdx's reading of declarations against the language's own parser.

    python3 tools/validate/check_structure.py go   PATH...    needs the go command
    python3 tools/validate/check_structure.py rust PATH...    needs cargo and the syn crate
    python3 tools/validate/check_structure.py c    PATH... [-- CLANG FLAGS]    needs libclang
    python3 tools/validate/check_structure.py cpp  PATH... [-- CLANG FLAGS]    needs libclang

For every source file under the paths it asks the toolchain's parser for the declarations
(functions with their receivers, parameters, results and lines, types with their fields and
methods, constants, variables, imports, and which of them are documented) and compares each
with what stdx reads from the same file. It prints how many agree in each category and the
first differences, and exits 1 if any differ. Nothing in the files is compiled or run.

For C and C++, each path is read as one repository: a macro means what the files a file includes
say it means. Flags after -- go to clang, for the include folders and macros of the build.
"""

import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / "src"))

import c_structure  # noqa: E402
import cpp_structure  # noqa: E402
from stdx import lang_go, lang_rust  # noqa: E402

SUFFIXES = {"go": (".go",), "rust": (".rs",)}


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


def rust_facts_theirs(records):
    """Turn the tab-separated records syn gave for one file into {category: set of facts}."""
    facts = {name: set() for name in RUST_CATEGORIES}
    for record in records:
        kind, fields = record[0], record[1:]
        if kind == "fn":
            name, line, end, vis, scope, params, doc, test, body = fields
            key = (name, int(line))
            facts["functions"].add((*key, int(end), scope, body == "true"))
            facts["function visibility"].add((*key, vis))
            facts["parameters"].add((*key, tuple(filter(None, params.split(",")))))
            facts["documented functions"].update([key] * (doc == "true"))
            facts["test functions"].update([key] * (test == "true"))
        elif kind in ("struct", "enum", "union", "trait", "type"):
            name, line, vis, doc = fields[:4]
            facts["types"].add((kind, name, int(line), vis))
            facts["documented types"].update([(name, int(line))] * (doc == "true"))
            if kind == "struct":
                facts["struct fields"].add((name, int(line), tuple(filter(None, fields[4].split(",")))))
            if kind == "enum":
                facts["enum variants"].add((name, int(line), tuple(filter(None, fields[4].split(",")))))
            if kind in ("struct", "enum"):
                facts["derive attributes"].add((name, int(line), int(fields[5])))
        elif kind in ("const", "static") and fields[0] != "_":  # 'const _' declares no name
            facts["constants and statics"].add((kind, fields[0], int(fields[1]), fields[2]))
        elif kind == "mod":
            facts["modules"].add((fields[0], int(fields[1]), fields[4] == "true", fields[5] == "true"))
        elif kind == "impl":
            facts["impl blocks"].add((fields[0], fields[2] if len(fields) > 2 else "", int(fields[1])))
        elif kind == "use":
            facts["use paths"].add((fields[0], int(fields[1])))
        elif kind == "macro":
            facts["macros"].add((fields[0], int(fields[1])))
        elif kind == "crate_attr":
            facts["crate attributes"].add(re.sub(r'"[^"]*"', '""', fields[0]))
    return facts


RUST_CATEGORIES = (
    "functions", "function visibility", "parameters", "documented functions", "test functions", "types",
    "documented types", "struct fields", "enum variants", "derive attributes", "constants and statics",
    "modules", "impl blocks", "use paths", "macros", "crate attributes",
)


def rust_facts_ours(text):
    """Turn stdx's reading of one Rust file into the same {category: set of facts}.

    Functions written inside a macro call are left out: syn does not look inside macros.
    """
    found = lang_rust.scan(text)
    functions = [f for f in found["functions"] if not f["in_macro"]]
    types = found["types"]
    return {
        "functions": {(f["name"], f["line"], f["end"], f["scope"], f["body"] is not None) for f in functions},
        "function visibility": {(f["name"], f["line"], f["vis"]) for f in functions},
        "parameters": {(f["name"], f["line"], tuple(f["params"])) for f in functions},
        "documented functions": {(f["name"], f["line"]) for f in functions if f["doc"]},
        "test functions": {(f["name"], f["line"]) for f in functions if f["test"]},
        "types": {(t["kind"], t["name"], t["line"], t["vis"]) for t in types},
        "documented types": {(t["name"], t["line"]) for t in types if t["doc"]},
        "struct fields": {
            (t["name"], t["line"], tuple(n for n, _, _ in t["fields"])) for t in types if t["kind"] == "struct"
        },
        "enum variants": {(t["name"], t["line"], tuple(t["variants"])) for t in types if t["kind"] == "enum"},
        "derive attributes": {
            (t["name"], t["line"], t["derive_attributes"]) for t in types if t["kind"] in ("struct", "enum")
        },
        "constants and statics": {(v["kind"], v["name"], v["line"], v["vis"]) for v in found["values"]},
        "modules": {(m["name"], m["line"], m["inline"], m["test"]) for m in found["mods"]},
        "impl blocks": {(i["target"], i["trait"], i["line"]) for i in found["impls"]},
        "use paths": set(found["uses"]),
        "macros": set(found["macros"]),
        "crate attributes": {attribute for attribute in found["crate_attrs"] if not attribute.startswith("doc")},
    }


def rust_rows(files):
    """Yield (path, their facts, our facts) for each Rust file that syn accepts."""
    crate = HERE / "rust"
    built = subprocess.run(["cargo", "build", "--release", "--quiet"], cwd=crate, capture_output=True, text=True)
    if built.returncode:
        raise SystemExit(
            f"could not build the Rust helper in {crate}; it needs the syn and proc-macro2 crates, from "
            f"crates.io or from a vendored source named in your cargo config:\n{built.stderr.strip()[-600:]}"
        )
    done = subprocess.run(
        [str(crate / "target" / "release" / "stdxvalidate"), "decls"],
        input="\n".join(map(str, files)),
        capture_output=True,
        text=True,
    )
    records, path = {}, None
    for row in done.stdout.splitlines():
        if row.startswith("FILE "):
            path, state = row.split(" ")[1:3]
            records[path] = [] if state == "ok" else None
        elif records.get(path) is not None:
            records[path].append(row.split("\t"))
    for path, rows in records.items():
        if rows is None:
            print(f"   skipped (syn rejects it): {path}")
            continue
        yield path, rust_facts_theirs(rows), rust_facts_ours(Path(path).read_text(encoding="utf-8"))


def main(argv):
    """Run the check for one language and return the exit code."""
    checks = {"go": go_rows, "rust": rust_rows}
    if len(argv) < 2 or argv[0] not in (*checks, "c", "cpp"):
        raise SystemExit(__doc__)
    if argv[0] in ("c", "cpp"):
        cut = argv.index("--") if "--" in argv else len(argv)
        rows = (c_structure if argv[0] == "c" else cpp_structure).rows(argv[1:cut], argv[cut + 1 :])
    else:
        files = source_files(argv[1:], argv[0])
        if not files:
            raise SystemExit(f"no {argv[0]} files under {', '.join(argv[1:])}")
        rows = checks[argv[0]](files)
    theirs_total, agreed, shown = Counter(), Counter(), Counter()
    for path, theirs, ours in rows:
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
