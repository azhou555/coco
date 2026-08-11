"""Human-input queue (DESIGN.md §1, §9). v1 default backend = blocking stdin prompt; a single
CLI session degrades this to a plain synchronous wait, which is the whole point — no redesign
needed if concurrent sessions get added later, they'd just contend for the same prompt.

set_backend() lets alternative front-ends (e.g. the TUI in coco/tui.py) swap in their own
request_review/request_direction/confirm_extend implementation without touching call sites.
"""


class _StdinBackend:
    def request_review(self, rule_name: str, details: str) -> str:
        print(f"\n[REVIEW] triggered by: {rule_name}\n{details}")
        try:
            answer = input("approve / reject / edit? ").strip().lower()
        except EOFError:
            # No human attached to answer (e.g. unattended run) — fail safe, deny by default.
            return "reject"
        return answer if answer in ("approve", "reject", "edit") else "reject"

    def request_direction(self, message: str) -> str:
        print(f"\n[HUMAN INPUT NEEDED] {message}")
        return input("> ")

    def confirm_extend(self, command: str) -> bool:
        answer = input(f"\n[SHELL] {command!r} still running, extend 5 more minutes? [y/N] ")
        return answer.strip().lower().startswith("y")


_backend = _StdinBackend()


def set_backend(backend) -> None:
    global _backend
    _backend = backend


def get_backend():
    return _backend


def request_review(rule_name: str, details: str) -> str:
    return _backend.request_review(rule_name, details)


def request_direction(message: str) -> str:
    return _backend.request_direction(message)


def confirm_extend(command: str) -> bool:
    return _backend.confirm_extend(command)
