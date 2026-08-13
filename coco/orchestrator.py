"""Plan-then-execute orchestrator (DESIGN.md §1). Resume reconstructs from disk: plan.md +
the sandbox's git history are the only state, so a fresh process can pick up where a
crashed one left off, and a crash mid-step is a free retry — it just never got committed.
"""
import json
from pathlib import Path

from . import git_ops, queue
from .model import call_model
from .subloop import run_step

MAX_ATTEMPTS_PER_STEP = 3
MAX_REPLANS = 1

PLAN_PROMPT = (
    "Produce a numbered plan to accomplish the user's task, as a JSON array of objects with "
    "keys: step_description, success_criteria (a shell command that exits 0 on success), "
    "relevant_files (array of paths). Reply with ONLY the JSON array, no other text."
)


def _generate_plan(model_name: str, task_description: str, on_event=None) -> list[dict]:
    messages = [
        {"role": "system", "content": PLAN_PROMPT},
        {"role": "user", "content": task_description},
    ]
    if on_event is None:
        response = call_model(model_name, messages, tools=[])
    else:
        response = call_model(
            model_name, messages, tools=[],
            on_token=lambda text: on_event("model_token", text=text),
        )
    return json.loads(response["content"])


def _write_plan(sandbox_root: str, steps: list[dict]) -> None:
    plan_path = Path(sandbox_root) / "plan.md"
    lines = [f"{i + 1}. {s['step_description']} (`{s['success_criteria']}`)" for i, s in enumerate(steps)]
    # The numbered list is for humans; the fenced JSON block is what makes plan.md the
    # durable, parseable half of "resume reconstructed from disk" (DESIGN.md §1) — without
    # it there's nothing round-trippable to resume from after a crash.
    body = "\n".join(lines) + "\n\n```json\n" + json.dumps(steps) + "\n```\n"
    plan_path.write_text(body)


def _read_plan(sandbox_root: str) -> list[dict] | None:
    plan_path = Path(sandbox_root) / "plan.md"
    if not plan_path.exists():
        return None
    text = plan_path.read_text()
    if "```json" not in text:
        return None
    blob = text.split("```json", 1)[1].split("```", 1)[0]
    return json.loads(blob)


def _read_valid_plan(sandbox_root: str) -> list[dict] | None:
    """_read_plan, but treats an unparseable or wrong-shaped plan.md as no-plan-at-all rather
    than raising or returning garbage — both the "should we prompt or resume" check and the
    orchestrator's own resume path need this same leniency now that sandbox_root can be an
    ordinary directory (e.g. the cwd default) that happens to contain an unrelated plan.md."""
    try:
        steps = _read_plan(sandbox_root)
    except json.JSONDecodeError:
        return None
    if not isinstance(steps, list) or not steps:
        return None
    return steps


def has_unfinished_plan(sandbox_root: str) -> bool:
    """True if the sandbox has a plan.md with at least one step not yet committed — the
    entry-point's signal to resume rather than ask what to do (see coco/cli.py, coco/tui.py)."""
    steps = _read_valid_plan(sandbox_root)
    if steps is None:
        return False
    return git_ops.completed_step_count(sandbox_root) < len(steps)


def run(task_description: str, sandbox_root: str, model_name: str, memory=None, on_event=None) -> None:
    git_ops.ensure_repo(sandbox_root)

    steps = _read_valid_plan(sandbox_root)
    if steps is not None:
        i = min(git_ops.completed_step_count(sandbox_root), len(steps))
    else:
        steps = _generate_plan(model_name, task_description, on_event=on_event)
        _write_plan(sandbox_root, steps)
        i = 0
    if on_event is not None:
        on_event("plan_ready", steps=steps)

    replans = 0
    while i < len(steps):
        step = steps[i]
        attempts = 0
        while True:
            if on_event is not None:
                on_event("step_start", index=i, step=step)
            result = run_step(sandbox_root, model_name, step, memory=memory, on_event=on_event)
            if on_event is not None:
                on_event("step_result", index=i, result=result)
            if result["status"] == "pass":
                i += 1
                break
            attempts += 1
            if attempts < MAX_ATTEMPTS_PER_STEP:
                continue
            # 3rd failed attempt: re-plan remaining steps, not just this one.
            if replans >= MAX_REPLANS:
                queue.request_direction(
                    f"Step {i + 1} failed {MAX_ATTEMPTS_PER_STEP} attempts and a re-plan already "
                    f"failed once. Last output: {result['test_output_summary']}"
                )
                return
            replans += 1
            remaining_task = f"{task_description}\n\nRemaining work starting from: {step['step_description']}"
            steps = steps[:i] + _generate_plan(model_name, remaining_task, on_event=on_event)
            _write_plan(sandbox_root, steps)
            if on_event is not None:
                on_event("plan_ready", steps=steps)
            step = steps[i]
            attempts = 0
