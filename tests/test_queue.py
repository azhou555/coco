import unittest
from unittest.mock import patch

from coco import queue


class TestQueue(unittest.TestCase):
    def test_request_review_fails_safe_on_eof(self):
        # No human attached to answer (e.g. unattended run) must deny, not crash.
        with patch("builtins.input", side_effect=EOFError):
            self.assertEqual(queue.request_review("some rule", "details"), "reject")


if __name__ == "__main__":
    unittest.main()
