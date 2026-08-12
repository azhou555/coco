import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coco import cli


class TestCli(unittest.TestCase):
    def test_positional_task_wires_to_orchestrator_in_cli_mode(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run") as mock_run, \
             patch.object(sys, "argv", ["coco", "do the thing", "--sandbox-root", root, "--ui", "cli"]):
            cli.main()

        mock_run.assert_called_once()
        task, sandbox_root, model_name = mock_run.call_args[0]
        self.assertEqual(task, "do the thing")
        self.assertEqual(sandbox_root, root)
        self.assertEqual(model_name, cli.DEFAULT_MODEL)

    def test_ui_defaults_to_tui(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.tui.run_tui") as mock_run_tui, \
             patch.object(sys, "argv", ["coco", "task", "--sandbox-root", root]):
            cli.main()

        mock_run_tui.assert_called_once()

    def test_sandbox_root_defaults_to_cwd(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.tui.run_tui") as mock_run_tui, \
             patch("os.getcwd", return_value=root), \
             patch.object(sys, "argv", ["coco", "task"]):
            cli.main()

        mock_run_tui.assert_called_once()
        _, sandbox_root, _ = mock_run_tui.call_args[0]
        self.assertEqual(sandbox_root, root)

    def test_ui_tui_dispatches_to_run_tui(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.tui.run_tui") as mock_run_tui, \
             patch.object(sys, "argv", ["coco", "task", "--sandbox-root", root, "--ui", "tui"]):
            cli.main()

        mock_run_tui.assert_called_once()
        task, sandbox_root, model_name = mock_run_tui.call_args[0]
        self.assertEqual(task, "task")
        self.assertEqual(sandbox_root, root)
        self.assertEqual(model_name, cli.DEFAULT_MODEL)

    def test_cli_mode_prompts_for_task_when_none_given_and_no_plan_exists(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run") as mock_run, \
             patch("builtins.input", return_value="typed task") as mock_input, \
             patch.object(sys, "argv", ["coco", "--sandbox-root", root, "--ui", "cli"]):
            cli.main()

        mock_input.assert_called_once()
        task, _, _ = mock_run.call_args[0]
        self.assertEqual(task, "typed task")

    def test_cli_mode_skips_prompt_when_an_unfinished_plan_exists(self):
        from coco import git_ops, orchestrator

        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run") as mock_run, \
             patch("builtins.input") as mock_input, \
             patch.object(sys, "argv", ["coco", "--sandbox-root", root, "--ui", "cli"]):
            git_ops.ensure_repo(root)
            orchestrator._write_plan(root, [
                {"step_description": "s1", "success_criteria": "true", "relevant_files": []},
            ])
            cli.main()

        mock_input.assert_not_called()
        mock_run.assert_called_once()

    def test_tui_mode_does_not_prompt_via_stdin_even_with_no_task(self):
        # The TUI prompts for the task itself (see coco/tui.py); cli.py must not also call
        # input() in that mode, or the two prompts would race/duplicate.
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.tui.run_tui") as mock_run_tui, \
             patch("builtins.input") as mock_input, \
             patch.object(sys, "argv", ["coco", "--sandbox-root", root, "--ui", "tui"]):
            cli.main()

        mock_input.assert_not_called()
        task, _, _ = mock_run_tui.call_args[0]
        self.assertIsNone(task)

    def test_cli_mode_does_not_run_orchestrator_when_input_is_empty(self):
        # Empty (or whitespace-only) stdin input must not be handed to orchestrator.run as an
        # empty task description, and no UI should be launched either.
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run") as mock_run, \
             patch("builtins.input", return_value="   ") as mock_input, \
             patch.object(sys, "argv", ["coco", "--sandbox-root", root, "--ui", "cli"]):
            cli.main()

        mock_input.assert_called_once()
        mock_run.assert_not_called()

    def test_summary_still_written_when_input_is_empty(self):
        # The finally block (memory.write_summary) must still run even though main() returns
        # early on empty input.
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run") as mock_run, \
             patch("builtins.input", return_value="") as mock_input, \
             patch.object(sys, "argv", ["coco", "--sandbox-root", root, "--ui", "cli"]):
            cli.main()

            mock_run.assert_not_called()
            summaries = list((Path(root) / ".mem" / "sessions").glob("*.md"))
            self.assertEqual(len(summaries), 1)

    def test_summary_written_even_if_orchestrator_raises(self):
        # The finally block must not be skipped just because the run blew up mid-task —
        # otherwise a crashed session leaves no .mem/ trace at all to debug from.
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run", side_effect=RuntimeError("boom")), \
             patch.object(sys, "argv", ["coco", "task", "--sandbox-root", root, "--ui", "cli"]):
            with self.assertRaises(RuntimeError):
                cli.main()

            summaries = list((Path(root) / ".mem" / "sessions").glob("*.md"))
            self.assertEqual(len(summaries), 1)


if __name__ == "__main__":
    unittest.main()
