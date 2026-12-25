"""Repository facts the survey feature promises: version, ignore rule, README warning, CI limits."""

import re
import unittest
from pathlib import Path

import wifi_analyzer
from wifi_analyzer import ui

ROOT = Path(__file__).resolve().parent.parent


def step_block(workflow: str, name: str) -> str:
    """The text of the workflow step called `name`, up to the next step."""
    steps = re.split(r"(?m)^      - ", workflow)
    found = [s for s in steps if s.startswith(f"name: {name}")]
    assert len(found) == 1, (name, len(found))
    return found[0]


class RepoFilesTests(unittest.TestCase):
    def test_version(self):
        self.assertEqual(wifi_analyzer.__version__, "0.8.0")

    def test_survey_files_are_git_ignored_and_the_readme_warns(self):
        lines = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("*.wfsurvey", lines)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertRegex(readme, r"(?s)\.wfsurvey.{0,400}real network names")
        self.assertIn("this project's choices", readme)

    def test_ci_steps_have_a_three_minute_timeout_and_the_job_is_still_build(self):
        wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        self.assertRegex(wf, r"(?m)^  build:\n")
        for name in ("Self-test the built exe", "Take native Windows screenshots"):
            self.assertIn("timeout-minutes: 3\n", step_block(wf, name), name)

    def test_ci_expects_exactly_the_screenshots_the_program_writes(self):
        wf = (ROOT / ".github" / "workflows" / "build.yml").read_text(encoding="utf-8")
        block = step_block(wf, "Take native Windows screenshots")
        found = re.findall(r"\$png\.Count -ne (\d+)", block)
        self.assertEqual(len(found), 1)
        tabs = len(ui.TAB_NAMES) + len(ui.EXTRA_SHOTS)  # light and dark of each
        self.assertEqual(int(found[0]), 2 * tabs)
        self.assertIn("survey-compare", ui.EXTRA_SHOTS)
        self.assertIn("survey-plan", ui.EXTRA_SHOTS)

    def test_guard_finds_a_step_without_the_timeout(self):
        wf = "      - name: One\n        run: x\n      - name: Two\n        timeout-minutes: 3\n"
        self.assertNotIn("timeout-minutes: 3", step_block(wf, "One"))
        self.assertIn("timeout-minutes: 3", step_block(wf, "Two"))


if __name__ == "__main__":
    unittest.main()
