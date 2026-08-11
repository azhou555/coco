"""textual-based live TUI (docs/superpowers/specs/2026-08-11-tui-design.md). Opted into with
`coco run ... --ui tui`; default CLI behavior is untouched.
"""
import threading

from textual.app import App, ComposeResult
from textual.widgets import Static

from . import orchestrator, queue

PASS_COLOR = "#3f8f5c"
CURRENT_COLOR = "#59a5ff"
DIM_COLOR = "#2c303c"
DIM_NAME_COLOR = "#4a5063"
CURRENT_NAME_COLOR = "#dde1ea"


class CocoApp(App):
    CSS = """
    Screen { background: #12141a; color: #aab0c2; }
    #steps { padding: 1 2; height: auto; }
    #log { padding: 1 2; height: 1fr; }
    #prompt { padding: 1 2; height: auto; display: none; }
    """

    def __init__(self, task_description=None, sandbox_root=None, model_name=None, memory=None):
        super().__init__()
        self.task_description = task_description
        self.sandbox_root = sandbox_root
        self.model_name = model_name
        self.memory = memory
        self.steps: list[dict] = []
        self.current_index: int = 0
        self._log_lines: list[str] = []

    def compose(self) -> ComposeResult:
        yield Static(id="steps")
        yield Static(id="log")
        yield Static(id="prompt")

    def _run_orchestrator(self) -> None:
        try:
            orchestrator.run(
                self.task_description, self.sandbox_root, self.model_name,
                memory=self.memory, on_event=self.handle_event,
            )
        finally:
            # Always post exit, whether the run succeeded, failed, or raised — otherwise
            # app.run() (and run_tui's thread.join()/cli.main()'s memory.write_summary)
            # would block forever on a failed task.
            try:
                self.call_from_thread(self.exit)
            except RuntimeError:
                pass  # app isn't running (e.g. App.run() patched out in tests)

    def handle_event(self, kind: str, **data) -> None:
        """Called from a background thread (Task 6) — marshals onto the UI thread."""
        try:
            self.call_from_thread(self._apply_event, kind, data)
        except RuntimeError:
            pass  # app has already exited (e.g. user quit); drop the event, nothing to update

    def _apply_event(self, kind: str, data: dict) -> None:
        """Same-thread event application. Safe to call directly in tests."""
        if kind == "plan_ready":
            self.steps = data["steps"]
            self._render_steps()
        elif kind == "step_start":
            self.current_index = data["index"]
            self._render_steps()
            self._log_lines = []
            self.query_one("#log", Static).update("")
        elif kind == "tool_call":
            line = f"[#565c6e]›[/] {data['name']} [#565c6e]{data['args']}[/] [#565c6e]{data['result'][:80]}[/]"
            self._log_lines.append(line)
            self.query_one("#log", Static).update("\n".join(self._log_lines))
        elif kind == "resource_violation":
            self._log_lines.append(f"[#d9534f]resource violation: {data['message']}[/]")
            self.query_one("#log", Static).update("\n".join(self._log_lines))

    def ask_review(self, rule_name: str, details: str) -> str:
        return self._block_for_answer("review", f"{details} ({rule_name})", {
            "a": "approve", "r": "reject", "e": "edit",
        })

    def ask_extend(self, command: str) -> bool:
        answer = self._block_for_answer("extend", f"{command!r} still running, extend?", {
            "y": True, "n": False,
        })
        return answer

    def ask_direction(self, message: str) -> str:
        event = threading.Event()
        box = {}
        self.call_from_thread(self._show_direction_prompt, message, event, box)
        event.wait()
        return box["answer"]

    def _block_for_answer(self, kind: str, prompt_text: str, key_map: dict):
        event = threading.Event()
        box = {}
        self.call_from_thread(self._show_choice_prompt, kind, prompt_text, key_map, event, box)
        event.wait()
        return box["answer"]

    def _show_choice_prompt(self, kind, prompt_text, key_map, event, box) -> None:
        assert getattr(self, "pending", None) is None, "a prompt is already pending"
        choices = "   ".join(f"[{('#59a5ff' if v in ('approve', True) else '#565c6e')}]{k} · {v}[/]"
                              for k, v in key_map.items())
        self.pending = {"kind": kind, "key_map": key_map, "event": event, "box": box}
        self.query_one("#prompt", Static).update(f"[#565c6e]{prompt_text}[/]\n{choices}")
        self.query_one("#prompt").styles.display = "block"

    def _show_direction_prompt(self, message, event, box) -> None:
        assert getattr(self, "pending", None) is None, "a prompt is already pending"
        from textual.widgets import Input
        self.pending = {"kind": "direction", "event": event, "box": box}
        prompt = self.query_one("#prompt", Static)
        prompt.update(f"[#565c6e]{message}[/]")
        prompt.styles.display = "block"
        self._direction_input = Input(id="direction-input")
        self.mount(self._direction_input)
        self._direction_input.focus()

    def on_input_submitted(self, event) -> None:
        pending = getattr(self, "pending", None)
        if pending is None or pending["kind"] != "direction":
            return
        pending["box"]["answer"] = event.value
        self._resolve_pending()

    def on_key(self, event) -> None:
        pending = getattr(self, "pending", None)
        if pending is None or pending["kind"] not in ("review", "extend"):
            return
        key_map = pending["key_map"]
        if event.key in key_map:
            pending["box"]["answer"] = key_map[event.key]
            self._resolve_pending()

    def _resolve_pending(self) -> None:
        pending = self.pending
        self.pending = None
        self.query_one("#prompt", Static).update("")
        self.query_one("#prompt").styles.display = "none"
        if getattr(self, "_direction_input", None) is not None:
            self._direction_input.remove()
            self._direction_input = None
        pending["event"].set()

    def _render_steps(self) -> None:
        parts = []
        for idx, step in enumerate(self.steps):
            name = step["step_description"]
            if idx < self.current_index:
                marker, marker_color, name_color = "✔", PASS_COLOR, DIM_NAME_COLOR
            elif idx == self.current_index:
                marker, marker_color, name_color = "▶", CURRENT_COLOR, CURRENT_NAME_COLOR
            else:
                marker, marker_color, name_color = "·", DIM_COLOR, DIM_COLOR
            parts.append(f"[{marker_color}]{marker}[/] [{name_color}]{name}[/]")
        self.query_one("#steps", Static).update("   ".join(parts))


class TUIQueueBackend:
    def __init__(self, app: CocoApp):
        self.app = app

    def request_review(self, rule_name: str, details: str) -> str:
        return self.app.ask_review(rule_name, details)

    def request_direction(self, message: str) -> str:
        return self.app.ask_direction(message)

    def confirm_extend(self, command: str) -> bool:
        return self.app.ask_extend(command)


def run_tui(task_description: str, sandbox_root: str, model_name: str, memory=None) -> None:
    app = CocoApp(task_description, sandbox_root, model_name, memory)
    queue.set_backend(TUIQueueBackend(app))
    thread = threading.Thread(target=app._run_orchestrator, daemon=True)
    thread.start()
    app.run()
    thread.join()
