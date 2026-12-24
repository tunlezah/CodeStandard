"""The output parser is the gate between the model and the standard, so it gets the most tests."""

import unittest

from stdx.config import PACKAGE_DIR, load_questions
from stdx.parse import (
    anchor_place,
    find_anchor,
    parse_avoid_blocks,
    parse_cluster,
    parse_draft,
    parse_observe,
    pattern_problem,
    strip_reasoning,
)

UNIT = {"unit_id": "u-1"}
TAGS = {"U1": UNIT, "U2": {"unit_id": "u-2"}}
LINEMAPS = {
    "U1": {41: "def load_config(path):", 42: "    return a | b"},
    "U2": {12: "cfg_mgr = None"},
}
QUESTIONS = {
    "NAM-06": {"options": ["full_words", "heavily_abbreviated"], "absent": []},
    "NAM-08": {"options": ["leading_underscore", "not_marked"], "absent": ["not_marked"]},
}


def observe(raw, **kwargs):
    return parse_observe(raw, TAGS, QUESTIONS, LINEMAPS, **kwargs)


class ParseObserveTest(unittest.TestCase):
    def test_accepts_a_well_formed_answer(self):
        answers, _, rejects, _ = observe("A|U1|NAM-06|full_words|41|load_config")
        self.assertEqual(rejects, [])
        self.assertEqual(
            answers[0], {"tag": "U1", "qid": "NAM-06", "option": "full_words", "line": 41, "anchor": "load_config"}
        )

    def test_na_and_absent_options_need_no_line(self):
        answers, _, rejects, _ = observe("A|U1|NAM-06|NA|-|-\nA|U1|NAM-08|not_marked*|-|-\nA|U2|NAM-08|not_marked")
        self.assertEqual(rejects, [])
        self.assertEqual([a["option"] for a in answers], ["NA", "not_marked", "not_marked"])
        self.assertTrue(all(a["line"] == 0 for a in answers))

    def test_anchor_may_contain_pipes(self):
        answers, _, rejects, _ = observe("A|U1|NAM-06|full_words|42|a | b")
        self.assertEqual(rejects, [])
        self.assertEqual(answers[0]["anchor"], "a | b")

    def test_anchor_one_line_off_is_corrected(self):
        answers, _, _, _ = observe("A|U1|NAM-06|full_words|42|load_config")
        self.assertEqual(answers[0]["line"], 41)

    def test_rejections(self):
        cases = {
            "A|U9|NAM-06|full_words|41|load_config": "unknown unit",
            "A|U1|NAM-99|full_words|41|load_config": "unknown question",
            "A|U1|NAM-06|camelCase|41|load_config": "unknown option",
            "A|U1|NAM-06|full_words|-|-": "missing line",
            "A|U1|NAM-06|full_words|41|not_there": "anchor not on line",
            "A|U1|NAM-06|full_words|90|load_config": "anchor not on line",
            "A|U1": "field count",
            "Here are my findings:": "not a finding line",
            "N|U1|opinion|41|Uses a helper|load_config": "unknown note kind",
            "N|U1|practice|41|Good clean naming|load_config": "judgement word",
            "N|U1|practice|41|Uses a helper|missing": "anchor not on line",
            "N|U1|practice|41|Uses a helper": "field count",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                _, _, rejects, _ = observe(line)
                self.assertEqual([r["reason"] for r in rejects], [reason])

    def test_duplicates_are_dropped_and_two_styles_are_kept(self):
        raw = "A|U1|NAM-06|full_words|41|load_config\n" * 2 + "A|U1|NAM-06|heavily_abbreviated|41|(path)"
        answers, _, rejects, _ = observe(raw)
        self.assertEqual(rejects, [])
        self.assertEqual([a["option"] for a in answers], ["full_words", "heavily_abbreviated"])

    def test_an_anchor_must_be_able_to_identify_the_line(self):
        cases = {
            "A|U1|NAM-06|full_words|41|e": "anchor too short",
            "A|U1|NAM-06|full_words|41|-": "anchor too short",
            "A|U1|NAM-06|full_words|41|(:)": "anchor has no letter or digit",
            "A|U1|NAM-06|full_words|41|def": "anchor is only a keyword",
            "A|U1|NAM-06|full_words|42|return": "anchor is only a keyword",
            "N|U1|practice|41|Uses a config loader|def": "anchor is only a keyword",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                answers, notes, rejects, _ = observe(line)
                self.assertEqual((answers, notes), ([], []))
                self.assertEqual(rejects[0]["reason"], reason)
        self.assertIsNone(find_anchor({41: "def load_config(path):"}, 41, "def"))

    def test_a_keyword_of_go_rust_or_cpp_cannot_identify_the_line(self):
        linemap = {
            7: "\tdefer f.Close()",
            8: "\tfor i := range items {",
            9: "    let mut count = match kind {",
            10: "    unsafe { ptr.read() }",
            11: "constexpr int kLimit = 4;",
            12: "template <typename T> T* make() noexcept { return nullptr; }",
        }
        keywords = [
            (7, "defer"), (8, "range"), (9, "mut"), (9, "match"), (10, "unsafe"), (11, "constexpr"),
            (12, "typename"), (12, "noexcept"), (12, "nullptr"),
        ]
        for line, word in keywords:
            with self.subTest(word=word):
                self.assertIsNone(find_anchor(linemap, line, word))
        for line, anchor in {7: "f.Close()", 8: "range items", 9: "mut count", 11: "kLimit"}.items():
            with self.subTest(anchor=anchor):
                self.assertEqual(find_anchor(linemap, line, anchor), line)

    def test_the_example_lines_in_the_prompt_are_refused_when_copied(self):
        prompt = (PACKAGE_DIR / "prompts" / "observe_user.txt").read_text(encoding="utf-8")
        example = [line for line in prompt.split("\nEXAMPLE", 1)[1].splitlines() if line[:2] in ("A|", "N|")]
        self.assertEqual(len(example), 5)
        bank = {q["id"]: q for q in load_questions([PACKAGE_DIR / "data" / "questions.csv"])}
        # even a unit that really has the example's names on the example's lines does not make them answers
        linemaps = {"U1": {41: "def load_config(path):"}, "U2": {12: "cfg_mgr = None", 88: "retries = 3"}}
        answers, notes, rejects, _ = parse_observe("\n".join(example), TAGS, bank, linemaps)
        self.assertEqual((answers, notes), ([], []))
        self.assertEqual([r["reason"] for r in rejects], ["unknown question"] * 4 + ["anchor not on line"])

    def test_anchor_place_tells_code_from_comments_and_strings(self):
        line = '    secret = os.environ["SIGNING_KEY"]  # read from the environment'
        code = '    secret = os.environ[             ]                             '
        self.assertEqual(len(line), len(code))
        self.assertEqual(anchor_place("os.environ", line, code), "code")
        self.assertEqual(anchor_place("from the environment", line, code), "comment_or_string")
        self.assertEqual(anchor_place("SIGNING_KEY", line, code), "comment_or_string")
        # an anchor that covers code and a string is evidence from code
        self.assertEqual(anchor_place('secret = os.environ["SIGNING_KEY"]', line, code), "code")
        self.assertEqual(anchor_place("secret  =  os.environ", line, code), "code")
        # a name that is in a comment and also in the code counts as code; text that is not there has no place
        self.assertEqual(anchor_place("eval(", "x = eval(y)  # eval(z)", "x = eval(y)           "), "code")
        self.assertEqual(anchor_place("[REDACTED]", line, code), "")

    def test_missing_lists_every_unanswered_pair(self):
        _, _, _, missing = observe("A|U1|NAM-06|full_words|41|load_config")
        self.assertEqual(sorted(missing), [("U1", "NAM-08"), ("U2", "NAM-06"), ("U2", "NAM-08")])

    def test_code_fences_bullets_and_case_are_tolerated(self):
        raw = "```\n- A|u1|NAM-06|full_words|41|load_config\n```"
        answers, _, rejects, _ = observe(raw)
        self.assertEqual((len(answers), rejects), (1, []))

    def test_notes_are_capped_per_unit(self):
        raw = "\n".join("N|U1|practice|41|Uses a config loader|load_config" for _ in range(3))
        _, notes, rejects, _ = observe(raw, max_notes=2)
        self.assertEqual(len(notes), 2)
        self.assertEqual(rejects[0]["reason"], "too many notes")

    def test_find_anchor_ignores_whitespace_differences(self):
        self.assertEqual(find_anchor({5: "x  =   1"}, 5, "x = 1"), 5)
        self.assertIsNone(find_anchor({5: "x = 1"}, 5, ""))


class ReasoningTest(unittest.TestCase):
    THOUGHTS = (
        "<think>\nMaybe it is abbreviated.\nA|U1|NAM-06|heavily_abbreviated|41|load_config\n"
        "C|G9|Drafted in thought|n1\nR|X|Draft|We draft.|See load_config.\nNo, the names are full words.\n</think>\n"
    )

    def test_answer_lines_inside_thinking_text_are_not_findings(self):
        answer = "A|U1|NAM-06|full_words|41|load_config"
        self.assertEqual(observe(self.THOUGHTS + answer), observe(answer))
        groups = "C|G1|Wraps network calls in a retry helper|n1,n2"
        self.assertEqual(parse_cluster(self.THOUGHTS + groups, ["n1", "n2"]), parse_cluster(groups, ["n1", "n2"]))
        rule = "R|X|Spell names out|We write names in full.|See load_config."
        items = {"X": ["def load_config(path):"]}
        self.assertEqual(parse_draft(self.THOUGHTS + rule, items), parse_draft(rule, items))
        block = "CANDIDATE: eval\nPATTERN: eval\\(\nEXAMPLE: eval(x)\n"
        thought = "<thinking>\nCANDIDATE: exec\nPATTERN: exec\\(\nEXAMPLE: exec(x)\n</thinking>\n"
        self.assertEqual(parse_avoid_blocks(thought + block), parse_avoid_blocks(block))

    def test_a_dropped_opening_tag_and_a_cut_off_thought_are_handled(self):
        answer = "A|U1|NAM-06|full_words|41|load_config"
        no_opening = "It could be A|U1|NAM-06|heavily_abbreviated|41|load_config\n</think>\n" + answer
        self.assertEqual(strip_reasoning(no_opening).strip(), answer)
        cut_off = answer + "\n<think>\nA|U2|NAM-06|full_words|12|cfg_mgr"
        self.assertEqual(strip_reasoning(cut_off).strip(), answer)
        self.assertEqual(strip_reasoning(answer), answer)


class ParseClusterTest(unittest.TestCase):
    def test_every_id_lands_in_exactly_one_group(self):
        raw = "C|G1|Wraps calls in retry|n1,n2\nC|G2|Logs with module name|n2,n3\nC|G3|Invented|n9"
        groups, dropped = parse_cluster(raw, ["n1", "n2", "n3", "n4"])
        self.assertEqual(
            groups, [("Wraps calls in retry", ["n1", "n2"]), ("Logs with module name", ["n3"]), ("MISC", ["n4"])]
        )
        self.assertEqual(dropped, 1)

    def test_misc_groups_are_merged(self):
        groups, dropped = parse_cluster("C|G1|MISC|n1\nC|G2|misc|n2", ["n1", "n2"])
        self.assertEqual((groups, dropped), ([("MISC", ["n1", "n2"])], 0))


class AvoidTest(unittest.TestCase):
    def test_blocks_are_parsed_and_incomplete_ones_dropped(self):
        raw = (
            "CANDIDATE: wildcard imports\nBASIS: imports\nPATTERN: ^from\\s+\\S+\\s+import\\s+\\*\n"
            "EXAMPLE: from os import *\n\nCANDIDATE: no pattern here\nEXAMPLE: x\n"
        )
        blocks = parse_avoid_blocks(raw)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["pattern"], "^from\\s+\\S+\\s+import\\s+\\*")

    def test_pattern_self_test(self):
        self.assertIsNone(pattern_problem(r"\beval\s*\(", "x = eval(y)"))
        self.assertIn("compile", pattern_problem("(", "x"))
        self.assertIn("own example", pattern_problem(r"\bexec\(", "x = eval(y)"))
        self.assertIn("empty", pattern_problem(r"\s*", "x"))


class ParseDraftTest(unittest.TestCase):
    ITEMS = {"NAM-06": ["def load_config(path):"], "DOC-08": []}

    def test_accepts_text_that_refers_to_the_code(self):
        raw = "R|NAM-06|Spell names out|We write names in full.|Functions read as phrases, such as load_config."
        rules, rejects = parse_draft(raw, self.ITEMS)
        self.assertEqual(rejects, [])
        self.assertEqual(rules["NAM-06"]["title"], "Spell names out")

    def test_rejections(self):
        cases = {
            "R|NAM-99|T|We do.|load_config": "unknown item",
            "R|NAM-06|T|We do this in 90% of files.|load_config": "number in text",
            "R|NAM-06|T|We do this in 12 files.|load_config": "number in text",
            "R|NAM-06|T|We write names in full.|Names are long and clear.": "detail does not refer to the code",
            "R|NAM-06||We write names in full.|load_config": "empty title or rule",
            "R|NAM-06|T|We do.": "field count",
        }
        for line, reason in cases.items():
            with self.subTest(line=line):
                _, rejects = parse_draft(line, self.ITEMS)
                self.assertEqual([r["reason"] for r in rejects], [reason])

    def test_rule_must_open_with_the_words_its_standing_allows(self):
        raw = "R|NAM-06|T|We always write names in full.|See load_config."
        rules, rejects = parse_draft(raw, self.ITEMS, {"NAM-06": "Most of our code"})
        self.assertEqual((rules, [r["reason"] for r in rejects]), ({}, ["rule does not open as told"]))
        raw = "R|NAM-06|T|Most of our code writes names in full.|See load_config."
        self.assertIn("NAM-06", parse_draft(raw, self.ITEMS, {"NAM-06": "Most of our code"})[0])

    def test_identifiers_with_digits_are_not_numbers(self):
        raw = "R|NAM-06|T|We hash with sha256 helpers.|See load_config and utf8 handling."
        rules, rejects = parse_draft(raw, self.ITEMS)
        self.assertEqual((len(rules), rejects), (1, []))

    def test_items_without_code_skip_the_code_check(self):
        rules, _ = parse_draft(
            "R|DOC-08|No dead code|We keep no commented-out code.|Files hold live code only.", self.ITEMS
        )
        self.assertIn("DOC-08", rules)


if __name__ == "__main__":
    unittest.main()
