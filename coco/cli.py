"""CLI-only invocation surface (DESIGN.md §9): blocks synchronously on the human-input queue."""
import argparse
import uuid

from . import orchestrator
from .memory import SessionMemory

DEFAULT_MODEL = "qwen2.5"


def main() -> None:
    parser = argparse.ArgumentParser(prog="coco")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run_parser = sub.add_parser("run", help="Run a task against a sandbox_root")
    run_parser.add_argument("task", help="Task description")
    run_parser.add_argument("--sandbox-root", required=True)
    run_parser.add_argument("--model", default=DEFAULT_MODEL)

    args = parser.parse_args()
    if args.cmd == "run":
        session_id = uuid.uuid4().hex[:12]
        memory = SessionMemory(args.sandbox_root, session_id)
        try:
            orchestrator.run(args.task, args.sandbox_root, args.model, memory=memory)
        finally:
            memory.write_summary(
                plan_state=f"session {session_id} finished",
                decisions=[], constraints=[], files_touched=[],
            )


if __name__ == "__main__":
    main()
