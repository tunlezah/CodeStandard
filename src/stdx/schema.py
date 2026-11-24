"""'stdx check': validate every file in the working directory against its schema, then cross-check ids.

The validator covers the subset of JSON Schema the schemas in schemas/ use: type, required,
properties, items, enum, pattern and minimum. It exists so the project needs no third-party package.
"""

import re

from .config import PACKAGE_DIR
from .util import log, read_json, read_jsonl

TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "integer": int,
    "number": (int, float),
    "boolean": bool,
    "null": type(None),
}


def validate(value, schema, where="$"):
    """Return a list of error strings; empty means valid."""
    errors = []
    wanted = schema.get("type")
    if wanted:
        names = wanted if isinstance(wanted, list) else [wanted]
        ok = any(
            isinstance(value, TYPES[n]) and not (n in ("integer", "number") and isinstance(value, bool)) for n in names
        )
        if not ok:
            return [f"{where}: expected {' or '.join(names)}, got {type(value).__name__}"]
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{where}: {value!r} is not one of {schema['enum']}")
    if "pattern" in schema and isinstance(value, str) and not re.search(schema["pattern"], value):
        errors.append(f"{where}: {value!r} does not match {schema['pattern']}")
    if "minimum" in schema and isinstance(value, (int, float)) and value < schema["minimum"]:
        errors.append(f"{where}: {value} is below {schema['minimum']}")
    if isinstance(value, dict):
        errors += [f"{where}: missing '{key}'" for key in schema.get("required", []) if key not in value]
        for key, sub in schema.get("properties", {}).items():
            if key in value:
                errors += validate(value[key], sub, f"{where}.{key}")
    if isinstance(value, list) and "items" in schema:
        for index, item in enumerate(value):
            errors += validate(item, schema["items"], f"{where}[{index}]")
    return errors


def load_schema(name):
    return read_json(PACKAGE_DIR / "schemas" / f"{name}.schema.json")


def run_check(ctx):
    """Validate the working directory. Returns the list of problems found."""
    problems = []

    def rows(relative, schema_name):
        schema = load_schema(schema_name)
        data = read_jsonl(ctx.p(relative))
        for number, row in enumerate(data, 1):
            problems.extend(f"{relative}:{number} {e}" for e in validate(row, schema))
        return data

    def document(relative, schema_name):
        path = ctx.p(relative)
        if not path.exists():
            return None
        data = read_json(path)
        problems.extend(f"{relative} {e}" for e in validate(data, load_schema(schema_name)))
        return data

    for repo in ctx.active_repos():
        document(f"inventory/{repo['name']}.json", "inventory")
        rows(f"metrics/{repo['name']}.answers.jsonl", "answer")
    units = {u["unit_id"] for u in rows("plan/units.jsonl", "unit")}
    questions = {q["id"]: q for q in ctx.questions}
    for call in rows("plan/calls.jsonl", "call"):
        problems += [f"call {call['call_id']}: unknown unit {u}" for u in call["units"] if u not in units]
        problems += [f"call {call['call_id']}: unknown question {q}" for q in call["qids"] if q not in questions]
    for answer in rows("obs/answers.jsonl", "answer"):
        q = questions.get(answer["qid"])
        if q is None:
            problems.append(f"answer for unknown question {answer['qid']}")
        elif answer["option"] != "NA" and answer["option"] not in q["options"]:
            problems.append(f"answer {answer['qid']}: unknown option {answer['option']}")
        if answer["unit_id"] not in units:
            problems.append(f"answer {answer['qid']}: unknown unit {answer['unit_id']}")
    notes = {n["note_id"] for n in rows("obs/notes.jsonl", "note")}
    clustered = {}
    for cluster in rows("clusters/clusters.jsonl", "cluster"):
        for note_id in cluster["note_ids"]:
            if note_id not in notes:
                problems.append(f"cluster {cluster['cluster_id']}: unknown note {note_id}")
            if note_id in clustered:
                problems.append(f"note {note_id} is in two clusters: {clustered[note_id]} and {cluster['cluster_id']}")
            clustered[note_id] = cluster["cluster_id"]
    tallies = document("tallies/tallies.json", "tallies")
    known_rules = set()
    if tallies:
        entry_schema = load_schema("tally_entry")
        for lang, entries in tallies["languages"].items():
            for qid, entry in entries.items():
                known_rules.add(qid)
                problems.extend(f"tallies {lang}:{qid} {e}" for e in validate(entry, entry_schema))
    rows("avoid/verified.jsonl", "verified")
    for rule in rows("draft/rules.jsonl", "rule"):
        if rule["qid"] not in known_rules:
            problems.append(f"rule {rule['qid']} has no tally")
    document("out/manifest.json", "manifest")
    for problem in problems:
        log(f"check: {problem}")
    log(f"check: {len(problems)} problems")
    return problems
