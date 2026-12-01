"""Repeatable scoring for reviewed model-answer fixtures."""

import json
from collections import Counter
from pathlib import Path

from .parse import parse_observe


def evaluate_cases(cases):
    """Score raw-answer cases against reviewed expected options, grouped by language and question."""
    result = {}
    for case in cases:
        required = {"id", "lang", "qid", "question", "options", "absent", "line", "raw", "expected"}
        if not isinstance(case, dict) or not required <= case.keys():
            raise ValueError(
                "each evaluation fixture needs id, lang, qid, question, options, absent, line, raw and expected"
            )
        key = (case["lang"], case["qid"])
        row = result.setdefault(key, Counter())
        question = {
            "id": case["qid"], "question": case["question"], "options": case["options"], "absent": case["absent"]
        }
        answers, _, rejects, missing = parse_observe(
            case["raw"], {"U1": {"unit_id": case["id"]}}, {case["qid"]: question},
            {"U1": {case["line"]: case.get("code", "")}},
        )
        actual = sorted(answer["option"] for answer in answers)
        expected = sorted(case["expected"] if isinstance(case["expected"], list) else [case["expected"]])
        row["cases"] += 1
        row["correct"] += actual == expected
        row["rejects"] += len(rejects)
        row["missing"] += bool(missing)
        row["na"] += actual.count("NA")
        row["not_present"] += sum(answer in case["absent"] for answer in actual)
    return {
        f"{lang}:{qid}": {
            "cases": counts["cases"],
            "correct": counts["correct"],
            "accuracy": round(counts["correct"] / counts["cases"], 4),
            "rejects": counts["rejects"],
            "missing": counts["missing"],
            "na": counts["na"],
            "not_present": counts["not_present"],
        }
        for (lang, qid), counts in sorted(result.items())
    }


def load_cases(path):
    """Load JSONL evaluation fixtures and report malformed input with its line number."""
    cases = []
    for number, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            cases.append(json.loads(line))
        except json.JSONDecodeError as error:
            raise SystemExit(f"{path}:{number}: invalid JSON: {error}")
    return cases
