"""One step's fresh sub-loop: narrow context (just this step), model+tool loop until the
model signals done or the turn cap is hit. Implements the orchestrator<->sub-loop contract
from DESIGN.md §1.
"""
from . import git_ops, guardrails, queue, tools
from .model import call_model
from .resource import SessionTracker, StuckLoopError, TurnCapError

MAX_SUBLOOP_TURNS = 30

TOOL_SCHEMAS = [
    {"type": "function", "function": {"name": "read_file", "description": "Read a file's contents.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}}},
    {"type": "function", "function": {"name": "edit_file", "description": "Replace old_str with new_str in a file; old_str must match exactly once.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "old_str": {"type": "string"}, "new_str": {"type": "string"}},
            "required": ["path", "old_str", "new_str"]}}},
    {"type": "function", "function": {"name": "create_file", "description": "Create a new file; fails if it already exists.",
        "parameters": {"type": "object", "properties": {
            "path": {"type": "string"}, "content": {"type": "string"}}, "required": ["path", "content"]}}},
    {"type": "function", "function": {"name": "run_shell", "description": "Run a shell command in the sandbox.",
        "parameters": {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]}}},
    {"type": "function", "function": {"name": "grep", "description": "Search for a pattern under a path.",
        "parameters": {"type": "object", "properties": {
            "pattern": {"type": "string"}, "path": {"type": "string"}}, "required": ["pattern"]}}},
    {"type": "function", "function": {"name": "list_dir", "description": "List a directory.",
        "parameters": {"type": "object", "properties": {"path": {"type": "string"}}, "required": []}}},
    {"type": "function", "function": {"name": "finish", "description": "Call this once the step is complete.",
        "parameters": {"type": "object", "properties": {"notes": {"type": "string"}}, "required": []}}},
]


def _dispatch(sandbox_root: str, name: str, args: dict) -> tuple[str, bool]:
    """Returns (result_text, mutated). mutated=True if this call changed sandbox state."""
    action = {"tool": name, **args}
    if name == "edit_file":
        # Diff magnitude must reflect the size of the change, not just the replacement text —
        # a 200-line deletion (new_str="") is as big a diff as a 200-line addition.
        action["diff_lines"] = max(
            len(args.get("old_str", "").splitlines()), len(args.get("new_str", "").splitlines())
        )
    elif name == "create_file":
        action["diff_lines"] = len(args.get("content", "").splitlines())
    verdict, rule = guardrails.evaluate(sandbox_root, action)
    if verdict == guardrails.BLOCK:
        return f"blocked by guardrail: {rule}", False
    if verdict == guardrails.REVIEW:
        decision = queue.request_review(rule, f"{name}({args})")
        if decision == "reject":
            return f"rejected by human review ({rule})", False
        if decision == "edit":
            # The human declined to apply this action as-is; there's no re-prompt-for-new-args
            # flow in v1, so the safest correct behavior is to not apply it and tell the model
            # to propose something different, rather than silently applying the original.
            return f"human requested changes to this action ({rule}); not applied as-is — propose a revised action", False

    if name == "read_file":
        return tools.read_file(sandbox_root, args["path"]), False
    if name == "edit_file":
        tools.edit_file(sandbox_root, args["path"], args["old_str"], args["new_str"])
        return "ok", True
    if name == "create_file":
        tools.create_file(sandbox_root, args["path"], args["content"])
        return "ok", True
    if name == "run_shell":
        result = tools.run_shell(sandbox_root, args["command"], extend=lambda: queue.confirm_extend(args["command"]))
        return result["output"], True
    if name == "grep":
        return tools.grep(sandbox_root, args["pattern"], args.get("path", ".")), False
    if name == "list_dir":
        return "\n".join(tools.list_dir(sandbox_root, args.get("path", "."))), False
    return f"unknown tool {name!r}", False


def run_step(sandbox_root: str, model_name: str, step: dict, memory=None, on_event=None) -> dict:
    """step: {step_description, success_criteria, relevant_files, scratchpad_path}."""
    tracker = SessionTracker()
    files_touched: list[str] = []
    messages = [
        {"role": "system", "content": "You are a coding agent working on one step of a larger plan. "
            "Use the provided tools. Call finish() once the step's changes are complete."},
        {"role": "user", "content": (
            f"Step: {step['step_description']}\n"
            f"Success criteria (will be run as a shell test): {step['success_criteria']}\n"
            f"Relevant files: {step.get('relevant_files', [])}\n"
        )},
    ]

    resource_violation = None
    for _ in range(MAX_SUBLOOP_TURNS):
        if on_event is None:
            response = call_model(model_name, messages, TOOL_SCHEMAS)
        else:
            response = call_model(
                model_name, messages, TOOL_SCHEMAS,
                on_token=lambda text: on_event("model_token", text=text),
            )
        messages.append(response)
        tool_calls = response.get("tool_calls") or []
        if not tool_calls:
            break

        done = False
        for call in tool_calls:
            name = call["function"]["name"]
            args = call["function"]["arguments"]
            if name == "finish":
                done = True
                continue
            try:
                tracker.record_tool_call(name, args)
            except (StuckLoopError, TurnCapError) as e:
                resource_violation = str(e)
                if on_event is not None:
                    on_event("resource_violation", message=resource_violation)
                break
            result_text, mutated = _dispatch(sandbox_root, name, args)
            if memory is not None:
                memory.record_tool_call(name, args, result_text)
            if on_event is not None:
                on_event("tool_call", name=name, args=args, result=result_text)
            if mutated:
                files_touched.append(args.get("path", args.get("command", "")))
            messages.append({"role": "tool", "content": result_text})
        if done or resource_violation:
            break

    if resource_violation:
        git_ops.reset_to_last_commit(sandbox_root)
        return {
            "status": "fail",
            "files_touched": files_touched,
            "test_output_summary": "",
            "notes": f"step aborted by resource governance: {resource_violation}",
        }

    # success_criteria comes from the model's own plan, not a live tool call — it must go
    # through the same guardrail check as run_shell, or a model-planned test command (e.g.
    # "sudo apt-get install ..." as its own success check) executes completely unguarded.
    verdict, rule = guardrails.evaluate(sandbox_root, {"tool": "run_shell", "command": step["success_criteria"]})
    if verdict == guardrails.BLOCK or (
        verdict == guardrails.REVIEW
        and queue.request_review(rule, f"run success_criteria: {step['success_criteria']}") == "reject"
    ):
        git_ops.reset_to_last_commit(sandbox_root)
        return {
            "status": "fail",
            "files_touched": files_touched,
            "test_output_summary": "",
            "notes": f"success_criteria blocked or rejected by guardrail: {rule}",
        }

    test_result = tools.run_shell(sandbox_root, step["success_criteria"])
    status = "pass" if test_result["returncode"] == 0 else "fail"
    if status == "pass":
        git_ops.commit_step(sandbox_root, step["step_description"])
    else:
        git_ops.reset_to_last_commit(sandbox_root)

    return {
        "status": status,
        "files_touched": files_touched,
        "test_output_summary": test_result["output"][-2000:],
        "notes": next((c["function"]["arguments"].get("notes", "") for m in messages
                        for c in (m.get("tool_calls") or []) if c["function"]["name"] == "finish"), ""),
    }
