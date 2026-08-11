import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coco.subloop import _dispatch


class TestReviewDecisions(unittest.TestCase):
    def test_reject_does_not_apply_the_edit(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "tests" / "test_x.py"
            path.parent.mkdir()
            path.write_text("assert True")

            with patch("coco.subloop.queue.request_review", return_value="reject"):
                result_text, mutated = _dispatch(
                    root, "edit_file",
                    {"path": "tests/test_x.py", "old_str": "assert True", "new_str": "assert False"},
                )

            self.assertFalse(mutated)
            self.assertIn("rejected", result_text)
            self.assertEqual(path.read_text(), "assert True")

    def test_edit_decision_does_not_silently_apply_the_original_action(self):
        # Regression: "edit" used to fall through and execute the unmodified action, same as
        # "approve" — exactly what the human asked NOT to happen by choosing "edit".
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "tests" / "test_x.py"
            path.parent.mkdir()
            path.write_text("assert True")

            with patch("coco.subloop.queue.request_review", return_value="edit"):
                result_text, mutated = _dispatch(
                    root, "edit_file",
                    {"path": "tests/test_x.py", "old_str": "assert True", "new_str": "assert False"},
                )

            self.assertFalse(mutated)
            self.assertEqual(path.read_text(), "assert True")

    def test_approve_applies_the_edit(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "tests" / "test_x.py"
            path.parent.mkdir()
            path.write_text("assert True")

            with patch("coco.subloop.queue.request_review", return_value="approve"):
                result_text, mutated = _dispatch(
                    root, "edit_file",
                    {"path": "tests/test_x.py", "old_str": "assert True", "new_str": "assert False"},
                )

            self.assertTrue(mutated)
            self.assertEqual(path.read_text(), "assert False")


class TestDiffSizeGuardrail(unittest.TestCase):
    def test_large_deletion_triggers_review(self):
        # Regression: diff_lines used to be computed only from new_str's length, so a large
        # deletion (new_str="") looked like a 0-line diff and skipped the >150-line REVIEW rule.
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "big.py"
            old_content = "\n".join(f"line{i}" for i in range(200))
            path.write_text(old_content)

            with patch("coco.subloop.queue.request_review", return_value="approve") as mock_review:
                _dispatch(root, "edit_file", {"path": "big.py", "old_str": old_content, "new_str": ""})

            mock_review.assert_called_once()
            self.assertEqual(mock_review.call_args[0][0], "Diffs >150 lines")


if __name__ == "__main__":
    unittest.main()
