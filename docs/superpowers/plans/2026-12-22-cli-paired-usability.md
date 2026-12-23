# Track 3 CLI Paired Usability Implementation Plan (Slices A & B)

> [!IMPORTANT]
> **Historical design record.** Preserved implementation context, not current
> operating instructions. See [Getting Started](../../getting-started.md),
> [Architecture and lifecycle](../../architecture.md), and
> [Local workflow](../../local-workflow.md) for current behavior.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement all CLI-side deliverables of Track 3 (Approach 1 — Slices A & B): pre-start `setup --local`, terminal whole-Task `abandon T1` + `status --include-abandoned`, `amend T1 --withdraw` + `amendment_withdrawable`, `start --body`/`--model`, positional `kaizen add T1`, opt-in `clean --prune-rounds` + `"prunable_round_branches"`, and Slice B positional `T1` hint normalization + state documentation.

**Architecture:** Extend existing local controller modules (`local_setup.py`, `local_tasks.py`, `lifecycle.py`, `transitions.py`, `local_workspace.py`, `local_workflow.py`, `local_inspection.py`, `local_artifacts.py`, `stats.py`, `portfolio.py`, `local_cli.py`, `cli.py`) using additive `_OPTIONAL_COMPAT_FIELDS` on `LocalTask` and additive `schema_version: 1` JSON keys so existing `T<n>.json` records and older Mac app versions remain backward-compatible. Keep the controller as the sole owner of Git refs, Claims, lifecycle journals, and runtime files.

**Tech Stack:** Python 3.11+, Click, Pydantic, Git CLI (via `Workspace` / `LocalWorkspace`), pytest, mypy, ruff (`bash scripts/verify.sh`).

**Spec:** `docs/superpowers/specs/2026-12-22-paired-usability-design.md`

## Global Constraints

- Controller owns all Git commits, ref updates, Claims, Verification, and Evidence transitions (`CLAUDE.md` core invariants).
- Every new field on `LocalTask` must be optional with default `None` and added to `_OPTIONAL_COMPAT_FIELDS` in `src/machinist/local_tasks.py`.
- All new JSON outputs are additive `schema_version: 1` contracts; `status --json` must always return all Tasks (including `"abandoned"`) regardless of `--include-abandoned`.
- `machinist status --all` remains reserved for multi-repo portfolio status (`cli.py:3388-3451`); never repurpose `--all` for abandoned Tasks.
- `abandon` never deletes Git branches or commits; `clean --prune-rounds` deletes only `<prefix>T<n>-r<m>` refs for terminal (`integrated`/`abandoned`) unclaimed Tasks and never touches `<prefix>task-<n>`.
- `tests/test_docs.py` enforces documentation drift: every `machinist <word>` in docs must be a registered subcommand, every `--flag` must exist on Click commands, and every `yaml` block must validate against `MachinistConfig`.
- Canonical local verification gate: `bash scripts/verify.sh` (workflow drift, format, lint, mypy, pytest + coverage, package builds, installed smoke check).

## Review Focus

1. **Dirty or unretained-commit Workshop during `abandon T1 --clean` (without `--force`):** If any retained Workshop fails any `_remove_owned_workspace` safety check (missing marker, uncommitted changes, or detached-HEAD unretained commits), `abandon` must fail **before** writing `task.abandoned`, leaving the Task completely unmodified.
2. **In-flight integration crash before `abandon T1`:** If `task.integration` exists without a terminal failure status (`needs_rebase` / `integration_gate_failed`) or `base_branch` has already advanced to `task.candidate_sha`, `abandon` must refuse rather than hiding a landed or mid-flight integration.
3. **Interrupted `amend` branch drift window:** If an amendment Spec run moved `refs/heads/<task.branch>` away from `candidate_sha` before `_deliver_spec` recorded `task.spec_sha` (`task.spec_sha is None` and `branch_sha != candidate_sha`), `is_amendment_withdrawable` must return `False` and `amend --withdraw` must refuse safely (pointing to `retry`) instead of force-resetting an unknown ref.
4. **Journal restoration ordering on `amend --withdraw`:** When withdrawing a failed/cancelled amendment Spec (`Phase.SPEC != SUCCEEDED`), `TaskLifecycle.restore_succeeded_attempt` must restore the original succeeded SPEC attempt's `attempt` number and original `updated_at` without creating a synthetic attempt number, so `lifecycle.latest()` still resolves to `REVIEW` and `history`/`stats` are not polluted.
5. **Targeting an active Task or bare list mode with `clean --prune-rounds`:** `machinist clean --prune-rounds` (no target, no `--all`) and `machinist clean --issue 1 --prune-rounds` must exit 2; `machinist clean T1 --prune-rounds` on a non-terminal Task (`needs_human`, `ready to integrate`) must refuse without deleting any round refs; `machinist clean T1 --prune-rounds` on an `integrated` or `abandoned` Task with **zero** retained Workshops must still prune its round refs and report them in `pruned_branches`.

---

## File Map

- `src/machinist/local_setup.py` — `SetupLocalResult`, `setup_local_config`, `apply_model_override`, updated missing-config hint
- `src/machinist/local_config_cli.py` — updated missing-config hint (`setup --local`)
- `src/machinist/local_tasks.py` — `abandoned` and `amendment_restore` optional compat fields + `_validate_task` rules
- `src/machinist/workspace.py` & `src/machinist/local_workspace.py` — `check_removable_workspace`, `reset_branch_cas`, rework round-branch listing & safe deletion helpers
- `src/machinist/lifecycle.py` — `TaskLifecycle.restore_succeeded_attempt`
- `src/machinist/transitions.py` — early `"abandoned"` classification + positional `T1` `next_action` hints
- `src/machinist/local_artifacts.py` & `src/machinist/stats.py` — `"abandoned"` outcome derivation + additive `abandoned_tasks` stat
- `src/machinist/local_workflow.py` — `abandon`, `amend` snapshot, `is_amendment_withdrawable`, `withdraw_amendment`, abandoned guards, `"abandoned"` & `"amendment_withdrawable"` status fields, positional `T1` hints
- `src/machinist/local_inspection.py` — terminal handling for `"abandoned"`, `"abandoned"` & `"amendment_withdrawable"` payload fields, positional `T1` `recovery_action` & `next_actions`
- `src/machinist/portfolio.py` — hide `"abandoned"` tasks in human portfolio summary unless `include_abandoned=True` (keep JSON complete)
- `src/machinist/local_cli.py` & `src/machinist/cli.py` — `setup --local`, `abandon`, `status --include-abandoned`, `amend --withdraw`, `start --body`/`--model`, positional `kaizen add`, `clean --prune-rounds` + `"prunable_round_branches"`, positional `T1` hints
- `docs/local-workflow.md` & `docs/operator-runbook.md` — document new commands, flags, and canonical local state vocabulary
- `tests/` — targeted unit, workflow, CLI, portfolio, stats, and docs tests

---

### Task 1: Pre-Start Local Setup (`machinist setup --local`)

**Files:**
- Modify: `src/machinist/local_setup.py:55-145`
- Modify: `src/machinist/local_config_cli.py:72-86`
- Modify: `src/machinist/local_cli.py` (add `local_setup_command`)
- Modify: `src/machinist/cli.py` (register `setup` command)
- Test: `tests/test_local_setup.py`, `tests/test_local_cli.py`

**Interfaces:**
- Produces:
  - `SetupLocalResult(config: MachinistConfig, path: Path, created: bool, updated: bool)` in `src/machinist/local_setup.py`
  - `setup_local_config(repo_root: Path, *, harness_name: str | None = None, test_command: str | None = None) -> SetupLocalResult` in `src/machinist/local_setup.py`
  - CLI command `machinist setup --local [--harness NAME] [--test-cmd CMD] [--json]` returning `schema_version: 1` JSON with `workflow`, `created`, `updated`, `path`, `configuration`, and `effective_projection()` keys.

- [ ] **Step 1: Write failing tests in `tests/test_local_setup.py` and `tests/test_local_cli.py`**

Add tests pinning:
- `test_setup_local_config_creates_then_preserves_idempotently`: first call writes `.machinist/runs/local/config.yaml` and `.git/info/exclude` with `created=True, updated=False`; second call with no flags returns `created=False, updated=False` without changing settings; third call with `--test-cmd` while no Tasks exist updates settings and returns `created=False, updated=True`; after creating a Task, conflicting `--test-cmd` raises `ConfigError` pointing to `machinist config set --local`.
- `test_cli_setup_requires_local_flag`: invoking `machinist setup` without `--local` exits 2 mentioning `machinist setup --local` and `machinist init`.
- `test_cli_setup_local_json_and_human`: `machinist setup --local --harness codex --test-cmd "pytest -q" --json` exits 0 with `schema_version == 1`, `workflow == "local"`, `created is True`, `updated is False`, `path.endswith(".machinist/runs/local/config.yaml")`, `configuration["source"] == "saved"`, and `verification["gates"]` populated; follow-up `config show --local --json` succeeds before any `start`; `load_local_config` missing-file error mentions `machinist setup --local`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run pytest tests/test_local_setup.py tests/test_local_cli.py -k "setup_local" -v`
Expected: FAIL (`ImportError` / missing `setup` command).

- [ ] **Step 3: Implement `SetupLocalResult`, `setup_local_config`, and `machinist setup --local`**

- In `src/machinist/local_setup.py`:
  - Add frozen dataclass `SetupLocalResult(config: MachinistConfig, path: Path, created: bool, updated: bool)`.
  - Implement `setup_local_config(repo_root, *, harness_name=None, test_command=None) -> SetupLocalResult` holding `.machinist/runs/local/setup.lock` while checking `existed_before = regular_file_exists(path)`, resolving config via `resolve_local_config`, and distinguishing `created` (`not existed_before`) vs `updated` (`existed_before and _flags_replace_saved_settings(...)`). Keep `ensure_local_config(...)` delegating to `setup_local_config(...).config` so no existing caller breaks.
  - Update `load_local_config` (`local_setup.py:69`) and `local_config_cli.py:80` error text to mention both `machinist setup --local` and `machinist start <task>`.
- In `src/machinist/local_cli.py` and `src/machinist/cli.py`:
  - Register `setup` command with `--local` (flag), `--harness` (`HarnessChoice()`), `--test-cmd`, and `--json`.
  - Exit 2 with usage error when `--local` is omitted.
  - Emit JSON `{ "schema_version": 1, "workflow": "local", "created": result.created, "updated": result.updated, "path": str(result.path), "configuration": { "workflow": "local", "source": "saved", "path": str(result.path), "changes_apply": LOCAL_CONFIG_CHANGE_NOTICE }, **result.config.effective_projection() }` when `--json` is set; otherwise print concise human summary (path, harness, gates, next commands).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_setup.py tests/test_local_cli.py tests/test_effective_local_config.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_setup.py src/machinist/local_config_cli.py src/machinist/local_cli.py src/machinist/cli.py tests/test_local_setup.py tests/test_local_cli.py
git commit -m "feat(cli): add machinist setup --local for pre-start local configuration"
```

---

### Task 2: Terminal Whole-Task Abandonment (`machinist abandon T1` & `status --include-abandoned`)

**Files:**
- Modify: `src/machinist/local_tasks.py:53-102, 461-545`
- Modify: `src/machinist/workspace.py:619-685`
- Modify: `src/machinist/local_workspace.py:1007-1030`
- Modify: `src/machinist/transitions.py:64-175`
- Modify: `src/machinist/local_artifacts.py:279-320`
- Modify: `src/machinist/stats.py:130-275`
- Modify: `src/machinist/local_workflow.py` (add `abandon`, abandoned guards on mutating verbs, `"abandoned"` in `status()`)
- Modify: `src/machinist/local_inspection.py:90-185, 250-325`
- Modify: `src/machinist/portfolio.py:280-360`
- Modify: `src/machinist/local_cli.py` & `src/machinist/cli.py` (register `abandon`, add `--include-abandoned` to `status`)
- Test: `tests/test_local_tasks.py`, `tests/test_local_workflow.py`, `tests/test_local_inspection.py`, `tests/test_local_cli.py`, `tests/test_portfolio.py`, `tests/test_stats_and_kaizen.py`

**Interfaces:**
- Produces:
  - `LocalTask.abandoned: dict[str, Any] | None = None` (in `_OPTIONAL_COMPAT_FIELDS`)
  - `Workspace.check_removable_workspace(self, target: Path, *, force: bool = False) -> None` & `LocalWorkspace.check_removable_workspace(self, path: Path, *, force: bool = False) -> None`
  - `LocalWorkflow.abandon(self, task_id: str | int, *, reason: str | None = None, clean: bool = False, force: bool = False) -> dict[str, Any]`
  - CLI command `machinist abandon [TARGET] [--task T1] [--reason TEXT] [--clean] [--force] [--json]`
  - CLI flag `machinist status --include-abandoned` (human list + portfolio hide `"abandoned"` by default; `--json` always includes all Tasks; single-task `status T1` always shows `T1`).

- [ ] **Step 1: Write failing tests covering core flow + Review Focus #1 and #2**

Add tests pinning:
- `test_local_task_loads_without_abandoned_and_validates_abandoned_field` (`tests/test_local_tasks.py`): legacy `T1.json` without `abandoned` loads as `None`; invalid `abandoned_at` or non-string `previous_state` fails `_validate_task`.
- `test_abandon_marks_terminal_clears_cancellation_and_blocks_mutations` (`tests/test_local_workflow.py`): abandoning a `needs_human` or `awaiting approval` Task sets `state == "abandoned"`, clears pending cancellation, preserves `task.branch`, blocks subsequent `approve`/`continue`/`revise`/`amend`/`retry`/`cancel`/`integrate`/`publish` and double-`abandon`, excludes from `integrate --queue`, and keeps `inspect T1` free of `"evidence unavailable"` with `"abandoned"` populated.
- **Review Focus #1** `test_abandon_clean_precheck_leaves_task_unchanged_on_dirty_or_unretained_workshop` (`tests/test_local_workflow.py`): with a dirty or unretained-detached-HEAD Workshop, `abandon(T1, clean=True, force=False)` raises an error and leaves `task.abandoned is None` and the Workshop untouched; with `force=True`, removes the Workshop and marks abandoned.
- **Review Focus #2** `test_abandon_refuses_active_claim_integrated_publishing_and_inflight_integration` (`tests/test_local_workflow.py`): refuses when Phase Claim is held, when `"integrated"`, when `publication.stage == "publishing"`, when `task.integration` has an in-flight intent (no `needs_rebase`/`integration_gate_failed` status), or when `base_branch` has already advanced to `task.candidate_sha`.
- `test_cli_abandon_and_status_include_abandoned` (`tests/test_local_cli.py` + `tests/test_portfolio.py` + `tests/test_stats_and_kaizen.py`):
  - `machinist abandon T1 --force` (without `--clean`) exits 2.
  - `machinist abandon T1 --reason "Superseded by T2" --clean --json` returns `schema_version == 1`, `task_id == "T1"`, `state == "abandoned"`, `previous_state`, `reason`, `abandoned_at`, `cleaned_workshops`, `branch_preserved`.
  - Human `machinist status` hides `T1` and prints footer mentioning `--include-abandoned`; `machinist status --include-abandoned` shows `T1`; `machinist status T1` shows `T1`; `machinist status --json` ALWAYS includes `T1` with `state == "abandoned"` and `abandoned` dict; `machinist status --all` (portfolio human) hides abandoned Tasks unless `--include-abandoned` is passed while `status --all --json` includes all Tasks.
  - `stats --json` reports `abandoned_tasks == 1` and keeps `evaluated_tasks` accurate.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run pytest tests/test_local_tasks.py tests/test_local_workflow.py tests/test_local_inspection.py tests/test_local_cli.py tests/test_portfolio.py tests/test_stats_and_kaizen.py -k "abandon" -v`
Expected: FAIL.

- [ ] **Step 3: Implement whole-Task `abandon` and `status --include-abandoned`**

- `src/machinist/local_tasks.py`: add `abandoned: dict[str, Any] | None = None` to `LocalTask` and `_OPTIONAL_COMPAT_FIELDS`; validate required ISO UTC `abandoned_at`, non-empty `previous_state: str`, and optional `reason: str | None` in `_validate_task`.
- `src/machinist/workspace.py` & `src/machinist/local_workspace.py`: factor the pre-removal safety assertions out of `_remove_owned_workspace` into `check_removable_workspace(target, *, force=False)` and call it from both `_remove_owned_workspace` and `LocalWorkspace.check_removable_workspace`.
- `src/machinist/transitions.py`: at the top of `classify_local_task`, check `if isinstance(task.abandoned, dict): return LocalTransitionDecision("abandoned", "Task abandoned. History remains on disk.")`.
- `src/machinist/local_artifacts.py` & `src/machinist/stats.py`: return `"abandoned"` in `_derive_outcome` when `task.abandoned` is a dict; include `abandoned_tasks` count in `build_stats_report`.
- `src/machinist/local_workflow.py`:
  - Add `_refuse_abandoned(task)` guard on `approve`, `_continue`, `revise`, `amend`, `retry`, `cancel`, `integrate`, `publish`.
  - Implement `abandon(task_id, *, reason=None, clean=False, force=False)` validating trimmed `reason` (`<= 500` chars), acquiring `store.claim(task_id)`, checking `not self.lifecycle.claim_held(task.number)`, refusing already-abandoned, integrated, publishing, in-flight integration intent (any `task.integration` dict whose `status` is not in `{"needs_rebase", "integration_gate_failed"}`), or `base_branch` already at `task.candidate_sha`. When `clean`, list `self.workspace.list_task_workspaces(task.number)` and run `self.workspace.check_removable_workspace(ws, force=force)` for every Workshop **before** updating `task.abandoned`. Clear pending cancellation (`self.lifecycle.clear_cancellation(task.number)`), persist `abandoned={"abandoned_at": ..., "previous_state": decision.state, "reason": normalized_reason}` (and clear `amendment_restore=None` once added in Task 3), remove checked Workshops if `clean`, sync run ledger, and return receipt dict.
  - Include `"abandoned": task.abandoned` in `status()`.
- `src/machinist/local_inspection.py`: treat `is_terminal = decision.state in {"integrated", "abandoned"}`, sanitize and include `"abandoned"` in inspection JSON.
- `src/machinist/local_cli.py`, `src/machinist/cli.py`, `src/machinist/portfolio.py`: register `abandon` command; add `--include-abandoned` option to `status` (routed cleanly to both `local_status` and `portfolio` human renderer while keeping JSON outputs unfiltered).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_tasks.py tests/test_local_workflow.py tests/test_local_inspection.py tests/test_local_cli.py tests/test_portfolio.py tests/test_stats_and_kaizen.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_tasks.py src/machinist/workspace.py src/machinist/local_workspace.py src/machinist/transitions.py src/machinist/local_artifacts.py src/machinist/stats.py src/machinist/local_workflow.py src/machinist/local_inspection.py src/machinist/portfolio.py src/machinist/local_cli.py src/machinist/cli.py tests/
git commit -m "feat(cli): add machinist abandon T1 and status --include-abandoned"
```

---

### Task 3: Withdraw Unapproved Amendment (`machinist amend T1 --withdraw` & `amendment_withdrawable`)

**Files:**
- Modify: `src/machinist/local_tasks.py:53-102, 461-545`
- Modify: `src/machinist/lifecycle.py:495-610`
- Modify: `src/machinist/local_workspace.py:348-415`
- Modify: `src/machinist/local_workflow.py:240-310, 705-745, 1275-1355`
- Modify: `src/machinist/local_inspection.py:290-335`
- Modify: `src/machinist/local_cli.py` & `src/machinist/cli.py:2620-2690`
- Test: `tests/test_lifecycle.py`, `tests/test_local_workflow.py`, `tests/test_local_inspection.py`, `tests/test_local_cli.py`

**Interfaces:**
- Consumes: `LocalTask.abandoned` and `LocalWorkflow.abandon` from Task 2.
- Produces:
  - `LocalTask.amendment_restore: dict[str, Any] | None = None` (in `_OPTIONAL_COMPAT_FIELDS`)
  - `TaskLifecycle.restore_succeeded_attempt(self, issue: int, phase: Phase, *, spec_sha: str, reason: str) -> RunRecord`
  - `LocalWorkspace.reset_branch_cas(self, branch: str, *, new_sha: str, expected_sha: str) -> None`
  - `LocalWorkflow.is_amendment_withdrawable(self, task: LocalTask, *, records: dict[Phase, RunRecord | None], claim_held: bool, branch_sha: str | None) -> bool`
  - `LocalWorkflow.withdraw_amendment(self, task_id: str | int) -> dict[str, Any]`
  - Additive `"amendment_withdrawable": bool` on `status --json` and `inspect --json`
  - CLI `machinist amend [TARGET] [--task T1] --withdraw [--json]`

- [ ] **Step 1: Write failing tests covering core flow + Review Focus #3 and #4**

Add tests pinning:
- `test_amend_saves_restore_snapshot_and_withdraw_restores_ready_to_integrate` (`tests/test_local_workflow.py`): after `amend` completes an unapproved Spec (`awaiting approval`), `status(T1)["amendment_withdrawable"] is True` and `inspect` includes `"amendment_withdrawable": True`; `withdraw_amendment("T1")` CAS-rolls `refs/heads/<task.branch>` back to `candidate_sha`, restores exact `spec_sha`, `approval`, `review_report`, `risk_report`, `rework`, `feedback`, clears `amendment_restore`, returns `restored_state == "ready to integrate"`, and `ready_candidate` / `integrate` succeed without re-running Execute.
- `test_approve_and_abandon_clear_amendment_restore` (`tests/test_local_workflow.py`): once the amended Spec is approved (or Task abandoned), `amendment_withdrawable` is `False` and `withdraw_amendment` refuses.
- **Review Focus #4** `test_withdraw_failed_or_cancelled_amendment_restores_spec_projection_without_polluting_history` (`tests/test_lifecycle.py` + `tests/test_local_workflow.py`): when an amendment Spec fails or is cancelled (`task.spec_sha is None`, `branch_sha == candidate_sha`, pending cancellation marker set, `Phase.SPEC` record is `FAILED`/`CANCELLED`), `amendment_withdrawable` is `True`; `withdraw_amendment` clears pending cancellation, calls `restore_succeeded_attempt` restoring the prior succeeded SPEC attempt's original `attempt` number and `updated_at` (no synthetic attempt added, `lifecycle.latest()` stays `REVIEW`), and returns to `"ready to integrate"`.
- **Review Focus #3** `test_withdraw_refuses_mid_delivery_branch_drift_and_missing_snapshot` (`tests/test_local_workflow.py`): when `task.spec_sha is None` and `branch_sha != candidate_sha` (branch moved mid-delivery), `is_amendment_withdrawable` is `False` and `withdraw_amendment` refuses mentioning `retry`; legacy Tasks without `amendment_restore` also refuse cleanly.
- `test_cli_amend_withdraw_flag_validation_and_json` (`tests/test_local_cli.py`): `amend T1 --withdraw --feedback "x"` exits 2; `amend T1 --withdraw --json` emits `schema_version == 1`, `task_id == "T1"`, `withdrawn is True`, `restored_state == "ready to integrate"`, `spec_sha`, `candidate_sha`.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run pytest tests/test_lifecycle.py tests/test_local_workflow.py tests/test_local_inspection.py tests/test_local_cli.py -k "withdraw" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `amendment_restore`, `restore_succeeded_attempt`, `reset_branch_cas`, `withdraw_amendment`, and `--withdraw`**

- `src/machinist/local_tasks.py`: add `amendment_restore: dict[str, Any] | None = None` to `LocalTask` and `_OPTIONAL_COMPAT_FIELDS`; validate dict shape (valid `spec_sha`, `candidate_sha`, optional `spec_base_sha`, dict types for `approval`/`review_report`/`risk_report`/`rework`) in `_validate_task`.
- `src/machinist/lifecycle.py`: implement `restore_succeeded_attempt(issue, phase, *, spec_sha, reason)` locking the issue lifecycle file, finding the latest `RunRecord` in `history(issue, phase)` with `status is RunStatus.SUCCEEDED` and `evidence.get("spec_sha") == spec_sha` (raising `LifecycleError` if none), appending a journal entry `{"event": "restored", "phase": phase.value, "attempt": prior.attempt, "reason": reason, ...}`, and atomically writing `prior` back to the current phase projection preserving `prior.attempt` and `prior.updated_at`.
- `src/machinist/local_workspace.py`: implement `reset_branch_cas(branch, *, new_sha, expected_sha)` executing `git update-ref refs/heads/<branch> <new_sha> <expected_sha>` via `self._run(...)`, raising `LocalWorkspaceError` if exit code != 0.
- `src/machinist/local_workflow.py`:
  - In `amend(...)` right after line 717 (`integration` cleared) and before clearing fields at line 722, capture `amendment_restore` (`spec_sha`, `candidate_sha`, `spec_base_sha`, deep copies of `approval`, `review_report`, `risk_report`, `rework`, and `feedback`).
  - Clear `amendment_restore=None` in `approve(...)` and `abandon(...)`.
  - Implement `is_amendment_withdrawable(...)` and `withdraw_amendment(task_id)` per Spec §5.1 A3 (clearing pending cancellation itself, CAS-rolling branch when `task.spec_sha` was committed, calling `restore_succeeded_attempt` if `Phase.SPEC` is not `SUCCEEDED`, restoring all fields + `integration=None` + `amendment_restore=None`, syncing run ledger).
  - Add `"amendment_withdrawable": withdrawable` to `status()` and `local_inspection.py` `build_local_inspection`.
- `src/machinist/cli.py` & `src/machinist/local_cli.py`: add `--withdraw` and `--json` options to `amend` (mutually exclusive with `--feedback` / `--feedback-file`; `--withdraw` is local-only and rejects numeric GitHub issue targets).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_lifecycle.py tests/test_local_workflow.py tests/test_local_inspection.py tests/test_local_cli.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_tasks.py src/machinist/lifecycle.py src/machinist/local_workspace.py src/machinist/local_workflow.py src/machinist/local_inspection.py src/machinist/local_cli.py src/machinist/cli.py tests/
git commit -m "feat(cli): add machinist amend --withdraw and amendment_withdrawable status"
```

---

### Task 4: CLI Ergonomics (`start --body`/`--model`, `kaizen add` positional `T1`, `clean --prune-rounds`)

**Files:**
- Modify: `src/machinist/local_setup.py:175-215` (add `apply_model_override`)
- Modify: `src/machinist/local_cli.py:675-810, 1040-1085` (`start --body`/`--model`, `kaizen add` positional `T1`)
- Modify: `src/machinist/rework.py:35-55` (add `parse_rework_branch_name` or round-ref matcher)
- Modify: `src/machinist/local_workspace.py:1005-1045` (add `list_task_rework_branches`, `delete_rework_branch`)
- Modify: `src/machinist/cli.py:2970-3210` (`clean --prune-rounds` + `"prunable_round_branches"` + `"pruned_branches"`)
- Test: `tests/test_local_cli.py`, `tests/test_stats_and_kaizen.py`, `tests/test_cli.py`, `tests/test_local_workspace.py`

**Interfaces:**
- Consumes: `LocalTask.abandoned` and terminal state `"abandoned"` from Task 2.
- Produces:
  - `machinist start [OBJECTIVE] [--body TEXT] [--body-file PATH] [--model TEXT] ...`
  - `machinist kaizen add [TARGET] [--task T1] --station ... --symptom ... --fix ... [--json]`
  - `machinist clean [TARGET] [--task T1] [--all] [--force] [--prune-rounds] [--json]`
  - `clean --json` list mode additive key `"prunable_round_branches": [{"task_id": "T1", "state": "integrated", "branches": ["agent/T1-r1"]}]`
  - `clean --json` remove mode additive key `"pruned_branches": ["agent/T1-r1", ...]`

- [ ] **Step 1: Write failing tests covering core flow + Review Focus #5**

Add tests pinning:
- `test_start_body_and_model_override_non_persistent` (`tests/test_local_cli.py`): `machinist start "Add cache" --body "Use LRU" --model gpt-5-mini` records `"Use LRU"` as `task.body`, passes `model="gpt-5-mini"` to the initial Spec run without overwriting `config.yaml`'s saved `harness.model`, and exits 2 when `--body` is combined with `--body-file` or `--from-issue` or exceeds `max_issue_body_chars`.
- `test_kaizen_add_accepts_positional_task_id` (`tests/test_stats_and_kaizen.py`): `machinist kaizen add T1 --station verify --symptom "..." --fix "..." --json` succeeds identically to `--task T1`; passing conflicting positional + `--task` or neither exits 2.
- **Review Focus #5** `test_clean_prune_rounds_safety_and_json_contract` (`tests/test_cli.py` + `tests/test_local_workspace.py`):
  - Bare `machinist clean --prune-rounds` (no target, no `--all`) exits 2; `machinist clean --issue 1 --prune-rounds` exits 2.
  - `machinist clean --json` (list mode) includes `"prunable_round_branches"` for terminal (`integrated` and `abandoned`) unclaimed Tasks even when they have **zero** retained Workshop directories, and omits active Tasks (`needs_human`, `ready to integrate`) and claimed Tasks.
  - `machinist clean T1 --prune-rounds` on an active non-terminal Task refuses without deleting round branches; on an `integrated` or `abandoned` Task with zero retained Workshops, deletes `<prefix>T1-r1`/`-r2` while preserving `<prefix>task-1` (`task.branch`), returning `"pruned_branches": ["agent/T1-r1", ...]`.
  - `machinist clean --all --prune-rounds --json` prunes round refs for terminal unclaimed Tasks while skipping active Tasks safely.

- [ ] **Step 2: Run targeted tests to verify they fail**

Run: `uv run pytest tests/test_local_cli.py tests/test_stats_and_kaizen.py tests/test_cli.py tests/test_local_workspace.py -k "body_and_model or positional_task_id or prune_rounds" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `start --body`/`--model`, positional `kaizen add`, and `clean --prune-rounds`**

- `src/machinist/local_setup.py`: add `apply_model_override(config: MachinistConfig, *, model: str) -> MachinistConfig` returning a non-persisted copy with `harness.model` (and any non-None `harness.spec` profile's `model`) overridden for the run.
- `src/machinist/local_cli.py`:
  - Add `--body` and `--model` options to `start`; validate mutual exclusivity (`--body` vs `--body-file` vs `--from-issue`) and body length limit; apply `--model` in-memory after `ensure_local_config` so `config.yaml` is not mutated.
  - Add optional positional `target` argument to `kaizen add`, resolving via `resolve_cli_target(target, task_id, allow_issue_number=False)`.
- `src/machinist/rework.py` & `src/machinist/local_workspace.py`:
  - Add `list_task_rework_branches(self, task_id: str) -> list[str]` listing local `refs/heads/<prefix><task_id>-r<digits>` refs strictly matching `^<escaped_prefix><task_id>-r[1-9][0-9]*$` (never matching `<prefix>task-<n>`).
  - Add `delete_rework_branch(self, branch: str, *, task_id: str) -> None` verifying the strict pattern before executing `git update-ref -d refs/heads/<branch>`.
- `src/machinist/cli.py`:
  - Add `--prune-rounds` flag to `clean`; enforce exit-2 usage check for bare list mode or `--issue`.
  - In list mode (`clean --json` and human output), compute `prunable_round_branches` across terminal unclaimed local Tasks (`state in {"integrated", "abandoned"}` and `not local_lifecycle.claim_held(task.number)`).
  - In targeted local remove mode (`clean T1 --prune-rounds`), refuse if `T1` is not terminal or has an active Claim; otherwise prune its round branches (even if `workspaces` is empty) and emit `"pruned_branches"`.
  - In `--all --prune-rounds`, prune round branches for all terminal unclaimed local Tasks (skipping active or claimed Tasks) and emit `"pruned_branches"`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_cli.py tests/test_stats_and_kaizen.py tests/test_cli.py tests/test_local_workspace.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_setup.py src/machinist/local_cli.py src/machinist/rework.py src/machinist/local_workspace.py src/machinist/cli.py tests/
git commit -m "feat(cli): add start --body/--model, positional kaizen add, and clean --prune-rounds"
```

---

### Task 5: Slice B — Positional `T1` Hint Normalization, `local_inspection.py` Alignment, Docs & Full Gate

**Files:**
- Modify: `src/machinist/transitions.py:36, 48, 88, 109, 151, 156, 197`
- Modify: `src/machinist/local_workflow.py:269, 1038, 1058, 1227`
- Modify: `src/machinist/local_cli.py:300, 575`
- Modify: `src/machinist/cli.py:3205`
- Modify: `src/machinist/local_inspection.py:250-285`
- Modify: `docs/local-workflow.md`, `docs/operator-runbook.md`
- Test: update existing hint assertions across `tests/`, plus `tests/test_docs.py`, then run `bash scripts/verify.sh`

**Interfaces:**
- Consumes: All commands, flags, and states from Tasks 1–4.
- Produces: Consistent positional `T1` command hints (`machinist approve T1 --spec-sha ...`, `machinist retry T1 --phase ...`, `machinist cancel T1`, `machinist cancel T1 --clear`, `machinist amend T1 --feedback ...`, `machinist clean T1`) compatible with `AgentMachinist-Mac`'s `NextAction.swift`, plus up-to-date docs passing `test_docs.py`.

- [ ] **Step 1: Write/update failing tests pinning positional `T1` hints & `local_inspection.py` recovery matching**

Add/update tests verifying:
- `transitions.py` emits positional `T1` hints (`machinist approve T1 --spec-sha ...`, `machinist retry T1 --phase ...`, `machinist cancel T1`, `machinist cancel T1 --clear`, `machinist retry T1 --phase execute --fresh`, `machinist retry T1 --phase execute --onto-head`).
- `local_inspection.py` recognizes both positional (`machinist retry T1 ...`, `machinist cancel T1`) and `--task` forms for `recovery_action` (still rejecting ` --clear`), and emits positional `machinist amend T1 --feedback ...` in `next_actions`.
- `docs/local-workflow.md` documents `setup --local`, `abandon`, `status --include-abandoned`, `amend --withdraw`, `start --body`/`--model`, `kaizen add T1`, `clean --prune-rounds`, and the canonical local state table distinguishing `"abandoned"` from `"<phase> abandoned"`.

- [ ] **Step 2: Run targeted tests to see old `--task T1` assertions fail**

Run: `uv run pytest tests/test_local_workflow.py tests/test_local_inspection.py tests/test_local_cli.py tests/test_docs.py -v`
Expected: FAIL on updated assertions before code/doc edits.

- [ ] **Step 3: Normalize hints, update `local_inspection.py`, update affected tests, and update docs**

- Update all 14 `--task T1` / `--task {id}` hint strings in `transitions.py`, `local_workflow.py`, `local_cli.py`, and `cli.py` to concise positional `T1`.
- Update `local_inspection.py:250-256` prefix tuple to `("machinist retry ", "machinist continue ", "machinist cancel ")` (matching both positional and `--task` forms while keeping `and not decision.next_action.endswith(" --clear")`), and lines 272-282 to `["machinist", "amend", task.id, "--feedback", "Describe the changes you want."]`.
- Update existing test expectations across `tests/` that pinned old `--task T1` hint wording (without weakening any behavioral assertions).
- Update `docs/local-workflow.md` and `docs/operator-runbook.md` cleanly respecting `test_docs.py` rules (only registered subcommands after `machinist `, valid flags, valid YAML snippets).

- [ ] **Step 4: Run full repository verification gate**

Run: `bash scripts/verify.sh`
Expected: PASS (0 workflow drift, ruff format/lint clean, mypy clean, full pytest suite passing with coverage threshold met, wheel/sdist builds and installed smoke checks green).

- [ ] **Step 5: Commit**

```bash
git add src/machinist/transitions.py src/machinist/local_workflow.py src/machinist/local_cli.py src/machinist/cli.py src/machinist/local_inspection.py docs/local-workflow.md docs/operator-runbook.md tests/
git commit -m "feat(cli): normalize positional T1 hints and document Track 3 usability commands"
```
