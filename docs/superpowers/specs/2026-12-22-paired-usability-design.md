# Track 3: Paired CLI & Mac App Usability Design (Approach 1)

> [!IMPORTANT]
> **Historical design record.** Preserved implementation context, not current
> operating instructions. See [Getting Started](../../getting-started.md),
> [Architecture and lifecycle](../../architecture.md), and
> [Local workflow](../../local-workflow.md) for current behavior.

- **Date:** 2026-12-22
- **Repositories:**
  - `AgentMachinist` CLI (`origin/main` @ `5222ab5`, post-PR #97)
  - `AgentMachinist-Mac` (`origin/main` @ `ad5b9fe`, post-PR #5)
- **Status:** Ready for user review (builder check completed; all 6 builder-check findings resolved)

---

## 1. Intent & Why Now

Tracks 1 and 2 established full local-workflow feature parity between `machinist` CLI and `AgentMachinist-Mac`. With parity landed on `main` in both repositories, the remaining drag on daily use is **usability friction and lifecycle dead-ends** shared across both surfaces:

1. **Environment & responsiveness failures on Mac:** `MachinistBootstrap` currently strips the child environment down to 5 variables (`PATH`, `HOME`, `USER`, `LANG`, `SHELL`), causing Harnesses, SSH, TLS proxies, and API keys that work in Terminal to fail inside the Mac app. Meanwhile, `RepositoryModel.doctorIsDue` re-runs slow `doctor --local` checks on every refresh whenever the user has uncommitted edits in their working tree.
2. **Missing local lifecycle escape hatches on both surfaces:** Users cannot configure a repository's Harness, gates, rework, or risk policy before burning model quota on `T1`; unwanted or superseded Tasks cannot be dismissed out of `Needs attention` without hand-editing `.machinist/runs/local/`; and an unapproved `amend` Spec cannot be withdrawn back to the previously reviewed candidate without re-running Execute.
3. **Daily-driver inspection & navigation paper cuts:** `ChecksTab` drops `stdout` whenever `stderr` contains a single warning line; middle-column `ActivityPanel` omits Cancel and Jump when viewing another Task; `WelcomeView`/`InstallGuidanceView` tell users to relaunch instead of re-checking; `ChangeTab` file lists aren't clickable; `PlanTab`/`ChangeTab` re-parse diffs/Markdown on every SwiftUI body pass; and `QuitWarning` misstates model-quota/Task recovery copy for non-Task commands.

The user explicitly asked to **keep CLI and Mac paired** so both surfaces stay in parity as usability improves.

---

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- Ship paired usability improvements in **two vertical slices (Slice A and Slice B)** across `AgentMachinist` (CLI) and `AgentMachinist-Mac` (Mac app), with CLI contracts landing first in each slice and Mac consuming them cleanly while remaining leniently compatible with `machinist >= 0.20.0`.
- Eliminate the "works in Terminal, fails in Mac app" environment mismatch without leaking ephemeral shell state or test overrides.
- Stop dirty working trees from triggering repeated `doctor --local` loops or alarming readiness banners during normal editing.
- Complete the local Task lifecycle across CLI + Mac (`setup --local`, `abandon T1`, `amend T1 --withdraw`, `start --body`/`--model`, positional `T1` consistency, opt-in `clean --prune-rounds`).
- Close every confirmed daily-driver UI/inspection gap in `AgentMachinist-Mac` and align CLI hint formatting to concise positional `T1`.

### Non-Goals (Deferred to Follow-Up Passes)
- **Multi-repo background FSEvents watchers & concurrent per-Task commands in one Mac window** (Approach 2's Slice C — intentionally excluded to avoid coupling this pass to a `RepositoryModel` concurrency overhaul).
- **Optional macOS Menu Bar status item** (separate future enhancement).
- **Legacy GitHub Actions automation** (`init`, `onboard`, `watch`, numeric issue workflows).
- **Automatic deletion of primary Task branches** (`<prefix>task-<n>`) during `abandon` or `clean`.
- **Re-implementing already-landed features:** `PlanTab` already displays `TaskInspection.objective`, and CLI human `status`/`inspect` already print `Visual evidence: ...` summaries.

### Anti-Goals (Failure Modes to Prevent)
- Breaking the thin-client trust boundary: `AgentMachinist-Mac` must NEVER read or write `.machinist/` state directly (all reads/writes go through argv-only `machinist` CLI calls and JSON contracts).
- Losing Git commits or unacknowledged local work: `abandon` never deletes branches, `--clean` refuses dirty Workshops without `--force`, `--prune-rounds` only prunes round refs for terminal (`integrated`/`abandoned`) tasks, and `amend --withdraw` uses compare-and-swap Git ref updates and refuses without a verified pre-amendment snapshot.
- Breaking older CLIs on Mac: every new Mac UI affordance (`Set up repository…`, `Abandon Task…`, `Withdraw Amendment…`, `Prune round branches`) must degrade cleanly with a concise upgrade message when run against `machinist` `0.20.0–0.24.0`.
- Breaking `SheetCopyTests`, SwiftLint `--strict`, SwiftFormat, or existing CLI/Mac test contracts (`NextAction`, `FixtureDecodingTests`, `QuitWarningTests`, `WelcomeViewPins`).

---

## 3. Approaches Considered

1. **Approach 1 — Paired Daily-Driver Foundations *(Selected)***: Two paired CLI + Mac slices delivering pre-start setup, Task abandonment, amendment withdrawal, CLI ergonomic flags, safe login-shell env capture, dirty-tree `doctor` decoupling, and daily-driver inspection/navigation polish, keeping `RepositoryModel`'s single-activity architecture untouched.
   - *Trade-off:* Captures ~90% of daily usability ROI with bounded concurrency risk and clean macOS testability; defers multi-repo watchers and per-Task Mac concurrency to a dedicated pass.
2. **Approach 2 — Full Paired Usability + Multi-Task & Multi-Repo Concurrency**: Approach 1 plus background watching across all sidebar repos and `[TaskID: ActivityModel]` concurrent execution per repo in Mac.
   - *Trade-off:* Higher concurrency/UI refactor surface across `AppModel`, `RepositoryModel`, `ActivityPanel`, and `QuitWarning` before verifying Slice A/B on macOS.
3. **Approach 3 — Lean Ergonomics Only**: No new CLI states or lifecycle commands; only env/doctor fixes, CLI flag polish, and Mac detail-view polish.
   - *Trade-off:* Smallest diff, but leaves pre-start configuration and dismissing dead Tasks unresolved.

---

## 4. Constraints

- **CLI (`AgentMachinist`):**
  - Controller owns all Git, Claim, Verification, and Evidence transitions (`CLAUDE.md` core invariants).
  - Additive `schema_version: 1` JSON payloads; existing keys and meanings remain backward-compatible.
  - All new `LocalTask` fields must be added to `_OPTIONAL_COMPAT_FIELDS` in `src/machinist/local_tasks.py` so existing `T<n>.json` files load without migration.
  - Local verification gate: `bash scripts/verify.sh` (workflow drift, format, lint, mypy, pytest + coverage, build, installed smoke check).
- **Mac App (`AgentMachinist-Mac`):**
  - `SWIFT_VERSION: 6.0`, `SWIFT_STRICT_CONCURRENCY: complete`, `SWIFT_DEFAULT_ACTOR_ISOLATION: MainActor` on `App`/`AppTests`.
  - SwiftLint `--strict` (`file_length <= 400`, `type_body_length <= 300`, `function_body_length <= 40`, `line_length <= 120`, `cyclomatic_complexity <= 10`, `large_tuple <= 2`, `multiple_closures_with_trailing_closure`, `sorted_imports`, `trailing_comma`, `hoistTry`).
  - SwiftFormat (`--ranges spaced`, `andOperator`, `modifierOrder` (`private final nonisolated`), `redundant_optional_initialization`).
  - `SheetCopyTests`: zero em/en dashes (`\u{2014}`/`\u{2013}`), `"sandbox"`, `"Sandbox"`, `"no Git access"`, `"arrives in Phase"`, `"arrive in Phase"`, `"Phase 4"`, `"Phase 5"` in `App/` (and dashes in `MachinistKit/Sources/`).
  - Accessibility: keep `NSPopUpButton` (`TaskActionsMenu`) for `"More"`, never attach `.keyboardShortcut`/`.defaultAction` to destructive confirm buttons.
  - `tasks/lessons.md:7`: production bootstrap must not pass test-only `FAKE_MACHINIST_*` variables.
  - Host constraint: Linux verification runs `python3 Scripts/check_static.py`, `swiftc -parse -swift-version 6`, and `git diff --check`; macOS gate (`make clean-app && make test && make test-app && make lint` + attended `make test-ui`) runs on Mac before merge.

---

## 5. Slice A — Paired Lifecycle, Pre-Start Setup, Environment & Doctor

### 5.1 CLI (`AgentMachinist`)

#### A1. `machinist setup --local` (Pre-Start Repository Configuration)
- **Command:** `machinist setup --local [--harness NAME] [--test-cmd CMD] [--json]`
  - `--local` is required for now (matching `doctor --local` / `config show --local` / `config validate --local`; omitting `--local` exits with usage error pointing to `machinist setup --local` or `machinist init` for GitHub Actions).
- **Behavior:**
  - Wraps `ensure_local_config(root, harness_name=harness, test_command=test_cmd)` in `src/machinist/local_setup.py`.
  - Records `existed_before = regular_file_exists(runtime.path / "config.yaml")` before writing (under `setup.lock` so `created` is race-free).
  - If `config.yaml` did not exist: resolves defaults (from root `machinist.yaml` or discovery, auto-attaching committed `AGENTS.md`), ensures `.git/info/exclude` ignores `/.machinist/runs/`, writes `.machinist/runs/local/config.yaml`, and returns `created: true`.
  - If `config.yaml` already existed:
    - With no flags: idempotently validates installed harnesses and existing config, preserves `config.yaml`, and returns `created: false`, `updated: false`.
    - With `--harness` / `--test-cmd` when **no Tasks exist yet**: replaces saved settings via existing `_flags_replace_saved_settings` semantics and returns `created: false`, `updated: true`.
    - With conflicting `--harness` / `--test-cmd` when Tasks already exist: raises `ConfigError` pointing to `machinist config set --local` (preserving existing contract).
- **JSON output (`--json`, `schema_version: 1`):**
  ```json
  {
    "schema_version": 1,
    "workflow": "local",
    "created": true,
    "updated": false,
    "path": "/abs/repo/.machinist/runs/local/config.yaml",
    "configuration": {
      "workflow": "local",
      "source": "saved",
      "path": "/abs/repo/.machinist/runs/local/config.yaml",
      "changes_apply": "..."
    },
    "...effective_projection fields..."
  }
  ```
- **Human output:** Concise summary showing saved path, configured Harness, required verification gates, and next steps (`machinist config show --local` / `machinist start "..."`).
- **Error hints updated:** `load_local_config` (`local_setup.py:69`) and `local_config_cli.py:80` mention both `machinist setup --local` and `machinist start <task>`.

#### A2. `machinist abandon T1` (Terminal Whole-Task Abandonment)
- **Command:** `machinist abandon [TARGET] [--task T1] [--reason TEXT] [--clean] [--force] [--json]`
  - Accepts positional `T1` or `--task T1` via `resolve_cli_target(..., allow_issue_number=False)` (mutually exclusive if different, required overall).
  - `--reason`: optional UTF-8 text (trimmed; capped at 500 chars; empty/omitted stored as `None`).
  - `--clean`: optional; after verifying safety, removes retained Workshop directories for `T1` (same ownership/dirty-check rules as `clean --task T1`).
  - `--force`: valid only with `--clean`; allows removing dirty retained Workshops (exits 2 with usage error if passed without `--clean`).
- **`LocalTask` schema addition (`src/machinist/local_tasks.py`):**
  - Add `abandoned: dict[str, Any] | None = None` to `LocalTask` and `_OPTIONAL_COMPAT_FIELDS`.
  - Validate dict shape in `_validate_task`: required `abandoned_at` (timezone-aware ISO-8601 UTC string), `previous_state` (str), optional `reason` (`str | None`).
- **Invariants & Refusals:**
  - Acquires `store.claim(task_id)` (operation lock) and checks `not lifecycle.claim_held(task.number)`; refuses if an active command or Phase Claim is held (`"Task T1 has an active Claim; cancel or wait for it first."`).
  - Refuses if `task.abandoned is not None` (`"Task T1 is already abandoned."`).
  - Refuses if classified state is `"integrated"` (`"Task T1 is already integrated and cannot be abandoned."`).
  - Refuses if `task.publication` has `stage == "publishing"`.
  - Refuses if `task.integration` records an in-flight integration intent (present without a failed status like `"needs_rebase"` or `"integration_gate_failed"`) or if `base_branch` has already advanced to `task.candidate_sha` *(builder-check call: prevents abandoning a Task whose integration landed or crashed mid-ref-update)*.
  - If `--clean` is passed without `--force`: pre-checks every retained Workshop for `T1` against **all** `_remove_owned_workspace` safety checks (ownership marker, dirty working tree, and unretained detached-HEAD commits) **before** writing `task.abandoned`, so any refusal leaves the Task unchanged instead of half-abandoned *(builder-check call)*.
  - Clears any pending cancellation marker (`lifecycle.clear_cancellation(task.number)`) and clears `amendment_restore` (if present) when writing `task.abandoned`.
  - **Never deletes Git branches or commits.**
  - Calls `sync_run_ledger` (updating `_derive_outcome` in `local_artifacts.py` to return `"abandoned"` when `task.abandoned` is set).
- **State classification & downstream behavior:**
  - `transitions.py` (`classify_local_task`): check `isinstance(task.abandoned, dict)` **first** (before phase checks and cancellation wrapper) and return `LocalTransitionDecision("abandoned", "Task abandoned. History remains on disk.")`.
  - `local_workflow.py`: guard `approve`, `continue`, `revise`, `amend`, `retry`, `cancel`, `integrate`, `publish` with explicit refusal (`"Task T1 was abandoned."`). (`open_candidates` and `integrate_queue` already select only `"ready to integrate"`.)
  - `local_inspection.py`: treat `is_terminal = decision.state in {"integrated", "abandoned"}` so `inspect T1` skips branch-drift `"evidence unavailable"` downgrade, suppresses mutating `next_actions`, and includes additive `"abandoned": task.abandoned`.
  - `local_workflow.py` (`status()`): include additive `"abandoned": task.abandoned` in single-task and list JSON payloads.
  - `local_cli.py` (`local_status`) & `portfolio.py`:
    - Add `--include-abandoned` flag to `status` (does **not** reuse `--all`, which already routes to portfolio multi-repository status in `cli.py:3388-3451` — *builder-check call*).
    - **Human list mode (`--json` false):** hides `"abandoned"` tasks by default unless `--include-abandoned` is passed (in both single-repo local `status` and portfolio `status --all` summaries), printing a 1-line footer when hidden (e.g., `"2 abandoned Tasks hidden. Run 'machinist status --include-abandoned' to include them."`). Single-task `machinist status T1` always shows `T1` even when abandoned.
    - **JSON mode (`--json` true):** **always** includes all tasks (including `"abandoned"`) regardless of `--include-abandoned`, guaranteeing full compatibility with Mac clients and scripting tools that filter client-side.
  - `stats.py`: `build_stats_report` excludes abandoned tasks without `rounds` naturally (existing `evaluated_tasks` checks non-empty `rounds`); add optional `abandoned_tasks: int` counter (additive) in `StatsReport` so yield metrics remain accurate and transparent.
- **JSON output (`--json`, `schema_version: 1`):**
  ```json
  {
    "schema_version": 1,
    "task_id": "T1",
    "state": "abandoned",
    "previous_state": "needs_human",
    "reason": "Superseded by T4",
    "abandoned_at": "2026-12-22T20:00:00+00:00",
    "cleaned_workshops": ["/path/to/ws"],
    "branch_preserved": "agent/task-1"
  }
  ```

#### A3. `machinist amend T1 --withdraw` (Withdraw Unapproved Amendment Spec)
- **Command:** Add `--withdraw` boolean flag to existing `machinist amend [TARGET] [--task T1] [--feedback ...] [--feedback-file ...] [--withdraw] [--json]`.
  - `--withdraw` is mutually exclusive with `--feedback` / `--feedback-file` (exits 2 if combined).
- **Pre-amendment snapshot on `LocalTask` (`src/machinist/local_tasks.py`):**
  - Add `amendment_restore: dict[str, Any] | None = None` to `LocalTask` and `_OPTIONAL_COMPAT_FIELDS`.
  - `LocalWorkflow.amend(...)` keeps its existing refusal on moved bases (`local_workflow.py:711-717`) and snapshots right before clearing fields at line 722 (`integration` is already `None` at this point, so withdrawal always restores `"ready to integrate"` — *builder-check call*):
    ```python
    amendment_restore = {
        "spec_sha": task.spec_sha,
        "candidate_sha": task.candidate_sha,
        "spec_base_sha": task.spec_base_sha,
        "approval": copy.deepcopy(task.approval),
        "review_report": copy.deepcopy(task.review_report),
        "risk_report": copy.deepcopy(task.risk_report),
        "rework": copy.deepcopy(task.rework),
        "feedback": task.feedback,
    }
    ```
  - Clear `amendment_restore = None` automatically when:
    - The amended Spec is approved (`LocalWorkflow.approve`),
    - `abandon` runs, or
    - `amend --withdraw` succeeds.
  - Validate `amendment_restore` dict/SHA fields in `_validate_task`.
- **When `amendment_withdrawable` is `true` (shared predicate in `local_workflow.py`):**
  - `task.abandoned is None`
  - `isinstance(task.amendment_restore, dict)` with valid `spec_sha` and `candidate_sha == task.candidate_sha`
  - `task.spec_base_sha == task.candidate_sha`
  - `task.approval is None` (not yet approved!)
  - `not claim_held`
  - `task.publication` is not `stage == "publishing"`
  - `EXECUTE` record is `SUCCEEDED` with `evidence["implementation_sha"] == task.candidate_sha` and `evidence["approved_sha"] == restore["spec_sha"]`
  - `REVIEW` record is `SUCCEEDED` with `evidence["reviewed_sha"] == task.candidate_sha`
  - Current `refs/heads/<task.branch>` SHA equals `task.spec_sha` (amendment spec committed) OR (`task.spec_sha is None` and branch SHA equals `task.candidate_sha`, e.g., amendment spec failed/cancelled before commit). If an interrupted run moved the branch before `_deliver_spec` recorded `task.spec_sha`, `amendment_withdrawable` is `false` and `--withdraw` refuses safely (pointing to `retry`) *(builder-check call)*.
  - Pending cancellation does **not** block `amendment_withdrawable` — cancelling an in-flight amendment is a primary reason users withdraw it *(builder-check call)*.
- **Withdrawal execution (`LocalWorkflow.withdraw_amendment(task_id)`):**
  1. Acquire `store.claim(task_id)` and verify the withdrawable predicate (with clear errors if no snapshot exists, if already approved, if branch drifted, or if a Claim is held). Clear any pending cancellation marker itself (matching `retry` and `abandon`).
  2. If `task.spec_sha is not None` and `task.spec_sha != candidate_sha`: perform a compare-and-swap ref reset of `refs/heads/<task.branch>` back to `candidate_sha` expecting old OID `task.spec_sha` (`git update-ref refs/heads/<branch> <candidate_sha> <spec_sha>`). If CAS fails, abort with `"candidate branch changed since amendment Spec"`.
  3. If `Phase.SPEC`'s current projection is NOT `SUCCEEDED` **or** its `evidence["spec_sha"] != restore["spec_sha"]` (whether the amendment Spec attempt failed, timed out, was cancelled, or committed an unapproved Spec `S2`): restore `Phase.SPEC`'s current projection via a dedicated journaled `TaskLifecycle.restore_succeeded_attempt(number, Phase.SPEC, spec_sha=restore["spec_sha"], reason="amendment withdrawn")` that locates the prior `SUCCEEDED` SPEC attempt matching `evidence["spec_sha"] == restore["spec_sha"]` in `lifecycle.history(number, Phase.SPEC)`, appends a restoration event to the journal without creating a synthetic attempt number (avoiding `history`/`stats` pollution), and restores the projection with that prior attempt's original `attempt` number and `updated_at` (so `REVIEW` remains `lifecycle.latest()` and `inspect` verifies `_saved_spec` cleanly) *(builder-check call)*.
  4. Restore `spec_sha`, `spec_base_sha`, `approval`, `review_report`, `risk_report`, `rework`, `feedback` from `amendment_restore`, set `integration = None`, and set `amendment_restore = None`.
  5. Re-sync `run.json` via `sync_run_ledger` and return the restored `status()` state (`"ready to integrate"`).
- **JSON exposure (`status --json`, `inspect --json`, and `amend --withdraw --json`):**
  - Add `"amendment_withdrawable": bool` (additive) to `status --json` and `inspect --json` so the Mac app never guesses withdrawal eligibility from raw files.
  - `amend T1 --withdraw --json` emits `{"schema_version": 1, "task_id": "T1", "withdrawn": true, "restored_state": "...", "spec_sha": "...", "candidate_sha": "..."}`.

#### A4. CLI Ergonomics (`start --body`/`--model`, `kaizen add` positional `T1`, `clean --prune-rounds`)
- **`start` (`src/machinist/local_cli.py`, `local_setup.py`):**
  - Add `--body TEXT` (inline UTF-8 task body; mutually exclusive with `--body-file` and `--from-issue`, bounded by `config.limits.max_issue_body_chars`).
  - Add `--model TEXT` (optional per-start model override for the initial Spec run, applied in-memory via `retry_local_config`-style override without silently mutating saved `config.yaml` — OR persisted on first setup if `first_setup`? Decision: keep `--model` as a **non-persistent per-start Spec override** matching `retry --model` so running one Task with a heavier/lighter model does not unexpectedly rewrite repo defaults; document clearly in `--help`!).
- **`kaizen add` (`src/machinist/local_cli.py`):**
  - Accept optional positional `TASK_ID` in addition to `--task TASK_ID` via `resolve_cli_target(target, task_id, allow_issue_number=False)` (both `machinist kaizen add T1 ...` and `machinist kaizen add --task T1 ...` work; omitting both exits 2). Keep `kaizen close` accepting optional `--task` as-is (its primary selector is `--index` / `--task`).
- **`clean --prune-rounds` (`src/machinist/cli.py`, `local_workspace.py`, `rework.py`):**
  - Add `--prune-rounds` flag to `clean` (works with positional `T1`, `--task T1`, or `--all`, with or without `--json`).
  - Usage validation *(builder-check call)*: passing `--prune-rounds` alone (bare list mode without a Task target or `--all`) or alongside `--issue <n>` exits 2 with a usage error (`"--prune-rounds requires a local Task target or --all."`).
  - Strictly scoped safety rule:
    - Only inspects local Git refs matching `rework_branch_name(branch_prefix, task.id, <int>)` (never `task.branch` `<prefix>task-<n>`, never arbitrary refs).
    - Only prunes round refs belonging to tasks that are **terminal** (`state in {"integrated", "abandoned"}`) AND have **no active Claim** (`not lifecycle.claim_held(task.number)`).
    - Works even when the terminal Task has **zero retained Workshop directories** (common under default `workspace.cleanup: on_success`).
    - If `--prune-rounds` targets a specific non-terminal task (`machinist clean T1 --prune-rounds` while `T1` is `needs_human` or `ready to integrate`), refuses with a clear explanation (`"Round branches for T1 are kept while T1 is active; integrate or abandon T1 first."`) rather than deleting preserved rework history.
    - When `--all --prune-rounds` runs, prunes round branches only for terminal unclaimed tasks (skipping active tasks safely) alongside removing unclaimed Workshops.
  - Additive `clean --json` keys *(builder-check call — enables Mac parity under default `cleanup: on_success`)*:
    - In list mode (`clean --json`): add `"prunable_round_branches": [{"task_id": "T1", "state": "integrated", "branches": ["agent/T1-r1"]}]` listing terminal unclaimed local Tasks that still have rework round refs on disk (even if they have no retained Workshop directories).
    - In remove mode (`clean T1 --prune-rounds --json` / `clean --all --prune-rounds --json`): add `"pruned_branches": ["agent/T1-r1", ...]` (`[]` when `--prune-rounds` is omitted or none pruned).

---

### 5.2 Mac App (`AgentMachinist-Mac`)

#### A5. Safe Login-Shell Environment Capture (`MachinistKit`)
- **Keep `LoginShellPath` intact** (all existing `LoginShellPathTests` stay green) and introduce `LoginShellEnvironment` in `MachinistKit/Sources/MachinistKit/CLI/LoginShellEnvironment.swift`:
  - Runs `[shell, "-l", "-i", "-c", command]` once during `MachinistBootstrap.environment(...)` with the existing 5s timeout.
  - **Capture command:** Shell-agnostic POSIX/fish-compatible `/usr/bin/awk` probe (avoids relying on shell-specific `$VAR` expansion or BSD `env -0` NUL handling across `Subprocess` line readers):
    ```swift
    public static let command =
        #"/usr/bin/awk 'BEGIN { printf "\001"; for (k in ENVIRON) { v = ENVIRON[k]; gsub(/[\001\002\036\037]/, "", v); printf "%s\037%s\036", k, v } printf "\002\n" }'"#
    ```
    - Uses single quotes + `/usr/bin/awk` (present on every macOS system, identical syntax in `zsh`, `bash`, `sh`, and `fish`!).
    - Delimits payload with `\u{1}...\u{2}` (skipping shell banners/MOTD just like `LoginShellPath`), record separator `\u{1E}` (RS), key-value separator `\u{1F}` (US), and preserves embedded newlines cleanly because `capture` joins stdout lines with `"\n"`.
  - **Fallback:** If the shell fails, times out, prints no sentinels, or returns empty (including `FakeShell` scripts in existing tests that only print `\u{1}<PATH>\u{2}` without `\u{1F}`/`\u{1E}`!), automatically fall back to `LoginShellPath.parse(_:)` if present or `LoginShellPath.fallback` + base defaults (`HOME`, `USER`, `LANG`, `SHELL`). That preserves 100% compatibility with existing `MachinistBootstrapTests`!
  - **Denylist (filtered out before returning):**
    - Exact keys: `PWD`, `OLDPWD`, `SHLVL`, `_`, `TERM`, `TERM_PROGRAM`, `TERM_PROGRAM_VERSION`, `TERM_SESSION_ID`, `PS1`, `PS2`, `PROMPT`, `RPROMPT`, `IFS`, `HISTFILE`, `HISTSIZE`, `SAVEHIST`, `PYTHONHOME`, `PYTHONPATH`, `CLICOLOR_FORCE`, `FORCE_COLOR`.
    - Prefixes: `DYLD_`, `LD_`, `ITERM_`, `KITTY_`, `GHOSTTY_`, `ALACRITTY_`, `VSCODE_`, `COMP_`, `FAKE_MACHINIST_` (preserving `tasks/lessons.md:7` — production bootstrap never forwards `FAKE_MACHINIST_*`).
    - Keys with invalid env-name characters (must match `^[A-Za-z_][A-Za-z0-9_]*$`).
  - **Guaranteed defaults & merge rules:**
    - `PATH`: shell's `PATH` entries (split on `:`, non-empty) with any missing `fallback` entries appended.
    - `HOME`: shell's `HOME` if non-empty, else `NSHomeDirectory()`.
    - `USER`: shell's `USER` if non-empty, else `NSUserName()`.
    - `LANG`: shell's `LANG` if non-empty, else `"en_US.UTF-8"`.
    - `SHELL`: `shell` parameter if non-nil.
    - Everything else not on the denylist (`TMPDIR`, `SSH_AUTH_SOCK`, proxies, CA bundles, `VIRTUAL_ENV`, `UV_*`, `ANTHROPIC_*`, `OPENAI_*`, `GEMINI_*`, `GH_TOKEN`, `GITLAB_TOKEN`, `MACHINIST_NO_UPDATE_CHECK`, etc.) passes through cleanly.
    - `MachinistRunner.processEnvironment(for:)` continues to enforce `MACHINIST_NO_UPDATE_CHECK = "1"` on all commands except `.updateCheck`.
    - `GeneralSettingsTab` shows only `PATH` and executable info as before — **never** logs or renders captured secret env values in UI, crash reports, or diagnostics.

#### A6. Decouple Dirty Working Trees from `doctor --local` Storms (`App` + `MachinistKit`)
- **In `MachinistKit` (`DoctorReport.swift`):**
  - Add computed property `public var hasNonWorkingTreeFailure: Bool`:
    - Returns `false` when `ok` is `true`.
    - Returns `true` when `!ok` and either `checks.isEmpty` or any check with `level == .fail` has `name.lowercased() != "working tree"`.
  - Add `public var isWorkingTreeOnlyFailure: Bool { !ok && !hasNonWorkingTreeFailure }`.
- **In `App` (`RepositoryModel+Doctor.swift`, `RepositoryModel.swift`, `TaskListView.swift`):**
  - Track `@ObservationIgnored var lastDoctorIsClean: Bool?` on `RepositoryModel` (recorded whenever `apply(doctor:listSucceeded:)` receives a `.success` report, using the current `isClean`).
  - Exact `doctorIsDue` rule *(builder-check call — eliminates dirty-tree storms while preserving `DoctorScheduleTests.swift:56-78`)*:
    - `doctor == nil` -> `true` (always run once on initial open).
    - `doctor.hasNonWorkingTreeFailure` -> `true` (genuine misconfiguration/missing Harness still re-checks on refresh).
    - `doctor.isWorkingTreeOnlyFailure` -> `isClean == true && lastDoctorIsClean == false` (stops hammering `doctor --local` on every edit in BOTH `.tasks` and `.readiness` states; automatically re-checks once when the working tree becomes clean again, or whenever the user triggers explicit `includingDoctor: true` Refresh / Fresh Workshop / Run Gates).
    - `doctor.ok == true` -> `tasks.isEmpty` (preserves `DoctorScheduleTests:56-65` while showing `ReadinessView` before any Task exists, and skips doctor once Tasks exist).
  - Also update the fallback call in `RepositoryModel.swift:244-246` so it does NOT bypass `doctorIsDue` when `doctor?.isWorkingTreeOnlyFailure == true` (only run fallback `readDoctor` when `report == nil, case .success = list, tasks.isEmpty, doctor?.isWorkingTreeOnlyFailure != true`) *(builder-check call)*.
  - In `TaskListView.swift:27`: show the `"Readiness needs attention"` banner only when `repository.doctorError != nil || repository.doctor?.hasNonWorkingTreeFailure == true` (when only `"working tree"` is dirty alongside active Tasks, do not show an alarming readiness banner — `NewTaskSheet` and `IntegrateSheet` already surface working-tree status when starting or integrating).

#### A7. Paired Mac Lifecycle UI (`setup --local`, `abandon`, `amend --withdraw`, `clean --prune-rounds`)
- **`MachinistKit` additions (all lenient with older CLIs):**
  - `TaskState`: add `.taskAbandoned` (`rawState == "abandoned"`, `needsAttention == false`, **`isStopped == false`** *(builder-check call: prevents leftover `error`/`logDir` from rendering a stale orange failure banner or stopped stepper icon beside the abandoned notice)*, `isRunning == false`, distinct from existing `.abandoned(Phase)`). Update `TaskState.displayName` (`"Abandoned"`), `NotificationPolicy` (`nil`), `TaskDetailTab.recommended` (`.history`), `TaskFilter.attention` (exclude `.taskAbandoned`), `StateBadge`.
  - Models:
    - `TaskAbandonment: Decodable, Hashable, Sendable` (`reason: String?`, `abandonedAt: String`, `previousState: String`) decoded leniently on `TaskStatus` and `TaskInspection` (`abandoned: TaskAbandonment?`).
    - `amendmentWithdrawable: Bool?` decoded leniently on `TaskStatus` and `TaskInspection`.
    - `SetupResult: Decodable, Hashable, Sendable` (`schemaVersion: Int?`, `created: Bool`, `updated: Bool`, `path: String`).
    - `AbandonResult: Decodable, Hashable, Sendable` (`taskID: TaskID`, `state: String`, `previousState: String`, `reason: String?`, `abandonedAt: String`, `cleanedWorkshops: [String]`, `branchPreserved: String?`).
    - `WithdrawAmendmentResult: Decodable, Hashable, Sendable` (`taskID: TaskID`, `withdrawn: Bool`, `restoredState: String`, `specSHA: String?`, `candidateSHA: String?`).
    - Extend `CleanReport` with optional `prunedBranches: [String]?` (coding key `"pruned_branches"`) and `prunableRoundBranches: [PrunableRoundBranchGroup]?` (coding key `"prunable_round_branches"`, struct with `taskID: TaskID`, `state: String`, `branches: [String]`).
  - Commands & Client (`MachinistCommand+Factory.swift`, `MachinistClient+Factory.swift`):
    - `.setupLocal(harness: String?, testCommand: String?, json: Bool)` -> `["setup", "--local", ...]`
    - `.abandon(TaskID, reason: String?, clean: Bool, force: Bool, json: Bool)` -> `["abandon", id.rawValue, ...]`
    - `.withdrawAmendment(TaskID, json: Bool)` -> `["amend", id.rawValue, "--withdraw", ...]`
    - `.cleanRemove(TaskID, force: Bool, pruneRounds: Bool, json: Bool)` (default `pruneRounds: Bool = false` to preserve existing call sites!)
    - `.start(..., body: String?, model: String?)` (optional defaults `nil`, preserving existing signatures).
  - `DecisionPolicy` & `DecisionActions`:
    - Add `TaskAction.withdrawAmendment` (eligible whenever `task.amendmentWithdrawable == true && !task.state.isRunning` — NOT restricted to `.awaitingApproval`, so failed/timed-out/cancelled amendment Specs are withdrawable too *(builder-check call)*; placed in `secondary` buttons).
    - Add `TaskAction.abandon` (eligible for any non-running, non-`.integrated`, non-`.taskAbandoned` Task, **including `.evidenceUnavailable`** by returning `[.abandon]` instead of `[]` on `DecisionPolicy.swift:66-70` *(builder-check call: prevents broken/drifted Tasks from being trapped forever)*; routed into `more` menu alongside `.publish` in `DecisionActions.swift:27` so it's always reachable without cluttering the primary decision bar).
- **Mac UI flows:**
  - **Pre-start Setup (`SetupRepositorySheet`):**
    - Triggered by `"Set up repository…"` in `ReadinessCommandRow` (when `presentation == .readiness(reason: .notConfigured)`) AND inside `RepositorySettingsTab`'s unconfigured notice banner!
    - Shows detected Harness picker + detected verification command field (prefilled from `repository.doctor`), runs `client.setupLocal(...)`, handles `< 0.25.0` `.usage` error with `"Setting up a repository before the first Task requires a newer machinist CLI."`, refreshes `RepositoryModel` + `RepositorySettingsModel`, and immediately unlocks `RepositorySettingsTab`.
  - **Abandon Task (`AbandonSheet`):**
    - Opened from `TaskActionsMenu` (`"More"` -> `"Abandon Task…"`).
    - Explains clearly that the Task will leave `Needs attention` and its Git branch/history stay on disk.
    - Optional Reason text field, unchecked `"Remove retained Workshops"` (`--clean`) toggle, and nested unchecked `"Discard uncommitted Workshop edits (--force)"` toggle (shown only when `--clean` is enabled, reset on open/dismiss). Zero `.keyboardShortcut`/`.defaultAction` on `"Abandon Task"`.
    - Handles `.usage` gracefully (`"Abandoning Tasks requires a newer machinist CLI."`).
    - `TaskDetailHeaderNotices` displays a concise info card for `.taskAbandoned` showing `previousState`, `reason` (if any), and `abandonedAt`.
  - **Withdraw Amendment (`WithdrawAmendmentSheet`):**
    - Opened via `"Withdraw Amendment…"` secondary button when `amendmentWithdrawable == true`.
    - Uses `ConfirmationSheet` explaining that the unapproved amendment Spec will be discarded and the Task will return to its previously reviewed candidate without re-running Execute.
    - Guards mid-run dismissal and handles `.usage` gracefully.
  - **Prune Round Branches (`WorkshopsToolsTab` & `RepositoryToolsModel`):**
    - In `CleanWorkshopConfirmationSheet`, when cleaning a terminal (`integrated` or `abandoned`) Task (or `"Clean All Unclaimed…"` when at least one unclaimed Task is terminal), offer an unchecked `"Also prune rework round branches (--prune-rounds)"` toggle (reset on open/dismiss). In `cleanAllUnclaimed`, pass `pruneRounds: isTerminal(taskID)` per Task so active non-terminal Tasks are never passed `--prune-rounds` and never fail *(builder-check call)*.
    - Additionally, when `cleanReport?.prunableRoundBranches` is non-empty, render a dedicated `"Retained Rework Round Branches"` section in `WorkshopsToolsTab` with per-Task `"Prune…"` and `"Prune All…"` confirmation (calling `cleanRemove(taskID, force: false, pruneRounds: true)`) so terminal Tasks whose Workshops were already removed under default `cleanup: on_success` can still prune stale round branches from the Mac UI *(builder-check call)*! Report pruned branch counts in `CleanBatchSummary`.

---

## 6. Slice B — Paired Inspection, Navigation & Daily-Driver Polish

### 6.1 CLI (`AgentMachinist`)
- **Normalize CLI `next_action` and error hints to concise positional `T1`:**
  - Update the 14 `--task T1` hint sites across `transitions.py`, `local_workflow.py`, `local_cli.py`, and `cli.py` (e.g., `machinist approve T1 --spec-sha ...`, `machinist retry T1 --phase ...`, `machinist cancel T1`, `machinist cancel T1 --clear`, `machinist amend T1 --feedback '...'`, `machinist clean T1`).
  - Update `local_inspection.py:250-256, 272-282` prefix matching and `next_actions` generation to match positional `T1` (while remaining tolerant of `--task` if encountered).
  - Verified backward-compatible with `AgentMachinist-Mac`'s `NextAction.swift:48-73`, which already parses both `--task T1` and positional `T1`.
  - Update affected CLI contract tests cleanly.
- **Canonical state vocabulary note:** Document the full local state table (including `"abandoned"` vs per-phase `"<phase> abandoned"`) in `docs/` (keeping `test_docs.py` green).

### 6.2 Mac App (`AgentMachinist-Mac`)
Every item below was verified as a real, open gap in `AgentMachinist-Mac` (`ad5b9fe`):

1. **`ChecksTab` — show both `stdout` and `stderr`:**
   - Keep `TaskInspection.Gate.outputExcerpt` intact so `FixtureDecodingTests.swift:143-155` stays backward-compatible.
   - Add `Gate.nonEmptyStdout` / `Gate.nonEmptyStderr` helpers and render **both** in `ChecksTab.GateRow`: if both are non-empty, render two labeled blocks (`"Standard error"` and `"Standard output"`); if only one is non-empty, render one block as today.
2. **Middle-column `ActivityPanel` — Cancel & `"Jump to T<n>"`:**
   - Add optional `var onJump: (() -> Void)?` to `ActivityPanel` (rendering `"Show \(taskID.rawValue)"` button when `onJump != nil`).
   - In `RepositoryContentView.swift:15`, pass `onCancel` (when `activity.taskID != nil` and `activity.command.spendsModelQuota`, opening `CancelSheet` for `activity.taskID`) AND `onJump: { repository.selectedTaskID = taskID }` (when `activity.taskID != nil && activity.taskID != repository.selectedTaskID`).
3. **`WelcomeView` & `InstallGuidanceView` — `"Check again"` button:**
   - Pass an optional `onRecheck: (() -> Void)?` + `isRechecking: Bool` (defaulting cleanly so existing previews and `WelcomeViewPins` in `WelcomeStatusTests.swift:75-84` keep passing — preserve `WelcomeView( bootstrap: app.bootstrap,` prefix!) wired to `Task { await app.rebootstrap() }`.
   - Update `"then relaunch this app."` in `InstallGuidanceView` to `"then click Check again."` (with `"Check again"` button right beside the copyable command).
4. **`ChangeTab` & `DiffView` — clickable file jump:**
   - Add `DiffAnchor.anchor(file: String, in lines: [DiffLine]) -> Int?` in `MachinistKit` matching the `.fileHeader` line for `b/<file>` (with quoted/escaped path tolerance).
   - Turn each file entry in `ChangeTab.TaskChangesSection` into a subtle interactive button that scrolls `DiffView` to its `.fileHeader` anchor via the existing `ScrollViewReader`.
5. **Parse caching in `PlanTab` & `ChangeTab`:**
   - Cache `DiffClassifier.lines(of:)` in `ChangeTab` and `PlanChangesSection`, and `MarkdownBlocks.parse(...)` in `PlanTab` (`objective` parsed once, `spec` parsed once per text change) using lightweight `@State` / `.task(id:)` or `onChange` cache structs so scrolling or sibling state ticks never re-parse large diffs/Markdown in `body`.
6. **`SHAView` `"Copied"` feedback:**
   - Add `@State private var copied = false` + brief 1.5s reset task (mirroring `CopyableCommand.swift:16-28`) switching `"Copy"` to `"Copied"` with checkmark feedback.
7. **`HistoryTab` whole-second ISO timestamps:**
   - Parse timestamps using `Date(string, strategy: .iso8601)` (matching `TaskInspection.oldestFirst`, handling both fractional-second and whole-second ISO-8601 strings without falling back to raw text).
8. **`TaskDetailView` header spacing:**
   - Wrap `header` contents (`TaskDetailView.swift:58-88`) in `VStack(alignment: .leading, spacing: 6)` so title, state row, progress, notices, and error have proper vertical rhythm.
9. **`QuitWarning` accurate copy for non-Task runs:**
   - Add a 3-way enum `QuitWarning.CommandKind` (`case modelQuotaRun`, `case queueIntegration`, `case otherCommand`) and `QuitWarning.message(for summary: String, kind: CommandKind)` (keeping `QuitWarning.message(for summary: String)` forwarding `kind: .modelQuotaRun` so `QuitWarningTests.swift:5-14` stays green!) *(builder-check call)*.
   - Copy per kind:
     - `.modelQuotaRun` (`run.command.spendsModelQuota == true`): existing copy (interrupts Task run, recovery step on relaunch, spent model quota is not refunded).
     - `.queueIntegration` (`run.command` is `.integrateQueue`): explains quitting interrupts queue integration after or during the current Task check without losing model quota.
     - `.otherCommand` (all non-quota commands: `rehearse`, `doctor`, `clean`, `kaizen`, `setupLocal`, `integrate`, `publish`, `abandon`, `withdrawAmendment`, `cancel`, `clearCancellation`): accurate copy noting quitting stops the active command without losing model quota or Git history.
   - Update `AppModel.quitWarning()` / `AppDelegate` to pass both `summary` and `CommandKind`.
10. **`NewTaskSheet` configured-repo Harness guard & `ReadinessCommandRow` disabled guard:**
    - In `NewTaskSheet`: check `hasInstalledHarness` for **both** unconfigured and configured repos (when `!hasInstalledHarness`, show the missing-Harness notice and disable `"Start Task"`). Also add optional inline Body field and optional Model override field in `NewTaskSheet`? Keep `NewTaskSheet` focused: the existing Detail field already maps cleanly to `--body` / `--body-file` (and keeping `--body-file -` via stdin works for arbitrary-length bodies on all CLIs `>= 0.20.0`, so Mac `NewTaskSheet` doesn't need to break compatibility!).
    - In `ReadinessCommandRow`: disable commands when `model.client == nil` or `model.presentation == .readiness(reason: .legacyRepository)` (not only when `model.activity?.isRunning == true`).
11. **`"Copy CLI command"` & `"Open in Terminal"` affordances:**
    - **Copy CLI command:** In `TaskActionsMenu` (`"More"` menu), add `"Copy CLI Command"` copying the Task's CLI command (preferring `task.nextAction` when it starts with `"machinist "` or `"git "`, otherwise `"machinist inspect \(task.id.rawValue)"`) with brief confirmation or clipboard copy.
    - **Open in Terminal:** In `MainWindow` toolbar / `Repository` menu (alongside `"Tools"`), add `"Open in Terminal"` that opens the selected repository's root folder in `Terminal.app` via `NSWorkspace.shared.open([url], withApplicationAt: terminalURL, configuration: ...)` (pure `NSWorkspace` open — zero AppleScript or shell injection, disabled when no repository is selected or folder doesn't exist).

---

## 7. What's Left to the Builder

Builders implementing the plans for Slice A and Slice B have latitude on:
- Exact SwiftUI file decomposition / extension file splits (as long as every file stays `<= 400` lines, type bodies `<= 300` code lines, functions `<= 40` code lines, CC `<= 10`).
- Exact helper function names, internal struct layouts, and test helper factoring (as long as all public CLI flags, JSON keys, and existing test contracts match §§4–6).
- Exact synthetic fixture filenames and `Scripts/fake-machinist/machinist` dispatch entries supporting `setup --local`, `abandon`, `amend --withdraw`, and `clean --prune-rounds`.
- Exact placement of `"Open in Terminal"` (toolbar menu or `Repository` command menu) and exact visual styling of the `"Standard error"` / `"Standard output"` sections in `ChecksTab`.

---

## 8. Sequencing & Verification Plan

Execution stays strictly paired across two milestones:
1. **Slice A — CLI PR (`AgentMachinist`):** Implement A1–A4 (`setup --local`, `abandon`, `amend --withdraw`, `start --body/--model`, `kaizen add` positional `T1`, `clean --prune-rounds`). Verify locally with `bash scripts/verify.sh`.
2. **Slice A — Mac PR (`AgentMachinist-Mac`):** Implement A5–A7 (`LoginShellEnvironment` + `MachinistBootstrap`, `DoctorReport` dirty-tree decoupling, `SetupRepositorySheet`, `AbandonSheet`, `WithdrawAmendmentSheet`, `clean --prune-rounds` option, fixtures + tests). Verify statically on Linux (`check_static.py`, `swiftc -parse -swift-version 6`), then macOS gate (`make clean-app && make test && make test-app && make lint` + `make test-ui`).
3. **Slice B — CLI PR (`AgentMachinist`):** Implement positional `T1` hint normalization, `local_inspection.py` alignment, and state docs. Verify with `bash scripts/verify.sh`.
4. **Slice B — Mac PR (`AgentMachinist-Mac`):** Implement §6.2 polish items 1–11 + tests. Verify statically on Linux, then macOS gate.
