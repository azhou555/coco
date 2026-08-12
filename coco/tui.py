"""textual-based live TUI (docs/superpowers/specs/2026-08-11-tui-design.md). Opted out of with
`--ui cli`; tui is the default.

Threading model: the UI thread owns the screen, a daemon worker thread runs orchestrator.run.
Two threading.Events coordinate them:

  _ui_ready  — set by on_mount. The worker waits on it before starting, so events fired very
               early (notably plan_ready on a resumed session) aren't dropped on the floor.
  _shutting_down  — set when the app is quitting. Consulted before starting the run and by every
               prompt, so a quit never leaves a worker thread parked in event.wait() forever
               (which would hang thread.join() and skip cli.main()'s memory.write_summary).
"""
import threading

from rich.markup import escape as _escape_markup
from textual.app import App, ComposeResult
from textual.containers import Vertical
from textual.widgets import Input, RichLog, Static

from . import orchestrator, queue

PASS_COLOR = "#3f8f5c"
CURRENT_COLOR = "#59a5ff"
PENDING_COLOR = "#d9b23c"
FAIL_COLOR = "#d9534f"
DIM_COLOR = "#565c6e"
DIM_NAME_COLOR = "#4a5063"
CURRENT_NAME_COLOR = "#dde1ea"

# How long the worker waits for the UI to come up before starting anyway. Bounded so a test
# that patches out App.run() (so on_mount never fires) still terminates instead of hanging.
UI_READY_TIMEOUT = 2.0
# Backstop for joining the worker after the app exits; the shutdown event should already have
# unblocked it, so this only matters if the worker is wedged in something uninterruptible.
JOIN_TIMEOUT = 5.0

# Fail-safe answers used when a prompt is raised (or is already pending) during shutdown.
# Same policy as queue._StdinBackend's EOFError branch: nobody is there to answer, so deny.
REVIEW_FAILSAFE = "reject"
EXTEND_FAILSAFE = False
DIRECTION_FAILSAFE = ""


class _ShutdownRequested(Exception):
    """Raised into the orchestrator's thread to stop it mutating the sandbox after a quit."""


class CocoApp(App):
    CSS = """
    Screen { background: #12141a; color: #aab0c2; }
    #steps { padding: 1 2; height: auto; }
    #log { padding: 1 2; height: 1fr; background: #12141a; scrollbar-size: 0 0; }
    #prompt { padding: 1 2; height: auto; display: none; background: #12141a; }
    #prompt-message { height: auto; }
    """

    def __init__(self, task_description=None, sandbox_root=None, model_name=None, memory=None):
        super().__init__()
        self.task_description = task_description
        self.sandbox_root = sandbox_root
        self.model_name = model_name
        self.memory = memory
        self.steps: list[dict] = []
        # -1, not 0: no step is running until step_start actually arrives, so plan_ready alone
        # must not light step 0 up as "running".
        self.current_index: int = -1
        self._step_statuses: dict[int, str] = {}
        self.pending = None
        self._direction_input = None
        self._error: BaseException | None = None
        self._ui_ready = threading.Event()
        self._shutting_down = threading.Event()

    def compose(self) -> ComposeResult:
        yield Static(id="steps")
        # RichLog, not Static: a Static clips anything past its rendered height, so the log
        # would freeze after ~19 tool calls. RichLog scrolls and auto-follows the tail.
        yield RichLog(id="log", markup=True, wrap=True)
        with Vertical(id="prompt"):
            yield Static(id="prompt-message")

    def on_mount(self) -> None:
        self._ui_ready.set()

    def on_unmount(self) -> None:
        self._begin_shutting_down()

    def exit(self, *args, **kwargs):
        self._begin_shutting_down()
        return super().exit(*args, **kwargs)

    def _begin_shutting_down(self) -> None:
        """Idempotent: flag shutdown and unblock any worker parked on a pending prompt."""
        self._shutting_down.set()
        self._ui_ready.set()  # nothing left to wait for; the shutdown check takes over
        self._resolve_pending_failsafe()

    def _resolve_pending_failsafe(self) -> None:
        pending = self.pending
        if pending is None:
            return
        self.pending = None
        pending["box"].setdefault("answer", pending["failsafe"])
        pending["event"].set()

    def _run_orchestrator(self) -> None:
        # Don't start firing events at a UI that isn't listening yet (a resumed session can
        # reach plan_ready in a single git call). Bounded, so a mocked App.run still works.
        self._ui_ready.wait(timeout=UI_READY_TIMEOUT)
        try:
            if self._shutting_down.is_set():
                return  # user quit before we started; don't touch the sandbox at all
            task_description = self._resolve_initial_task()
            if task_description is None:
                return  # app went away before anyone answered the "what to do" prompt
            orchestrator.run(
                task_description, self.sandbox_root, self.model_name,
                memory=self.memory, on_event=self.handle_event,
            )
        except _ShutdownRequested:
            pass  # user quit mid-run; unwinding here is the point, not an error
        except BaseException as e:  # noqa: BLE001 - re-raised by run_tui on the main thread
            # Without this the traceback dies in a background thread via threading.excepthook,
            # which is easily lost behind the alternate screen — the user would just see the
            # TUI vanish and a .mem summary claiming the session "finished".
            self._error = e
        finally:
            # Always post exit, whether the run succeeded, failed, or raised — otherwise
            # app.run() (and run_tui's thread.join()/cli.main()'s memory.write_summary)
            # would block forever on a failed task.
            try:
                self.call_from_thread(self.exit)
            except RuntimeError:
                pass  # app isn't running (e.g. App.run() patched out in tests)

    def _resolve_initial_task(self) -> str | None:
        """Returns the task text to run with, or None if the run should not start at all —
        the app already went away before anyone could answer the initial-task prompt."""
        if self._shutting_down.is_set():
            return None
        if self.task_description is not None:
            return self.task_description
        if orchestrator.has_unfinished_plan(self.sandbox_root):
            # Resuming: run() ignores task_description for an existing plan, so any non-None
            # string works — no prompt needed.
            return ""
        event = threading.Event()
        box = {}
        try:
            self.call_from_thread(self._show_initial_task_prompt, event, box)
        except RuntimeError:
            return None  # app already gone
        event.wait()
        answer = box.get("answer")
        if answer:
            self.task_description = answer
        return answer or None

    def _show_initial_task_prompt(self, event, box) -> None:
        if self.pending is not None:
            raise RuntimeError("a prompt is already pending")
        # No safe default task text exists; a forced shutdown while this is pending must abort
        # starting the run rather than run with an empty task.
        self.pending = {"kind": "initial_task", "event": event, "box": box, "failsafe": None}
        self.query_one("#prompt-message", Static).update(
            f"[{DIM_COLOR}]What would you like coco to do?[/]"
        )
        self.query_one("#prompt").styles.display = "block"
        self._direction_input = Input(id="direction-input")
        self.query_one("#prompt").mount(self._direction_input)
        self._direction_input.focus()

    def handle_event(self, kind: str, **data) -> None:
        """Called from the orchestrator's thread — marshals onto the UI thread.

        Once shutdown is known, this raises _ShutdownRequested so the orchestrator unwinds
        instead of carrying on editing files and committing with no UI attached.
        """
        if self._shutting_down.is_set():
            raise _ShutdownRequested()
        try:
            self.call_from_thread(self._apply_event, kind, data)
        except RuntimeError:
            # App has already exited (e.g. user quit). Drop this event, but flag shutdown so
            # the next one stops the run rather than silently swallowing forever.
            self._shutting_down.set()

    def _apply_event(self, kind: str, data: dict) -> None:
        """Same-thread event application. Safe to call directly in tests."""
        if kind == "plan_ready":
            self.steps = data["steps"]
            self._render_steps()
        elif kind == "step_start":
            self.current_index = data["index"]
            # A retry of a previously failed attempt starts clean, not still red.
            self._step_statuses.pop(data["index"], None)
            self._render_steps()
            self.query_one("#log", RichLog).clear()
        elif kind == "step_result":
            self._step_statuses[data["index"]] = data["result"]["status"]
            self._render_steps()
        elif kind == "tool_call":
            self.query_one("#log", RichLog).write(
                f"[{DIM_COLOR}]›[/] {_escape_markup(data['name'])} "
                f"[{DIM_COLOR}]{_escape_markup(str(data['args']))}[/] "
                f"[{DIM_COLOR}]{_escape_markup(str(data['result'])[:80])}[/]"
            )
        elif kind == "resource_violation":
            self.query_one("#log", RichLog).write(
                f"[{FAIL_COLOR}]resource violation: {_escape_markup(data['message'])}[/]"
            )

    def ask_review(self, rule_name: str, details: str) -> str:
        return self._block_for_answer(
            "review", f"{details} ({rule_name})",
            {"a": "approve", "r": "reject", "e": "edit"},
            {"a": "approve", "r": "reject", "e": "edit"},
            accent_key="a", failsafe=REVIEW_FAILSAFE,
        )

    def ask_extend(self, command: str) -> bool:
        return self._block_for_answer(
            "extend", f"{command!r} still running, extend?",
            {"y": True, "n": False},
            # Separate label map: the user should read "y · extend", not "y · True".
            {"y": "extend", "n": "stop"},
            accent_key="y", failsafe=EXTEND_FAILSAFE,
        )

    def ask_direction(self, message: str) -> str:
        if self._shutting_down.is_set():
            return DIRECTION_FAILSAFE
        event = threading.Event()
        box = {}
        try:
            self.call_from_thread(
                self._show_direction_prompt, message, event, box, DIRECTION_FAILSAFE
            )
        except RuntimeError:
            return DIRECTION_FAILSAFE  # app gone; nobody can answer
        event.wait()
        return box.get("answer", DIRECTION_FAILSAFE)

    def _block_for_answer(self, kind, prompt_text, key_map, label_map, accent_key, failsafe):
        if self._shutting_down.is_set():
            return failsafe
        event = threading.Event()
        box = {}
        try:
            self.call_from_thread(
                self._show_choice_prompt, kind, prompt_text, key_map, label_map,
                accent_key, event, box, failsafe,
            )
        except RuntimeError:
            return failsafe  # app gone; nobody can answer
        event.wait()
        return box.get("answer", failsafe)

    def _show_choice_prompt(self, kind, prompt_text, key_map, label_map, accent_key,
                            event, box, failsafe) -> None:
        # `assert` would be stripped under -O/PYTHONOPTIMIZE, silently clobbering the first
        # prompt (and stranding its worker thread) instead of failing loudly.
        if self.pending is not None:
            raise RuntimeError("a prompt is already pending")
        # TODO: click-to-select on each choice is a known gap vs. the approved spec
        # ("keyboard + clickable buttons"); keyboard-only for now.
        choices = "   ".join(
            f"[{CURRENT_COLOR if k == accent_key else DIM_COLOR}]{k} · {label_map[k]}[/]"
            for k in key_map
        )
        self.pending = {"kind": kind, "key_map": key_map, "event": event, "box": box,
                        "failsafe": failsafe}
        if kind == "review":
            # Spec: a step awaiting review shows a yellow marker.
            self._step_statuses[self.current_index] = "review"
            self._render_steps()
        self.query_one("#prompt-message", Static).update(
            f"[{DIM_COLOR}]{_escape_markup(prompt_text)}[/]\n{choices}"
        )
        self.query_one("#prompt").styles.display = "block"

    def _show_direction_prompt(self, message, event, box, failsafe=DIRECTION_FAILSAFE) -> None:
        if self.pending is not None:
            raise RuntimeError("a prompt is already pending")
        # TODO: click-to-select is a known gap vs. the approved spec (see _show_choice_prompt).
        self.pending = {"kind": "direction", "event": event, "box": box, "failsafe": failsafe}
        self.query_one("#prompt-message", Static).update(
            f"[{DIM_COLOR}]{_escape_markup(message)}[/]"
        )
        self.query_one("#prompt").styles.display = "block"
        self._direction_input = Input(id="direction-input")
        # Mounted *into* #prompt (the Vertical container), alongside #prompt-message rather
        # than on top of it: spec says "same region, different control", so the input has to
        # live in the prompt bar without overdrawing the message that explains why it's there.
        self.query_one("#prompt").mount(self._direction_input)
        self._direction_input.focus()

    def on_input_submitted(self, event) -> None:
        pending = self.pending
        if pending is None or pending["kind"] not in ("direction", "initial_task"):
            return
        if pending["kind"] == "initial_task" and not event.value.strip():
            # An accidental empty enter on "what would you like coco to do?" should re-prompt,
            # not be treated as an abort signal (there's no safe default task text either way).
            return
        pending["box"]["answer"] = event.value
        self._resolve_pending()

    def on_key(self, event) -> None:
        pending = self.pending
        if pending is None or pending["kind"] not in ("review", "extend"):
            return
        key_map = pending["key_map"]
        if event.key in key_map:
            pending["box"]["answer"] = key_map[event.key]
            self._resolve_pending()

    def _resolve_pending(self) -> None:
        pending = self.pending
        self.pending = None
        if pending["kind"] == "review" and self._step_statuses.get(self.current_index) == "review":
            self._step_statuses.pop(self.current_index, None)
            self._render_steps()
        self.query_one("#prompt-message", Static).update("")
        self.query_one("#prompt").styles.display = "none"
        if self._direction_input is not None:
            self._direction_input.remove()
            self._direction_input = None
        pending["event"].set()

    def _render_steps(self) -> None:
        parts = []
        for idx, step in enumerate(self.steps):
            name = _escape_markup(step["step_description"])
            status = self._step_statuses.get(idx)
            if status == "pass":
                marker, marker_color, name_color = "✔", PASS_COLOR, DIM_NAME_COLOR
            elif status == "fail":
                marker, marker_color, name_color = "✘", FAIL_COLOR, DIM_NAME_COLOR
            elif status == "review":
                marker, marker_color, name_color = "▶", PENDING_COLOR, CURRENT_NAME_COLOR
            elif idx == self.current_index:
                marker, marker_color, name_color = "▶", CURRENT_COLOR, CURRENT_NAME_COLOR
            elif idx < self.current_index:
                # No step_result was recorded in this process (e.g. a resumed session that
                # started at i = completed_step_count, skipping already-finished steps) — but
                # the orchestrator wouldn't be past this index unless it had passed.
                marker, marker_color, name_color = "✔", PASS_COLOR, DIM_NAME_COLOR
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
    previous_backend = queue.get_backend()
    queue.set_backend(TUIQueueBackend(app))
    thread = threading.Thread(target=app._run_orchestrator, daemon=True)
    try:
        thread.start()
        app.run()
        # Backstop in case the app exited without on_unmount/exit running: never leave the
        # worker parked on a prompt nobody can answer, and never join unbounded.
        app._begin_shutting_down()
        thread.join(timeout=JOIN_TIMEOUT)
    finally:
        # set_backend is process-global — restore whatever was installed before.
        queue.set_backend(previous_backend)
    if app._error is not None:
        raise app._error
