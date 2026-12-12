"""Human-owned policy records and a small, explicit conformance checker."""

import ast
import json
import re
from pathlib import Path

from .inventory import classify_files, file_role
from .languages import decided
from .measure import is_script_measured, script_answers
from .util import any_glob, md_text, read_json, regular_files, safe_read_text, write_json, write_text

FORMAT_VERSION = 1
STRENGTHS = {"must", "should", "may"}
DECISIONS = {"pending", "accept", "reject", "revise"}
PYTHON_CHECKS = {"python_max_line_length", "python_function_snake_case"}
CHECKS = PYTHON_CHECKS | {"measured"}


def validate_policy(data, questions=None):
    """Return validation errors for the versioned policy document.

    With the question bank, a measured check's question, options and languages are checked against it too.
    """
    problems = []
    if not isinstance(data, dict) or data.get("format_version") != FORMAT_VERSION:
        return ["format_version must be 1"]
    rules = data.get("rules")
    if not isinstance(rules, list):
        return ["rules must be a list"]
    seen = set()
    for index, rule in enumerate(rules):
        prefix = f"rules[{index}]"
        if not isinstance(rule, dict):
            problems.append(f"{prefix} must be an object")
            continue
        required = (
            "id", "decision", "owner", "rationale", "statement", "applicability", "exceptions", "evidence",
            "enforcement",
        )
        for key in required:
            if key not in rule:
                problems.append(f"{prefix}.{key} is required")
        rid = rule.get("id")
        if not isinstance(rid, str) or not rid or rid in seen:
            problems.append(f"{prefix}.id must be a unique non-empty string")
        else:
            seen.add(rid)
        decision = rule.get("decision")
        if decision not in DECISIONS:
            problems.append(f"{prefix}.decision must be one of {sorted(DECISIONS)}")
        for key in ("owner", "rationale", "statement"):
            if not isinstance(rule.get(key, ""), str):
                problems.append(f"{prefix}.{key} must be a string")
        if decision in {"accept", "reject", "revise"}:
            if not isinstance(rule.get("owner"), str) or not rule["owner"].strip():
                problems.append(f"{prefix}.owner is required for a human decision")
            if not isinstance(rule.get("rationale"), str) or not rule["rationale"].strip():
                problems.append(f"{prefix}.rationale is required for a human decision")
        if decision in {"accept", "revise"}:
            if rule.get("strength") not in STRENGTHS:
                problems.append(f"{prefix}.strength must be one of {sorted(STRENGTHS)}")
        elif "strength" in rule and rule["strength"] not in ("", *STRENGTHS):
            problems.append(f"{prefix}.strength must be empty or one of {sorted(STRENGTHS)}")
        if not isinstance(rule.get("applicability"), dict) or any(
            not isinstance(rule["applicability"].get(key, []), list)
            or any(not isinstance(value, str) for value in rule["applicability"].get(key, []))
            for key in ("languages", "roles", "areas")
        ):
            problems.append(f"{prefix}.applicability must have languages, roles and areas lists")
        if not isinstance(rule.get("exceptions"), list):
            problems.append(f"{prefix}.exceptions must be a list")
        else:
            for number, exception in enumerate(rule["exceptions"]):
                if (
                    not isinstance(exception, dict)
                    or not isinstance(exception.get("path_glob"), str)
                    or not exception["path_glob"]
                    or not isinstance(exception.get("why"), str)
                    or not exception["why"]
                ):
                    problems.append(f"{prefix}.exceptions[{number}] needs path_glob and why")
        if not isinstance(rule.get("evidence"), list):
            problems.append(f"{prefix}.evidence must be a list")
        else:
            for number, evidence in enumerate(rule["evidence"]):
                evidence_keys = ("repo", "commit", "path", "line", "source")
                if not isinstance(evidence, dict) or any(key not in evidence for key in evidence_keys):
                    problems.append(
                        f"{prefix}.evidence[{number}] needs repo, commit, path, line and source provenance"
                    )
                elif (
                    any(
                        not isinstance(evidence[key], str) or not evidence[key]
                        for key in evidence_keys
                        if key != "line"
                    )
                    or not isinstance(evidence["line"], int)
                    or evidence["line"] < 0
                ):
                    problems.append(f"{prefix}.evidence[{number}] provenance values have invalid types")
        enforcement = rule.get("enforcement", {})
        if not isinstance(enforcement, dict) or enforcement.get("type") not in {"advisory", "check"}:
            problems.append(f"{prefix}.enforcement.type must be advisory or check")
        elif enforcement["type"] == "check" and enforcement.get("check") not in CHECKS:
            problems.append(f"{prefix}.enforcement.check must be one of {sorted(CHECKS)}")
        elif enforcement["type"] == "check" and enforcement["check"] == "measured":
            problems += [f"{prefix}.enforcement.{problem}" for problem in measured_problems(rule, questions)]
        if decision == "revise" and isinstance(rule.get("statement"), str) and not rule["statement"].strip():
            problems.append(f"{prefix}.statement is required for a revision")
    return problems


def measured_target(rule):
    """Return (question id, required option, other accepted options) for a measured check.

    The question defaults to the part of a 'language:question id' rule id after the colon.
    """
    params = rule["enforcement"].get("params", {})
    if not isinstance(params, dict):
        return "", None, []
    qid = params.get("question") or (rule["id"].partition(":")[2] if isinstance(rule.get("id"), str) else "")
    return qid, params.get("option"), params.get("accept", [])


def read_by_script(question, lang):
    """Return whether stage 2 answers the question for files in the language, so a check can read it."""
    return is_script_measured(question, lang) and question["id"] not in decided(lang)


def measured_problems(rule, questions=None):
    """Return what is wrong with a measured check's params, checked against the question bank when given."""
    if not isinstance(rule["enforcement"].get("params", {}), dict):
        return ["params must be an object"]
    qid, option, accept = measured_target(rule)
    problems = []
    if not isinstance(qid, str) or not qid:
        problems.append('params.question must name a question when the rule id is not "language:question id"')
    if not isinstance(option, str) or not option:
        problems.append(
            'params.option must name the option the rule asks for, as in "params": {"option": "snake_case"}'
        )
    if not isinstance(accept, list) or any(not isinstance(other, str) for other in accept):
        problems.append('params.accept must be a list of other options that pass, as in "accept": ["not_used"]')
    if problems or questions is None:
        return problems
    question = {q["id"]: q for q in questions}.get(qid)
    if question is None:
        return [f"params.question {qid} is not in the question bank; name a question the bank has"]
    unknown = [name for name in (option, *accept) if name not in question["options"]]
    if unknown:
        problems.append(f"params options {unknown} are not options of {qid}; choose from {question['options']}")
    applicability = rule["applicability"] if isinstance(rule.get("applicability"), dict) else {}
    languages = [lang for lang in applicability.get("languages", []) if isinstance(lang, str)]
    unread = [lang for lang in languages if not read_by_script(question, lang)]
    if unread:
        problems.append(
            f"check measured needs {qid} answered by script, and it is not in {unread}; "
            "drop those languages from applicability or make the rule advisory"
        )
    elif not languages and question["source"] != "script":
        problems.append(f"check measured needs {qid} answered by script, and a model answers it; make it advisory")
    return problems


def load_policy(path, questions=None):
    """Load and validate a policy file, raising a user-fixable error on invalid data.

    questions is the question bank, which a measured check is checked against.
    """
    try:
        data = read_json(path)
    except (OSError, json.JSONDecodeError) as error:
        raise SystemExit(f"cannot read policy file {path}: {error}; provide a valid JSON policy")
    problems = validate_policy(data, questions)
    if problems:
        raise SystemExit("policy errors:\n  " + "\n  ".join(problems))
    return data


def draft_policy(tallies, questions, commits=None):
    """Create pending candidate entries from observed tallies; no entry is approved automatically."""
    out = []
    commits = commits or {}
    by_id = {q["id"]: q for q in questions}
    for lang, entries in sorted(tallies["languages"].items()):
        for qid, entry in sorted(entries.items()):
            if entry["standing"] not in {"consensus", "majority", "decided"} or not entry["winner"]:
                continue
            support = entry.get("support", [])
            out.append(
                {
                    "id": f"{lang}:{qid}",
                    "decision": "pending",
                    "owner": "",
                    "rationale": "",
                    "statement": (
                        f"Observed: {by_id.get(qid, {}).get('question', entry['question'])} — {entry['winner']}."
                    ),
                    "strength": "",
                    "applicability": {
                        "languages": [lang],
                        "roles": sorted({role for row in support for role in row.get("roles", [])}),
                        "areas": sorted({area for row in support for area in row.get("areas", [])}),
                    },
                    "exceptions": [],
                    "evidence": [
                        {
                            "repo": ev["repo"],
                            "commit": commits.get(ev["repo"], ""),
                            "path": ev["path"],
                            "line": ev["line"],
                            "source": ev["source"],
                        }
                        for ev in entry.get("evidence", [])
                    ],
                    "enforcement": {"type": "advisory"},
                }
            )
    return {"format_version": FORMAT_VERSION, "rules": out}


def render_policy(data, markdown_path, agent_path):
    """Write accepted policy as human-readable and coding-agent guidance."""
    accepted = [r for r in data["rules"] if r["decision"] in {"accept", "revise"}]
    md = ["# Approved coding policy", "", "Only owner-reviewed accepted or revised rules appear here.", ""]
    agent = ["# Approved coding rules", "", "Apply only the rules listed below.", ""]
    for rule in accepted:
        md += [
            f"## {md_text(rule['id'])}: {md_text(rule['strength'])}",
            "",
            md_text(rule["statement"]),
            "",
            f"- Owner: {md_text(rule['owner'])}",
            f"- Rationale: {md_text(rule['rationale'])}",
            f"- Applies to: {md_text(json.dumps(rule['applicability'], sort_keys=True))}",
            "- Exceptions: "
            + (
                "; ".join(
                    f"{md_text(exception['path_glob'])}: {md_text(exception['why'])}"
                    for exception in rule["exceptions"]
                )
                or "None recorded"
            ),
            f"- Enforcement: {rule['enforcement']['type']}"
            + (f" ({rule['enforcement']['check']})" if rule["enforcement"]["type"] == "check" else ""),
            "- Evidence: "
            + (
                ", ".join(
                    md_text(f"{e['repo']}/{e['path']}:{e['line']}@{e['commit']}") for e in rule["evidence"]
                )
                or "None recorded"
            ),
            "",
        ]
        agent.append(
            f"- ({md_text(rule['strength'])}) {md_text(rule['statement'])} "
            f"[{md_text(rule['id'])}; owner: {md_text(rule['owner'])}]"
        )
    if not accepted:
        md.append("No policy rules have been accepted by an owner.")
        agent.append("No accepted rules are recorded. Treat observed practices as advisory evidence only.")
    write_text(markdown_path, "\n".join(md))
    write_text(agent_path, "\n".join(agent) + "\n")


def _rule_applies(rule, f, area_globs):
    """Return whether the approved rule applies to a file: an entry with its relative path, language and role."""
    applicability = rule["applicability"]
    languages = applicability.get("languages", [])
    if languages and f["lang"] not in languages:
        return False
    roles = applicability.get("roles", [])
    if roles and f["role"] not in roles:
        return False
    areas = applicability.get("areas", [])
    if areas:
        if any(area not in area_globs for area in areas):
            missing = sorted(area for area in areas if area not in area_globs)
            raise SystemExit(
                f"policy areas {missing} are not configured; add path globs under [areas] or revise applicability"
            )
        if not any(any_glob(f["path"], area_globs[area]) for area in areas):
            return False
    return not any(any_glob(f["path"], [exception["path_glob"]]) for exception in rule["exceptions"])


def _check_python(repo, path, check, params):
    """Return concrete path and line findings for a supported Python check."""
    text = safe_read_text(repo, path.relative_to(repo)) or ""
    findings = []
    if check == "python_max_line_length":
        limit = params.get("limit")
        if not isinstance(limit, int) or limit < 1:
            raise SystemExit(
                "python_max_line_length needs a line limit; add \"params\": {\"limit\": 100} (a positive integer) "
                "to the rule's enforcement in the policy file"
            )
        findings.extend(
            (number, f"line has {len(line)} characters; limit is {limit}")
            for number, line in enumerate(text.splitlines(), 1)
            if len(line) > limit
        )
    elif check == "python_function_snake_case":
        try:
            tree = ast.parse(text)
        except SyntaxError:
            return []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                dunder = node.name.startswith("__") and node.name.endswith("__")
                if dunder:
                    continue
                if not re.fullmatch(r"[a-z_][a-z0-9_]*", node.name):
                    findings.append((node.lineno, f"function {node.name!r} is not snake_case"))
    return findings


def _check_measured(rule, answers, area_globs, questions):
    """Return (path, line, rule id, message) for each script answer to the rule's question it does not accept.

    answers are (file, question id, option, line, anchor) as script_answers() gives them.
    """
    problems = measured_problems(rule, questions)
    if problems:
        raise SystemExit(f"policy rule {rule['id']}: " + "; ".join(problems))
    qid, option, accept = measured_target(rule)
    allowed = [option, *(other for other in accept if other != option)]
    findings = []
    for f, answered, found, line, anchor in answers:
        if answered != qid or found in allowed or not _rule_applies(rule, f, area_globs):
            continue
        where = f"at {anchor!r}" if anchor else "for this file"
        message = f"{qid} is {found} {where}; the rule accepts {' or '.join(allowed)}"
        findings.append((f["path"], line, rule["id"], message))
    return findings


def conform(data, repo, area_globs=None, questions=(), exclude_globs=()):
    """Return advisory notes and blocking findings for approved, applicable policy rules.

    The Python checks read every .py file. A measured check reads the script answers stage 2 would
    write for the repo's code files, leaving out the files exclude_globs name and generated,
    minified or binary ones; questions is the question bank it is checked against.
    """
    repo = Path(repo).resolve()
    area_globs = area_globs or {}
    if not repo.is_dir():
        raise SystemExit(f"repo path not found: {repo}")
    approved = [rule for rule in data["rules"] if rule["decision"] in {"accept", "revise"}]
    listed = regular_files(repo)
    python = [
        {"path": path, "lang": "python", "role": file_role(path, "python")} for path in listed if path.endswith(".py")
    ]
    code = []
    if any(rule["enforcement"].get("check") not in PYTHON_CHECKS for rule in approved):
        entries, _, _ = classify_files({"areas": area_globs, "exclude_globs": list(exclude_globs)}, repo, listed)
        code = [f for f in entries if f["status"] == "in" and f["lang"] != "doc"]
    answers = None
    advisories, findings = [], []
    for rule in approved:
        enforcement = rule["enforcement"]
        check = enforcement["check"] if enforcement["type"] == "check" else None
        if check == "measured":
            if answers is None:
                answers = script_answers(repo, code)
            findings += _check_measured(rule, answers, area_globs, questions)
            continue
        applicable = [f for f in (python if check in PYTHON_CHECKS else code) if _rule_applies(rule, f, area_globs)]
        if not applicable:
            continue
        if check is None:
            advisories.append(rule["id"])
            continue
        for f in applicable:
            for line, message in _check_python(repo, repo / f["path"], check, enforcement.get("params", {})):
                findings.append((f["path"], line, rule["id"], message))
    return advisories, findings
