import sys
import tempfile
import unittest
from unittest.mock import patch

from coco import cli


class TestCli(unittest.TestCase):
    def test_run_wires_args_to_orchestrator(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run") as mock_run, \
             patch.object(sys, "argv", ["coco", "run", "do the thing", "--sandbox-root", root]):
            cli.main()

        mock_run.assert_called_once()
        task, sandbox_root, model_name = mock_run.call_args[0]
        self.assertEqual(task, "do the thing")
        self.assertEqual(sandbox_root, root)
        self.assertEqual(model_name, cli.DEFAULT_MODEL)

    def test_run_with_ui_tui_dispatches_to_run_tui(self):
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.tui.run_tui") as mock_run_tui, \
             patch.object(sys, "argv", ["coco", "run", "task", "--sandbox-root", root, "--ui", "tui"]):
            cli.main()

        mock_run_tui.assert_called_once()
        task, sandbox_root, model_name = mock_run_tui.call_args[0]
        self.assertEqual(task, "task")
        self.assertEqual(sandbox_root, root)
        self.assertEqual(model_name, cli.DEFAULT_MODEL)

    def test_summary_written_even_if_orchestrator_raises(self):
        # The finally block must not be skipped just because the run blew up mid-task —
        # otherwise a crashed session leaves no .mem/ trace at all to debug from.
        with tempfile.TemporaryDirectory() as root, \
             patch("coco.orchestrator.run", side_effect=RuntimeError("boom")), \
             patch.object(sys, "argv", ["coco", "run", "task", "--sandbox-root", root]):
            with self.assertRaises(RuntimeError):
                cli.main()

            from pathlib import Path
            summaries = list((Path(root) / ".mem" / "sessions").glob("*.md"))
            self.assertEqual(len(summaries), 1)


if __name__ == "__main__":
    unittest.main()
