"""Compare findings and sampled files across independently seeded workdirs."""

from collections import defaultdict
from pathlib import Path

from .util import read_json, read_jsonl


def compare_runs(workdirs):
    """Return sampled-file overlap and per-question standing/winner agreement across completed runs."""
    runs = []
    for workdir in workdirs:
        root = Path(workdir)
        manifest = read_json(root / "out/manifest.json")
        units = read_jsonl(root / "plan/units.jsonl")
        sample = {
            (unit["repo"], unit["path"])
            for unit in units
            if unit["role"] not in ("doc", "outline") and unit.get("round", 1) == 1
        }
        tallies = read_json(root / "tallies/tallies.json")["languages"]
        findings = {
            (lang, qid): (entry["standing"], entry["winner"])
            for lang, entries in tallies.items()
            for qid, entry in entries.items()
        }
        runs.append({"path": str(root), "seed": manifest["seed"], "sample": sample, "findings": findings})
    keys = sorted(set.intersection(*(set(run["findings"]) for run in runs))) if runs else []
    questions = []
    for key in keys:
        results = [run["findings"][key] for run in runs]
        questions.append(
            {
                "language": key[0],
                "qid": key[1],
                "results": results,
                "agree": len(set(results)) == 1,
            }
        )
    base = runs[0]["sample"] if runs else set()
    return {
        "seeds": [run["seed"] for run in runs],
        "sampled_files": [len(run["sample"]) for run in runs],
        "sample_overlap_with_first": [len(base & run["sample"]) for run in runs],
        "questions": questions,
    }
