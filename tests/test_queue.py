import unittest
from unittest.mock import patch

from coco import queue


class TestQueue(unittest.TestCase):
    def test_request_review_fails_safe_on_eof(self):
        # No human attached to answer (e.g. unattended run) must deny, not crash.
        with patch("builtins.input", side_effect=EOFError):
            self.assertEqual(queue.request_review("some rule", "details"), "reject")


class FakeBackend:
    def __init__(self):
        self.calls = []

    def request_review(self, rule_name, details):
        self.calls.append(("request_review", rule_name, details))
        return "approve"

    def request_direction(self, message):
        self.calls.append(("request_direction", message))
        return "go this way"

    def confirm_extend(self, command):
        self.calls.append(("confirm_extend", command))
        return True


class TestQueueBackend(unittest.TestCase):
    def setUp(self):
        self._original_backend = queue.get_backend()

    def tearDown(self):
        queue.set_backend(self._original_backend)

    def test_set_backend_routes_all_three_calls(self):
        fake = FakeBackend()
        queue.set_backend(fake)

        self.assertEqual(queue.request_review("some rule", "details"), "approve")
        self.assertEqual(queue.request_direction("what now"), "go this way")
        self.assertTrue(queue.confirm_extend("sleep 999"))

        self.assertEqual(fake.calls, [
            ("request_review", "some rule", "details"),
            ("request_direction", "what now"),
            ("confirm_extend", "sleep 999"),
        ])


if __name__ == "__main__":
    unittest.main()
