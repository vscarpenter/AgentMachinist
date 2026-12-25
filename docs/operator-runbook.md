# Operator runbook

This runbook covers AgentMachinist 0.26.0, including local Tasks, GitHub
and GitLab issues, optional publication, diagnostics, and recovery.
See the [installation instructions](getting-started.md#install) for the
package installation and optional contributor setup.

## Local foreground operation

Use the [local workflow guide](local-workflow.md) for the complete no-forge
journey. Optional `machinist setup --local [--harness NAME] [--test-cmd CMD] [--json]`
creates or validates `.machinist/runs/local/config.yaml` before planning.
`machinist start` saves a local Task (accepting `--body`, `--body-file`, and a
one-shot `--model` override for the initial Spec run) and stops at exact-SHA
Approval; `machinist approve T1 --spec-sha <sha>` continues Execute,
verification, and independent Review. `machinist inspect T1` presents the plan,
candidate diff, Verification, Review, and next action without fetching forge
state. Read it before `machinist integrate T1`.

To [save an issue for later](local-workflow.md#create-an-issue-for-later),
run `machinist issue new` in a terminal. Press Enter for a local Task at the
current commit or choose GitHub or GitLab and confirm the destination.
For scripts, supply `--title` and omit `--interactive`. Adding `--provider github`
or `--provider gitlab` then submits directly to Git origin. See
[issue recovery](#issue-recovery) for setup and submission errors.

Use `machinist start --guided` in a terminal
to approve the displayed Spec and inspect the result inline. Pressing Enter
leaves the plan awaiting Approval. For scripts, keep using separate commands
and the full Spec SHA. A pending cancellation blocks Approval until you clear
it with `machinist cancel T1 --clear`. If the branch moved, inspect the
current state with `machinist status T1` before acting.

Use `machinist status` to scan the local Task list, `machinist status -v`
for the detailed receipts, and `machinist status T1 --watch` to follow one
Task. Progress updates omit unchanged plans. Use `--watch --json` for complete snapshots,
one JSON object per change.

Start requires a clean named branch, initial commit, installed Harnesses,
and at least one required Verification Gate. Configure a repository-local
Git author to use your identity.
Setup checks executables and Phase support; it does not probe authentication.
Use optional `doctor --local` for the available authentication checks.
Baseline verification runs in an isolated committed checkout before the Spec
Harness; ignored dependencies must be prepared by the Gate command or provided
externally. Local Review always runs.

Failed Phases require `machinist retry T1 --phase execute` (or
`--phase spec`/`--phase review`). Local retry runs immediately, clears
cancellation, and resumes Execute edits by default; `--fresh` chooses a fresh
Workshop. Local Execute resume skips a completed Harness and reruns Gates on the
same bytes, so it requires the retained bytes to match the failure checkpoint.
When a Gate failed after the Harness finished, or resume is refused, the printed
next action is `machinist retry T1 --phase execute --fresh`. If you change the configured Gates, limits, instruction overlays,
or enabled repair settings, use
`machinist retry T1 --phase execute --fresh`; those inputs invalidate
the matching recovery checkpoint. Inspect retained local edits without changing
them when you intend to resume. `machinist continue T1` does not replace explicit
retry or exact-SHA Approval. `machinist amend T1 --feedback <text>`
requires a completed reviewed candidate, generates a new Spec, and invalidates
Approval. Before the amended Spec is approved, `machinist amend T1 --withdraw`
(when `inspect T1 --json` reports `amendment_withdrawable: true`) restores the
previously reviewed candidate without re-running Execute. To retire an unwanted
or superseded Task without deleting its Git branch or history, run
`machinist abandon T1 [--reason ...] [--clean [--force]] [--json]`; abandoned
Tasks are hidden from default text `status` output, shown with
`machinist status --include-abandoned`, and always included in
`machinist status --json` (distinct from per-phase `<phase> abandoned`).
Recover a failed Phase with retry first. For an initial saved Spec
before a candidate exists, use
`machinist revise T1 --feedback "Keep the public API unchanged."` instead.
Revision keeps the Task and requires fresh Approval of its new Spec. After
integration has begun, start a new Task from the
current base instead of amending that Task.

Publication is independent: `machinist publish T1 --provider gitlab` (or
`github`) can retry an uncertain push or change creation without repeating the
local Phases. Keep one persistent runner checkout per repository for a small
team; local Claims and Task records are not multi-host coordination.
GitLab supports nested namespaces and explicit self-managed hosts through
`--host`; the host must match origin. Authenticate `glab` for that host; GitLab
CI Spec dispatch and remote Approval are not implemented. Local orchestration
can use a cloud model; it does not establish offline inference.

### Issue recovery

| Symptom | What to do |
| --- | --- |
| `issue new` says the title is required even in a terminal | Interactive mode needs 0.26.0 or newer. Run `machinist --version`. For a uv installation, run `uv tool upgrade agentmachinist` and check that `machinist issue new --help` lists `--interactive`. |
| The command skipped prompts | `--title` selects direct submission. Add `-i` to answer the remaining questions and confirm remote creation. If you already submitted, check the destination before retrying. |
| A local issue shows `awaiting spec` and `configured` is `false` | Run `machinist setup --local` with an installed Harness and a required Gate. From a clean checkout, run `machinist continue T1` with the printed ID. Use `machinist abandon T1` to retire it without setup. |
| The plan uses an older commit | Check `base_sha` in `machinist status T1 --json`. The Task keeps the commit from capture. To plan against newer code, create a new Task after committing the changes. |
| The command asks for `--title` instead of prompting | Run in a terminal with both input and output attached. For redirected streams, `--json`, or `--body-file -`, supply `--title` and omit `-i`. |
| The destination or host is rejected | Confirm that Git `origin` has exactly one URL, no separate push URL, and no URL rewrites. Choose the provider that matches the project. On a self-hosted forge, enter the exact hostname at the prompt or pass it with `--host`. |
| The forge rejects the request | Check the account and host with `gh auth status` or `glab auth status` and confirm permission to open issues in that project. |
| Submission times out or returns an unexpected URL | Check the project for an existing issue before retrying to avoid duplicates. If you supplied a description, reuse the printed draft under `.machinist/runs/intake/` with `--body-file`. Title-only submissions have no draft. |

A remote issue has no local Task ID until you import it. Run
`machinist start --from-issue <url>` with its HTTPS URL to begin planning.

### Optional local readiness

**New in 0.15.0:** these diagnostics are optional and need no forge setup or
saved local Task state.

```sh
machinist doctor --local
machinist doctor --local --json
```

No setup step is added. The check resolves the same local settings as `start`,
including first-run discovery without saving it, and inspects Git branch,
commit, identity, cleanliness, Workshop location, Harness Phase support and
available version/help/authentication probes, required Gate entry points, and `screenshot_cmd` availability whenever
`evidence.screenshot_cmd` is configured (read-only PATH lookup).
It creates no Task, Claim, Workshop, runtime/config file, exclusion, or ref and
does not invoke a model, forge, update probe, or Gate by default. JSON uses the
existing doctor report shape plus per-check `fix_hint` (`null` unless failed)
and a top-level `detected` block (`config_source`, `harness`, `test_command`,
`gates`, `screenshot_cmd`); failed checks return a nonzero exit status.
An available command or successful authentication probe does not prove passing
tests, model access, or quota.

The controller ignores global Git configuration. Without repository-local
`user.email`, readiness warns and commits use the AgentMachinist identity.
If you set an email, Git must resolve both author and committer. Configure
`user.name` and `user.email` together. Clone Workshops do
not copy repository settings, so their commits always use that identity. Runtime exclusion is checked without writing
it. Unsafe exclusion paths fail; an exclusion that still needs setup is a warning
because `start` must apply and verify it against the repository's ignore rules.

`machinist doctor --local --run-gates` explicitly executes configured Gates
after readiness failures are resolved. It uses the shared Verification engine
in the controller checkout; commands can write files or download dependencies.
This does not replace `start`'s isolated Workshop baseline check. Plain `doctor` checks GitHub setup
when a root `machinist.yaml` exists and local readiness otherwise.

To test the committed baseline in a fresh dependency environment, use
`machinist doctor --local --fresh-workshop`. It explicitly runs Gates in a
disposable clone of committed `HEAD`, leaves controller Git metadata unchanged,
and creates no Task or model call. Project commands can download dependencies.
This catches a command that works only because the original checkout already
has ignored dependencies; `start` still verifies the Task's own baseline.

### Local settings and Evidence

The first `setup --local` or `start` saves applicable root settings once in
`.machinist/runs/local/config.yaml`. Subsequent local commands use this copy:

```sh
machinist config show --local
machinist config validate --local
machinist config validate --local --json
machinist config set tests.command "uv run pytest" --local
machinist status T1 --json
machinist status T1 --watch --interval 2
```

The explicit `--path .machinist/runs/local/config.yaml` form remains available
(`--local` and `--path` are mutually exclusive).
Setting `verification.gates` to a non-empty list via `config set --local`
clears legacy `tests.command` before validation; setting `tests.command` to a
non-empty command clears an empty or sole `legacy-tests` Gate list without
touching custom named Gates. `config validate --local` checks both the shared
schema and the local constraints checked on load (returning the shared `ok`,
`path`, and `error` JSON payload under `--json`): required verification, Review
enabled, local Spec source, managed workflows off, telemetry endpoint unset,
and an absolute Workshop root outside the repository. `machinist status T1`
reports a baseline Gate failure as `baseline failed` with the Gate's error and
log directory. Repair the Gate here and run
`machinist retry T1 --phase spec`. If the committed baseline itself
needs a fix, commit it and start a new Task from the new base; a retry reuses
the Task's original base commit.
This repository's root configuration now uses ordered workflow, format, lint,
type, and full-suite coverage Gates. Existing saved local settings retain their
previous Gates until explicitly updated; packaging and the OS/Python CI matrix
remain separate verification steps.

Task records and reports are in `.machinist/runs/local/tasks/`; Phase projections
and history are under `.machinist/runs/local/`, and per-Task artifacts
(`run.json`, `review.json`, `review.md`, and `risk.json`) are projected under
`.machinist/runs/local/<task>/`. Local setup uses Git's local
exclude file to keep runtime state untracked. Do not edit Task JSON or delete
retained recovery Evidence. Review the report path printed by status; the
candidate ref is `agent/task-1` for `T1` with the default branch prefix.

If local Review fails because the Harness returned malformed or schema-invalid
JSON, the controller writes the raw output to `.machinist/runs/local/<task>/review.md`
(and the attempt's `harness-report.txt`), records `review_parse_status: "invalid"`
and verdict `NEEDS_HUMAN` in `review.json` and `run.json`, and stops the Review
Phase so a parse failure never masquerades as `PASS`. Inspect the raw output and
rerun `machinist retry T1 --phase review` unless the Task shows
`needs_human`. For that state, follow the rework recovery steps below.

If integration fails, resolve a dirty checkout or select the recorded base
branch, then rerun `machinist integrate T1` (pass `--json` for the updated
`status T1 --json` payload). When `risk_policy.require_elevated_ack: true` is
configured and a candidate triggers an `ELEVATED` risk tier (`protected_paths`,
`max_diff_lines`, or `max_files_changed`) — either before integration or after
`integrate T1 --rebase` — inspect the tripwires in `machinist inspect T1` and
either confirm interactively in a terminal or pass
`machinist integrate T1 --ack-elevated` (non-TTY and `--json` runs never
prompt). For batch drains, `machinist integrate --queue --json` emits
`schema_version: 1`, `integrated`, `skipped_elevated`, and `failed` (exiting
`1` after printing JSON if any Task failed) and continues skipping
elevated-risk Tasks unless `--ack-elevated` is explicitly passed. A changed
base/candidate is a
conflict requiring a new decision, not authorization to force a merge. Repeat
an interrupted integration using its saved intent. For publication failures,
repeat the same `publish` command; resolve pending publication before amending.

### Fresh-session rework (`needs_human`) recovery

When `rework.max_rounds` (`1`–`3`) is enabled and the loop halts in
`needs_human` — because `max_rounds` was exhausted
(`rework_round_cap_reached`), two consecutive rounds produced the same failure
fingerprint (`repeated_failure_signature`), or Review returned `NEEDS_HUMAN` /
invalid JSON — integration and publication remain blocked. Inspect the preserved
round branches (`<branch_prefix>T1-r1`, ...) and `machinist status T1`, resolve
any environmental or Spec ambiguity, and rerun explicitly with
`machinist retry T1 --phase execute --fresh`. If the approved Spec itself
must change, start a new Task. `revise` only applies before Approval.

### Rebase-and-reverify (`needs_rebase` / `integration_gate_failed`) recovery

Local integration acquires a non-blocking OS lock at
`.machinist/runs/local/integration.lock` and reports the holding PID and Task on
contention. When `machinist integrate T1 --rebase` hits a merge conflict, the
controller aborts the rebase in its ephemeral clone, leaves the base checkout
untouched, and marks the Task `needs_rebase` with the exact conflicting paths.
When a clean rebase fails post-rebase Verification (a logical collision), the
controller leaves the base untouched, keeps the logs under
`.machinist/runs/local/T1/integration-rebase-logs/`, and marks the Task
`integration_gate_failed`. In either case, replay the approved Spec onto the
current base `HEAD` and re-run Execute + Review with
`machinist retry T1 --phase execute --onto-head`. Use `machinist stats`
to track recurring gate or rebase failures, `machinist kaizen add T1 [--json]`
(or `--task T1`) to
log process fixes in `.machinist/kaizen.md`, `machinist kaizen list` to view
entries with their stable 1-based `#<index>`, and
`machinist kaizen close (--index N | --task T1 [--station S]) [--json]` to mark
one open entry closed without staging or committing it.

### Bounded repair recovery

Repair defaults off. Enable `verification.repair.max_attempts: 1` deliberately
in the effective configuration; local Tasks use their saved local file. Root
configuration changes do not rewrite that file. The default extra-work budget
is `verification.repair.timeout_minutes: 10` (1–240), covering one additional
Harness invocation and all final Gates inside the active Execute run. Failure
Evidence is a diagnostic aid, never permission to widen scope or weaken Gates.
Individual Harness and Gate timeouts remain in force. This repair policy applies
only to Execute, not Spec baseline verification, readiness checks, or Review.

Only ordinary required command failures with exit code 1–125 qualify. Missing
commands (including exit 126/127), signal exits, timeouts, cancellation, output
limits, stragglers, custody errors, forbidden mutations, and snapshot errors do
not qualify. An abnormal advisory Gate outcome also suppresses an otherwise
eligible repair. Exit status cannot prove whether the root cause is code or
infrastructure. If repair or final
Verification fails, inspect the separate reports/logs and use explicit retry.

A retained interrupted repair or a repair that ended in failure, timeout, or
cancellation requires a fresh attempt:

```sh
machinist retry T1 --phase execute --fresh
# Legacy GitHub equivalent:
machinist retry 42 --phase execute --run --fresh
```

When the Harness itself is the problem (a rate limit, an outage, or a missing
login), retry once with another installed Harness. Execute needs `--fresh`:

```sh
machinist retry T1 --phase execute --fresh --harness codex
```

The choice is not saved, and Evidence records which Harness ran each Phase.

Resume never replays an interrupted or failed paid repair or replenishes its
consumed budget. Completed repair with valid retained state may finish Verification
within the saved deadline without another Harness invocation. Fresh Execute
attempts start a new budget. Recovery after a successful implementation commit
continues to reconcile delivery without repeating paid work or successful Gates.

Resumed verification does not reread or replace already-consumed instruction
Evidence. If another repair invocation becomes necessary, its instructions must
match the saved digest. Missing or changed instruction files require `--fresh`.
Legacy amendment feedback is not retained as reconstructable text, so a resumed
legacy amendment also needs `--fresh` if a new repair would require that feedback.

### Command scope in mixed checkouts

With local settings or a saved local Task, `status` and `status --local`
list local Tasks. `status T1` selects one, and `--watch` follows local changes.
This works before setup and does not query GitHub.
`inspect T1` reads the local plan, diff, checks, and Review (including
integrated Tasks after branch deletion/move and `needs_human` Tasks). Legacy
`runs`, numeric `inspect 42`, and `explain` continue reading `.machinist/runs/`
issue records; portfolio `status --all` reads legacy runs and also includes
read-only local Task summaries (`local_configured`, `local_tasks`,
`local_error`). Aggregate `report` reads both local and
legacy history by default; `--source local` or `--source legacy` selects one.
Without local Tasks or settings, `status --local` reads legacy records when
`machinist.yaml` or legacy run records exist. In an empty repository,
`status --local --json` returns
`{"configured": false, "tasks": []}`. Use `runs` and `inspect 42` for legacy
Evidence in a mixed checkout.

Plain `doctor` is a GitHub setup preflight when `machinist.yaml` exists and
runs local readiness otherwise; `doctor --local` always checks local readiness.
`watch`, `queue`, service scheduling, and admission budgets govern the
legacy workflow. Foreground Tasks also support [notifications](getting-started.md#notifications-and-safety-limits)
for a saved plan, reviewed candidate, or failure. `clean`
lists issue and local Task Workshops together, and `clean T1` (or
`clean --task T1`) removes one local Task's retained Workshops; add opt-in
`--prune-rounds` to delete `<prefix>T<n>-r<m>` rework round branches for
terminal (`integrated` or `abandoned`) unclaimed local Tasks without touching
`<prefix>task-<n>`. Add `--json` for structured output
(`schema_version`, `action`, `configured`, `workspaces`, `removed`,
`prunable_round_branches` on list, and `pruned_branches` on remove). Read-only
`clean --json` returns `configured: false` with empty lists when unconfigured.
Local success cleanup follows
`workspace.cleanup`; keep
failed local Workshops until you have selected a recovery action.

The remaining sections describe the legacy GitHub workflow unless explicitly
stated otherwise.

## GitHub preflight

The managed Spec workflow pins the installed controller version when using
`github.spec_install: pypi`. That exact version must be available on PyPI.
This repository's development workflows use `github.spec_install: checkout`.

Run from the configured repository root:

```sh
machinist doctor --run-gates   # single health check — prints the exact fix for any FAIL

# Read-only confirmations of one subsystem at a time. doctor already covers all
# three; reach for these only when you want to re-check one in isolation.
machinist sync-labels --check
machinist sync-workflows --check
machinist task template --check
machinist rehearse
machinist status
```

Resolve `FAIL` checks before unattended work. `doctor` also reports whether a
newer release is published; `machinist update-check` prints the same result
with the upgrade command for this installation, and
`machinist update-check --json` is the scriptable form. Both probes are
advisory: they never fail a pipeline command, and `MACHINIST_NO_UPDATE_CHECK=1`
disables them on offline hosts.

`update-check` also reports managed-workflow drift, and `machinist watch`
reports it at startup. A workflow fix ships in a projected file rather than in
library code, so upgrading the package alone leaves the previous workflow in
place; the advisory names `machinist sync-workflows` so the gap is not silent.
It never blocks a command and never appears in `update-check --json`. `doctor`
remains the check that fails on drift. Decide explicitly whether a
warning that no verification gates are configured is acceptable. A Task Run
warning points to a failed or process-abandoned record that should be inspected
and explicitly retried.

## GitHub run modes

- Interactive: `machinist watch`
- One scheduler-friendly pass: `machinist watch --once`
- Read-only admission preview: `machinist watch --dry-run`
- Manual phases: `machinist spec <issue>`, `machinist run <issue>`, and
  `machinist review <issue>` when `review.enabled: true` in root
  `machinist.yaml`. With Review disabled, Execute marks the PR ready itself;
  invoking `review` fails.

**Available since 0.16.0:** expanded completion output prints the next
action and a sample command. After
`machinist task new`, the suggestion follows `github.spec_source` and whether
`--dispatch` was used: generate the Spec manually, process eligible Tasks with
the watcher, add the trigger label for GitHub Actions, or wait for hosted Spec
generation. A completed Spec points to Approval; Execute points to independent
Review when enabled; completed delivery points to human PR inspection.
`watch --once` prints these Phase receipts too. Follow the receipt for the
completed operation; it does not run the suggested command automatically.

GitHub `machinist approve --issue <issue>` requests Approval asynchronously.
Before a manual `run`, wait for the managed approval workflow to succeed and
verify the PR has both the configured approval label and a
`github-actions[bot]` approval marker matching its exact current head.
`machinist inspect <issue> --json` exposes the full `head_sha` and trusted
`approval_sha`. They must match. In a GitHub checkout without local Tasks
or settings, `status --watch` can also show a draft PR become `approved`.
A watcher waits for that state. A premature manual `run` can create a
failed Execute that needs explicit retry.

Run one local watcher per repository. The claim is local, not cross-host. If
`github.spec_source` is `github-actions`, the local watcher handles approved
execution but deliberately skips spec generation.

`watch` prints a managed-workflow drift advisory at startup when the projection
no longer matches this installation. It is a warning, not a gate: a package
upgrade must not stop a running daemon. Run `machinist sync-workflows` to clear
it.

On macOS, AgentMachinist can manage that scheduler integration directly;
`install` writes the plist, registers it, and starts it immediately:

```sh
machinist service install
machinist service status
machinist service logs --lines 100
```

The LaunchAgent runs `watch --once` from the repository at
`github.poll_interval_seconds`. `start` starts an installed service,
`restart` replaces its current process, and `stop` preserves its plist and
logs. `status` reports `loaded/scheduled` plus watcher health, the last
completed poll, and active Task Runs; the one-shot watcher is normally idle
between intervals. Install, restart, stop, and uninstall refuse while a Task
holds a Claim. Wait for it to finish, or use `--force` only when intentionally
terminating it. `start`, `restart`, `stop`, `status`, `logs`, and `uninstall`
remain available if `machinist.yaml` is missing or invalid or the installed
controller is no longer on the current `PATH`. Only `install` needs a valid
current config and executable. `uninstall` removes the managed plist but
preserves logs. For
another scheduler, set the working directory to the repository root, use an
absolute controller path, run `watch --once`, and capture stdout/stderr.

`service logs` reads and emits at most 64 KiB from each log as well as applying
the requested line limit. It prints an explicit truncation marker when either
limit hides older content, so a runaway or single-line log cannot flood the
operator terminal.

Identical successful notifications are remembered for 24 hours in
`.machinist/runs/notification-ledger.json`, so a new one-shot process does not
repeat the same failure or stale-approval alert every interval. Failed or
filtered deliveries remain eligible for another attempt; a corrupt or
unavailable ledger warns and fails open rather than suppressing an alert.

## GitHub watcher admission control

The configured `queue.max_tasks_per_pass` limits each poll; the
`watch --max-tasks <n>` option overrides it for one process. `watch --dry-run`
reports eligible and deferred Tasks without claiming or dispatching them.
Optional allowed hours and daily Task Run/runtime budgets are evaluated from
local time and legacy Task Run history. `queue.task_budget.max_runs_per_day`
counts Phase attempts, not unique issues: Spec, Execute, and Review each count.
The older `max_tasks_per_day` key loads as an alias with the same semantics;
conflicting values are rejected. These controls do not cap foreground local
work.

Use durable operator controls for planned pauses:

```sh
machinist queue pause --reason "maintenance"
machinist queue defer 42 --reason "waiting for product decision"
machinist queue show --json
machinist queue allow 42
machinist queue resume
```

Pause applies to all new dispatches; defer applies to one issue. Neither stops
a Task that already holds a claim. Corrupt queue state fails closed and is
reported by `queue show`/the watcher.

## Observe legacy GitHub work

The canonical local Task states — including terminal whole-Task `abandoned`
versus per-phase `spec abandoned`, `execute abandoned`, and `review abandoned`
— are summarized in the [local Task states table](local-workflow.md#local-task-states).

In a GitHub checkout without local Tasks or settings, `machinist status`
shows `awaiting spec`, `awaiting approval`,
`approval pending`, `approval stale`, `approved`, `awaiting review`, and
`in review`. Locally persisted issue-run
outcomes add `spec running`, `spec interrupted`, `spec failed`,
`spec cancelled`, `spec abandoned`, `spec closed`, `execute running`,
`execute interrupted`, `execute failed`, `execute cancelled`,
`execute abandoned`, `review running`, `review interrupted`, `review failed`,
`review cancelled`, and `review abandoned`. A persisted `running` projection without a held Claim is
reported as interrupted. `status`, `runs`, and `inspect` show named stages,
attempt history, elapsed time, and an exact `Next:` command where recovery is
available. A `retryable` persistence state projects back to remote eligibility
so the watcher can dispatch it; it is not shown as a second competing pipeline
state.

Legacy issue Task Run records are under `.machinist/runs/`. They are runtime state and
should remain ignored by Git. `machinist init` idempotently adds
`/.machinist/runs/` to `.gitignore`, and `doctor` reports a failure if the rule
is removed. Failed workspaces are retained by the default `cleanup: on_success`
policy; the error prints their path.

Use `explain` and `runs` for scriptable legacy Evidence. The two `status`
examples below apply to GitHub checkouts without local Tasks or settings.

```sh
machinist explain 42 --json
machinist status --watch --interval 2
machinist status --local --json
machinist runs --issue 42 --json
machinist inspect 42 --offline --json
```

The legacy local read model includes current/history records plus orphaned, partial,
and corrupt artifacts. Without `--offline`, inspection adds GitHub sources but
still preserves readable local evidence when a remote source fails.

`explain` is the side-effect-free policy view: it resolves effective phase
profiles, gates, limits, queue state, attempts, cancellation, workspace paths,
and the exact next action while showing credential names only. Live status
prints the initial pipeline snapshot and later changes; JSON watch mode is
newline-delimited and Ctrl-C exits successfully.

`report --source all|legacy|local` aggregates stored Phase outcomes, retries,
cancellations, durations, gate failures, and safe Harness/model metadata. The
default is `all`; local-only reporting requires no root configuration or forge
access. `success_rate` counts terminal Phase attempts; `first_pass_execute`
counts first Execute attempts that succeeded without repair. `repairs` counts
consumed rounds, final Verification outcomes, and recorded durations, without
counting a resumed round twice. A verified repair does not prove later commit,
push, or human acceptance. `local_delivery` counts current stored snapshots of
Tasks updated in the window, not delivery events or live Git/forge state.
Missing usage is unknown; `usage_coverage` accompanies known `token_totals`.
The default `--since 30d` selects Phase attempts by their last saved update;
positive integer `h`, `d`, and `w` windows are accepted. Rates with no eligible
denominator are `null`. `gate_failures` counts the final authoritative report
for each attempt; failures fixed by repair remain in the repair Evidence.

```sh
machinist report --source all --since 30d --json
machinist report --source local --since 7d --json
machinist report --source legacy --since 30d --json
```

The configured root `telemetry.otlp_endpoint` applies only with
`--source legacy`; add this selector to existing legacy export scripts to keep
that endpoint behavior. Default/all and local reports require explicit
`--otlp-endpoint` to export and omit repository identity. Authorization comes
from `MACHINIST_OTLP_AUTHORIZATION`. An export failure returns non-zero after
the local report and never modifies history or prints the response body.

For a solo portfolio, register canonical repository roots and read them without
changing directories:

```sh
machinist repo add /absolute/path/to/repository
machinist repo list
machinist status --all --json
machinist repo remove /absolute/path/to/repository
```

Portfolio status reads locally persisted legacy issue-run Evidence plus
read-only local Task summaries (`local_configured`, `local_tasks`, and
`local_error`, with `ok` reflecting both `error` and `local_error`), and
isolates per-repository errors so one failing repo never hides the others.

## Recover a failed GitHub issue Task

**New in 0.15.0:** new remote Workshops fetch the intended base
branch explicitly and pin its resulting commit. A deleted or renamed remote
base fails before Workshop creation even if a stale tracking ref survives.
Check origin and the repository's current default branch, then use the normal
explicit retry path. Existing remote Task branches remain the recovery
authority; this does not replace approved heads with a newer default-branch
commit. Foreground local Workshops continue to use local commits without a
remote fetch.

1. Stop or let the current watcher pass finish.
2. Inspect the Task Run error with `machinist inspect <issue>` or `machinist status -v`.
3. Inspect any retained workspace before choosing whether to preserve its edits.
4. Fix authentication, configuration, tests, or the issue/spec as appropriate.
5. A failed Review remains draft; after fixing the adapter or output problem:

   ```sh
   machinist retry 42 --phase review
   machinist review 42
   ```

6. To continue the retained Execute workspace, run from the repository root:

   ```sh
   machinist retry 42 --phase execute --run --resume
   ```

7. To leave the failed workspace behind and provision a clean Execute attempt,
   use `--fresh`:

   ```sh
   machinist retry 42 --phase execute --run --fresh
   ```

   Fresh is the default when neither `--resume` nor `--fresh` is supplied.
8. Restart a long-running watcher (`machinist watch`) only after the explicit
   retry completes or the Task Run is marked retryable.

Do not edit Task Run JSON by hand. `--resume` validates the managed workspace
against the recorded branch and head before reusing it. `--fresh` starts from
the approved head without treating diagnostic edits as implementation input.

A run that fails with `implementation deleted test file(s)` hit the
test-deletion guard. Read the retained workspace's diff first: if the harness
deleted tests to get past the gate, retry fresh; if the approved Spec
legitimately removes or renames tests, set
`limits.allow_test_deletions: true`, retry, and turn the setting back off
afterwards.

A run that fails with `controller-owned Git metadata changed during an
untrusted phase` hit the Git metadata custody guard. The message names the file
and, for a config file, the exact keys that moved. Under
`workspace.strategy: worktree` that file is usually your own repository's,
because a worktree shares `config`, `hooks/`, and `info/` with its parent, so
check first whether you installed a hook or changed Git config while the Task
was running. If you did, retry the Task and keep your own Git edits out of the
harness window, or set `workspace.strategy: clone` so each Workshop owns its
Git metadata. If you did not, treat the named keys as a custody incident:
inspect the retained workspace, revert the metadata, and rotate any credential
the changed keys could have reached before retrying.

## Cancel or amend a GitHub issue Task

To cooperatively terminate an active supervised harness/gate process and block
future watcher dispatches for the issue:

```sh
machinist cancel 42 --reason "requirements changed"
```

The cancellation marker is durable. Inspect the cancelled run and resolve the
reason first. An explicit retry marks the run retryable and clears the marker:

```sh
machinist retry 42 --phase execute --run --fresh
```

Use `machinist cancel 42 --clear` when you only want to remove the marker
without marking or running a Task retry.

For review feedback on a ready PR, approve its current head again and run one
fresh amendment:

```sh
machinist approve --issue 42
machinist inspect 42 --json
```

Wait for the managed approval workflow to succeed. Verify the PR's approval
label is present and repeat inspection until its full `approval_sha` matches
`head_sha`. A ready PR remains `in review` in legacy status even after fresh
Approval, so do not wait for an `approved` status. Then run:

```sh
machinist amend 42 --feedback-file review-notes.txt
# Or read bounded UTF-8 feedback from stdin:
# cat review-notes.txt | machinist amend 42 --feedback-file -
```

Exactly one of `--feedback` or `--feedback-file` is required. Amendment does
not resume a retained failed Workshop or create a new Spec. A new successful
Execute SHA can receive a fresh independent Review and findings; same-head
successful Review is not repeated. When `review.enabled: true`, run
`machinist review 42` after the amendment succeeds, or let the watcher dispatch
it. This differs from local `amend --task`,
which generates a new Spec and requires its Approval before Execute.

## Diagnostic output

**New in 0.15.0:** controller Git, `gh`, `glab`, and doctor
diagnostics redact recognized URL credentials, authorization values, and
secret assignments, remove unsafe terminal controls, and bound rendered text.
A truncation notice means the displayed diagnostic is incomplete. This is not
an arbitrary-secret guarantee or a sanitizer for stored raw logs; inspect
Evidence and logs before sharing them.

## Configuration operations

These commands default to root `machinist.yaml`. Use read-only config
inspection before changing the GitHub watcher:

```sh
machinist config validate
machinist config validate --local
machinist config show
machinist config schema --output machinist.schema.json
```

`machinist config set <dotted-key> <yaml-value>` atomically rewrites the
validated config as canonical YAML and normalizes comments. Phase-specific
harness profiles, instruction overlays, named verification gates, the harness
verification feedback loop, bounded Execute repair, independent Review,
telemetry, the test-deletion guard, notifications, admission budgets, and change limits are documented in the
[getting-started reference](getting-started.md).

## GitHub Approval incidents

- `approval pending`: inspect the managed approval workflow before requesting
  approval again. The label is visible, but trusted evidence for the current
  SHA is not. Retry with `machinist approve --pr <pr>` (or
  `machinist approve --issue <issue>`) only if the workflow failed.
- `approval stale`: reread the changed spec, then approve the current head.
- Unexpected manual label: remove it, review repository workflow permissions,
  and inspect PR events. The label alone cannot authorize execution, and the
  managed workflow refuses to mint evidence unless the labeling actor has
  write or admin access.
- Approval evidence records who approved. Read the approval comment on the PR
  to see the login the workflow bound the SHA for. If that login is not who
  you expected, revoke their access before retrying anything.
- Existing installs must run `machinist sync-workflows` to pick up the actor
  check; `machinist doctor` reports the drift until they do.

## Legacy Workshop cleanup

`clean` lists issue Workshops and local Task Workshops together and works
without a root `machinist.yaml`. Inspect before deleting. You can list and
prune managed workspaces directly:

```sh
machinist clean
machinist clean --json
machinist clean --issue 42
machinist clean T1 --json
machinist clean T1 --prune-rounds --json
machinist clean --all --prune-rounds --json
```

Or manage worktrees manually from the source checkout:

```sh
git worktree list
git worktree remove /absolute/path/to/workspace
git worktree prune
```

Use `--force` only after confirming no useful uncommitted diagnosis remains.
Clone-strategy workspaces are ordinary directories but deserve the same check.

## GitHub workflow changes

After editing dispatcher ownership or labels:

```sh
machinist sync-workflows
machinist task template --write
git diff -- .github/workflows
git diff -- .github/ISSUE_TEMPLATE/agentmachinist-task.yml
uv run pytest
```

Commit and push the reviewed projections. Do not hand-maintain managed workflow
or task-template content; ownership markers make modified files fail closed.

## Release checklist

1. Update `CHANGELOG.md` and `pyproject.toml` to the same version.
2. Run `uv lock` and `bash scripts/verify.sh`; this runs tests, checks managed
   workflows, builds both distributions, installs the wheel and sdist, and
   exercises a generated first-run project.
3. Run `machinist sync-workflows --check` (after a version bump, run `machinist sync-workflows`, review, and commit the projection).
4. Commit and push, then verify CI for that exact commit.
5. Create GitHub Release `v<version>`. The release workflow repeats verification,
   stages SHA-256 checksums, and publishes the verified artifacts through the
   minimal Trusted Publishing job.
6. After publish succeeds, verify that the wheel, sdist, and `SHA256SUMS` are
   attached to the GitHub Release and that their hashes match.
7. Verify the exact PyPI version exists and can run in isolation, for example
   `uv tool run --isolated --no-cache --from "agentmachinist==<version>" machinist --version`.

A local build, pushed commit, published PyPI version, attached release assets,
checksum match, and exact-version installation are separate proof states.
