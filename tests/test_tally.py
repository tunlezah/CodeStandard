"""Standing arithmetic: every number in the standard comes from these functions."""

import unittest

from stdx.tally import file_view, stability, summarise, team_standing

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
    def test_positive_option_beats_absent_in_the_same_file(self):
        answers = [
            {"repo": "a", "path": "f.py", "option": "present", "line": 3},
            {"repo": "a", "path": "f.py", "option": "absent", "line": 0},
            {"repo": "a", "path": "g.py", "option": "absent", "line": 0},
        ]
        view = file_view(answers, absent=["absent"])
        self.assertEqual(list(view["a"]["f.py"]), ["present"])
        self.assertEqual(list(view["a"]["g.py"]), ["absent"])


if __name__ == "__main__":
    unittest.main()
