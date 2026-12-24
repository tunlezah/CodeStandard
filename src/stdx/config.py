"""Configuration, defaults, question bank and the run context."""

import copy
import csv
import difflib
import json
import re
import tomllib
from pathlib import Path
from urllib.parse import urlsplit

from .util import read_text

PACKAGE_DIR = Path(__file__).resolve().parent
PROMPT_OVERHEAD = 1200  # tokens of instructions and questions around the code in one observe call

LENS_NAMES = {
    "NAM": "Naming",
    "DOC": "Comments and documentation",
    "STR": "Structure and layout",
    "ERR": "Errors and logging",
    "TYP": "Types, state and idioms",
    "DEP": "Dependencies and interfaces",
    "TST": "Testing",
    "SEC": "Security and robustness",
    "ARC": "Architecture",
}

DEFAULTS = {
    "team": "Team",
    "purpose": "descriptive",
    "seed": 1,
    "workdir": "stdx-work",
    "repos": [],
    "exclude_globs": [
        "**/vendor/**",
        "**/third_party/**",
        "**/node_modules/**",
        "**/generated/**",
        "**/testdata/**",
        "**/*.min.*",
        "**/.venv/**",
        "**/dist/**",
        "**/build/**",
    ],
    "languages": [],
    "min_files_per_language": 30,
    "recency_months": 24,
    "sample": {
        "files_per_repo_per_language": 60,
        "strata": ["src", "test", "script"],
        "round2_fraction": 0.5,
        "min_per_area": 3,
        "max_chunks_per_file": 2,
    },
    "areas": {},
    "call": {
        "code_tokens": 30000,
        "max_units": 6,
        "max_unit_tokens": 8000,
        "max_questions": 12,
        "max_output_tokens": 3000,
        "reasoning_tokens": 0,
        "max_notes_per_unit": 5,
        "temperature": 0,
        "retries": 1,
    },
    "lenses": list(LENS_NAMES),
    "thresholds": {
        "repo_follows": 0.70,
        "consensus_repos": 0.80,
        "majority_repos": 0.50,
        "min_evidence_units": 10,
        "min_files_per_repo": 3,
        "min_evidence_share": 0.20,
        "promote_min_files": 5,
        "promote_min_repos": 2,
        "rare_max_files": 3,
        "stage_stop_reject_rate": 0.10,
        "stage_stop_unanswered_share": 0.05,
        "stable_share": 0.90,
    },
    "weighting": "per_repo",
    "declared_vs_observed": "report_both",
    "evidence": "snippets",
    "rationale": "recorded_only",
    "model": {
        "mode": "http",
        "endpoint": "http://localhost:4000/v1",
        "name": "",
        "context_tokens": 0,
        "api_key_env": "STDX_API_KEY",
        "concurrency": 4,
        "timeout_s": 300,
        "proxy": "",
        "extra_body": {},
    },
    "paths": {"questions": "", "prompts_dir": "", "avoid_seeds": ""},
}

ENUMS = {
    "purpose": {"descriptive", "normative"},
    "weighting": {"per_repo"},
    "declared_vs_observed": {"report_both"},
    "evidence": {"snippets", "paths", "none"},
    "rationale": {"recorded_only"},
}
TIERS = {"production", "research", "excluded"}
MODEL_MODES = {"http", "mock", "files"}
REPO_KEYS = {"name", "path", "commit", "tier"}
# tables whose keys the user chooses
FREE_TABLES = {"areas", "model.extra_body"}
# settings with a whole-number default that may also be given as a fraction
FRACTION_OK = {"recency_months", "call.temperature"}
# the smallest value each count may take
MINIMUM = {
    "min_files_per_language": 1,
    "recency_months": 0,
    "sample.files_per_repo_per_language": 1,
    "sample.min_per_area": 0,
    "sample.max_chunks_per_file": 1,
    "call.code_tokens": 1,
    "call.max_units": 1,
    "call.max_unit_tokens": 1,
    "call.max_questions": 1,
    "call.max_notes_per_unit": 0,
    "call.temperature": 0,
    "call.retries": 0,
    "thresholds.promote_min_files": 1,
    "thresholds.promote_min_repos": 1,
    "thresholds.rare_max_files": 0,
    "model.concurrency": 1,
    "model.timeout_s": 1,
}


def _merge(base, extra):
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value
    return base


def _kind(value):
    """Return the name of a setting's kind, as used in messages: table, list, text, yes/no or number."""
    for kind, name in ((dict, "table"), (list, "list"), (str, "text"), (bool, "true or false")):
        if isinstance(value, kind):
            return name
    return "number"


def structure_problems(raw, defaults, prefix=""):
    """Return messages for settings that are unknown or of the wrong kind, each naming its key.

    A misspelt key used to be merged in and ignored, so the run went on with the default.
    """
    problems = []
    for key, value in raw.items():
        name = prefix + key
        if key not in defaults:
            close = difflib.get_close_matches(key, defaults, n=1)
            hint = f"; did you mean {prefix}{close[0]}?" if close else ""
            problems.append(f"{name} is not a known setting{hint}")
        elif name == "repos":
            for repo in value if isinstance(value, list) else []:
                extra = sorted(set(repo) - REPO_KEYS) if isinstance(repo, dict) else []
                problems += [f"repos entry {repo.get('name', '?')!r}: {k} is not a known setting" for k in extra]
        elif _kind(value) != _kind(defaults[key]):
            problems.append(f"{name} must be a {_kind(defaults[key])}, not a {_kind(value)}")
        elif isinstance(value, dict) and name not in FREE_TABLES:
            problems += structure_problems(value, defaults[key], name + ".")
        elif _kind(value) == "number" and isinstance(defaults[key], int) and not isinstance(value, int):
            if name not in FRACTION_OK:
                problems.append(f"{name} must be a whole number")
    return problems


def load_config(path):
    """Read a TOML or JSON config and apply defaults."""
    path = Path(path)
    if not path.exists():
        raise SystemExit(f"config not found: {path}")
    if path.suffix == ".toml":
        raw = tomllib.loads(read_text(path))
    elif path.suffix == ".json":
        raw = json.loads(read_text(path))
    else:
        raise SystemExit(f"unsupported config type: {path.suffix}; use TOML or JSON (standard library only)")
    problems = structure_problems(raw, DEFAULTS)
    if problems:
        raise SystemExit(f"config errors in {path}:\n  " + "\n  ".join(problems))
    cfg = _merge(copy.deepcopy(DEFAULTS), raw)
    validate_config(cfg, path)
    return cfg


def validate_config(cfg, path):
    errors = []
    for key, allowed in ENUMS.items():
        if cfg[key] not in allowed:
            errors.append(f"{key} must be one of {sorted(allowed)} (got {cfg[key]!r})")
    if cfg["model"]["mode"] not in MODEL_MODES:
        errors.append(f"model.mode must be one of {sorted(MODEL_MODES)}")
    proxy = cfg["model"].get("proxy", "")
    if proxy:
        parsed_proxy = urlsplit(proxy)
        if (
            parsed_proxy.scheme not in ("http", "https")
            or not parsed_proxy.hostname
            or parsed_proxy.username
            or parsed_proxy.password
            or parsed_proxy.query
        ):
            errors.append("model.proxy must be an http(s) URL without embedded credentials or query parameters")
    sizes = {
        "model.context_tokens": cfg["model"]["context_tokens"],
        "call.max_output_tokens": cfg["call"]["max_output_tokens"],
        "call.reasoning_tokens": cfg["call"]["reasoning_tokens"],
    }
    for key, value in sizes.items():
        if not isinstance(value, int) or isinstance(value, bool) or value < 0:
            errors.append(f"{key} must be a whole number of tokens, 0 or more")
    window = sizes["model.context_tokens"]
    if not errors and window and sizes["call.max_output_tokens"] + sizes["call.reasoning_tokens"] >= window:
        errors.append(
            "call.max_output_tokens plus call.reasoning_tokens must be below model.context_tokens, "
            "or no room is left for the prompt"
        )
    extra_body = cfg["model"].get("extra_body", {})
    if not isinstance(extra_body, dict) or {"model", "messages"} & set(extra_body):
        errors.append("model.extra_body must be a table of extra request fields; it may not set model or messages")
    endpoint = cfg["model"].get("endpoint", "")
    parsed_endpoint = urlsplit(endpoint)
    if (
        parsed_endpoint.scheme not in ("http", "https")
        or not parsed_endpoint.hostname
        or parsed_endpoint.username
        or parsed_endpoint.password
        or parsed_endpoint.query
    ):
        errors.append("model.endpoint must be an http(s) URL without embedded credentials or query parameters")
    if not cfg["repos"]:
        errors.append("at least one [[repos]] entry is required")
    names = set()
    for repo in cfg["repos"]:
        name = repo.get("name", "")
        if not re.fullmatch(r"[A-Za-z0-9._-]+", name):
            errors.append(f"repo name {name!r} must use only letters, digits, dot, dash, underscore")
        if name in names:
            errors.append(f"duplicate repo name {name!r}")
        names.add(name)
        if not repo.get("path"):
            errors.append(f"repo {name!r} needs a path")
        repo.setdefault("tier", "production")
        repo.setdefault("commit", "")
        if repo["tier"] not in TIERS:
            errors.append(f"repo {name!r} tier must be one of {sorted(TIERS)}")
        # relative repo paths are taken relative to the config file
        if repo.get("path") and not Path(repo["path"]).is_absolute():
            repo["path"] = str((path.parent / repo["path"]).resolve())
    for lens in cfg["lenses"]:
        if lens not in LENS_NAMES:
            errors.append(f"unknown lens {lens!r}")
    for key in (
        "repo_follows", "consensus_repos", "majority_repos", "stage_stop_reject_rate", "stable_share",
        "min_evidence_share", "stage_stop_unanswered_share",
    ):
        if not 0 <= cfg["thresholds"][key] <= 1:
            errors.append(f"thresholds.{key} must be between 0 and 1")
    for key in ("min_evidence_units", "min_files_per_repo"):
        if not isinstance(cfg["thresholds"][key], int) or cfg["thresholds"][key] < 1:
            errors.append(f"thresholds.{key} must be a positive integer")
    for name, least in MINIMUM.items():
        value = cfg
        for part in name.split("."):
            value = value[part]
        if value < least:
            errors.append(f"{name} must be {least} or more (got {value})")
    if not 0 <= cfg["sample"]["round2_fraction"] <= 1:
        errors.append("sample.round2_fraction must be between 0 and 1")
    if cfg["thresholds"]["majority_repos"] > cfg["thresholds"]["consensus_repos"]:
        errors.append(
            "thresholds.majority_repos must not be above thresholds.consensus_repos, "
            "or a practice could be a majority and never a consensus"
        )
    if cfg["call"]["max_unit_tokens"] > cfg["call"]["code_tokens"]:
        errors.append(
            "call.max_unit_tokens must not be above call.code_tokens, or one unit would not fit a call; "
            "lower call.max_unit_tokens"
        )
    for key, value in cfg["paths"].items():
        if value and not Path(value).is_absolute():
            cfg["paths"][key] = value = str((path.parent / value).resolve())
        if value and not Path(value).exists():
            errors.append(
                f"paths.{key}: {value} does not exist; give a path relative to the config file, or leave it empty"
            )
    if errors:
        raise SystemExit("config errors:\n  " + "\n  ".join(errors))


def load_questions(paths):
    """Load question rows from one or more CSV files. A trailing * on an option marks 'not there'."""
    rows, seen = [], set()
    for path in paths:
        if not Path(path).exists():
            continue
        with open(path, newline="", encoding="utf-8") as handle:
            for row in csv.DictReader(handle):
                options = [o.strip() for o in row["options"].split(";") if o.strip()]
                question = {
                    "id": row["id"].strip(),
                    "lens": row["lens"].strip(),
                    "applies_to": row["applies_to"].strip(),
                    "source": row["source"].strip(),
                    "lang": (row.get("lang") or "").strip(),
                    "question": row["question"].strip(),
                    "statement": (row.get("statement") or "").strip(),
                    "options": [o.rstrip("*") for o in options],
                    "absent": [o.rstrip("*") for o in options if o.endswith("*")],
                }
                problems = []
                if question["id"] in seen:
                    problems.append("duplicate id")
                if question["lens"] not in LENS_NAMES:
                    problems.append("unknown lens")
                if question["applies_to"] not in ("src", "test", "any", "outline", "repo"):
                    problems.append("bad applies_to")
                if question["source"] not in ("model", "script"):
                    problems.append("bad source")
                if len(question["options"]) < 2:
                    problems.append("needs two or more options")
                if problems:
                    raise SystemExit(f"{path}: question {question['id']!r}: {', '.join(problems)}")
                seen.add(question["id"])
                rows.append(question)
    return rows


class Ctx:
    """Everything a stage needs: the config, the working directory and the packaged data."""

    def __init__(self, cfg, workdir):
        self.cfg = cfg
        self.workdir = Path(workdir)
        self._questions = None

    def p(self, relative):
        return self.workdir / relative

    def repo(self, name):
        return next(r for r in self.cfg["repos"] if r["name"] == name)

    @property
    def bank_path(self):
        return Path(self.cfg["paths"]["questions"] or PACKAGE_DIR / "data" / "questions.csv")

    @property
    def seeds_path(self):
        """Return the team's list of banned constructs, or None when the config names none."""
        return Path(self.cfg["paths"]["avoid_seeds"]) if self.cfg["paths"]["avoid_seeds"] else None

    @property
    def prompts_dir(self):
        return Path(self.cfg["paths"]["prompts_dir"] or PACKAGE_DIR / "prompts")

    @property
    def questions(self):
        if self._questions is None:
            self._questions = load_questions([self.bank_path, self.p("questions_promoted.csv")])
        return self._questions

    def reload_questions(self):
        self._questions = None

    def prompt(self, name):
        return read_text(self.prompts_dir / f"{name}.txt").rstrip("\n")

    @property
    def prompt_budget(self):
        """Tokens one prompt may use: the model's window less the answer and thinking allowances.

        None when model.context_tokens is 0, which means the window is unknown and nothing is checked.
        """
        window = self.cfg["model"]["context_tokens"]
        if not window:
            return None
        return window - self.cfg["call"]["max_output_tokens"] - self.cfg["call"]["reasoning_tokens"]

    def active_repos(self):
        return [r for r in self.cfg["repos"] if r["tier"] != "excluded"]
