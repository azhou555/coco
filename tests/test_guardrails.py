import tempfile
import unittest

from coco import guardrails


class TestGuardrails(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.root.cleanup()

    def test_allows_ordinary_edit(self):
        verdict, _ = guardrails.evaluate(self.root.name, {"tool": "edit_file", "path": "app.py"})
        self.assertEqual(verdict, guardrails.ALLOW)

    def test_reviews_test_file_edits(self):
        verdict, rule = guardrails.evaluate(self.root.name, {"tool": "edit_file", "path": "tests/test_app.py"})
        self.assertEqual(verdict, guardrails.REVIEW)
        self.assertEqual(rule, "Test file edits")

    def test_allows_reading_test_files(self):
        # Reads shouldn't need a human in the loop, only mutations.
        for tool in ("read_file", "grep", "list_dir"):
            verdict, _ = guardrails.evaluate(self.root.name, {"tool": tool, "path": "tests/test_app.py"})
            self.assertEqual(verdict, guardrails.ALLOW, f"{tool} should not trigger REVIEW")

    def test_blocks_sandbox_escape(self):
        verdict, rule = guardrails.evaluate(self.root.name, {"tool": "edit_file", "path": "../../etc/passwd"})
        self.assertEqual(verdict, guardrails.BLOCK)
        self.assertEqual(rule, "Sandbox escape")

    def test_blocks_denylisted_shell(self):
        verdict, rule = guardrails.evaluate(self.root.name, {"tool": "run_shell", "command": "sudo apt-get install foo"})
        self.assertEqual(verdict, guardrails.BLOCK)
        self.assertEqual(rule, "Denylisted shell")

    def test_reviews_large_diff(self):
        verdict, rule = guardrails.evaluate(self.root.name, {"tool": "edit_file", "diff_lines": 200})
        self.assertEqual(verdict, guardrails.REVIEW)
        self.assertEqual(rule, "Diffs >150 lines")


if __name__ == "__main__":
    unittest.main()
