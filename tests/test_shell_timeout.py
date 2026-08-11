import tempfile
import unittest
from unittest.mock import patch

from coco import subloop, tools


class TestRunShellTimeout(unittest.TestCase):
    def test_killed_when_extend_declines(self):
        with tempfile.TemporaryDirectory() as root:
            result = tools.run_shell(root, "sleep 2", timeout=0.2, extend=lambda: False)
            self.assertTrue(result.get("timed_out"))
            self.assertIsNone(result["returncode"])

    def test_continues_when_extend_approves_and_finishes_within_extension(self):
        with tempfile.TemporaryDirectory() as root:
            calls = {"n": 0}

            def extend():
                calls["n"] += 1
                return calls["n"] == 1  # approve once, then stop asking

            result = tools.run_shell(root, "sleep 0.3 && echo done", timeout=0.2, extend=extend)
            self.assertEqual(result["returncode"], 0)
            self.assertIn("done", result["output"])
            self.assertEqual(calls["n"], 1)

    def test_no_extend_callback_kills_immediately_on_timeout(self):
        with tempfile.TemporaryDirectory() as root:
            result = tools.run_shell(root, "sleep 2", timeout=0.2)
            self.assertTrue(result.get("timed_out"))


class TestDispatchWiresExtendToQueue(unittest.TestCase):
    def test_run_shell_extend_prompt_goes_through_queue(self):
        # Verifies the wiring, not just tools.run_shell in isolation: a slow command dispatched
        # through subloop must route its extend-prompt to queue.confirm_extend with the command.
        captured = {}

        def fake_run_shell(sandbox_root, command, timeout=None, extend=None):
            captured["asked"] = extend()
            return {"returncode": 0, "output": "ok"}

        with tempfile.TemporaryDirectory() as root:
            with patch("coco.subloop.tools.run_shell", fake_run_shell), \
                 patch("coco.subloop.queue.confirm_extend", return_value=True) as mock_confirm:
                subloop._dispatch(root, "run_shell", {"command": "sleep 999"})

            mock_confirm.assert_called_once_with("sleep 999")
            self.assertTrue(captured["asked"])


if __name__ == "__main__":
    unittest.main()
