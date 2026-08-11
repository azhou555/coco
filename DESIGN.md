# coco Agent Harness

## Core Decisions

1. Loop shape: Plan-then-execute. Orchestrator produces plan.md (numbered steps, each with success
   criteria — usually "these tests pass"), spawns a fresh sub-loop per step with narrow context
   (just that step + relevant files + scratchpad, not full orchestrator history).
   Orchestrator aggregates, decides replan vs. continue.

- We have set pass/fail criteria in place(test based suite + hard-coded stopgaps for resource
  usage). One counter per step: a failed test attempt triggers auto-review (see section 8's REVIEW
  resolution); if the human verdict is "retry," that consumes one of the step's 3 attempts. On the
  3rd failed attempt, re-plan the remaining, not-yet-completed steps — already-passed steps and
  their commits are untouched.
- After 1 failed re-plan, move to request direction directly from the user via the same human-input
  queue used for REVIEW escalations. Single-session use degrades this to a plain blocking wait; the
  queue only matters once multiple sessions run concurrently, and needs no redesign when that happens.
- Sub-loop contract: orchestrator → sub-loop input is `{step_description, success_criteria,
  relevant_files, scratchpad_path}`; sub-loop → orchestrator output is `{status: pass|fail,
  files_touched, test_output_summary, notes}`.
- Crash/resume: no separate checkpoint store — resume point is reconstructed from disk (last git
  commit + plan.md state), since a successful step is already committed. A crash mid-step is
  treated as an interrupted attempt, not a failed one: the sandbox resets like any failed attempt,
  but it does not consume one of the step's 3 attempts. Resume is manual (rerun the orchestrator);
  no watchdog for v1.
- When passing context between agents and also back to main agent(for human input for example) it
  should give a short summary with strictly only the necessary context, rather than a whole log dump

2. Tools: read_file, edit_file (diff-based: old_str/new_str, must match uniquely), create_file
   (guarded by a path-must-not-already-exist check, so new files don't need to be shoehorned into
   diff semantics), run_shell, grep, list_dir.

- Enforce strict checking, if anything is off about a edit file attempt it should be blocked and
  immediately re-queried to make sure nothing unexpected happens
- When running a shell command, agent can set an expected run-time length(an ls is quicker than
  executing a complex script). After a certain capped time such as five minutes, query the user
  whether or not they want to let it run for another five minutes or quit it.
- All commands and reads should use truncates and greps whenever possible, avoid reading entire
  log outputs whenever possible

3. Sandbox: Docker container per session. Current scaffold executes directly against a host
   sandbox_root with path-escape checks as a stand-in — real container exec (docker exec into a
   long-lived container) is an unfilled seam (\_execute_in_container). Explicit Phase 2 deferral:
   v1 runs a single hardcoded model provider against the host sandbox_root stand-in, not real
   container isolation.

- Deny network attempts by default. Any outgoing network requests MUST be allowed by user,
  whitelisting only
- Any needed secrets or env vars must be injected as short-lived env vars, scoped only to the
  specific process that needs it and nothing else, and be scrubbed immediately after completion

4. Stopping condition: Test suite as ground truth, not model self-report.

- Plan stage must include a basic test plan for each included task, which will be used to verify
- This can be a lint-default or compile-default, but only if explicitly stated
- Failing tests get 1 attempt before treating it as a full failure which triggers an auto-review
- Explicit test-based developemnt, define pass criteria prior to implementation
- Commit strategy: commit at the end of each successful step attempt only. On a failed attempt,
  `git reset --hard` to the last good commit before retrying — the sandbox is disposable, so failed
  attempts don't need preserving. History only ever contains steps that passed, so "rollback
  potential" means exactly that.

5. Resource governance (two separate mechanisms):

Per-session: Docker --cpus/--memory hard ceiling; track cumulative CPU-seconds (not wall-clock/turn
count — noisy with local models); stuck-loop detector — hash last N tool calls (name+args), 3x
repeat with no state change = kill; hard turn cap as backstop.Global concurrency: separate
supervisor polling system-wide CPU, semaphore-limited concurrent sessions, backpressure (queue new
sessions / throttle running ones via docker update) rather than hard rejection.

- All available data is tracked -> for external model calls, token usage is tracked(cost if available)

6. Memory: Two separate systems, don't conflate.

Scratchpad (plan.md, todo.md) — agent-authored, deliberate, always in context, survives compaction
untouched. .mem/ — automatic overflow on context exhaustion. .mem/transcript/ = full raw
append-only dump, never refed into context. .mem/summary.md = actual compacted artifact, must
explicitly preserve plan/decisions/constraints/files-touched and aggressively drop raw tool output.
Minimal schema:

    ---
    plan_state: <current step index / re-plan count>
    last_updated: <timestamp>
    ---
    ## Decisions
    ## Constraints
    ## Files touched

Anything not fitting these four buckets gets dropped.

- Agent only references docs(.mem) on review, use active transcript if possible until failure
- Session data is placed in .mem/sessions/ as well as a .md file on quit if available
- Observability: alongside the .mem/sessions/*.md human-readable summary, each session also writes
  .mem/sessions/<id>.jsonl — one line per tool call (name, args, result, timestamp) — so past
  sessions can be grepped/scripted over without re-parsing prose. No cross-session correlation IDs
  yet (e.g. linking a re-plan to its parent session); add only once re-plans are frequent enough to
  lose track of.

7. Model-agnostic: provider/model switching supported. Phase 2 deferral: no adapter layer yet
   reconciling native function-calling vs. parsed-from-text tool calls across different local
   models — needed before dispatcher can trust ToolCall shape is uniform. v1 runs a single
   hardcoded model provider.

- On model call failure, 3 total attempts before fall-back behavior(error code, model unavailable)

8. Safety — guardrail policy table (first-match-wins, evaluated pre-execution):

Sandbox escape → BLOCK
Test file edits → REVIEW
CI/config file edits → REVIEW
Shell deletes → REVIEW
Denylisted shell (network, sudo, package install, docker socket) → BLOCK
Diffs >150 lines → REVIEW

Rules are evaluated in the order listed above, first match wins.

REVIEW resolution: execution pauses, the triggering diff/action is pushed onto the human-input
queue (section 1) with the triggering rule attached, and the sub-loop blocks until the human
returns approve / reject / edit. No separate reviewer-model layer for v1 — this reuses the same
queue already used for re-plan escalation. A model-based first-pass reviewer is a deferred upgrade,
not built now.

All file/web content read by the agent is explicitly marked and treated as data rather than
instructions.

Secret handling, in priority order: short-lived env vars (section 3) scoped only to the process
that needs them, scrubbed immediately after, are the primary control — secrets should mostly never
reach model context at all. Heuristic redaction of input/output is the backstop for whatever still
ends up in logs or output, not a co-equal defense.

Commit strategy is defined in section 4 (commit on success only, reset on failure) — it also
covers session management and state preservation, so it's not repeated here.

9. Operational scope: single-host, CLI-only for v1.

- The global concurrency supervisor (section 5) polls system-wide CPU on one machine — there is no
  shared coordinator for multiple hosts, so multi-host is explicitly out of scope, not an oversight.
- Invocation is CLI-only; API/web surfaces are deferred, not designed against.
- The CLI blocks synchronously when a session hits the human-input queue (REVIEW or re-plan
  escalation) — no daemon-plus-attach model. That's only worth building once sessions run
  unattended.
