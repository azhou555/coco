import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from textual.widgets import Input, Static

from coco import git_ops, model, queue, subloop
from coco.tui import CocoApp, TUIQueueBackend


def _log_text(app) -> str:
    """RichLog keeps rendered Strips rather than a single renderable — join them back."""
    from textual.widgets import RichLog

    return "\n".join(strip.text for strip in app.query_one("#log", RichLog).lines)


async def _join(thread, pilot, timeout=10.0):
    """Wait on a worker thread without blocking the UI's event loop."""
    deadline = time.monotonic() + timeout
    while thread.is_alive() and time.monotonic() < deadline:
        await pilot.pause()
        time.sleep(0.01)
    return not thread.is_alive()


async def _wait_for_pending(app, pilot, timeout=3.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if app.pending is not None:
            return True
        await pilot.pause()
        time.sleep(0.01)
    return False


class TestTuiSkeleton(unittest.IsolatedAsyncioTestCase):
    async def test_plan_ready_renders_all_steps_dim(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            steps = [
                {"step_description": "add retry decorator", "success_criteria": "true"},
                {"step_description": "wire into fetch_user", "success_criteria": "true"},
            ]
            app._apply_event("plan_ready", {"steps": steps})
            await pilot.pause()

            rendered = str(app.query_one("#steps").render())
            self.assertIn("add retry decorator", rendered)
            self.assertIn("wire into fetch_user", rendered)
            # plan_ready alone must not light step 0 up as "running".
            self.assertEqual(app.current_index, -1)
            self.assertNotIn("▶", rendered)

    async def test_step_start_marks_current_step_and_clears_log(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            steps = [
                {"step_description": "add retry decorator", "success_criteria": "true"},
                {"step_description": "wire into fetch_user", "success_criteria": "true"},
            ]
            app._apply_event("plan_ready", {"steps": steps})
            app._apply_event("step_start", {"index": 1, "step": steps[1]})
            app._apply_event(
                "tool_call", {"name": "read_file", "args": {"path": "x.py"}, "result": "ok"}
            )
            await pilot.pause()
            self.assertIn("read_file", _log_text(app))

            app._apply_event("step_start", {"index": 1, "step": steps[1]})
            await pilot.pause()

            self.assertEqual(app.current_index, 1)
            self.assertEqual(_log_text(app).strip(), "")

    async def test_step_result_colors_markers_pass_and_fail(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            steps = [
                {"step_description": "first", "success_criteria": "true"},
                {"step_description": "second", "success_criteria": "true"},
            ]
            app._apply_event("plan_ready", {"steps": steps})
            app._apply_event("step_start", {"index": 0, "step": steps[0]})
            app._apply_event("step_result", {"index": 0, "result": {"status": "pass"}})
            app._apply_event("step_start", {"index": 1, "step": steps[1]})
            app._apply_event("step_result", {"index": 1, "result": {"status": "fail"}})
            await pilot.pause()

            self.assertEqual(app._step_statuses, {0: "pass", 1: "fail"})
            rendered = str(app.query_one("#steps").render())
            self.assertIn("✔", rendered)  # pass marker (green)
            self.assertIn("✘", rendered)  # fail marker (red)

    async def test_last_step_turns_green_after_its_result(self):
        # Nothing advances current_index past the last step, so only step_result can make the
        # final step read as done.
        app = CocoApp()
        async with app.run_test() as pilot:
            steps = [{"step_description": "only step", "success_criteria": "true"}]
            app._apply_event("plan_ready", {"steps": steps})
            app._apply_event("step_start", {"index": 0, "step": steps[0]})
            app._apply_event("step_result", {"index": 0, "result": {"status": "pass"}})
            await pilot.pause()

            self.assertIn("✔", str(app.query_one("#steps").render()))

    async def test_retry_after_failure_clears_the_fail_marker(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            steps = [{"step_description": "flaky", "success_criteria": "true"}]
            app._apply_event("plan_ready", {"steps": steps})
            app._apply_event("step_start", {"index": 0, "step": steps[0]})
            app._apply_event("step_result", {"index": 0, "result": {"status": "fail"}})
            app._apply_event("step_start", {"index": 0, "step": steps[0]})
            await pilot.pause()

            self.assertEqual(app._step_statuses, {})
            self.assertNotIn("✘", str(app.query_one("#steps").render()))

    async def test_resumed_session_shows_skipped_steps_as_passed_not_dim(self):
        # Regression: on a resumed session orchestrator.run starts at
        # i = completed_step_count, skipping already-finished steps. Those steps never emit a
        # step_result in this process, so they must not render as untouched/dim.
        app = CocoApp()
        async with app.run_test() as pilot:
            steps = [
                {"step_description": "first", "success_criteria": "true"},
                {"step_description": "second", "success_criteria": "true"},
                {"step_description": "third", "success_criteria": "true"},
            ]
            app._apply_event("plan_ready", {"steps": steps})
            app._apply_event("step_start", {"index": 2, "step": steps[2]})
            await pilot.pause()

            self.assertEqual(app._step_statuses, {})
            rendered = str(app.query_one("#steps").render())
            # Steps 0 and 1 (skipped, no recorded status) still read as passed/green.
            self.assertEqual(rendered.count("✔"), 2)
            self.assertIn("▶", rendered)  # step 2 is the current/running one

    async def test_log_keeps_all_lines_past_the_visible_height(self):
        # Regression: a Static clipped everything past its rendered height, so the log froze
        # after ~19 tool calls.
        app = CocoApp()
        async with app.run_test() as pilot:
            for i in range(60):
                app._apply_event(
                    "tool_call", {"name": f"call_{i}", "args": {}, "result": "ok"}
                )
            await pilot.pause()

            text = _log_text(app)
            self.assertIn("call_0", text)
            self.assertIn("call_59", text)


class TestTuiPromptRoundTrip(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._original_backend = queue.get_backend()

    async def asyncTearDown(self):
        queue.set_backend(self._original_backend)

    async def test_review_prompt_resolves_on_keypress(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            queue.set_backend(TUIQueueBackend(app))
            result_box = {}

            def worker():
                result_box["answer"] = queue.request_review("Test file edits", "edit_file(tests/test_x.py)")

            t = threading.Thread(target=worker)
            t.start()
            await _wait_for_pending(app, pilot)
            await pilot.press("a")
            t.join(timeout=2)

            self.assertEqual(result_box["answer"], "approve")

    async def test_extend_prompt_shows_readable_labels(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            queue.set_backend(TUIQueueBackend(app))
            result_box = {}

            def worker():
                result_box["answer"] = queue.confirm_extend("sleep 999")

            t = threading.Thread(target=worker)
            t.start()
            await _wait_for_pending(app, pilot)

            prompt_text = str(app.query_one("#prompt-message").render())
            self.assertIn("y · extend", prompt_text)
            self.assertIn("n · stop", prompt_text)
            self.assertNotIn("True", prompt_text)
            self.assertNotIn("False", prompt_text)

            await pilot.press("y")
            t.join(timeout=2)
            self.assertIs(result_box["answer"], True)

    async def test_review_prompt_marks_step_review_pending_then_clears(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            queue.set_backend(TUIQueueBackend(app))
            app._apply_event("plan_ready", {"steps": [{"step_description": "s", "success_criteria": "true"}]})
            app._apply_event("step_start", {"index": 0, "step": {"step_description": "s"}})

            t = threading.Thread(target=lambda: queue.request_review("Test file edits", "x"))
            t.start()
            await _wait_for_pending(app, pilot)
            self.assertEqual(app._step_statuses.get(0), "review")

            await pilot.press("r")
            t.join(timeout=2)
            self.assertNotIn(0, app._step_statuses)

    async def test_direction_input_is_mounted_inside_the_prompt_bar(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            queue.set_backend(TUIQueueBackend(app))
            result_box = {}

            def worker():
                result_box["answer"] = queue.request_direction("what now?")

            t = threading.Thread(target=worker)
            t.start()
            await _wait_for_pending(app, pilot)

            self.assertIs(app.query_one("#direction-input").parent, app.query_one("#prompt"))

            app.query_one("#direction-input").value = "go left"
            await pilot.press("enter")
            t.join(timeout=2)
            self.assertEqual(result_box["answer"], "go left")

    async def test_direction_prompt_message_stays_visible_alongside_the_input(self):
        # Regression: the Input used to be mounted directly into #prompt when #prompt was
        # itself the Static rendering the message, so the Input fully overdrew the message —
        # the user saw an unlabeled, contextless text box instead of the escalation question.
        app = CocoApp()
        async with app.run_test() as pilot:
            queue.set_backend(TUIQueueBackend(app))
            message = "step 3 failed twice; last test output: AssertionError: expected 4 got 3"

            t = threading.Thread(target=lambda: queue.request_direction(message))
            t.start()
            await _wait_for_pending(app, pilot)
            await pilot.pause()

            # The input is mounted and visible...
            self.assertIsNotNone(app.query_one("#direction-input", Input))
            # ...but so is the original escalation message, not just the input box. A live
            # headless render (export_screenshot renders the actual compositor output as SVG
            # text) is the strongest check here: it proves the message isn't being overdrawn
            # by the Input, not merely that both widgets exist somewhere in the tree.
            # The SVG renders spaces as literal "&#160;" (non-breaking space) entities, so
            # unescape before substring-matching the message.
            import html
            screenshot = html.unescape(app.export_screenshot()).replace("\xa0", " ")
            self.assertIn("step 3 failed twice", screenshot)
            self.assertIn("AssertionError", screenshot)
            # Fallback/belt-and-suspenders: the message widget's own content, independent of
            # rendering/layout.
            rendered_message = str(app.query_one("#prompt-message", Static).render())
            self.assertIn(message, rendered_message)

            app.query_one("#direction-input", Input).value = "try a different approach"
            await pilot.press("enter")
            t.join(timeout=2)

    async def test_tool_call_event_appends_log_line(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            app._apply_event("tool_call", {"name": "read_file", "args": {"path": "x.py"}, "result": "ok"})
            await pilot.pause()

            self.assertIn("read_file", _log_text(app))

    async def test_tool_call_result_with_markup_syntax_does_not_crash_the_log(self):
        # Regression: real tool output can contain literal Rich markup syntax (e.g. shell
        # output with brackets). Interpolating it unescaped into a markup-enabled RichLog
        # write raises rich.errors.MarkupError, crashing the whole session.
        app = CocoApp()
        async with app.run_test() as pilot:
            app._apply_event(
                "tool_call",
                {"name": "run_shell", "args": {"cmd": "echo x"},
                 "result": "[bold]not a tag[/bold] and [red]also not[/red]"},
            )
            await pilot.pause()

            text = _log_text(app)
            self.assertIn("not a tag", text)

    async def test_second_prompt_while_one_pending_raises_instead_of_clobbering(self):
        app = CocoApp()
        async with app.run_test():
            event = threading.Event()
            box = {}
            app._show_choice_prompt(
                "review", "first prompt", {"a": "approve"}, {"a": "approve"},
                "a", event, box, "reject",
            )

            # Explicit raise, not `assert` — `assert` is stripped under -O/PYTHONOPTIMIZE.
            with self.assertRaises(RuntimeError):
                app._show_direction_prompt("second prompt", threading.Event(), {})


class TestTuiShutdown(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._original_backend = queue.get_backend()

    async def asyncTearDown(self):
        queue.set_backend(self._original_backend)

    async def test_quitting_with_a_prompt_pending_unblocks_the_worker(self):
        # Otherwise the worker stays parked in event.wait() forever, thread.join() never
        # returns, and cli.main()'s finally: memory.write_summary never runs.
        app = CocoApp()
        result_box = {}

        async with app.run_test() as pilot:
            queue.set_backend(TUIQueueBackend(app))

            def worker():
                result_box["answer"] = queue.request_review("Test file edits", "x")

            t = threading.Thread(target=worker)
            t.start()
            await _wait_for_pending(app, pilot)
            app.exit()

        t.join(timeout=2)
        self.assertFalse(t.is_alive())
        self.assertEqual(result_box["answer"], "reject")  # fail-safe: deny

    def test_prompts_return_failsafes_once_shutdown_is_flagged(self):
        app = CocoApp()
        app._begin_shutting_down()
        self.assertEqual(app.ask_review("rule", "details"), "reject")
        self.assertIs(app.ask_extend("sleep 999"), False)
        self.assertEqual(app.ask_direction("what now?"), "")

    def test_orchestrator_does_not_start_after_shutdown(self):
        app = CocoApp("task", "/tmp/whatever", "fake-model")
        app._begin_shutting_down()
        with patch("coco.tui.orchestrator.run") as mock_run:
            app._run_orchestrator()
        mock_run.assert_not_called()

    def test_handle_event_stops_the_orchestrator_once_shutdown_is_flagged(self):
        from coco.tui import _ShutdownRequested

        app = CocoApp()
        app._begin_shutting_down()
        with self.assertRaises(_ShutdownRequested):
            app.handle_event("tool_call", name="read_file", args={}, result="ok")


class TestTuiIntegration(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self._original_backend = queue.get_backend()

    async def asyncTearDown(self):
        queue.set_backend(self._original_backend)

    async def test_real_review_verdict_round_trips_from_subloop_to_tui_and_back(self):
        # End-to-end through the assembled stack: a real guardrails REVIEW verdict raised by
        # subloop._dispatch, answered with a real keypress on a real CocoApp, and the approved
        # edit actually applied.
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            target = Path(root) / "tests" / "test_x.py"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("old\n")
            git_ops.commit_step(root, "seed")

            responses = [
                {"role": "assistant", "tool_calls": [{"function": {
                    "name": "edit_file",
                    "arguments": {"path": "tests/test_x.py", "old_str": "old", "new_str": "new"},
                }}]},
                {"role": "assistant", "tool_calls": [{"function": {
                    "name": "finish", "arguments": {"notes": "done"},
                }}]},
            ]

            app = CocoApp()
            result_box = {}
            async with app.run_test() as pilot:
                queue.set_backend(TUIQueueBackend(app))

                def worker():
                    with patch("coco.subloop.call_model", side_effect=responses):
                        result_box["result"] = subloop.run_step(
                            root, "fake-model",
                            {"step_description": "edit a test file", "success_criteria": "true"},
                        )

                t = threading.Thread(target=worker)
                t.start()
                self.assertTrue(await _wait_for_pending(app, pilot), "review prompt never appeared")
                self.assertEqual(app.pending["kind"], "review")

                await pilot.press("a")  # approve
                self.assertTrue(await _join(t, pilot), "run_step never finished")

            self.assertEqual(result_box["result"]["status"], "pass")
            self.assertEqual(target.read_text(), "new\n")  # approved edit was applied


class TestTuiRunEntrypoint(unittest.TestCase):
    def setUp(self):
        self._original_backend = queue.get_backend()

    def tearDown(self):
        queue.set_backend(self._original_backend)

    def test_run_tui_starts_orchestrator_with_event_callback_and_installs_backend(self):
        captured = {}
        orchestrator_done = threading.Event()

        def fake_orchestrator_run(task_description, sandbox_root, model_name, memory=None, on_event=None):
            captured["task_description"] = task_description
            captured["sandbox_root"] = sandbox_root
            captured["model_name"] = model_name
            captured["on_event_is_callable"] = callable(on_event)
            captured["backend"] = queue.get_backend()
            orchestrator_done.set()

        def fake_app_run(self):
            # Stand in for the real event loop: signal readiness, stay "up" until the
            # orchestrator thread is done, like a real session would.
            self._ui_ready.set()
            orchestrator_done.wait(timeout=5)

        with patch("coco.tui.orchestrator.run", side_effect=fake_orchestrator_run), \
             patch("coco.tui.CocoApp.run", fake_app_run):
            from coco.tui import run_tui
            run_tui("do a thing", "/tmp/whatever", "fake-model")

        self.assertEqual(captured["task_description"], "do a thing")
        self.assertEqual(captured["sandbox_root"], "/tmp/whatever")
        self.assertEqual(captured["model_name"](), "fake-model")
        self.assertTrue(captured["on_event_is_callable"])
        self.assertIsInstance(captured["backend"], TUIQueueBackend)
        # Process-global backend must be restored, not left pointing at a dead app.
        self.assertIs(queue.get_backend(), self._original_backend)

    def test_run_tui_surfaces_orchestrator_exceptions(self):
        # A crash in the worker thread must not vanish behind the alternate screen; run_tui
        # re-raises it on the main thread so cli.main() (and the user) actually sees it.
        orchestrator_done = threading.Event()

        def boom(*args, **kwargs):
            orchestrator_done.set()
            raise RuntimeError("boom")

        def fake_app_run(self):
            self._ui_ready.set()
            orchestrator_done.wait(timeout=5)

        with patch("coco.tui.orchestrator.run", side_effect=boom), \
             patch("coco.tui.CocoApp.run", fake_app_run):
            from coco.tui import run_tui
            with self.assertRaises(RuntimeError):
                run_tui("do a thing", "/tmp/whatever", "fake-model")

        self.assertIs(queue.get_backend(), self._original_backend)

    def test_run_tui_waits_for_the_ui_before_firing_events(self):
        # Regression: on a resumed session plan_ready can fire in a single git call, before
        # the UI is up, and would be dropped forever.
        seen_ready = {}
        orchestrator_done = threading.Event()

        def fake_orchestrator_run(task_description, sandbox_root, model_name, memory=None, on_event=None):
            seen_ready["ready"] = app_box["app"]._ui_ready.is_set()
            orchestrator_done.set()

        app_box = {}
        original_init = CocoApp.__init__

        def capturing_init(self, *args, **kwargs):
            original_init(self, *args, **kwargs)
            app_box["app"] = self

        def fake_app_run(self):
            time.sleep(0.05)  # UI takes a moment to come up
            self._ui_ready.set()
            orchestrator_done.wait(timeout=5)

        with patch("coco.tui.orchestrator.run", side_effect=fake_orchestrator_run), \
             patch("coco.tui.CocoApp.__init__", capturing_init), \
             patch("coco.tui.CocoApp.run", fake_app_run):
            from coco.tui import run_tui
            run_tui("do a thing", "/tmp/whatever", "fake-model")

        self.assertTrue(seen_ready["ready"])

    def test_run_tui_does_not_hang_when_the_ui_never_comes_up(self):
        # Bounded ready-wait backstop: no on_mount ever fires here.
        with patch("coco.tui.UI_READY_TIMEOUT", 0.05), \
             patch("coco.tui.orchestrator.run") as mock_run, \
             patch("coco.tui.CocoApp.run"):
            from coco.tui import run_tui
            run_tui("do a thing", "/tmp/whatever", "fake-model")
        # Either it ran or shutdown beat it; the contract here is only that we returned.
        self.assertLessEqual(mock_run.call_count, 1)

    def test_run_tui_passes_empty_string_task_on_resume_not_none(self):
        # Regression: CocoApp._resolve_initial_task() returns "" (not None) when resuming an
        # unfinished plan. This must reach orchestrator.run as "" — a regression back to
        # passing self.task_description directly would send None instead, since the app was
        # constructed with task_description=None.
        with tempfile.TemporaryDirectory() as root:
            git_ops.ensure_repo(root)
            from coco import orchestrator
            orchestrator._write_plan(root, [
                {"step_description": "s1", "success_criteria": "true", "relevant_files": []},
            ])

            captured = {}

            def fake_orchestrator_run(task_description, sandbox_root, model_name, memory=None, on_event=None):
                captured["task_description"] = task_description

            with patch("coco.tui.orchestrator.run", side_effect=fake_orchestrator_run):
                app = CocoApp(task_description=None, sandbox_root=root, model_name="fake-model")
                app._ui_ready.set()  # UI already up; skip the ready-wait
                app._run_orchestrator()

            self.assertIn("task_description", captured)
            self.assertEqual(captured["task_description"], "")

    def test_handle_event_does_not_raise_when_app_is_not_running(self):
        # A background orchestrator thread may deliver an event after the app has already
        # exited (e.g. the user quit mid-task). call_from_thread raises RuntimeError in that
        # case; the first such event must not propagate out of the on_event callback.
        app = CocoApp()
        app.handle_event("tool_call", name="read_file", args={"path": "x.py"}, result="ok")
        # ...but it flags shutdown, so the run stops instead of mutating on invisibly.
        self.assertTrue(app._shutting_down.is_set())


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

    async def test_empty_submission_leaves_the_initial_task_prompt_pending(self):
        # An accidental empty enter on "what would you like coco to do?" must re-prompt, not
        # be treated as an abort — there's no safe default task text to run with.
        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description=None, sandbox_root=root, model_name="fake-model")
            async with app.run_test() as pilot:
                result_box = {}

                def worker():
                    result_box["task"] = app._resolve_initial_task()

                t = threading.Thread(target=worker)
                t.start()
                await _wait_for_pending(app, pilot)

                app.query_one("#direction-input", Input).value = "   "
                await pilot.press("enter")
                await pilot.pause()

                self.assertIsNotNone(app.pending)
                self.assertEqual(app.pending["kind"], "initial_task")

                app.query_one("#direction-input", Input).value = "build a widget"
                await pilot.press("enter")
                await _join(t, pilot)

                self.assertEqual(result_box["task"], "build a widget")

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


class TestModelTokenLog(unittest.IsolatedAsyncioTestCase):
    async def test_content_flushes_to_the_log_on_newline(self):
        app = CocoApp()
        async with app.run_test():
            app._apply_event("model_token", {"text": "hello "})
            app._apply_event("model_token", {"text": "world\n"})
            self.assertEqual(_log_text(app), "hello world")
            self.assertEqual(app._model_buffer, "")

    async def test_long_unbroken_text_flushes_without_a_newline(self):
        from coco.tui import MODEL_BUFFER_FLUSH_CHARS

        app = CocoApp()
        async with app.run_test():
            app._apply_event("model_token", {"text": "x" * (MODEL_BUFFER_FLUSH_CHARS + 1)})
            self.assertIn("x", _log_text(app))
            self.assertEqual(app._model_buffer, "")

    async def test_pending_fragment_flushes_before_a_tool_call_event(self):
        # A token fragment with no trailing newline must not be silently dropped when a
        # tool_call (or any other non-model_token event) arrives before it would flush itself.
        app = CocoApp()
        async with app.run_test():
            app._apply_event("model_token", {"text": "thinking about it"})
            app._apply_event("tool_call", {"name": "read_file", "args": {"path": "x.py"}, "result": "ok"})
            log = _log_text(app)
            self.assertIn("thinking about it", log)
            self.assertIn("read_file", log)
            self.assertEqual(app._model_buffer, "")


class _IsolatedLastModelPath(unittest.IsolatedAsyncioTestCase):
    """Redirects model.LAST_MODEL_PATH into a throwaway temp dir for the duration of each test —
    otherwise a real _pick_model call here would read/write the developer's actual
    ~/.config/coco/model.json, both polluting later tests and mutating real machine state."""

    def setUp(self):
        self._tmp_config = tempfile.TemporaryDirectory()
        self._model_path_patcher = patch.object(
            model, "LAST_MODEL_PATH", Path(self._tmp_config.name) / "model.json"
        )
        self._model_path_patcher.start()

    def tearDown(self):
        self._model_path_patcher.stop()
        self._tmp_config.cleanup()


class TestModelPicker(_IsolatedLastModelPath):
    async def test_startup_skips_the_prompt_when_a_model_was_saved_from_a_previous_session(self):
        saved = model.ModelRef("openrouter", "anthropic/claude-3.5-sonnet")
        model.save_last_model(saved)
        with tempfile.TemporaryDirectory() as root:
            captured = {}

            def fake_orchestrator_run(task_description, sandbox_root, model_selection, memory=None, on_event=None):
                captured["model"] = model_selection.current

            # A fresh CocoApp — as if this were a brand new `coco` invocation — with no
            # --model given at all. It must pick up last session's choice, not re-prompt.
            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name=None)
            async with app.run_test() as pilot:
                with patch("coco.tui.model.list_ollama_models") as mock_list_ollama, \
                     patch("coco.tui.model.list_openrouter_models") as mock_list_openrouter, \
                     patch("coco.tui.orchestrator.run", side_effect=fake_orchestrator_run):
                    t = threading.Thread(target=app._run_orchestrator)
                    t.start()
                    await _join(t, pilot)

            mock_list_ollama.assert_not_called()
            mock_list_openrouter.assert_not_called()
            self.assertIsNone(app.pending)
            self.assertEqual(captured["model"], saved)

    async def test_startup_prompts_when_no_model_given_and_feeds_the_chosen_model_to_run(self):
        with tempfile.TemporaryDirectory() as root:
            captured = {}

            def fake_orchestrator_run(task_description, sandbox_root, model_selection, memory=None, on_event=None):
                captured["model"] = model_selection.current

            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name=None)
            async with app.run_test() as pilot:
                with patch("coco.tui.model.list_ollama_models", return_value=["glm-4.7-flash", "qwen3:8b"]), \
                     patch("coco.tui.orchestrator.run", side_effect=fake_orchestrator_run):
                    t = threading.Thread(target=app._run_orchestrator)
                    t.start()
                    await _wait_for_pending(app, pilot)

                    self.assertEqual(app.pending["kind"], "model_pick")
                    prompt_text = str(app.query_one("#prompt-message").render())
                    self.assertIn("Choose a provider", prompt_text)
                    await pilot.press("1")  # ollama

                    await _wait_for_pending(app, pilot)
                    self.assertEqual(app.pending["kind"], "model_pick")
                    prompt_text = str(app.query_one("#prompt-message").render())
                    self.assertIn("qwen3:8b", prompt_text)
                    await pilot.press("2")
                    await _join(t, pilot)

            self.assertEqual(app.model_selection.current, model.ModelRef("ollama", "qwen3:8b"))
            self.assertEqual(captured["model"], model.ModelRef("ollama", "qwen3:8b"))

    async def test_skips_the_prompt_when_model_was_already_given(self):
        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name="fake-model")
            async with app.run_test() as pilot:
                with patch("coco.tui.model.list_ollama_models") as mock_list, \
                     patch("coco.tui.orchestrator.run"):
                    t = threading.Thread(target=app._run_orchestrator)
                    t.start()
                    await _join(t, pilot)

            mock_list.assert_not_called()

    async def test_no_models_available_sets_error_and_does_not_start_the_run(self):
        from coco import model

        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name=None)
            async with app.run_test() as pilot:
                with patch("coco.tui.model.list_ollama_models", side_effect=model.ModelUnavailableError("no ollama")), \
                     patch("coco.tui.orchestrator.run") as mock_run:
                    t = threading.Thread(target=app._run_orchestrator)
                    t.start()
                    await _wait_for_pending(app, pilot)
                    await pilot.press("1")  # ollama; list_ollama_models raises inside the pick
                    await _join(t, pilot)

            mock_run.assert_not_called()
            self.assertIsInstance(app._error, model.ModelUnavailableError)


class TestOpenRouterModelPicker(_IsolatedLastModelPath):
    async def test_search_narrows_the_list_and_enter_selects_the_highlighted_match(self):
        from coco import model

        catalog = [
            {"id": "anthropic/claude-3.5-sonnet", "name": "Claude 3.5 Sonnet"},
            {"id": "openai/gpt-4o", "name": "GPT-4o"},
            {"id": "google/gemini-2.0-flash", "name": "Gemini 2.0 Flash"},
        ]
        with tempfile.TemporaryDirectory() as root:
            captured = {}

            def fake_orchestrator_run(task_description, sandbox_root, model_selection, memory=None, on_event=None):
                captured["model"] = model_selection.current

            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name=None)
            async with app.run_test() as pilot:
                with patch("coco.tui.model.list_openrouter_models", return_value=catalog), \
                     patch("coco.tui.orchestrator.run", side_effect=fake_orchestrator_run):
                    t = threading.Thread(target=app._run_orchestrator)
                    t.start()
                    await _wait_for_pending(app, pilot)
                    await pilot.press("2")  # openrouter

                    await _wait_for_pending(app, pilot)
                    self.assertEqual(app.pending["kind"], "model_search")

                    app.query_one("#model-search-input", Input).value = "claude"
                    await pilot.pause()
                    from textual.widgets import OptionList
                    option_list = app.query_one("#model-option-list", OptionList)
                    self.assertEqual(option_list.option_count, 1)
                    self.assertEqual(option_list.get_option_at_index(0).id, "anthropic/claude-3.5-sonnet")

                    await pilot.press("enter")
                    await _join(t, pilot)

            expected = model.ModelRef("openrouter", "anthropic/claude-3.5-sonnet")
            self.assertEqual(app.model_selection.current, expected)
            self.assertEqual(captured["model"], expected)

    async def test_enter_with_no_matches_stays_pending(self):
        catalog = [{"id": "openai/gpt-4o", "name": "GPT-4o"}]
        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name="qwen3:8b")
            async with app.run_test() as pilot:
                with patch("coco.tui.model.list_openrouter_models", return_value=catalog):
                    await pilot.press("m")
                    await _wait_for_pending(app, pilot)
                    await pilot.press("2")  # openrouter
                    await _wait_for_pending(app, pilot)

                    app.query_one("#model-search-input", Input).value = "nothing matches this"
                    await pilot.pause()
                    await pilot.press("enter")
                    await pilot.pause()

                    self.assertIsNotNone(app.pending)
                    self.assertEqual(app.pending["kind"], "model_search")


class TestMidRunModelSwitch(_IsolatedLastModelPath):
    async def test_m_key_opens_a_picker_and_updates_the_selection(self):
        from coco import model

        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name="qwen3:8b")
            async with app.run_test() as pilot:
                with patch("coco.tui.model.list_ollama_models", return_value=["glm-4.7-flash", "qwen3:8b"]):
                    await pilot.press("m")
                    await _wait_for_pending(app, pilot)

                    self.assertEqual(app.pending["kind"], "model_pick")
                    await pilot.press("1")  # ollama
                    await _wait_for_pending(app, pilot)
                    await pilot.press("1")
                    await pilot.pause()

            self.assertEqual(app.model_selection.current, model.ModelRef("ollama", "glm-4.7-flash"))

    async def test_does_nothing_if_a_prompt_is_already_pending(self):
        with tempfile.TemporaryDirectory() as root:
            app = CocoApp(task_description="do a thing", sandbox_root=root, model_name="qwen3:8b")
            async with app.run_test() as pilot:
                event = threading.Event()
                box = {}
                app._show_direction_prompt("already asking something", event, box)
                await pilot.pause()

                with patch("coco.tui.model.list_ollama_models") as mock_list:
                    app.action_switch_model()
                    await pilot.pause()

                mock_list.assert_not_called()
                self.assertEqual(app.pending["kind"], "direction")


if __name__ == "__main__":
    unittest.main()
