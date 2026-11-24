"""A deterministic stand-in for the model, used by tests, CI and the demo. It is not a model.

Behaviour, so tests can steer it:
- observe: answers every question with its first option, anchored on the unit's first code line.
  Documents answer NA, except NAM-01 when the document mentions snake_case.
  A line containing 'MOCK <question id>=<option>' in a unit overrides that answer.
  Promoted (X-) questions get 'yes' when the unit calls retry(, otherwise 'no'.
  In the ERR lens a line calling retry( yields a practice note. A line saying 'do not use'
  yields an avoid note (DOC lens, code) or a declared note (NAM lens, documents).
- cluster: groups notes with identical text.
- avoid: proposes bare except clauses for Python, nothing for other languages.
- draft: writes a plain sentence per item that names one identifier from the item's code.
"""

import re

from .parse import meaningful_idents

WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{3,}")
OVERRIDE = re.compile(r"MOCK ([A-Z]+-\d+)=(\w+)")


class MockModel:
    def __init__(self, ctx):
        self.ctx = ctx
        self.calls = 0

    def complete(self, system, user, meta):
        self.calls += 1
        return getattr(self, "_" + meta["stage"])(meta)

    def _observe(self, meta):
        out = []
        for tag, linemap in meta["linemaps"].items():
            text = "\n".join(linemap.values())
            overrides = dict(OVERRIDE.findall(text))
            first = next(((n, WORD.search(t).group(0)) for n, t in linemap.items() if WORD.search(t)), None)
            retry = next(((n, "retry(") for n, t in linemap.items() if "retry(" in t), None)
            is_doc = meta["call"]["role"] == "doc"
            stated = next(((n, "snake_case") for n, t in linemap.items() if "snake_case" in t), None)
            for q in meta["questions"]:
                if is_doc:
                    option, where = ("snake_case", stated) if q["id"] == "NAM-01" and stated else ("NA", None)
                elif q["id"].startswith("X-"):
                    option, where = ("yes", retry) if retry else ("no", None)
                else:
                    option, where = overrides.get(q["id"], q["options"][0]), first
                if option in q["absent"] or where is None:
                    option = option if option in q["absent"] else "NA"
                    out.append(f"A|{tag}|{q['id']}|{option}|-|-")
                else:
                    out.append(f"A|{tag}|{q['id']}|{option}|{where[0]}|{where[1]}")
            lens = meta["call"]["lens"]
            if meta["call"]["round"] == 1 and lens in ("ERR", "DOC", "NAM"):
                if retry and lens == "ERR":
                    out.append(f"N|{tag}|practice|{retry[0]}|Wraps calls in a shared retry helper|retry(")
                for n, t in linemap.items():
                    found = re.search(r"do not use \w+", t, re.I) if lens != "ERR" else None
                    if found and lens == ("NAM" if is_doc else "DOC"):
                        kind = "declared" if is_doc else "avoid"
                        out.append(f"N|{tag}|{kind}|{n}|Says {found.group(0).lower()}|{found.group(0)}")
                        break
        return "\n".join(out)

    def _clusters(self, meta):
        groups = {}
        for note_id, text in meta["items"]:
            groups.setdefault(text.lower(), []).append(note_id)
        return "\n".join(
            f"C|G{i}|{text.capitalize()}|{','.join(ids)}" for i, (text, ids) in enumerate(groups.items(), 1)
        )

    def _avoid(self, meta):
        if meta["lang"] != "python":
            return "NONE"
        return (
            "CANDIDATE: bare except clauses\n"
            "BASIS: mock proposal\n"
            "PATTERN: ^\\s*except\\s*:\n"
            "EXAMPLE: except:\n"
        )

    def _draft(self, meta):
        out = []
        for item in meta["items"]:
            words = sorted(meaningful_idents(" ".join(item["code"])))
            detail = (
                f"For example, see {words[0]} in the cited code." if words else "This is how the sampled code reads."
            )
            practice = item["practice"].replace("_", " ")
            if item["voice"].startswith("an instruction"):
                rule = f"Use {practice}."
            else:
                rule = f"{item['voice']} {'uses' if item['voice'].startswith('Most') else 'use'} {practice}."
            out.append(f"R|{item['id']}|Use {practice[:40]}|{rule}|{detail}")
        return "\n".join(out)
