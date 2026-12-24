"""Standing arithmetic: every number in the standard comes from these functions."""

import shutil
import tempfile
import unittest
from pathlib import Path

from stdx.cli import main
from stdx.tally import file_view, stability, summarise, team_standing
from stdx.util import read_json

TH = {"repo_follows": 0.70, "consensus_repos": 0.80, "majority_repos": 0.50}


def repo(option, n, other=None, m=0):
    return [[option]] * n + [[other]] * m


class StandingTest(unittest.TestCase):
    def test_consensus_when_all_repos_follow(self):
        lists = {"a": repo("x", 10), "b": repo("x", 8, "y", 2), "c": repo("x", 9, "y", 1)}
        standing, winner, per_repo = team_standing(lists, TH, min_units=10)
        self.assertEqual((standing, winner), ("consensus", "x"))
        self.assertEqual(per_repo["b"]["share"], 0.8)

    def test_majority_when_one_of_three_differs(self):
        lists = {"a": repo("x", 10), "b": repo("x", 10), "c": repo("y", 10)}
        self.assertEqual(team_standing(lists, TH, 10)[:2], ("majority", "x"))

    def test_split_when_no_option_has_more_than_half(self):
        lists = {"a": repo("x", 10), "b": repo("y", 10)}
        self.assertEqual(team_standing(lists, TH, 10)[:2], ("split", None))

    def test_repo_below_follow_threshold_has_no_vote(self):
        lists = {"a": repo("x", 6, "y", 4), "b": repo("x", 10)}
        standing, winner, per_repo = team_standing(lists, TH, 10)
        self.assertIsNone(per_repo["a"]["dominant"])
        self.assertEqual((standing, winner), ("split", None))

    def test_insufficient_below_minimum_evidence(self):
        self.assertEqual(team_standing({"a": repo("x", 3)}, TH, 10)[0], "insufficient")
        self.assertEqual(team_standing({"a": repo("x", 3)}, TH, 1, min_repos=2)[0], "insufficient")

    def test_one_big_repo_does_not_outvote_two_small_ones(self):
        lists = {"big": repo("y", 500), "s1": repo("x", 10), "s2": repo("x", 10)}
        self.assertEqual(team_standing(lists, TH, 10)[:2], ("majority", "x"))

    def test_mixed_file_gives_each_option_a_share(self):
        summary = summarise([["x", "y"], ["x"], ["x"]], 0.7)
        self.assertEqual(summary["options"], {"x": 2.5, "y": 0.5})
        self.assertEqual(summary["dominant"], "x")

    def test_stability_is_high_for_clear_results_and_lower_for_marginal_ones(self):
        clear = {"a": repo("x", 30), "b": repo("x", 30)}
        marginal = {"a": repo("x", 15, "y", 6), "b": repo("x", 15, "y", 6)}
        self.assertEqual(stability(clear, TH, 10, 1, ("consensus", "x"), "seed"), 1.0)
        self.assertLess(stability(marginal, TH, 10, 1, ("consensus", "x"), "seed"), 0.9)


class FileViewTest(unittest.TestCase):
    def test_positive_option_beats_absent_and_absence_alone_is_no_evidence(self):
        answers = [
            {"repo": "a", "path": "f.py", "option": "present", "line": 3},
            {"repo": "a", "path": "f.py", "option": "absent", "line": 0},
            {"repo": "a", "path": "g.py", "option": "absent", "line": 0},
        ]
        view = file_view(answers, absent=["absent"])
        self.assertEqual(list(view["a"]["f.py"]), ["present"])
        self.assertNotIn("g.py", view["a"])

    def test_a_scripts_not_there_is_a_fact_about_the_file_and_votes(self):
        answers = [
            {"repo": "a", "path": "f.py", "option": "absent", "line": 0, "source": "script"},
            {"repo": "a", "path": "g.py", "option": "absent", "line": 0, "source": "model"},
            {"repo": "a", "path": "h.py", "option": "present", "line": 3, "source": "script"},
        ]
        view = file_view(answers, absent=["absent"])
        self.assertEqual(sorted(view["a"]), ["f.py", "h.py"])
        self.assertEqual(list(view["a"]["f.py"]), ["absent"])


class ScriptEvidenceTest(unittest.TestCase):
    """What a script counts over every file is not second-guessed like what a model read in a sample."""

    def run_repo(self, files):
        tmp = Path(tempfile.mkdtemp(prefix="stdx-tally-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        for name, text in files.items():
            target = tmp / "repo" / "src" / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        config = tmp / "stdx.toml"
        config.write_text(
            'min_files_per_language = 1\nrecency_months = 0\n[[repos]]\nname = "a"\npath = "repo"\n'
            '[thresholds]\nmin_evidence_units = 3\n[model]\nmode = "mock"\n'
        )
        self.assertEqual(main(["--config", str(config), "run-all", "--no-checkpoints"]), 0)
        return read_json(tmp / "stdx-work" / "tallies" / "tallies.json")["languages"]["python"]

    def test_code_with_none_of_a_thing_is_reported_as_having_none(self):
        files = {f"m{i}.py": f"def load_item_{i}(key):\n    return key\n" for i in range(5)}
        annotations = self.run_repo(files)["TYP-01"]
        self.assertEqual((annotations["standing"], annotations["winner"]), ("consensus", "none"))
        self.assertEqual(annotations["files_following"], 5)

    def test_a_script_answer_in_few_files_is_still_evidence(self):
        # only names of more than one word show a file-naming style: three files in twenty here
        files = {f"m{i}.py": "x = 1\n" for i in range(17)}
        files.update({f"load_data_{i}.py": "x = 1\n" for i in range(3)})
        naming = self.run_repo(files)["NAM-05"]
        self.assertEqual(naming["evidence_share"], 0.15)
        self.assertEqual((naming["standing"], naming["winner"]), ("consensus", "snake_case"))

    def test_a_manifest_is_one_piece_of_evidence_for_its_repo(self):
        # a repo has one requirements file however many source files it has; two repos that agree are a rule
        tmp = Path(tempfile.mkdtemp(prefix="stdx-tally-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        config = 'min_files_per_language = 1\nrecency_months = 0\n[model]\nmode = "mock"\n'
        for name in ("a", "b"):
            (tmp / name / "src").mkdir(parents=True)
            (tmp / name / "requirements.txt").write_text("requests==2.31.0\nurllib3==2.2.1\n")
            for i in range(4):
                (tmp / name / "src" / f"m{i}.py").write_text(f"def load_item_{i}(key):\n    return key\n")
            config += f'[[repos]]\nname = "{name}"\npath = "{name}"\n'
        (tmp / "stdx.toml").write_text(config)
        self.assertEqual(main(["--config", str(tmp / "stdx.toml"), "run-all", "--no-checkpoints"]), 0)
        pinning = read_json(tmp / "stdx-work" / "tallies" / "tallies.json")["languages"]["python"]["DEP-05"]
        self.assertEqual((pinning["standing"], pinning["winner"]), ("consensus", "exact"))
        self.assertEqual((pinning["files_with_evidence"], pinning["files_asked"]), (2, 2))

    def test_every_file_a_script_answered_about_counts_as_asked(self):
        # function naming is a question about source files, and the script also reads the helpers in test files
        files = {"load.py": "def load_item(key):\n    return key\n"}
        files.update({f"test_load_{i}.py": "def make_item():\n    return 1\n" for i in range(2)})
        naming = self.run_repo(files)["NAM-01"]
        self.assertEqual((naming["files_with_evidence"], naming["files_asked"]), (3, 3))
        self.assertEqual(naming["evidence_share"], 1.0)


if __name__ == "__main__":
    unittest.main()
