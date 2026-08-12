# coco One-Command CLI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `coco` launchable with one command, the way claude/codex are — `coco` alone (or `coco "task"`) in any directory, no required flags, resuming automatically if there's unfinished work.

**Architecture:** Drop the `run` subcommand from `coco/cli.py`; default `--sandbox-root` to `os.getcwd()` and `--ui` to `tui`. A new `orchestrator.has_unfinished_plan(sandbox_root)` predicate (built from the same `_read_plan`/`completed_step_count` calls `run()` already makes) tells both entry points whether to prompt for a task or just resume. `--ui cli` prompts via a plain `input()`; `--ui tui` reuses the prompt-bar/`Input` machinery `CocoApp` already has for `request_direction`, gated inside `_run_orchestrator` so the background thread doesn't call `orchestrator.run` until a task is resolved.

**Tech Stack:** Python 3.10+, stdlib `unittest`/`argparse`, `textual` (already a dependency).

## Global Constraints

- No subcommand: `coco [task] [--sandbox-root PATH] [--model NAME] [--ui cli|tui]`.
- `--sandbox-root` defaults to `os.getcwd()` when omitted.
- `--ui` defaults to `tui` (was `cli`). `--model` keeps its existing default (`qwen2.5`).
- If `task` is omitted and `orchestrator.has_unfinished_plan(sandbox_root)` is `True`, never prompt — resume immediately.
- If `task` is omitted and there's no unfinished plan: `--ui cli` prompts via `input("What would you like coco to do? ")`; `--ui tui` prompts via `CocoApp`'s own prompt bar, not stdin.
- Known, pre-existing, out-of-scope limitation: `plan.md` doesn't store the original task text, so a re-plan on a resumed session loses the original ask's context. Do not attempt to fix this in this plan.

---

### Task 1: `orchestrator.has_unfinished_plan`

**Files:**
- Modify: `coco/orchestrator.py`
- Test: `tests/test_orchestrator.py`

**Interfaces:**
- Consumes: `orchestrator._read_plan(sandbox_root) -> list[dict] | None` and `git_ops.completed_step_count(sandbox_root) -> int` (both already exist, unchanged).
- Produces: `orchestrator.has_unfinished_plan(sandbox_root: str) -> bool`. Tasks 2 and 3 both call this exact function with this exact signature.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_orchestrator.py` (the file already imports `tempfile`, `unittest`, `git_ops`, `orchestrator` at the top — reuse those, don't duplicate):

```python
class TestHasUnfinishedPlan(unittest.TestCase):
    def test_false_when_no_plan_exists(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertFalse(orchestrator.has_unfinished_plan(root))

    def test_false_when_all_steps_are_completed(self):
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            steps = [
                {"step_description": "s1", "success_criteria": "true", "relevant_files": []},
                {"step_description": "s2", "success_criteria": "true", "relevant_files": []},
            ]
            orchestrator._write_plan(root, steps)
            git_ops.commit_step(root, "s1")
            git_ops.commit_step(root, "s2")

            self.assertFalse(orchestrator.has_unfinished_plan(root))

    def test_true_when_steps_remain(self):
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            steps = [
                {"step_description": "s1", "success_criteria": "true", "relevant_files": []},
                {"step_description": "s2", "success_criteria": "true", "relevant_files": []},
            ]
            orchestrator._write_plan(root, steps)
            git_ops.commit_step(root, "s1")

            self.assertTrue(orchestrator.has_unfinished_plan(root))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests.test_orchestrator.TestHasUnfinishedPlan -v`
Expected: `FAIL` with `AttributeError: module 'coco.orchestrator' has no attribute 'has_unfinished_plan'`

- [ ] **Step 3: Implement `has_unfinished_plan`**

Add to `coco/orchestrator.py`, directly below `_read_plan` (which ends at line 49) and above `def run(...)`:

```python
def has_unfinished_plan(sandbox_root: str) -> bool:
    """True if the sandbox has a plan.md with at least one step not yet committed — the
    entry-point's signal to resume rather than ask what to do (see coco/cli.py, coco/tui.py)."""
    steps = _read_plan(sandbox_root)
    if steps is None:
        return False
    return git_ops.completed_step_count(sandbox_root) < len(steps)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_orchestrator.TestHasUnfinishedPlan -v`
Expected: `PASS`

- [ ] **Step 5: Run the full existing test_orchestrator.py suite to confirm no regression**

Run: `.venv/bin/python -m unittest tests.test_orchestrator -v`
Expected: all tests `PASS`

- [ ] **Step 6: Commit**

```bash
git add coco/orchestrator.py tests/test_orchestrator.py
git commit -m "feat: add orchestrator.has_unfinished_plan"
```

---

### Task 2: One-command `cli.py`

**Files:**
- Modify: `coco/cli.py` (full-file replacement)
- Test: `tests/test_cli.py` (full-file replacement)

**Interfaces:**
- Consumes: `orchestrator.has_unfinished_plan(sandbox_root)` from Task 1; `orchestrator.run(task_description, sandbox_root, model_name, memory=None, on_event=None)` and `tui.run_tui(task_description, sandbox_root, model_name, memory=None)` (both already exist, unchanged).
- Produces: no new public interface — this task changes `main()`'s argument parsing and dispatch only. `cli.DEFAULT_MODEL` stays as-is for any other code that imports it.

- [ ] **Step 1: Write the failing tests**

Replace the full contents of `tests/test_cli.py` with:

```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests.test_cli -v`
Expected: `FAIL` — the old `run` subcommand is still `required=True`, so most of these invocations (which pass no subcommand) fail argparse parsing.

- [ ] **Step 3: Implement the new `cli.py`**

Replace the full contents of `coco/cli.py` with:

```python
"""One-command invocation surface: `coco [task] [--sandbox-root PATH] [--model NAME] [--ui cli|tui]`.
No subcommand — bare `coco` behaves like other in-terminal agent harnesses (claude, codex): it
operates on the current directory, resumes an unfinished plan if one exists, and otherwise asks
what to do (via stdin in --ui cli, via the TUI's own prompt bar in --ui tui, the default).
"""
import argparse
import os
import uuid

from . import orchestrator
from .memory import SessionMemory

DEFAULT_MODEL = "qwen2.5"


def main() -> None:
    parser = argparse.ArgumentParser(prog="coco")
    parser.add_argument("task", nargs="?", default=None, help="Task description")
    parser.add_argument("--sandbox-root", default=None, help="Defaults to the current directory")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--ui", choices=["cli", "tui"], default="tui")

    args = parser.parse_args()
    sandbox_root = args.sandbox_root or os.getcwd()
    session_id = uuid.uuid4().hex[:12]
    memory = SessionMemory(sandbox_root, session_id)
    try:
        task_description = args.task
        if (
            args.ui == "cli"
            and task_description is None
            and not orchestrator.has_unfinished_plan(sandbox_root)
        ):
            task_description = input("What would you like coco to do? ")

        if args.ui == "tui":
            # Imported lazily so --ui cli (and any code that just imports coco.cli) never
            # pays textual's import cost, even though tui is the default UI.
            from .tui import run_tui

            run_tui(task_description, sandbox_root, args.model, memory=memory)
        else:
            orchestrator.run(task_description, sandbox_root, args.model, memory=memory)
    finally:
        memory.write_summary(
            plan_state=f"session {session_id} finished",
            decisions=[], constraints=[], files_touched=[],
        )


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_cli -v`
Expected: `PASS`

- [ ] **Step 5: Run the full test suite to confirm no regression**

Run: `.venv/bin/python -m unittest discover tests -v 2>&1 | tail -20`
Expected: all tests `PASS` (Task 3's TUI-side prompt doesn't exist yet, so nothing here depends on it)

- [ ] **Step 6: Commit**

```bash
git add coco/cli.py tests/test_cli.py
git commit -m "feat: one-command CLI — drop run subcommand, cwd-default sandbox root, tui-default UI"
```

---

### Task 3: TUI initial-task prompt

**Files:**
- Modify: `coco/tui.py`
- Test: `tests/test_tui.py`

**Interfaces:**
- Consumes: `orchestrator.has_unfinished_plan(sandbox_root)` from Task 1 (already imported into `coco/tui.py` via `from . import orchestrator, queue`).
- Produces: `CocoApp._resolve_initial_task() -> str | None` — returns the task text to run with (from `self.task_description` if already set, `""` if resuming an unfinished plan, the user's typed text if prompted, or `None` if the app went away before anyone answered — the caller must not start the orchestrator run in that case). No other task depends on this beyond `_run_orchestrator` itself, which this task also modifies.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_tui.py` (the file already imports `tempfile`, `threading`, `unittest`, `git_ops`, `queue`, `CocoApp`, `Input`, and has the `_wait_for_pending`/`_join` helpers — reuse those):

```python
class TestTuiInitialTaskPrompt(unittest.IsolatedAsyncioTestCase):
    async def test_prompts_for_task_when_none_given_and_no_plan_exists(self):
        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description=None, sandbox_root=root, model_name="fake-model")
            async with app.run_test() as pilot:
                result_box = {}

                def worker():
                    result_box["task"] = app._resolve_initial_task()

                t = threading.Thread(target=worker)
                t.start()
                await _wait_for_pending(app, pilot)

                self.assertEqual(app.pending["kind"], "initial_task")
                prompt_text = str(app.query_one("#prompt-message").render())
                self.assertIn("What would you like coco to do?", prompt_text)

                app.query_one("#direction-input", Input).value = "build a widget"
                await pilot.press("enter")
                await _join(t, pilot)

                self.assertEqual(result_box["task"], "build a widget")
                self.assertEqual(app.task_description, "build a widget")

    async def test_skips_prompt_and_resumes_when_an_unfinished_plan_exists(self):
        from coco import orchestrator

        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            orchestrator._write_plan(root, [
                {"step_description": "s1", "success_criteria": "true", "relevant_files": []},
            ])

            app = CocoApp(task_description=None, sandbox_root=root, model_name="fake-model")
            async with app.run_test() as pilot:
                result = app._resolve_initial_task()

                self.assertEqual(result, "")
                self.assertIsNone(app.pending)

    async def test_returns_none_if_shutdown_fires_while_prompt_is_pending(self):
        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description=None, sandbox_root=root, model_name="fake-model")
            async with app.run_test() as pilot:
                result_box = {}

                def worker():
                    result_box["task"] = app._resolve_initial_task()

                t = threading.Thread(target=worker)
                t.start()
                await _wait_for_pending(app, pilot)

                app._begin_shutting_down()
                await _join(t, pilot)

                self.assertIsNone(result_box["task"])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `.venv/bin/python -m unittest tests.test_tui.TestTuiInitialTaskPrompt -v`
Expected: `FAIL` with `AttributeError: 'CocoApp' object has no attribute '_resolve_initial_task'`

- [ ] **Step 3: Implement the initial-task prompt in `coco/tui.py`**

Replace the existing `_run_orchestrator` method (currently the one starting `def _run_orchestrator(self) -> None:` that begins with `self._ui_ready.wait(timeout=UI_READY_TIMEOUT)`) with:

```python
    def _run_orchestrator(self) -> None:
        # Don't start firing events at a UI that isn't listening yet (a resumed session can
        # reach plan_ready in a single git call). Bounded, so a mocked App.run still works.
        self._ui_ready.wait(timeout=UI_READY_TIMEOUT)
        try:
            if self._shutting_down.is_set():
                return  # user quit before we started; don't touch the sandbox at all
            task_description = self._resolve_initial_task()
            if task_description is None:
                return  # app went away before anyone answered the "what to do" prompt
            orchestrator.run(
                task_description, self.sandbox_root, self.model_name,
                memory=self.memory, on_event=self.handle_event,
            )
        except _ShutdownRequested:
            pass  # user quit mid-run; unwinding here is the point, not an error
        except BaseException as e:  # noqa: BLE001 - re-raised by run_tui on the main thread
            # Without this the traceback dies in a background thread via threading.excepthook,
            # which is easily lost behind the alternate screen — the user would just see the
            # TUI vanish and a .mem summary claiming the session "finished".
            self._error = e
        finally:
            # Always post exit, whether the run succeeded, failed, or raised — otherwise
            # app.run() (and run_tui's thread.join()/cli.main()'s memory.write_summary)
            # would block forever on a failed task.
            try:
                self.call_from_thread(self.exit)
            except RuntimeError:
                pass  # app isn't running (e.g. App.run() patched out in tests)

    def _resolve_initial_task(self) -> str | None:
        """Returns the task text to run with, or None if the run should not start at all —
        the app already went away before anyone could answer the initial-task prompt."""
        if self.task_description is not None:
            return self.task_description
        if orchestrator.has_unfinished_plan(self.sandbox_root):
            # Resuming: run() ignores task_description for an existing plan, so any non-None
            # string works — no prompt needed.
            return ""
        event = threading.Event()
        box = {}
        try:
            self.call_from_thread(self._show_initial_task_prompt, event, box)
        except RuntimeError:
            return None  # app already gone
        event.wait()
        answer = box.get("answer")
        if answer:
            self.task_description = answer
        return answer or None

    def _show_initial_task_prompt(self, event, box) -> None:
        if self.pending is not None:
            raise RuntimeError("a prompt is already pending")
        # No safe default task text exists; a forced shutdown while this is pending must abort
        # starting the run rather than run with an empty task.
        self.pending = {"kind": "initial_task", "event": event, "box": box, "failsafe": None}
        self.query_one("#prompt-message", Static).update(
            f"[{DIM_COLOR}]What would you like coco to do?[/]"
        )
        self.query_one("#prompt").styles.display = "block"
        self._direction_input = Input(id="direction-input")
        self.query_one("#prompt").mount(self._direction_input)
        self._direction_input.focus()
```

Then update `on_input_submitted` (currently `if pending is None or pending["kind"] != "direction": return`) to also accept the new kind:

```python
    def on_input_submitted(self, event) -> None:
        pending = self.pending
        if pending is None or pending["kind"] not in ("direction", "initial_task"):
            return
        pending["box"]["answer"] = event.value
        self._resolve_pending()
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/python -m unittest tests.test_tui.TestTuiInitialTaskPrompt -v`
Expected: `PASS`

- [ ] **Step 5: Run the full test suite to confirm no regression**

Run: `.venv/bin/python -m unittest discover tests -v 2>&1 | tail -20`
Expected: all tests `PASS`

- [ ] **Step 6: Commit**

```bash
git add coco/tui.py tests/test_tui.py
git commit -m "feat: TUI prompts for the initial task when none is given and no plan exists"
```

---

## Manual Smoke Test (after Task 3)

Not automated — run once by hand to confirm the real one-command flow works:

```bash
cd /tmp && mkdir coco-onecmd-demo && cd coco-onecmd-demo
.venv/bin/coco  # (adjust path to the coco entry point if not on PATH)
```

Expected: the TUI launches immediately (no `--sandbox-root`/`--ui` needed), shows the "What would you like coco to do?" prompt, and starts a real plan once you type something and hit enter. Run it a second time in the same directory after interrupting mid-plan (ctrl+C) to confirm it resumes without re-prompting.
