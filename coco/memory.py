"""Scratchpad + .mem/ overflow memory (DESIGN.md §6)."""
import json
import time
from pathlib import Path


class SessionMemory:
    def __init__(self, sandbox_root: str, session_id: str):
        self.mem_dir = Path(sandbox_root) / ".mem"
        self.sessions_dir = self.mem_dir / "sessions"
        self.sessions_dir.mkdir(parents=True, exist_ok=True)
        self.trace_path = self.sessions_dir / f"{session_id}.jsonl"
        self.summary_path = self.sessions_dir / f"{session_id}.md"

    def record_tool_call(self, name: str, args: dict, result) -> None:
        line = {"name": name, "args": args, "result": result, "timestamp": time.time()}
        with self.trace_path.open("a") as f:
            f.write(json.dumps(line) + "\n")

    def write_summary(self, plan_state: str, decisions: list[str], constraints: list[str], files_touched: list[str]) -> None:
        body = (
            f"---\nplan_state: {plan_state}\nlast_updated: {time.strftime('%Y-%m-%dT%H:%M:%S')}\n---\n"
            f"## Decisions\n" + "".join(f"- {d}\n" for d in decisions) +
            f"## Constraints\n" + "".join(f"- {c}\n" for c in constraints) +
            f"## Files touched\n" + "".join(f"- {p}\n" for p in files_touched)
        )
        self.summary_path.write_text(body)
