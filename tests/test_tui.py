import unittest

from coco.tui import CocoApp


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


if __name__ == "__main__":
    unittest.main()
