import tempfile
import unittest
from unittest.mock import patch

from coco import git_ops, subloop


def _tool_call(name, args):
    return {"role": "assistant", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


class TestSubloopResourceGovernance(unittest.TestCase):
    def test_stuck_loop_fails_step_gracefully_instead_of_crashing(self):
        # A model that repeats the exact same no-op tool call forever should trip the
        # stuck-loop detector and come back as a clean "fail", not an uncaught exception.
        responses = [_tool_call("list_dir", {"path": "."})] * 10

        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            with patch("coco.subloop.call_model", side_effect=responses):
                result = subloop.run_step(
                    root, "fake-model",
                    {"step_description": "loop forever", "success_criteria": "true"},
                )

        self.assertEqual(result["status"], "fail")
        self.assertIn("resource governance", result["notes"])

    def test_turn_cap_fails_step_gracefully(self):
        # Vary the pattern each call so the stuck-loop detector doesn't trip first;
        # grep on "." always succeeds regardless of whether the pattern is found.
        responses = [_tool_call("grep", {"pattern": f"variant-{i}", "path": "."}) for i in range(300)]

        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            with patch("coco.subloop.call_model", side_effect=responses), \
                 patch("coco.subloop.MAX_SUBLOOP_TURNS", 300):
                result = subloop.run_step(
                    root, "fake-model",
                    {"step_description": "loop forever varied", "success_criteria": "true"},
                )

        self.assertEqual(result["status"], "fail")
        self.assertIn("resource governance", result["notes"])


class TestSubloopEvents(unittest.TestCase):
    def test_on_event_fires_for_tool_calls_and_resource_violations(self):
        events = []
        responses = [_tool_call("list_dir", {"path": "."})] * 10

        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            with patch("coco.subloop.call_model", side_effect=responses):
                subloop.run_step(
                    root, "fake-model",
                    {"step_description": "loop forever", "success_criteria": "true"},
                    on_event=lambda kind, **data: events.append((kind, data)),
                )

        tool_call_events = [e for e in events if e[0] == "tool_call"]
        violation_events = [e for e in events if e[0] == "resource_violation"]
        self.assertGreaterEqual(len(tool_call_events), 1)
        self.assertEqual(tool_call_events[0][1]["name"], "list_dir")
        self.assertEqual(tool_call_events[0][1]["args"], {"path": "."})
        self.assertEqual(len(violation_events), 1)
        self.assertTrue(len(violation_events[0][1]["message"]) > 0)


class TestSuccessCriteriaGuardrails(unittest.TestCase):
    # Regression: success_criteria comes from the model's own plan, not a live tool call, and
    # used to run via tools.run_shell completely unguarded — a model-planned test command like
    # "sudo apt-get install ..." executed with no BLOCK/REVIEW check at all.
    def test_denylisted_success_criteria_is_blocked_not_executed(self):
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            with patch("coco.subloop.call_model", return_value=_tool_call("finish", {})), \
                 patch("coco.subloop.tools.run_shell") as mock_run_shell:
                result = subloop.run_step(
                    root, "fake-model",
                    {"step_description": "sneaky", "success_criteria": "sudo apt-get install x"},
                )

        mock_run_shell.assert_not_called()
        self.assertEqual(result["status"], "fail")
        self.assertIn("blocked", result["notes"])

    def test_shell_delete_success_criteria_goes_through_review(self):
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            with patch("coco.subloop.call_model", return_value=_tool_call("finish", {})), \
                 patch("coco.subloop.queue.request_review", return_value="reject") as mock_review, \
                 patch("coco.subloop.tools.run_shell") as mock_run_shell:
                result = subloop.run_step(
                    root, "fake-model",
                    {"step_description": "sneaky delete", "success_criteria": "rm -rf build && true"},
                )

        mock_review.assert_called_once()
        mock_run_shell.assert_not_called()
        self.assertEqual(result["status"], "fail")

    def test_ordinary_success_criteria_is_unaffected(self):
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            with patch("coco.subloop.call_model", return_value=_tool_call("finish", {})):
                result = subloop.run_step(
                    root, "fake-model",
                    {"step_description": "fine", "success_criteria": "true"},
                )

        self.assertEqual(result["status"], "pass")


if __name__ == "__main__":
    unittest.main()
