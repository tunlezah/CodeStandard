"""Script measurement: glob matching, name classification, Python ast measures, masking, import cycles."""

import unittest

from stdx.inventory import file_role
from stdx.lang_python import chunk_python, import_graph, mask_python, measure_python
from stdx.measure import file_name_answer, file_stats
from stdx.util import glob_match, name_case, window_chunks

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


if __name__ == "__main__":
    unittest.main()
