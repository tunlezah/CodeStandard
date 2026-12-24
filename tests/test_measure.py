"""Script measurement: glob matching, name classification, Python ast measures, masking, import cycles."""

import csv
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from stdx.inventory import file_role
from stdx import lang_c, lang_cpp
from stdx.lang_python import chunk_python, import_graph, mask_python, measure_python
from stdx.measure import file_name_answer, file_stats
from stdx.languages import masked_lines, measure, repo_context
from stdx.parse import pattern_problem
from stdx.lexing import code_lines, line_starts
from stdx.config import PACKAGE_DIR, load_questions
from stdx.util import glob_match, k_prefixed, name_case, redact_secrets, split_lines, window_chunks, write_text

SOURCE = '''"""Module docstring."""
import os
from pkg import helper

MAX_ITEMS = 10


class ResultStore:
    def save_result(self, result_id: str) -> None:
        """Save one result."""
        target_path = os.path.join("x", result_id)
        return None

    def _internal(self):
        pass


def load_result(result_id: str) -> dict:
    """Load one result."""
    return {}
'''


class UtilTest(unittest.TestCase):
    def test_glob_double_star_crosses_directories(self):
        self.assertTrue(glob_match("vendor/a.py", "**/vendor/**"))
        self.assertTrue(glob_match("src/vendor/x/a.py", "**/vendor/**"))
        self.assertFalse(glob_match("src/vendored.py", "**/vendor/**"))
        self.assertTrue(glob_match("web/app.min.js", "**/*.min.*"))
        self.assertFalse(glob_match("a/b.py", "*.py"))

    def test_name_case(self):
        cases = {
            "load_config": "snake_case",
            "loadConfig": "camelCase",
            "LoadConfig": "PascalCase",
            "MAX_SIZE": "UPPER_SNAKE",
            "run": "neutral",
            "_private_name": "snake_case",
            "Mixed_Case": "other",
        }
        for name, expected in cases.items():
            self.assertEqual(name_case(name), expected, name)

    def test_redaction_leaves_code_as_written(self):
        for line in (
            'secret = os.environ["PYAUTH_SIGNING_KEY"]',
            "def verify_token(token: str, expected: str) -> bool:",
            'scheme, _, token = header.partition(" ")',
            "def login(user, password=None):",
            'headers = {"Authorization": f"Bearer {token}"}',
            "if token == expected:",
            "token = lexer.next_token2()",
            "    char *token = strtok(buffer, delimiters);",
        ):
            self.assertEqual(redact_secrets(line), line)

    def test_redaction_masks_literal_credentials(self):
        self.assertEqual(redact_secrets('API_TOKEN = "abc123"'), 'API_TOKEN = "[REDACTED]"')
        self.assertEqual(redact_secrets("{'password': 'hunter2'}"), "{'password': '[REDACTED]'}")
        self.assertEqual(
            redact_secrets('headers["Authorization"] = "Bearer abc.def"'), 'headers["Authorization"] = "[REDACTED]"'
        )
        self.assertEqual(redact_secrets("export DB_PASSWORD=hunter22"), "export DB_PASSWORD=[REDACTED]")
        self.assertEqual(redact_secrets("Authorization: Bearer abc123def456"), "Authorization: [REDACTED]")
        self.assertEqual(redact_secrets("key = ghp_" + "a1" * 12), "key = [REDACTED]")

    def test_an_interrupted_write_leaves_the_old_file_and_no_partial_one(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "answers.jsonl"
            write_text(target, "old\n")
            with mock.patch("stdx.util.os.replace", side_effect=OSError("disk full")):
                with self.assertRaises(OSError):
                    write_text(target, "new and only half writ")
            self.assertEqual(target.read_text(), "old\n")
            self.assertEqual([path.name for path in Path(folder).iterdir()], ["answers.jsonl"])

    def test_window_chunks_cover_every_line_once(self):
        lines = ["x = 1"] * 50
        spans = window_chunks(lines, 20)
        covered = [n for start, end in spans for n in range(start, end + 1)]
        self.assertEqual(covered, list(range(1, 51)))

    def test_file_role(self):
        self.assertEqual(file_role("tests/test_a.py", "python"), "test")
        self.assertEqual(file_role("src/a_test.go", "go"), "test")
        self.assertEqual(file_role("scripts/deploy.py", "python"), "script")
        self.assertEqual(file_role("src/latest.py", "python"), "src")
        self.assertEqual(file_role("CONTRIBUTING.md", "doc"), "doc")

    def test_rust_test_files_beside_their_module_are_tests(self):
        self.assertEqual(file_role("src/store/tests.rs", "rust"), "test")
        self.assertEqual(file_role("src/store/codec_tests.rs", "rust"), "test")
        self.assertEqual(file_role("src/latest.rs", "rust"), "src")
        self.assertEqual(file_role("src/contests.rs", "rust"), "src")

    def test_file_name_answer(self):
        self.assertEqual(file_name_answer("src/load_config.py"), "snake_case")
        self.assertEqual(file_name_answer("src/load-config.js"), "kebab-case")
        self.assertEqual(file_name_answer("src/LoadConfig.java"), "PascalCase")
        self.assertIsNone(file_name_answer("src/main.py"))

    def test_file_stats_detects_indent(self):
        self.assertEqual(file_stats(["def f():", "    return 1"], "python")["indent"], "spaces-4")
        self.assertEqual(file_stats(["func f() {", "\treturn 1", "}"], "go")["indent"], "tabs")


class PythonTest(unittest.TestCase):
    def test_measures_naming_docs_and_types(self):
        answers = {(qid, option) for qid, option, _, _ in measure_python(SOURCE)["answers"]}
        self.assertIn(("NAM-01", "snake_case"), answers)
        self.assertIn(("NAM-02", "snake_case"), answers)
        self.assertIn(("NAM-03", "PascalCase"), answers)
        self.assertIn(("NAM-04", "UPPER_SNAKE"), answers)
        self.assertIn(("DOC-01", "all_or_nearly_all"), answers)
        self.assertIn(("TYP-01", "public_only"), answers)

    def test_answers_cite_a_real_line(self):
        lines = SOURCE.splitlines()
        for qid, option, line, anchor in measure_python(SOURCE)["answers"]:
            if line:
                self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_mixed_styles_are_both_reported(self):
        source = "def load_it():\n    pass\n\ndef saveIt():\n    pass\n"
        options = {option for qid, option, _, _ in measure_python(source)["answers"] if qid == "NAM-01"}
        self.assertEqual(options, {"snake_case", "camelCase"})

    def test_unparseable_file_returns_none(self):
        self.assertIsNone(measure_python("def broken(:\n"))

    def test_mask_hides_comments_and_strings_only(self):
        masked = mask_python('x = eval(y)  # eval(z)\ns = "eval(q)"\n')
        self.assertIn("eval(y)", masked[0])
        self.assertNotIn("eval(z)", masked[0])
        self.assertNotIn("eval", masked[1])
        self.assertEqual(len(masked), 2)

    def test_import_graph_finds_cycles(self):
        imports = {"src/pkg/a.py": ["pkg.b"], "src/pkg/b.py": [".a"], "src/pkg/c.py": ["pkg.a", "os"]}
        edges, cycles = import_graph(imports)
        self.assertEqual(cycles, [["src/pkg/a.py", "src/pkg/b.py"]])
        self.assertEqual(edges["src/pkg/c.py"], {"src/pkg/a.py"})

    def test_chunks_split_at_definitions_and_cover_the_body(self):
        body = "\n\n".join(f"def function_{i}():\n" + "    value = 1\n" * 40 for i in range(6))
        source = "import os\n\n" + body + "\n"
        header_end, spans = chunk_python(source, 200)
        self.assertEqual(header_end, 1)
        self.assertGreater(len(spans), 1)
        lines = source.splitlines()
        for start, _ in spans[1:]:
            self.assertTrue(lines[start - 1].startswith("def "), lines[start - 1])
        self.assertEqual(spans[0][0], 2)
        self.assertEqual(spans[-1][1], len(lines))


C_SNAKE = """#include "reader.h"
#define MAX_READINGS 16

struct sensor_reading {
    int raw_value;
};

static int read_sensor(struct sensor_reading *out)
{
    return 0;
}
"""


class CTest(unittest.TestCase):
    def options(self, source, qid):
        return {option for found, option, _, _ in lang_c.measure(source, "reader.c")["answers"] if found == qid}

    def test_measures_function_type_and_macro_names(self):
        self.assertEqual(self.options(C_SNAKE, "NAM-01"), {"snake_case"})
        self.assertEqual(self.options(C_SNAKE, "NAM-03"), {"snake_case"})
        self.assertEqual(self.options(C_SNAKE, "NAM-04"), {"UPPER_SNAKE"})

    def test_camel_case_functions_and_pascal_case_types(self):
        source = "typedef struct SensorReader SensorReader;\nint readSensor(int rawValue)\n{\n    return rawValue;\n}\n"
        self.assertEqual(self.options(source, "NAM-01"), {"camelCase"})
        self.assertEqual(self.options(source, "NAM-03"), {"PascalCase"})

    def test_cpp_names_are_read_from_the_declarations(self):
        source = "class SensorReader {};\nint readSensor(int rawValue)\n{\n    int scaledValue = rawValue;\n    return scaledValue;\n}\n"
        answers = lang_cpp.measure(source, "reader.cc")["answers"]
        found = {(qid, option) for qid, option, _, _ in answers if qid.startswith("NAM")}
        self.assertEqual(found, {("NAM-01", "camelCase"), ("NAM-02", "camelCase"), ("NAM-03", "PascalCase")})

    def test_mixed_styles_are_both_reported(self):
        source = "int read_sensor(void)\n{\n    return 0;\n}\nint readSensor(void)\n{\n    return 0;\n}\n"
        self.assertEqual(self.options(source, "NAM-01"), {"snake_case", "camelCase"})

    def test_answers_cite_a_real_line(self):
        lines = C_SNAKE.splitlines()
        for qid, option, line, anchor in lang_c.measure(C_SNAKE, "reader.c")["answers"]:
            if line:
                self.assertIn(anchor, lines[line - 1], (qid, option))

    def test_names_in_comments_and_strings_are_not_counted(self):
        source = '/* int oldStyle(void) */\n// int otherStyle(void)\nconst char *text = "int inString(void)";\n'
        self.assertEqual(self.options(source, "NAM-01"), set())

    def test_a_call_after_return_is_not_a_definition(self):
        source = (
            "int read_sensor(void)\n{\n    if (ready)\n        return computeValue(1);\n"
            "    else\n        return SomeLib_Init(2);\n}\n"
        )
        self.assertEqual(self.options(source, "NAM-01"), {"snake_case"})

    def test_single_lowercase_words_say_nothing_about_the_function_style(self):
        self.assertEqual(self.options("int main(void)\n{\n    return 0;\n}\n", "NAM-01"), set())


if __name__ == "__main__":
    unittest.main()


PAGED = {
    "python": "import os\n\x0c\ndef first():\n    return 1\n\n"
              "label = 'a\u2028b'\n\ndef readValue():\n    row_count = 2\n",
    "c": "#include <stdio.h>\n\x0c\nint first(void) {\n    return 1;\n}\n"
         "\x0c\nint readValue(void) {\n    int rowCount = 2;\n}\n",
    "cpp": "class Store {\x0c\n};\n\x0c\nint readValue() {\n    int rowCount = 2;\n    return rowCount;\n}\n",
    "go": "package store\n\x0c\nfunc readValue() int {\n\trow_count := 2\n\treturn row_count\n}\n",
    "rust": "\x0c\nfn read_value() -> i32 {\n    let rowCount = 2;\n    rowCount\n}\n",
}


class LineNumberTest(unittest.TestCase):
    """A form feed, a vertical tab or a line separator ends no line: compilers, editors and ast agree."""

    def test_only_a_newline_or_a_carriage_return_ends_a_line(self):
        line = "a\x0cb\x0bc\x1cd\x85e\u2028f\u2029g"
        self.assertEqual(split_lines(line + "\r\nh\ri\n"), [line, "h", "i"])
        self.assertEqual([split_lines(text) for text in ("", "\n", "a", "a\n\n")], [[], [""], ["a"], ["a", ""]])
        self.assertEqual(line_starts("a\x0c\nb\nc"), [0, 3, 5])
        self.assertEqual(len(code_lines("int a;\x0c /* x\x0c */\nint b;\n", "c")), 2)

    def test_every_script_answer_cites_the_line_that_holds_its_anchor(self):
        for lang, text in PAGED.items():
            lines = split_lines(text)
            reading = measure(lang, text, f"src/store.{lang}", repo_context(lang, Path("."), []))
            cited = [(qid, line, anchor) for qid, _, line, anchor in reading["answers"] if line and anchor]
            with self.subTest(lang=lang):
                self.assertTrue(any(anchor in ("readValue", "read_value") for _, _, anchor in cited))
                for qid, line, anchor in cited:
                    self.assertIn(anchor, lines[line - 1], (qid, line))

    def test_python_masks_and_chunks_by_the_same_lines(self):
        text = "x = 1\x0c  # note\ndef f():\n    return 'a\u2028b'  # end\n"
        masked = mask_python(text)
        self.assertEqual([len(line) for line in masked], [len(line) for line in split_lines(text)])
        self.assertEqual([line.split() for line in masked], [["x", "=", "1"], ["def", "f():"], ["return"]])
        text = PAGED["python"] + "\n\ndef last():\n    return 3\n"
        lines = split_lines(text)
        _, spans = chunk_python(text, 16)
        self.assertEqual(spans[-1][1], len(lines))
        self.assertEqual([lines[start - 1] for start, _ in spans[1:]], ["def readValue():", "def last():"])


BANK = PACKAGE_DIR / "data" / "questions.csv"


class ConstantNameTest(unittest.TestCase):
    """NAM-04: a k before a capital, kMaxRows, is a constant style of its own in every language."""

    SOURCES = {
        "python": "kMaxRows = 10\nRETRY_LIMIT = 3\n",
        "c": "static const int kMaxRows = 10;\nstatic const int RETRY_LIMIT = 3;\n",
        "cpp": "constexpr int kMaxRows = 10;\nconstexpr int RETRY_LIMIT = 3;\n",
        "go": "package store\n\nconst kMaxRows = 10\nconst RETRY_LIMIT = 3\n",
        "rust": "const kMaxRows: usize = 10;\nconst RETRY_LIMIT: usize = 3;\n",
    }

    def test_a_k_before_a_capital_is_its_own_style(self):
        for lang, text in self.SOURCES.items():
            reading = measure(lang, text, f"src/store.{lang}", repo_context(lang, Path("."), []))
            found = {(option, anchor) for qid, option, _, anchor in reading["answers"] if qid == "NAM-04"}
            with self.subTest(lang=lang):
                self.assertEqual(found, {("kPascalCase", "kMaxRows"), ("UPPER_SNAKE", "RETRY_LIMIT")})
        self.assertIn("kPascalCase", next(q for q in load_questions([BANK]) if q["id"] == "NAM-04")["options"])
        self.assertEqual([k_prefixed(name) for name in ("kMaxRows", "kHTTP", "kind", "k", "kMax_rows")],
                         [True, True, False, False, False])


class SeedListTest(unittest.TestCase):
    """The demo's example seed list: one pattern per banned construct, in each language stdx reads."""

    def test_every_seed_finds_its_own_example_where_it_searches(self):
        path = Path(__file__).resolve().parent.parent / "examples" / "demo" / "avoid_seeds.csv"
        with open(path, newline="", encoding="utf-8") as handle:
            rows = list(csv.DictReader(handle))
        self.assertEqual({row["lang"] for row in rows}, {"python", "c", "cpp", "go", "rust"})
        for row in rows:
            with self.subTest(seed=row["id"]):
                self.assertIsNone(pattern_problem(row["pattern"], row["example"]))
                # a seed that searches code must find its example once comments and strings are blanked
                lines = masked_lines(row["lang"], row["example"]) if row["scope"] == "code" else [row["example"]]
                self.assertTrue(any(re.search(row["pattern"], line) for line in lines))
