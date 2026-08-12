# coco CLI ergonomics — design spec

## Purpose

Today, running coco requires `coco run "<task>" --sandbox-root <path> --model <name> --ui tui` —
explicit subcommand, explicit sandbox path, explicit UI flag. This is a lot of ceremony compared
to how claude/codex work: `claude` alone drops you into an interactive session in the current
directory; `claude "task"` does the same thing as a one-shot. This spec brings coco's invocation
to that same one-command bar, as a first step toward coco becoming its own take on the
general-purpose-agent-harness idea (claude/codex/etc.) — this pass is just the entry point;
further "spin" on top of this backbone is explicitly out of scope here.

## CLI surface

Drop the `run` subcommand entirely.

```
coco [task] [--sandbox-root PATH] [--model NAME] [--ui cli|tui]
```

- `task` — optional, positional. Free text describing what to do.
- `--sandbox-root` — defaults to `os.getcwd()` (was: required, no default).
- `--model` — unchanged default (`qwen2.5`).
- `--ui` — defaults to `tui` (was: `cli`). `cli` remains available for scripting/CI/no-terminal
  contexts (same blocking-stdin behavior as before, unchanged).

## Task resolution at startup

Before calling `orchestrator.run`, decide where the task description comes from. Three cases,
checked in this order:

1. **`task` given on the command line** → use it as-is, regardless of whether an unfinished plan
   already exists in the sandbox. (This matches `orchestrator.run`'s existing internal behavior:
   an existing plan always wins over regenerating one, so passing a task alongside a resumable
   plan is harmless — the task text is simply unused unless a re-plan happens.)
2. **No `task`, but the sandbox has an unfinished plan** → skip prompting, resume immediately.
   "Unfinished" means `orchestrator._read_plan(sandbox_root)` returns a plan and
   `git_ops.completed_step_count(sandbox_root) < len(steps)`. Expose this check as a new public
   function, `orchestrator.has_unfinished_plan(sandbox_root: str) -> bool`, built from the same
   two calls `run()` already makes internally — no new state, just a named predicate over
   existing state.
3. **No `task`, no unfinished plan** → prompt for one:
   - `--ui cli`: a plain `input("What would you like coco to do? ")` in `cli.py`, before calling
     `orchestrator.run`.
   - `--ui tui`: `CocoApp` shows the same message+`Input` prompt-bar UI already built for
     `request_direction` (Task 5 of the TUI plan) — reused, not reinvented — with the message
     "What would you like coco to do?". Once submitted, the app stores the text as
     `self.task_description` and starts the background orchestrator thread exactly as it does
     today when `task_description` is provided upfront. This requires distinguishing this
     one-shot "initial task" input from the recurring "direction" (escalation) input in
     `on_input_submitted` — a `kind` check, since both currently mount into the same `#prompt`
     `Input` widget.

## Known limitation (not fixed by this spec)

`plan.md` stores only the generated steps, never the original task text. So if a *resumed*
session (case 2 above) later needs to re-plan (3 failed attempts on some step), the re-plan
prompt's `task_description` context is empty/whatever was passed at resume time — not the
original ask that produced the plan. This gap predates this spec; fixing it would mean extending
`plan.md`'s schema to also persist the original task text, which is out of scope for a
CLI-ergonomics-only change.

## Testing

- `orchestrator.has_unfinished_plan`: unit tests for all three states — no plan at all, a plan
  with all steps completed, a plan with some steps remaining.
- `cli.py`: argument parsing defaults (`--sandbox-root` resolves to cwd when omitted, `--ui`
  defaults to `tui`), and the three task-resolution branches (task given; no task + unfinished
  plan → no prompt; no task + no plan → prompts via `input()` in cli mode).
- `tui.py`: `CocoApp` constructed with `task_description=None` shows the initial-task prompt on
  mount instead of starting the orchestrator thread immediately; submitting text through it
  starts the thread with that text as the task.
