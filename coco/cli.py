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

DEFAULT_MODEL = None  # None: TUI prompts a model picker; --ui cli requires --model explicitly


def main() -> None:
    parser = argparse.ArgumentParser(prog="coco")
    parser.add_argument("task", nargs="?", default=None, help="Task description")
    parser.add_argument("--sandbox-root", default=None, help="Defaults to the current directory")
    parser.add_argument(
        "--model", default=DEFAULT_MODEL,
        help="Optional override; omit to pick interactively in the TUI",
    )
    parser.add_argument("--ui", choices=["cli", "tui"], default="tui")

    args = parser.parse_args()
    sandbox_root = args.sandbox_root or os.getcwd()
    print(f"coco: working in {sandbox_root}")
    session_id = uuid.uuid4().hex[:12]
    memory = SessionMemory(sandbox_root, session_id)
    try:
        task_description = args.task
        if (
            args.ui == "cli"
            and task_description is None
            and not orchestrator.has_unfinished_plan(sandbox_root)
        ):
            task_description = input("What would you like coco to do? ").strip()
            if not task_description:
                return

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
