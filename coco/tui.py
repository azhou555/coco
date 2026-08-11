"""textual-based live TUI (docs/superpowers/specs/2026-08-11-tui-design.md). Opted into with
`coco run ... --ui tui`; default CLI behavior is untouched.
"""
from textual.app import App, ComposeResult
from textual.widgets import Static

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

    def __init__(self):
        super().__init__()
        self.steps: list[dict] = []
        self.current_index: int = 0
        self._log_lines: list[str] = []

    def compose(self) -> ComposeResult:
        yield Static(id="steps")
        yield Static(id="log")
        yield Static(id="prompt")

    def handle_event(self, kind: str, **data) -> None:
        """Called from a background thread (Task 6) — marshals onto the UI thread."""
        self.call_from_thread(self._apply_event, kind, data)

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
