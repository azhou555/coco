"""Per-session resource governance (DESIGN.md §5). Global cross-session concurrency
supervisor is explicitly not built here — single-host, single-session CLI use (§9)
doesn't need it yet.
"""
import hashlib
import json
import resource as _resource

STUCK_LOOP_REPEATS = 3  # same call this many times in a row => kill
HARD_TURN_CAP = 200


class StuckLoopError(Exception):
    pass


class TurnCapError(Exception):
    pass


def cumulative_cpu_seconds() -> float:
    usage = _resource.getrusage(_resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


class SessionTracker:
    def __init__(self):
        self.turns = 0
        self._recent_calls: list[str] = []

    def record_tool_call(self, name: str, args: dict) -> None:
        self.turns += 1
        if self.turns > HARD_TURN_CAP:
            raise TurnCapError(f"hard turn cap of {HARD_TURN_CAP} exceeded")

        call_hash = hashlib.sha256(f"{name}:{json.dumps(args, sort_keys=True)}".encode()).hexdigest()
        self._recent_calls.append(call_hash)
        self._recent_calls = self._recent_calls[-STUCK_LOOP_REPEATS:]

        if len(self._recent_calls) == STUCK_LOOP_REPEATS and len(set(self._recent_calls)) == 1:
            raise StuckLoopError(f"same tool call repeated {STUCK_LOOP_REPEATS}x with no state change")
