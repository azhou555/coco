# coco TUI — design spec

## Purpose

`coco run` today is CLI-only: blocking `stdin` prompts for REVIEW/BLOCK/escalation, no live
visibility into plan progress or the tool-call log while a session runs (DESIGN.md §9). This
adds a live, single-session terminal UI as an alternative front-end, opted into with
`--ui tui`. Default (no flag) behavior — plain stdin prompts — is unchanged.

Out of scope, deliberately: multi-session views, a historical/past-session browser (may be a
separate follow-on spec later), and any remote/web access. This stays local-terminal-only,
single session, matching DESIGN.md §9's existing scope.

## Architecture

- New dependency: `textual`. First non-stdlib dependency in the project — accepted
  specifically for this feature; a split-pane live TUI is meaningfully harder to get right in
  raw `curses` for no real benefit here.
- `coco/tui.py` (new): a `textual.App` that runs `orchestrator.run(...)` in a background
  worker thread (`textual`'s thread-worker support) while the main thread owns the screen.
- **Event callback**: `orchestrator.run` and `subloop.run_step` gain an optional `on_event`
  callback parameter (same pattern as the existing `memory=None` parameter), invoked at:
  plan-ready, step-start, tool-call, step-result, resource-violation. CLI mode passes nothing
  (no behavior change); the TUI passes a callback that marshals the event onto the UI thread.
- **Pluggable queue backend**: `queue.py` keeps its current stdin-based functions as the
  default backend and gains `set_backend(backend)`. `tui.py` installs a backend whose
  `request_review` / `request_direction` / `confirm_extend` block the calling (worker) thread
  on a `threading.Event` while scheduling the actual prompt onto the UI thread via
  `call_from_thread`. Existing tests that patch `coco.subloop.queue.request_review` etc.
  directly are unaffected — they patch the function itself, not the backend indirection.
- `cli.py` gains a `--ui {cli,tui}` flag (default `cli`) that either runs the existing blocking
  loop or constructs and runs the `tui.py` `App`.

## Layout

Three regions in a single terminal screen, no separate windows:

1. **Step marker row** (top) — no task title, no "step N of M" text. Just the plan's steps as
   compact markers with names: `✔ add retry decorator   ▶ wire into fetch_user   · add test   · update docs`.
   Passed steps dim to gray; the current step name stays full-brightness white; the marker
   itself is colored by state (pass = green, running = blue, review-pending = yellow, fail =
   red); untouched steps and their markers stay dim.
2. **Log** (middle, fills remaining space) — scrolling, one line per tool call for the
   *current* step only (`› tool_name args`), with the result appended in dim gray on the same
   or a following indented line. Clears/resets when a new step starts.
3. **Prompt bar** (bottom) — only rendered at all when a decision is pending; otherwise the log
   simply extends to the bottom of the screen. Shows the prompt text in dim gray, then the
   available responses on one line, distinguished by color alone (no boxes, no background
   fills, no borders anywhere in the whole screen): `a · approve` in accent blue, `r · reject`
   and `e · edit` in the same dim gray as body text. Regions are separated purely by vertical
   spacing, not by any rule/hairline/border.

## Visual style

- Background: dark slate (`#12141a`).
- Body text: `#aab0c2`. Dim/secondary text (passed steps, tool args, result lines): `#565c6e`
  range.
- Accent (current step marker, active log entries, approve text): blue (`#59a5ff`).
- Status colors used *only* for state, nowhere else: pass green (`#3f8f5c`), review/pending
  yellow (`#d9b23c`), fail red (`#d9534f`, same brightness/desaturation family as the other two).
- Font: JetBrains Mono.
- No borders, no boxes, no filled button backgrounds anywhere. The only thing that's ever
  "loud" is the current step and the approve action, and both get there through color alone.

## Prompt semantics (mapping to existing backend contract)

- `request_review` returns `"approve" | "reject" | "edit"` today — there is no channel for
  edited *content*; `subloop._dispatch`'s `"edit"` branch already just tells the model to
  propose a different action rather than applying anything. The TUI's `e` key/click sends the
  same bare `"edit"` signal — no text field, matching current behavior exactly. (If free-form
  edit content is wanted later, that's a backend contract change, not a TUI-only change — out
  of scope here.)
- `request_direction` (escalation) and `confirm_extend` (shell timeout) already expect
  free text / yes-no respectively. For these, the prompt bar swaps its response row for a text
  input or a `y`/`n` prompt as appropriate — same region, different control.
- Every response is reachable by both a single keypress and a click on its text (per the
  "keyboard + clickable buttons" decision) — there are no separate button widgets with borders,
  the colored/labeled text itself is the click target.

## Testing

- Two plain unit tests (existing monkeypatch style, no `textual` involved): `on_event` fires at
  the expected points with the expected event kinds; `queue.set_backend` actually routes
  `request_review`/`request_direction`/`confirm_extend` calls to the installed backend instead
  of the stdin default.
- One `textual`-native test using `App.run_test()`'s `Pilot`: drive a fake orchestrator run that
  triggers a REVIEW event, simulate pressing `a`, assert the installed backend's
  `request_review` returned `"approve"` and the worker thread's `threading.Event` was set.
