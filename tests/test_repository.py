"""The files the documents name are in the repository, and each CI runs the checks AGENTS.md asks for."""

import re
import unittest
from pathlib import Path

from stdx.util import read_text

ROOT = Path(__file__).resolve().parent.parent


class RepositoryFilesTest(unittest.TestCase):
    def test_each_ci_runs_the_three_checks_agents_md_names(self):
        block = read_text(ROOT / "AGENTS.md").split("## Checking your work", 1)[1].split("```sh\n", 1)[1]
        checks = [line.strip() for line in block.split("```", 1)[0].splitlines() if line.strip()]
        self.assertEqual(len(checks), 3)
        for ci in (".gitlab-ci.yml", ".github/workflows/ci.yml"):
            text = read_text(ROOT / ci)
            for check in checks:
                with self.subTest(ci=ci, check=check):
                    self.assertIn(check if check.startswith("python3 ") else f"python3 {check}", text)

    def test_the_files_the_documents_name_exist(self):
        setup = read_text(ROOT / "docs" / "offline-setup.md")
        named = set(re.findall(r"`(\.git(?:lab|hub)[^`]*)`", setup))
        self.assertEqual(named, {".gitlab-ci.yml", ".gitlab/"})
        for path in (*named, ".gitlab/issue_templates/Default.md", ".gitlab/merge_request_templates/Default.md"):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).exists())
        # CONTRIBUTING asks for the merge request template; GitHub shows the same one for a pull request
        self.assertIn("using the template", read_text(ROOT / "CONTRIBUTING.md"))
        template = read_text(ROOT / ".gitlab" / "merge_request_templates" / "Default.md")
        self.assertEqual(read_text(ROOT / ".github" / "pull_request_template.md"), template)
