import threading
import unittest
from unittest.mock import patch

from coco import queue
from coco.tui import CocoApp, TUIQueueBackend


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

            rendered = app.query_one("#steps").render()
            self.assertIn("add retry decorator", str(rendered))
            self.assertIn("wire into fetch_user", str(rendered))

    async def test_step_start_marks_current_step_and_clears_log(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            steps = [
                {"step_description": "add retry decorator", "success_criteria": "true"},
                {"step_description": "wire into fetch_user", "success_criteria": "true"},
            ]
            app._apply_event("plan_ready", {"steps": steps})
            app._apply_event("step_start", {"index": 1, "step": steps[1]})
            await pilot.pause()

            self.assertEqual(app.current_index, 1)
            log_text = str(app.query_one("#log").render())
            self.assertEqual(log_text.strip(), "")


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
            await pilot.pause()
            await pilot.press("a")
            t.join(timeout=2)

            self.assertEqual(result_box["answer"], "approve")

    async def test_tool_call_event_appends_log_line(self):
        app = CocoApp()
        async with app.run_test() as pilot:
            app._apply_event("tool_call", {"name": "read_file", "args": {"path": "x.py"}, "result": "ok"})
            await pilot.pause()

            log_text = str(app.query_one("#log").render())
            self.assertIn("read_file", log_text)

    async def test_second_prompt_while_one_pending_raises_instead_of_clobbering(self):
        app = CocoApp()
        async with app.run_test():
            event = threading.Event()
            box = {}
            app._show_choice_prompt("review", "first prompt", {"a": "approve"}, event, box)

            with self.assertRaises(AssertionError):
                app._show_direction_prompt("second prompt", threading.Event(), {})


class TestTuiRunEntrypoint(unittest.TestCase):
    def test_run_tui_starts_orchestrator_with_event_callback_and_installs_backend(self):
        captured = {}

        def fake_orchestrator_run(task_description, sandbox_root, model_name, memory=None, on_event=None):
            captured["task_description"] = task_description
            captured["sandbox_root"] = sandbox_root
            captured["model_name"] = model_name
            captured["on_event_is_callable"] = callable(on_event)
            captured["backend"] = queue.get_backend()

        with patch("coco.tui.orchestrator.run", side_effect=fake_orchestrator_run), \
             patch("coco.tui.CocoApp.run"):
            from coco.tui import run_tui
            run_tui("do a thing", "/tmp/whatever", "fake-model")

        self.assertEqual(captured["task_description"], "do a thing")
        self.assertEqual(captured["sandbox_root"], "/tmp/whatever")
        self.assertEqual(captured["model_name"], "fake-model")
        self.assertTrue(captured["on_event_is_callable"])
        self.assertIsInstance(captured["backend"], TUIQueueBackend)

    def test_run_tui_returns_even_if_orchestrator_raises(self):
        # If orchestrator.run blows up mid-task, the background thread must still post exit
        # so app.run()/thread.join() (and cli.main()'s finally: memory.write_summary) are
        # never blocked forever waiting on a task that already died.
        with patch("coco.tui.orchestrator.run", side_effect=RuntimeError("boom")), \
             patch("coco.tui.CocoApp.run"):
            from coco.tui import run_tui
            run_tui("do a thing", "/tmp/whatever", "fake-model")  # must return, not hang/raise

    def test_handle_event_does_not_raise_when_app_is_not_running(self):
        # A background orchestrator thread may deliver an event after the app has already
        # exited (e.g. the user quit mid-task). call_from_thread raises RuntimeError in that
        # case; handle_event must swallow it rather than letting it propagate out of the
        # on_event callback and abort the orchestrator's background thread.
        app = CocoApp()
        app.handle_event("tool_call", name="read_file", args={"path": "x.py"}, result="ok")


if __name__ == "__main__":
    unittest.main()
