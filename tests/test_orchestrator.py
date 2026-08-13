import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from coco import git_ops, orchestrator


def _tool_call(name, args):
    return {"role": "assistant", "tool_calls": [{"function": {"name": name, "arguments": args}}]}


def _plan_response(steps):
    return {"role": "assistant", "content": json.dumps(steps)}


class TestReplan(unittest.TestCase):
    def test_replan_swaps_in_and_executes_the_new_step(self):
        # Step 1's plan is impossible to satisfy (fake model never creates phase1.txt), so it
        # must fail 3 times and trigger a re-plan. The regression this guards: after a re-plan,
        # the orchestrator must actually execute the *new* step, not keep retrying the stale one.
        subloop_calls = {"n": 0}

        def fake_call_model(model_name, messages, tools):
            if not tools:  # plan generation, not a sub-loop tool-call turn
                if subloop_calls["n"] == 0:
                    return _plan_response([{"step_description": "phase1",
                        "success_criteria": "test -f phase1.txt", "relevant_files": []}])
                return _plan_response([{"step_description": "phase2",
                    "success_criteria": "test -f phase2.txt", "relevant_files": []}])
            idx = subloop_calls["n"]
            subloop_calls["n"] += 1
            if idx < 3:
                return _tool_call("finish", {"notes": "done"})
            if idx == 3:
                return _tool_call("create_file", {"path": "phase2.txt", "content": "ok"})
            return _tool_call("finish", {"notes": "done"})

        with tempfile.TemporaryDirectory() as root:
            with patch("coco.orchestrator.call_model", fake_call_model), \
                 patch("coco.subloop.call_model", fake_call_model):
                orchestrator.run("do the phased thing", root, "fake-model")

            self.assertTrue((Path(root) / "phase2.txt").exists())
            self.assertFalse((Path(root) / "phase1.txt").exists())
            log = git_ops._git(root, "log", "--format=%s").stdout
            self.assertIn("phase2", log)
            self.assertNotIn("phase1", log)


class TestCrashResume(unittest.TestCase):
    def test_resume_skips_already_completed_steps(self):
        plan = [
            {"step_description": "s1", "success_criteria": "test -f f1.txt", "relevant_files": []},
            {"step_description": "s2", "success_criteria": "test -f f2.txt", "relevant_files": []},
        ]

        def crashing_model(model_name, messages, tools):
            if not tools:
                return _plan_response(plan)
            # First subloop turn overall is step 1's create_file; second call for step 1 is
            # finish; the call after that (step 2's first turn) simulates a mid-step crash.
            crashing_model.n += 1
            if crashing_model.n == 1:
                return _tool_call("create_file", {"path": "f1.txt", "content": "ok"})
            if crashing_model.n == 2:
                return _tool_call("finish", {"notes": "done"})
            raise RuntimeError("simulated process crash mid-step")

        crashing_model.n = 0

        with tempfile.TemporaryDirectory() as root:
            with patch("coco.orchestrator.call_model", crashing_model), \
                 patch("coco.subloop.call_model", crashing_model):
                with self.assertRaises(RuntimeError):
                    orchestrator.run("do two things", root, "fake-model")

            self.assertTrue((Path(root) / "f1.txt").exists())
            self.assertFalse((Path(root) / "f2.txt").exists())
            self.assertEqual(git_ops.completed_step_count(root), 1)

            # Simulate a fresh process: resuming must not regenerate the plan (which would
            # mean it lost track of already-completed work) and must not redo step 1.
            def resumed_model(model_name, messages, tools):
                if not tools:
                    raise AssertionError("resume must not regenerate the plan")
                resumed_model.n += 1
                if resumed_model.n == 1:
                    return _tool_call("create_file", {"path": "f2.txt", "content": "ok"})
                return _tool_call("finish", {"notes": "done"})

            resumed_model.n = 0
            with patch("coco.orchestrator.call_model", resumed_model), \
                 patch("coco.subloop.call_model", resumed_model):
                orchestrator.run("do two things", root, "fake-model")

            self.assertTrue((Path(root) / "f2.txt").exists())
            self.assertEqual(git_ops.completed_step_count(root), 2)


class TestEscalation(unittest.TestCase):
    def test_escalates_to_human_after_replan_also_fails(self):
        # A step whose success_criteria can never be satisfied: 3 attempts, re-plan (only 1
        # allowed), 3 more attempts, then it must escalate to the human queue and return
        # cleanly rather than looping forever or raising.
        def never_succeeds_model(model_name, messages, tools):
            if not tools:
                return _plan_response([{"step_description": "impossible",
                    "success_criteria": "test -f nope.txt", "relevant_files": []}])
            return _tool_call("finish", {"notes": "giving up"})

        with tempfile.TemporaryDirectory() as root:
            with patch("coco.orchestrator.call_model", never_succeeds_model), \
                 patch("coco.subloop.call_model", never_succeeds_model), \
                 patch("coco.orchestrator.queue.request_direction") as mock_direction:
                result = orchestrator.run("do the impossible thing", root, "fake-model")

            self.assertIsNone(result)
            mock_direction.assert_called_once()
            message = mock_direction.call_args[0][0]
            self.assertIn("failed", message.lower())
            self.assertEqual(git_ops.completed_step_count(root), 0)


class TestForeignPlanMd(unittest.TestCase):
    def test_run_generates_a_fresh_plan_when_plan_md_has_invalid_json(self):
        # Regression: has_unfinished_plan safely returns False for a foreign/corrupt plan.md,
        # but run() used to call the strict _read_plan directly and crash the moment it started
        # for real. run() must treat this the same way: no plan, generate a fresh one, and
        # overwrite the foreign file.
        with tempfile.TemporaryDirectory() as root:
            Path(root).joinpath("plan.md").write_text("some notes\n\n```json\nnot valid json\n```\n")

            def fake_model(model_name, messages, tools):
                if not tools:
                    return _plan_response([{"step_description": "step one",
                        "success_criteria": "true", "relevant_files": []}])
                return _tool_call("finish", {"notes": "done"})

            with patch("coco.orchestrator.call_model", fake_model), \
                 patch("coco.subloop.call_model", fake_model):
                orchestrator.run("do a thing", root, "fake-model")

            self.assertEqual(git_ops.completed_step_count(root), 1)
            written = orchestrator._read_plan(root)
            self.assertEqual(written, [{"step_description": "step one",
                "success_criteria": "true", "relevant_files": []}])


class TestOrchestratorEvents(unittest.TestCase):
    def test_on_event_fires_plan_ready_step_start_step_result(self):
        events = []

        def fake_generate_plan(model_name, task_description, on_event=None):
            return [
                {"step_description": "step one", "success_criteria": "true", "relevant_files": []},
            ]

        def fake_run_step(sandbox_root, model_name, step, memory=None, on_event=None):
            return {"status": "pass", "files_touched": [], "test_output_summary": "", "notes": ""}

        with tempfile.TemporaryDirectory() as root:
            with patch("coco.orchestrator._generate_plan", side_effect=fake_generate_plan), \
                 patch("coco.orchestrator.run_step", side_effect=fake_run_step):
                orchestrator.run(
                    "do a thing", root, "fake-model",
                    on_event=lambda kind, **data: events.append((kind, data)),
                )

        kinds = [k for k, _ in events]
        self.assertEqual(kinds, ["plan_ready", "step_start", "step_result"])
        self.assertEqual(events[1][1]["index"], 0)
        self.assertEqual(events[2][1]["result"]["status"], "pass")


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
            Path(root).joinpath("file1.txt").write_text("s1")
            git_ops.commit_step(root, "s1")
            Path(root).joinpath("file2.txt").write_text("s2")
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
            Path(root).joinpath("file1.txt").write_text("s1")
            git_ops.commit_step(root, "s1")

            self.assertTrue(orchestrator.has_unfinished_plan(root))

    def test_false_when_plan_md_has_invalid_json_after_the_fence(self):
        # --sandbox-root now defaults to cwd, so a bare `coco` in an ordinary directory that
        # happens to contain an unrelated plan.md must not raise on garbage JSON.
        with tempfile.TemporaryDirectory() as root:
            Path(root).joinpath("plan.md").write_text("some notes\n\n```json\nnot valid json\n```\n")

            self.assertFalse(orchestrator.has_unfinished_plan(root))

    def test_false_when_plan_md_json_is_not_a_list(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root).joinpath("plan.md").write_text('notes\n\n```json\n{"a": 1}\n```\n')

            self.assertFalse(orchestrator.has_unfinished_plan(root))

    def test_false_when_plan_md_json_is_an_empty_list(self):
        with tempfile.TemporaryDirectory() as root:
            Path(root).joinpath("plan.md").write_text("notes\n\n```json\n[]\n```\n")

            self.assertFalse(orchestrator.has_unfinished_plan(root))


if __name__ == "__main__":
    unittest.main()
