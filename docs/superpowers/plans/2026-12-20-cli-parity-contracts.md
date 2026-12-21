# CLI Parity Contracts and Bug-Fix Pass (Track 1) Implementation Plan

> [!IMPORTANT]
> **Historical design record.** Preserved implementation context, not current
> operating instructions. See [Getting Started](../../getting-started.md),
> [Architecture and lifecycle](../../architecture.md), and
> [Local workflow](../../local-workflow.md) for current behavior.

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix all six `HEAD` (`v0.24.0`) bugs in `AgentMachinist` and land the seven additive `schema_version: 1` JSON/CLI contracts required for full local parity in `AgentMachinist-Mac` (`Track 2`).

**Architecture:** All changes live inside the existing Python controller modules under `src/machinist/`, preserving `schema_version: 1` everywhere so `AgentMachinist-Mac` `v0.2.0` remains 100% backwards-compatible. Controller invariants (Git custody, SHA-bound Approval, explicit retry, explicit human integration, batch `--queue` elevated-risk skip) stay untouched; every behavior change starts with a failing contract test and finishes with `bash scripts/verify.sh` green.

**Tech Stack:** Python 3.12–3.14, Click, Pydantic >= 2.7, PyYAML, pytest (real local Git repos in `tmp_path`, injected runners, zero network), Ruff, mypy.

**Spec:** `docs/superpowers/specs/2026-12-20-cli-parity-contracts-design.md`

## Global Constraints

- Python 3.12–3.14, Pydantic >= 2.7; offline test suite only (`MACHINIST_NO_UPDATE_CHECK=1`, no network).
- Git tests must configure identity explicitly or use `user.useConfigOnly`, and set `maintenance.auto=false` when snapshotting `.git`.
- Preserve `schema_version: 1` and all required fields read by `AgentMachinist-Mac` `v0.2.0` (`TaskInspection.Review` requires `completed`, `summary`, `findings`, `finding_count`).
- Preserve all 9 Core Invariants in `CLAUDE.md` and `integrate --queue`'s safety default (skip elevated-risk Tasks unless `--ack-elevated`).
- `doctor --local` must stay strictly read-only unless `--run-gates` or `--fresh-workshop` is passed.
- Every documented `machinist` subcommand and `--flag` must exist in Click (`tests/test_docs.py`), and `bash scripts/verify.sh` must pass.
- Do not bump package release version in `pyproject.toml` unless asked; record changes under `## Unreleased` in `CHANGELOG.md`.

## Review Focus

- `clean --json` outside a Git repo vs inside an unconfigured Git repo vs with `--all`: non-Git folders and removal flags must still fail cleanly with exit 1; only read-only `clean --json` inside an unconfigured Git repo returns `configured: false` with exit 0 (pinned in Task 8).
- `config validate --local --json` pre-read failures (symlink at `config.yaml`, non-Git directory, missing config): must always emit valid `ConfigValidationResult` JSON (`{"ok": false, "error": {"kind": ...}}`) on stdout with exit 1, never a raw traceback or empty stdout (pinned in Task 2).
- `inspect T1` on `needs_human` after Round-1 candidate + Round-2 Execute gate failure: must not crash via `ready_candidate`, must surface Round 2's failed `verification` gates + `rework` + `rounds`, and must keep `candidate["reviewed"] == False` (pinned in Tasks 3 and 4).
- `kaizen close` on a hand-edited `.machinist/kaizen.md` with custom notes and multiple open entries for the same Task: closing by `--index` must update only that entry while leaving surrounding text and the Git index untouched; closing by `--task` when >1 open entry matches must refuse and list matching indices (pinned in Task 10).
- `integrate T1 --rebase --json` in an interactive TTY when rebase escalates risk to `elevated` under `require_elevated_ack: true`: must never print a `click.confirm` prompt to stdout; must fail cleanly on stderr with the `--ack-elevated` hint (pinned in Task 6).

---

## File Structure

| File | Responsibility in this pass |
| --- | --- |
| `src/machinist/local_tasks.py` | Export `effective_base_sha(task: LocalTask) -> str` (`task.onto_base_sha or task.base_sha`). |
| `src/machinist/local_config_cli.py` | Atomic `tests.command` ↔ `verification.gates` migration in `_updated_configuration`; add `validate_local_config(repo_root: Path) -> ConfigValidationResult`. |
| `src/machinist/local_inspection.py` | Use `effective_base_sha`; fix `inspect` on deleted integrated branches & `needs_human` (incl. Round-2 failed Execute & post-rebase risk); add 8 additive `v1` JSON keys + invalid-parse `review` projection + concise human summary lines. |
| `src/machinist/local_workflow.py` | Use `effective_base_sha` in `_status_risk`/`integrate`/`integrate_queue`; add `onto_base_sha` & `source` to `status()`; add `confirm_elevated` callback to `integrate()`. |
| `src/machinist/publication.py` | Use `effective_base_sha` for PR/MR `product_diff_stat`. |
| `src/machinist/phases/local.py` | Use `effective_base_sha` for `capture_visual_evidence`. |
| `src/machinist/portfolio.py` | Add read-only `local_configured`, `local_tasks`, `local_error` to `RepositoryStatus`; decouple `ok` from legacy-only `error`. |
| `src/machinist/reporting.py` | Count rebased integrated Tasks (`status == "integrated"` with `integrated_sha`/`observed_sha`) in `_local_delivery`. |
| `src/machinist/doctor.py` | Add sanitized `fix_hint: str | None = None` on `DoctorCheck` and optional `detected: dict[str, Any] | None = None` on `DoctorReport.to_dict()`. |
| `src/machinist/local_doctor.py` | Populate `fix_hint` on `FAIL` checks, populate `detected` metadata on `DoctorReport`, and run read-only `probe_screenshot_command` on plain `doctor --local`. |
| `src/machinist/harness/__init__.py` | Add `list_harness_inventory(*, which, entry_points) -> dict[str, Any]` backed by `discover_harnesses()` and `adapter.capabilities.spec_repository_writes`. |
| `src/machinist/kaizen.py` | Add 1-based `index` to `KaizenEntry` / `as_dict()` and add `close_kaizen_entry(...)` updating `.machinist/kaizen.md` safely in place. |
| `src/machinist/local_cli.py` | Render `visual_evidence` in human `status`; wire `integrate [--queue] --json` and interactive post-rebase `confirm_elevated`; wire `kaizen close` and `--json` on `kaizen add`/`close`; prefix `#<index>` in human `kaizen list`. |
| `src/machinist/cli.py` | Wire `config validate --local`, `status --local` unconfigured fix, `status --all` local rendering, `clean --json`, `amend --feedback-file -`, and `harnesses [--json]` under `"Readiness and settings"`. |
| `docs/*`, `README.md`, `CHANGELOG.md`, `CLAUDE.md` | Document new flags/commands/contracts so `tests/test_docs.py` and `scripts/verify.sh` pass. |

---

### Task 1: Effective Base Helper & `onto_base_sha` Fix Across All 6 Sites (`B2`)

**Files:**
- Modify: `src/machinist/local_tasks.py:70-85`
- Modify: `src/machinist/local_workflow.py:1130-1145,1372-1389` (and `integrate` base lookup)
- Modify: `src/machinist/local_inspection.py:125-138,674-730`
- Modify: `src/machinist/publication.py:448-460`
- Modify: `src/machinist/phases/local.py:740-756`
- Test: `tests/test_integration_queue.py`

**Interfaces:**
- Consumes: `LocalTask.onto_base_sha` and `LocalTask.base_sha`
- Produces: `effective_base_sha(task: LocalTask) -> str` exported from `machinist.local_tasks`

- [ ] **Step 1: Write the failing test**

In `tests/test_integration_queue.py`, add `test_retry_onto_head_uses_onto_base_sha_for_risk_inspect_publication_and_visual_evidence`:
- Start `T1` on commit A, advance `main` with a commit B touching a protected path (`protected/unrelated.py`) and an extra file (`unrelated.txt`).
- Replay `T1` via `retry --onto-head` so `onto_base_sha == B` and `T1` edits only `feature.py` (with `evidence.screenshot_cmd` writing a marker recording `MACHINIST_EVIDENCE_SHA` for `before` and `after`).
- Assert:
  - `wf.status(t1.id)["risk"]["tier"] == "standard"` (does not trip on `protected/unrelated.py` from `A..B`).
  - `insp = build_local_inspection(repo, t1.id)`: `insp["risk"]["tier"] == "standard"`, `insp["task_changes"]["base_sha"] == B`, `"unrelated.txt" not in insp["task_changes"]["changed_files"]`.
  - `_render_body_for_task` / published PR body does not list `unrelated.txt` in `## Product Files Changed`.
  - Visual evidence manifest has `visual["base_sha"] == B` (not A).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_integration_queue.py::test_retry_onto_head_uses_onto_base_sha_for_risk_inspect_publication_and_visual_evidence -v`
Expected: FAIL (risk trips on `protected/unrelated.py`, `task_changes["base_sha"] == A`, or `visual["base_sha"] == A`).

- [ ] **Step 3: Implement `effective_base_sha` and wire all 6 sites**

- Add `def effective_base_sha(task: LocalTask) -> str: return task.onto_base_sha or task.base_sha` in `src/machinist/local_tasks.py`.
- Replace `task.base_sha` (and inline `task.onto_base_sha or task.base_sha`) with `effective_base_sha(task)` in:
  1. `local_workflow.py` (`integrate`, `integrate_queue`, and `_status_risk`).
  2. `local_inspection.py` (`build_local_inspection` `evaluate_git_risk`, and `_exact_diffs` `resolve_commit`, `task_refs`, `task_changes["base_sha"]`).
  3. `publication.py` (`_render_body_for_task` `product_diff_stat`).
  4. `phases/local.py` (`run_local_review` `capture_visual_evidence`).
- Leave top-level `status["base_sha"]` and `inspect["base_sha"]` as immutable `task.base_sha`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_integration_queue.py tests/test_local_inspection.py tests/test_publication_packaging.py tests/test_visual_evidence.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_tasks.py src/machinist/local_workflow.py src/machinist/local_inspection.py src/machinist/publication.py src/machinist/phases/local.py tests/test_integration_queue.py
git commit -m "fix(local): use onto_base_sha consistently after retry --onto-head"
```

---

### Task 2: `config set --local` Migration Deadlock (`B1`) & `config validate --local` (`C7a`)

**Files:**
- Modify: `src/machinist/local_config_cli.py:1-158`
- Modify: `src/machinist/cli.py:1787-1804`
- Test: `tests/test_effective_local_config.py`, `tests/test_config_cli.py`

**Interfaces:**
- Consumes: `ConfigValidationResult`, `ConfigValidationError`, `ConfigValidationErrorKind` from `machinist.config_cli`; `_validate_local_config` from `machinist.local_setup`; `find_repository_root` from `machinist.local_setup`
- Produces: `validate_local_config(repo_root: Path) -> ConfigValidationResult` in `machinist.local_config_cli`; CLI option `machinist config validate --local [--json]`

- [ ] **Step 1: Write the failing tests**

In `tests/test_effective_local_config.py`:
- `test_set_local_verification_gates_clears_legacy_tests_command`: starting from saved local config with `tests.command: "pytest"`, `set_local_value("verification.gates", '[{"name": "unit", "command": "uv run pytest"}]', repo)` succeeds, writes `verification.gates`, and clears `tests.command`.
- `test_set_local_tests_command_clears_single_legacy_tests_gate_only`: succeeds when `verification.gates` has `[]` or a single `{"name": "legacy-tests", ...}` entry; raises `ConfigError` when `verification.gates` has a custom named gate (e.g. `"lint"`).
- `test_set_local_verification_gates_empty_list_fails_without_modifying_disk`: setting `verification.gates` to `[]` fails validation and leaves `config.yaml` unchanged.

In `tests/test_config_cli.py`:
- `test_config_validate_local_json_valid_and_invalid_local_invariant`: valid saved local config returns `{"ok": True, "path": ..., "error": None}` (exit 0); saved local config with `review.enabled: false` (schema-valid, local-invalid) returns `{"ok": False, "path": ..., "error": {"kind": "validation", "path": ..., "message": ...}}` (exit 1).
- `test_config_validate_local_json_pre_read_failures`: covers (a) missing `config.yaml` (`kind == "not_found"`), (b) symlink at `.machinist/runs/local/config.yaml` (`kind == "io"`), (c) invoked outside a Git repository (`kind == "io"`). Every case prints valid JSON on stdout and exits 1.
- `test_config_validate_local_rejects_path_combination`: `--local --path machinist.yaml` exits 2 with usage error.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_effective_local_config.py tests/test_config_cli.py -v`
Expected: FAIL (`tests.command` conflict on `set_local_value`; no `--local` option on `config validate`).

- [ ] **Step 3: Implement `_updated_configuration` migration and `validate_local_config`**

- In `src/machinist/local_config_cli.py`:
  - In `_updated_configuration`:
    - If `dotted_key == "verification.gates"` and `isinstance(value, list)` and `len(value) > 0` and `isinstance(raw.get("tests"), dict)` and `"command" in raw["tests"]`: pop `"command"` from `raw["tests"]` and pop `"tests"` if empty.
    - If `dotted_key == "tests.command"` and `isinstance(value, str)` and `value.strip()` and `isinstance(raw.get("verification"), dict)` and `"gates" in raw["verification"]`: inspect `gates = raw["verification"]["gates"]`; if `gates == []` or (`isinstance(gates, list)` and `len(gates) == 1` and `isinstance(gates[0], dict)` and `gates[0].get("name") == "legacy-tests"`): pop `"gates"` from `raw["verification"]` and pop `"verification"` if empty.
  - Add `validate_local_config(repo_root: Path) -> ConfigValidationResult`:
    - Resolve runtime & `config.yaml` via `_runtime(repo_root)` + `regular_file_exists(path)` (catching `ConfigError`/`RuntimePathError`/`OSError` into `ConfigValidationError(kind=IO, ...)` and missing file into `kind=NOT_FOUND`).
    - Load/parse YAML and validate with `MachinistConfig.model_validate` + `_validate_local_config` (mapping `yaml.YAMLError` → `YAML`, `ValidationError`/`ConfigError` → `VALIDATION`, `OSError`/`UnicodeError` → `IO`).
- In `src/machinist/cli.py`:
  - Add `--local` flag to `config validate`; reject `--local` + `--path` with `click.UsageError("choose --local or --path, not both")`.
  - When `local_only=True`, resolve `find_repository_root(Path.cwd())` (catching `ConfigError`/`OSError`/`ValueError` into `ConfigValidationResult(path=str(Path.cwd()), error=ConfigValidationError(kind=ConfigValidationErrorKind.IO, path=str(Path.cwd()), message=str(exc)))`), else call `validate_local_config(root)`. Render via existing JSON/text output and exit 1 if `not result.ok`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_effective_local_config.py tests/test_config_cli.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_config_cli.py src/machinist/cli.py tests/test_effective_local_config.py tests/test_config_cli.py
git commit -m "fix(config): resolve local gate migration deadlock and add config validate --local"
```

---

### Task 3: Fix `inspect T1` for Deleted Integrated Branches, `needs_human`, and Post-Rebase Risk (`B3`)

**Files:**
- Modify: `src/machinist/local_inspection.py:100-200`
- Test: `tests/test_local_inspection.py`

**Interfaces:**
- Consumes: `effective_base_sha` (Task 1)
- Produces: Stable `build_local_inspection(repo_root, task_id)` that succeeds on integrated Tasks with deleted/moved branches, succeeds on `needs_human` Tasks (preserving failed Round-2 Execute `verification` and keeping `candidate["reviewed"] == False`), and matches post-rebase risk.

- [ ] **Step 1: Write the failing tests**

In `tests/test_local_inspection.py`:
- `test_inspect_integrated_task_survives_deleted_or_moved_branch`: integrate `T1`, delete `agent/task-1` (and test moving it to another commit), call `build_local_inspection(repo, "T1")`. Assert `state == "integrated"`, `issues == []`, `candidate["verified"] is True`, `candidate["reviewed"] is True`, `diff is not None`.
- `test_inspect_integrated_rebased_task_uses_rebased_risk`: integrate `T1` via `--rebase` where rebase onto moved base turns risk from `standard` to `elevated` (e.g. combined diff crosses `max_diff_lines` or touches protected path). Assert `build_local_inspection(repo, "T1")["risk"]["tier"] == "elevated"` and matches `wf.status("T1")["risk"]["tier"]`.
- `test_inspect_needs_human_after_completed_review_does_not_crash`: escalate `T1` to `needs_human` (e.g. `verdict == "NEEDS_HUMAN"` or `rework_round_cap_reached` on Review `FAIL`). Assert `build_local_inspection(repo, "T1")` succeeds without raising `LocalInspectionError`, `state == "needs_human"`, `issues == []`, `candidate["reviewed"] is False`, `review["verdict"] in {"FAIL", "NEEDS_HUMAN"}`, `next_action == "machinist retry --task T1 --phase execute --fresh"`.
- `test_inspect_needs_human_after_round2_execute_gate_failure_preserves_verification`: Round 1 produces a candidate (`task.candidate_sha` set), Round 2 Execute fails a required gate and escalates to `needs_human`. Assert `build_local_inspection(repo, "T1")` has `state == "needs_human"`, `verification is not None`, `verification["phase"] == "execute"`, `verification["success"] is False`, `issues == []`, `candidate["reviewed"] is False`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_local_inspection.py -k "survives_deleted or rebased_risk or needs_human" -v`
Expected: FAIL (`evidence unavailable` on deleted branch; `LocalInspectionError` on `needs_human`; `verification is None` on Round-2 gate failure).

- [ ] **Step 3: Update `build_local_inspection` in `src/machinist/local_inspection.py`**

- Identify `is_integrated = decision.state == "integrated"` and `is_needs_human = decision.state == "needs_human"`.
- When `is_integrated`:
  - Replace the `workspace.branch_sha(task.branch) != task.candidate_sha` check with `workspace.resolve_commit(task.candidate_sha) != task.candidate_sha` (catching `WorkspaceError` into an issue).
  - Skip `ready_candidate(...)` (both at ~L141 and ~L174); set `candidate["reviewed"] = True` when `review is not None and not issues`.
  - For `risk`: if `isinstance(task.integration, dict)` has valid 40-hex `reverified_base_sha` and `rebased_sha`, call `evaluate_git_risk` on `(reverified_base_sha, rebased_sha)` (falling back to `dict(task.risk_report)` if `WorkspaceError`); otherwise evaluate against `(effective_base_sha(task), task.candidate_sha)`.
  - Skip the post-read `workspace.branch_sha(task.branch) != expected_branch` check at ~L168 when `is_integrated`.
- When `is_needs_human`:
  - Skip `ready_candidate(...)` and leave `candidate["reviewed"] = False`.
  - If `task.candidate_sha` is set and `not _bound_execute(task, execute)` because `execute` is `FAILED` (e.g. Round-2 rework gate failure) with `execute_evidence.approved_sha == task.spec_sha` and a `verification_report` dict: keep `verification = _verification(execute, "execute")` and do NOT append `"Execute Evidence does not match this Spec and candidate."` to `issues`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_inspection.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_inspection.py tests/test_local_inspection.py
git commit -m "fix(inspect): handle deleted integrated branches, needs_human, and post-rebase risk"
```

---

### Task 4: Enrich `inspect T1 --json` & `status --json` Additively (`C1`)

**Files:**
- Modify: `src/machinist/local_inspection.py:135-395,810-898`
- Modify: `src/machinist/local_workflow.py:1291-1328`
- Modify: `src/machinist/local_cli.py:225-265`
- Test: `tests/test_local_inspection.py`, `tests/test_local_workflow.py`, `tests/test_local_cli.py`

**Interfaces:**
- Consumes: `load_visual_evidence` (`visual_evidence.py`), `read_task_json_artifact`, `_build_rounds` (promote or expose as `build_task_rounds` in `local_artifacts.py`)
- Produces: Additive `schema_version: 1` fields on `inspect T1 --json` (`onto_base_sha`, `source`, `approval`, `rework`, `visual_evidence`, `integration`, `publication`, `rounds`, invalid-parse `review`) and `status --json` (`onto_base_sha`, `source`).

- [ ] **Step 1: Write the failing tests**

In `tests/test_local_inspection.py`:
- `test_inspect_json_includes_v1_additive_sections`: verify `schema_version == 1` and presence/shapes of `onto_base_sha`, `source`, `approval`, `rework`, `visual_evidence`, `integration` (including bounded `conflicting_paths` and bounded `verification_report` gates on `integration_gate_failed`), `publication`, and `rounds`.
- `test_inspect_json_surfaces_invalid_parse_review_compatible_with_v1`: when Review fails with malformed JSON (`review_parse_status == "invalid"`), assert `insp["review"]` is non-null with `completed is False`, `summary` (non-empty str), `findings == []`, `finding_count == 0`, `severity_counts == {"high": 0, "medium": 0, "low": 0}`, `high_findings == []`, `verdict == "NEEDS_HUMAN"`, `review_parse_status == "invalid"`, `override_reasons == ["invalid_review_json"]`, and `insp["candidate"]["reviewed"] is False`.
- `test_inspect_text_renders_rework_visual_evidence_and_integration`: assert `render_local_inspection` includes `Rework`, `Visual evidence`, and `Integration` summary lines when present.

In `tests/test_local_workflow.py` and `tests/test_local_cli.py`:
- `test_status_json_includes_onto_base_sha_and_source`: assert `wf.status(t.id)["onto_base_sha"]` and `["source"]` match the stored Task.
- `test_status_text_renders_visual_evidence_line`: assert `machinist status T1` prints `Visual evidence: ... paired (...)` when visual evidence exists.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_local_inspection.py tests/test_local_workflow.py tests/test_local_cli.py -k "additive_sections or invalid_parse_review or onto_base_sha_and_source or visual_evidence_line" -v`
Expected: FAIL (`KeyError` on missing keys / `review is None`).

- [ ] **Step 3: Implement additive projections and human summary lines**

- Export `build_task_rounds(lifecycle: TaskLifecycle, task: LocalTask) -> list[dict[str, Any]]` (or reuse `_build_rounds`) from `src/machinist/local_artifacts.py`.
- In `src/machinist/local_inspection.py`:
  - Add bounded sanitizers `_sanitize_source`, `_sanitize_approval`, `_sanitize_rework`, `_sanitize_integration` (bounds `conflicting_paths` to `_MAX_ITEMS`, formats nested `verification_report` through `_verification_from_report(..., phase="integration")` instead of raw unbounded logs), `_sanitize_publication`.
  - Add fallback in `_exact_review` / `build_local_inspection`: when `review is None`, `records[Phase.REVIEW]` is non-succeeded, and `TaskEvidence.load(records[Phase.REVIEW].evidence).review_parse_status == "invalid"`, read `read_task_json_artifact(root, task.id, "review.json")` and build the v1-compatible `completed: False` review dict.
  - Attach `onto_base_sha`, `source`, `approval`, `rework`, `visual_evidence` (`load_visual_evidence(root, task.id)`), `integration`, `publication`, `rounds` (last `_MAX_HISTORY` entries) to the returned `inspect` payload.
  - Add concise `Rework`, `Visual evidence`, and `Integration` lines in `render_local_inspection` (and `_decision_summary` when relevant).
- In `src/machinist/local_workflow.py:status()`: add `"onto_base_sha": task.onto_base_sha` and `"source": dict(task.source) if isinstance(task.source, dict) else None`.
- In `src/machinist/local_cli.py:_render_status`: print `Visual evidence: <paired> paired (<before> before, <after> after)` when `payload.get("visual_evidence")` is a dict.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_inspection.py tests/test_local_workflow.py tests/test_local_cli.py tests/test_factory_hardening_phases_1_2.py tests/test_factory_hardening_phases_3_4.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_artifacts.py src/machinist/local_inspection.py src/machinist/local_workflow.py src/machinist/local_cli.py tests/test_local_inspection.py tests/test_local_workflow.py tests/test_local_cli.py
git commit -m "feat(inspect): add v0.24 sections, invalid review projection, and status provenance"
```

---

### Task 5: Fix `status --local`, `status --all`, and `reporting.py` Rebase Counting (`B4`, `B5`)

**Files:**
- Modify: `src/machinist/cli.py:3165-3225`
- Modify: `src/machinist/portfolio.py:36-62,263-290`
- Modify: `src/machinist/reporting.py:301-320`
- Test: `tests/test_cli.py`, `tests/test_portfolio.py`, `tests/test_reporting.py`

**Interfaces:**
- Consumes: `LocalTaskStore`, `LocalWorkflow`, `load_local_config`
- Produces: `RepositoryStatus` fields `local_configured: bool`, `local_tasks: tuple[dict[str, Any], ...]`, `local_error: str | None` in `to_dict()`; updated `ok` property (`self.error is None and self.local_error is None`).

- [ ] **Step 1: Write the failing tests**

In `tests/test_cli.py`:
- `test_status_local_json_unconfigured_repo_without_legacy_runs`: in a clean Git repo (no `machinist.yaml`, no `.machinist/runs`), `machinist status --local --json` exits 0 and outputs `{"configured": false, "tasks": []}`. Verify legacy `.machinist/runs` test (`test_cli.py:1486`) still works unchanged.
- `test_status_all_json_and_text_includes_local_tasks_and_isolates_local_error`: register a local-configured repo with a local Task and a second repo with a corrupt `.machinist/runs/local/config.yaml`; assert `status --all --json` includes `local_configured: True`, `local_tasks: [{"id": "T1", "title": ..., "state": ..., "next_action": ..., "risk_tier": ...}]`, `local_error: None`, `ok: True` for repo 1, and `ok: False`, `error: None`, `local_error: "..."` for repo 2; verify plain-text `status --all` still prints healthy legacy reports alongside a `local_error`.

In `tests/test_reporting.py`:
- `test_local_delivery_counts_rebased_integrations`: create a reviewed local Task with `integration = {"status": "integrated", "candidate_sha": cand, "rebased_sha": rebased, "integrated_sha": rebased, "observed_sha": rebased}` where `rebased != cand`, plus a legacy pre-0.24 integrated Task (`{"candidate_sha": cand, "observed_sha": cand}`). Assert `local_delivery["integrated"] == 2`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_cli.py tests/test_portfolio.py tests/test_reporting.py -k "unconfigured_repo_without_legacy or includes_local_tasks or counts_rebased_integrations" -v`
Expected: FAIL.

- [ ] **Step 3: Implement B4 and B5**

- In `src/machinist/cli.py:status`:
  - Helper `_has_legacy_runs(root: Path) -> bool`: true if `(root / ".machinist/runs").is_dir()` and contains any entry other than `"local"`.
  - Treat as unconfigured local when `not all_repositories and not _root_config_present() and (not local_only or not _has_legacy_runs(Path.cwd()))`.
  - In `status --all` plain text: render `item.report` whenever `item.error is None` (not `if not item.ok`), then render `item.local_tasks` or `item.local_error` independently.
- In `src/machinist/portfolio.py`:
  - Extend `RepositoryStatus` with `local_configured: bool = False`, `local_tasks: tuple[dict[str, Any], ...] = ()`, `local_error: str | None = None`.
  - Set `ok` property to `self.error is None and self.local_error is None`.
  - In `to_dict()`, decouple `"error": None if self.error is None else {"type": self.error_type, "message": self.error}` from `self.ok`, and always emit `"local_configured"`, `"local_tasks": list(self.local_tasks)`, `"local_error": self.local_error`.
  - In `collect_local_status`, when `(path / ".machinist/runs/local/config.yaml").is_file()`, load local Tasks read-only (`load_local_config`, `LocalTaskStore`, `LocalWorkflow(config, repo_root=path, progress=None).status(t.id)`) extracting `{"id", "title", "state", "next_action", "risk_tier": (snap.get("risk") or {}).get("tier")}`, catching exceptions into `local_error`.
- In `src/machinist/reporting.py:_local_delivery`: count a Task as integrated when `task.integration.get("candidate_sha") == task.candidate_sha` and either (`task.integration.get("status") == "integrated"` and `isinstance(task.integration.get("integrated_sha") or task.integration.get("observed_sha"), str)`) or (`"status" not in task.integration` and `task.integration.get("observed_sha") == task.candidate_sha`).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_cli.py tests/test_portfolio.py tests/test_reporting.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/cli.py src/machinist/portfolio.py src/machinist/reporting.py tests/test_cli.py tests/test_portfolio.py tests/test_reporting.py
git commit -m "fix(status,reporting): unify unconfigured --local, include local tasks in --all, count rebased integrations"
```

---

### Task 6: Post-Rebase Interactive Elevated Confirm (`B6`) & `integrate [--queue] --json` (`C3`)

**Files:**
- Modify: `src/machinist/local_workflow.py:1000-1100`
- Modify: `src/machinist/local_cli.py:818-908`
- Test: `tests/test_integration_queue.py`, `tests/test_local_cli.py`

**Interfaces:**
- Consumes: `QueueDrainResult.as_dict()` (`integration_queue.py:100`)
- Produces: `LocalWorkflow.integrate(..., confirm_elevated: Callable[[dict[str, Any]], bool] | None = None)`; CLI option `machinist integrate [TASK_ID | --queue] --json`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_integration_queue.py`:
- `test_integrate_rebase_post_escalation_invokes_confirm_callback`: configure `require_elevated_ack=True`, `max_diff_lines=5`; candidate is `standard` pre-rebase, becomes `elevated` after rebase onto moved base. Assert:
  - With `confirm_elevated=None` and `ack_elevated=False`: raises `LocalWorkflowError` naming `--ack-elevated` and leaves base untouched.
  - With `confirm_elevated=lambda risk: False`: raises `LocalWorkflowError("Elevated-risk integration of T1 declined.")` and leaves base untouched.
  - With `confirm_elevated=lambda risk: True`: fast-forwards base and records `integrated` with elevated `risk_report`.

In `tests/test_local_cli.py`:
- `test_integrate_queue_json_success_and_failure_exit_codes`:
  - `machinist integrate --queue --json` with ready Tasks (including 1 elevated skipped) prints valid JSON `{"schema_version": 1, "integrated": [...], "skipped_elevated": [...], "failed": []}` with no stray progress text and exits 0.
  - When a queued Task fails (e.g. rebase conflict), prints valid JSON containing `"failed": [{"task_id": ..., "error": ...}]` on stdout and exits 1.
- `test_integrate_single_json_prints_status_and_never_prompts_tty`:
  - `machinist integrate T1 --json` prints `status T1 --json` payload with no progress noise and exits 0.
  - With `stdin_is_interactive` monkeypatched to `True`, `machinist integrate T1 --rebase --json` on an elevated-risk Task with `require_elevated_ack=True` does NOT call `click.confirm`, prints nothing to stdout, and exits 1 naming `--ack-elevated`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_integration_queue.py tests/test_local_cli.py -k "confirm_callback or queue_json or single_json" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `confirm_elevated` and `integrate --json`**

- In `src/machinist/local_workflow.py:integrate(...)`:
  - Add `confirm_elevated: Callable[[dict[str, Any]], bool] | None = None`.
  - When `post_risk["tier"] == "elevated"` and `self.config.risk_policy.require_elevated_ack` and `not ack_elevated`: if `confirm_elevated is not None`, call it — if `False`, raise `LocalWorkflowError(f"Elevated-risk integration of {task.id} declined.")`; if `None`, raise the existing `--ack-elevated` `LocalWorkflowError`.
- In `src/machinist/local_cli.py:integrate_command`:
  - Add `@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")` and `@click.pass_context`.
  - When `as_json` is `True`, construct `_workflow(config, root, progress=False)` and never prompt `click.confirm`.
  - For `--queue --json`: echo `json.dumps({"schema_version": 1, **result.as_dict()}, indent=2, sort_keys=True)`; if `result.failed`, `ctx.exit(1)`.
  - For single-task: when `not as_json and stdin_is_interactive()`, pass a `confirm_elevated` callback printing `format_risk_banner(risk)` and calling `click.confirm(f"Acknowledge elevated risk and integrate {task_id}?", default=False)` into `workflow.integrate(...)`. Render output via `_render_status(workflow.status(task.id), as_json=as_json)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_integration_queue.py tests/test_local_cli.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/local_workflow.py src/machinist/local_cli.py tests/test_integration_queue.py tests/test_local_cli.py
git commit -m "feat(integrate): add --json output and interactive post-rebase elevated-risk confirmation"
```

---

### Task 7: Structured `doctor --local --json` (`fix_hint`, `detected`, Always-On `visual evidence`) (`C2`)

**Files:**
- Modify: `src/machinist/doctor.py:163-196`
- Modify: `src/machinist/local_doctor.py:311-452`
- Modify: `src/machinist/cli.py:1662-1749`
- Test: `tests/test_local_doctor.py`, `tests/test_local_doctor_cli.py`, `tests/test_doctor.py`

**Interfaces:**
- Consumes: `local_fix_hint_for_check_name`, `fix_hint_for_check_name`, `probe_screenshot_command`
- Produces: `DoctorCheck.fix_hint: str | None = None`; `DoctorReport.detected: dict[str, Any] | None = None`; JSON check key `"fix_hint"` and local top-level `"detected"`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_local_doctor.py` & `tests/test_local_doctor_cli.py`:
- `test_local_doctor_json_includes_fix_hints_and_detected_block`:
  - Passing local repo: `payload["detected"]` has `config_source in {"saved", "root", "discovered"}`, `harness`, `test_command`, `gates` (`[{"name", "command", "required"}]`), `screenshot_cmd`; every `PASS`/`WARN` check has `"fix_hint": None`.
  - Failing local check (e.g. dirty working tree): failing check dict has non-empty `"fix_hint"` matching `local_fix_hint_for_check_name("working tree")`.
  - Unconfigured repo whose config fails (missing test command): `"detected"` is still present with `config_source: None` and best-effort `harness`/`test_command`/`gates: []`/`screenshot_cmd: None`.
- `test_local_doctor_probes_visual_evidence_without_run_gates`: configure `evidence.screenshot_cmd: "missing-screenshot-bin {output_dir}"`, run `run_local_doctor(repo, run_gates=False, fresh_workshop=False)`. Assert `"visual evidence"` check is present with `CheckLevel.FAIL` and a non-empty `fix_hint`, and `detected["screenshot_cmd"] == "missing-screenshot-bin {output_dir}"`.

In `tests/test_doctor.py`:
- `test_legacy_doctor_json_includes_fix_hint_on_failures_and_omits_detected`: verify failing legacy checks carry `"fix_hint"` and `"detected"` is absent from legacy `DoctorReport.to_dict()`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_local_doctor.py tests/test_local_doctor_cli.py tests/test_doctor.py -k "fix_hints_and_detected or probes_visual_evidence or fix_hint_on_failures" -v`
Expected: FAIL.

- [ ] **Step 3: Implement `fix_hint`, `detected`, and always-on read-only `visual evidence` probe**

- In `src/machinist/doctor.py`:
  - Add `fix_hint: str | None = None` to `DoctorCheck` (sanitize when non-`None` in `__post_init__`).
  - Add `detected: dict[str, Any] | None = None` to `DoctorReport`.
  - In `DoctorReport.to_dict()`: include `"fix_hint": check.fix_hint` in each check dict, and include `"detected": self.detected` when `self.detected is not None`.
  - Helper `_with_fix_hints(checks, lookup) -> tuple[DoctorCheck, ...]` that attaches `fix_hint=lookup(check.name)` on every `CheckLevel.FAIL` check (used at the end of `run_doctor` and `run_local_doctor`).
- In `src/machinist/local_doctor.py`:
  - Move `probe_screenshot_command(config, root, which)` out of `if run_gates or fresh_workshop:` so it runs whenever `config.evidence.screenshot_cmd` is configured.
  - Build `detected`:
    - `config_source`: `"saved"` if `.machinist/runs/local/config.yaml` exists, else `"root"` if `machinist.yaml` exists, else `"discovered"` (or `None` on config error).
    - `harness`: `harness_identifier(config.harness_for("execute").name)` (or `detect_installed_harness(which=which)` fallback on config error).
    - `gates`: `[{"name": g.name, "command": g.command, "required": g.required} for g in gates]`.
    - `test_command`: single required gate's `command` if `len(required_gates) == 1`, else `None` (or `detect_test_command(root, which=which)` fallback on config error).
    - `screenshot_cmd`: `config.evidence.screenshot_cmd`.
  - Return `DoctorReport(_with_fix_hints(checks, lambda n: local_fix_hint_for_check_name(n, fresh_workshop=fresh_workshop)), detected=detected)`.
- Update `_doctor_fix_hints` in `cli.py` to prefer `check.fix_hint` when present (preserving identical text output).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_doctor.py tests/test_local_doctor_cli.py tests/test_fresh_local_doctor.py tests/test_doctor.py tests/test_visual_evidence.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/doctor.py src/machinist/local_doctor.py src/machinist/cli.py tests/test_local_doctor.py tests/test_local_doctor_cli.py tests/test_doctor.py
git commit -m "feat(doctor): add fix_hint, structured detected metadata, and always-on visual evidence probe"
```

---

### Task 8: `clean --json` (`C4`) & `amend --feedback-file -` (`C7b`)

**Files:**
- Modify: `src/machinist/cli.py:2495-2610,2845-2965`
- Test: `tests/test_local_cli.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `LocalWorkspace`, `Workspace`, `TaskLifecycle`, `MAX_FEEDBACK_FILE_BYTES`
- Produces: CLI flags `machinist clean [TARGET | --task | --issue | --all] [--force] --json` and `machinist amend ... --feedback-file -`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_local_cli.py`:
- `test_clean_json_unconfigured_git_repo_vs_non_git_vs_removal`:
  - Read-only `machinist clean --json` in an unconfigured Git repo exits 0 and outputs `{"schema_version": 1, "action": "list", "configured": False, "workspaces": [], "removed": []}`.
  - `machinist clean --all --json` in an unconfigured Git repo exits 1 (`ConfigError`) with empty stdout.
  - `machinist clean --json` outside any Git repo exits 1 with empty stdout.
- `test_clean_json_lists_and_removes_local_workshops_and_reports_claims`:
  - With a retained local Workshop for `T1`, `clean --json` outputs `{"schema_version": 1, "action": "list", "configured": True, "workspaces": [{"kind": "task", "id": "T1", "path": ..., "claimed": False}], "removed": []}`.
  - `clean T1 --json` removes it and outputs `action == "remove"` with the entry in `"removed"`.
  - When `T1` holds an active Claim, `clean T1 --json` exits 1 with stderr error and empty stdout.
- `test_amend_feedback_file_stdin`:
  - `machinist amend T1 --feedback-file -` with `input="Add edge-case test"` succeeds and passes feedback to `amend_local`.
  - Empty stdin, NUL byte, or >`MAX_FEEDBACK_FILE_BYTES` fails cleanly without invoking a Harness.
  - Passing a real path continues enforcing `_read_feedback_file` (`O_NOFOLLOW` / regular file).

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_local_cli.py -k "clean_json or amend_feedback_file_stdin" -v`
Expected: FAIL (`No such option: --json` / `Path '-' does not exist`).

- [ ] **Step 3: Implement `clean --json` and `amend --feedback-file -`**

- In `src/machinist/cli.py:clean`:
  - Add `@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")`.
  - When `legacy_ws is None and local_ws is None`: if `as_json and task_id is None and issue_number is None and not all_workspaces`: emit `{"schema_version": 1, "action": "list", "configured": False, "workspaces": [], "removed": []}` and return; otherwise keep raising `ConfigError(_NO_CONFIGURATION)`.
  - Build structured workspace entries `{"kind": kind, "id": label, "path": str(path), "claimed": claimed}` for listing and removal; emit `{"schema_version": 1, "action": "list"|"remove", "configured": True, "workspaces": ..., "removed": ...}` when `as_json` is `True`.
- In `src/machinist/cli.py:amend`:
  - Change `--feedback-file` option type from `click.Path(...)` to `str` (help: `"Read operator feedback from a UTF-8 file, or '-' for stdin."`).
  - If `feedback_file == "-"`: read via bounded stdin helper checking UTF-8, NUL bytes, non-empty, and `MAX_FEEDBACK_FILE_BYTES` (matching `read_body_file` / `_read_feedback_file` limits). Else call `_read_feedback_file(Path(feedback_file))`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_local_cli.py tests/test_cli.py -k "clean or amend" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/cli.py tests/test_local_cli.py
git commit -m "feat(cli): add clean --json and stdin support for amend --feedback-file -"
```

---

### Task 9: `harnesses [--json]` Discovery Command (`C5`)

**Files:**
- Modify: `src/machinist/harness/__init__.py:1-185`
- Modify: `src/machinist/cli.py:582-585` (add `"harnesses"` to `"Readiness and settings"` group & command definition)
- Test: `tests/test_harness_plugins.py`, `tests/test_cli.py`

**Interfaces:**
- Consumes: `discover_harnesses`, `Harness.capabilities.spec_repository_writes`, `Harness.descriptor`, `Harness.default_command`, `Harness.auto_select`
- Produces: `list_harness_inventory(*, which: Callable[[str], str | None] = shutil.which, entry_points: Iterable[Any] | None = None) -> dict[str, Any]` in `machinist.harness`; CLI command `machinist harnesses [--json]`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_harness_plugins.py`:
- `test_list_harness_inventory_orders_builtins_then_plugins_and_reports_failures`: inject a fake healthy plugin adapter, a failing plugin entry point, and a fake `which` returning paths for `claude` and the plugin only. Assert:
  - `payload["schema_version"] == 1`
  - First 5 entries are `["claude-code", "codex", "opencode", "pi", "goose"]` with `builtin is True`, followed by sorted plugin names with `builtin is False`.
  - `spec_custody` is `"cli-enforced"` for `claude-code`, `codex`, `pi`, and `"advisory"` for `opencode`, `goose`.
  - `installed` and `executable_path` match `which`; `auto_select` is `False` for `goose` and `True` for the other 4 built-ins; `supports_ci_spec` is `False` for `goose`.
  - `plugin_failures` lists the broken entry point without crashing discovery.

In `tests/test_cli.py`:
- `test_harnesses_command_json_and_text_and_help_group`: invoke `machinist harnesses --json`, `machinist harnesses`, and `machinist --help`; assert exit 0, valid JSON schema, human table output, and `harnesses` appears under `"Readiness and settings"`.

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_harness_plugins.py tests/test_cli.py -k "list_harness_inventory or harnesses_command" -v`
Expected: FAIL (`ImportError` / `No such command 'harnesses'`).

- [ ] **Step 3: Implement `list_harness_inventory` and `machinist harnesses`**

- In `src/machinist/harness/__init__.py`:
  - Define `_BUILTIN_ORDER = ("claude-code", "codex", "opencode", "pi", "goose")`.
  - Add `list_harness_inventory(*, which=shutil.which, entry_points=None) -> dict[str, Any]` using `discover_harnesses(entry_points=entry_points)`.
  - Emit each adapter dict: `name`, `display_name`, `builtin`, `default_command`, `executable_path`, `installed` (`executable_path is not None`), `auto_select`, `phases` (ordered `["spec", "execute", "review"]` filtered by `descriptor.phases`), `spec_custody` (`adapter.capabilities.spec_repository_writes`), `supports_ci_spec` (`descriptor.ci_spec is not None`), `documentation_url`.
  - Emit `plugin_failures`: `[{"entry_point": f.entry_point, "value": f.value, "message": f.message}]`.
- In `src/machinist/cli.py`:
  - Add `"harnesses"` to `"Readiness and settings"` in `_COMMAND_GROUPS`.
  - Add `@main.command("harnesses")` with `--json` flag rendering JSON or a clean readable list (including any plugin load failures).

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_harness_plugins.py tests/test_harness.py tests/test_cli.py -k "harness" -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/harness/__init__.py src/machinist/cli.py tests/test_harness_plugins.py tests/test_cli.py
git commit -m "feat(cli): add read-only machinist harnesses [--json] discovery command"
```

---

### Task 10: `kaizen close`, Stable 1-Based `index`, and `--json` on `kaizen add`/`close` (`C6`)

**Files:**
- Modify: `src/machinist/kaizen.py:52-208`
- Modify: `src/machinist/local_cli.py:988-1060`
- Test: `tests/test_stats_and_kaizen.py`

**Interfaces:**
- Consumes: `read_managed_text`, `write_managed_text` (`managed_paths.py`)
- Produces: `KaizenEntry.index: int` (1-based position in `.machinist/kaizen.md`, included in `as_dict()`); `close_kaizen_entry(repo_root: Path, *, index: int | None = None, task_id: str | None = None, station: str | None = None) -> tuple[Path, KaizenEntry]`; CLI `machinist kaizen close (--index N | --task T1 [--station S]) [--json]` and `machinist kaizen add ... --json`.

- [ ] **Step 1: Write the failing tests**

In `tests/test_stats_and_kaizen.py`:
- `test_kaizen_add_and_list_json_include_stable_index`: append 2 entries via `kaizen add ... --json`; assert `entry["index"] == 1`, `entry["index"] == 2`, `schema_version == 1`, `path` ends with `.machinist/kaizen.md`; after closing entry 1, `kaizen list --status open --json` still reports entry 2 with `"index": 2` (and text output prefixes `#2`).
- `test_kaizen_close_by_index_preserves_custom_prose_and_git_index`: hand-edit `.machinist/kaizen.md` to add custom intro/notes between entries and two open entries for `T1` (`verify` and `review`); commit `.machinist/kaizen.md`; run `machinist kaizen close --index 2 --json`. Assert:
  - Output JSON has `entry["index"] == 2`, `entry["status"] == "closed"`.
  - Custom prose and entry `#1` remain byte-identical; only entry `#2`'s heading `(open)` → `(closed)` and `- **Status:** open` → `- **Status:** closed` changed.
  - `git diff --cached` is empty (Git index untouched).
- `test_kaizen_close_by_task_station_and_ambiguity_errors`:
  - `kaizen close --task T1` with 2 open `T1` entries fails cleanly naming both indices (`#1`, `#2`).
  - `kaizen close --task T1 --station review` succeeds when unique.
  - Closing an already-closed entry or out-of-range `--index` fails cleanly (`KaizenError` → exit 1).
  - Invalid flag combinations (`--index` + `--task`, neither `--index` nor `--task`, `--station` without `--task`) exit 2 (`UsageError`).

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_stats_and_kaizen.py -k "stable_index or kaizen_close" -v`
Expected: FAIL (`No such command 'close'` / missing `index`).

- [ ] **Step 3: Implement `index`, `close_kaizen_entry`, and CLI plumbing**

- In `src/machinist/kaizen.py`:
  - Add `index: int = 1` field to `KaizenEntry` and include `"index": self.index` in `as_dict()`.
  - Populate 1-based `index` sequentially in `parse_kaizen_markdown` and in `append_kaizen_entry` (`len(existing_entries) + 1`).
  - Add `close_kaizen_entry(repo_root, *, index=None, task_id=None, station=None) -> tuple[Path, KaizenEntry]`:
    - Parse line ranges `(heading_line_idx, end_line_idx, entry)` for every entry in `.machinist/kaizen.md` so edits modify **only** the targeted entry's heading line (`(open)` → `(closed)`) and `- **Status:**` line (inserting `- **Status:** closed` if omitted), preserving all other bytes/newlines untouched.
    - Enforce exact-one match rules and already-closed checks with clear `KaizenError` messages.
    - Persist via `write_managed_text` without staging or committing.
- In `src/machinist/local_cli.py`:
  - Add `--json` to `kaizen add`.
  - Add `@kaizen_group.command("close")` with `--index`, `--task`, `--station`, `--json` and usage validation.
  - Prefix `#<entry.index> ` on plain-text `kaizen list` lines.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_stats_and_kaizen.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/machinist/kaizen.py src/machinist/local_cli.py tests/test_stats_and_kaizen.py
git commit -m "feat(kaizen): add kaizen close, 1-based index, and JSON output"
```

---

### Task 11: Update Docs, `CHANGELOG.md`, `CLAUDE.md`, and Run Full Verification Gate

**Files:**
- Modify: `docs/local-workflow.md`
- Modify: `docs/getting-started.md` (if command/flag lists mention updated commands)
- Modify: `docs/harnesses.md` (document `machinist harnesses [--json]`)
- Modify: `docs/operator-runbook.md` (document `kaizen close`, `clean --json`, `config validate --local`, `integrate --queue --json`)
- Modify: `README.md` (if command summary lists `harnesses` / `kaizen close`)
- Modify: `CHANGELOG.md` (add `## Unreleased` entries for all B1–B6 and C1–C7 changes)
- Modify: `CLAUDE.md` (record current checkout changes & updated module/command notes)

**Interfaces:**
- Consumes: All CLI commands, flags, and JSON contracts from Tasks 1–10.
- Produces: Synchronized user & developer documentation passing `tests/test_docs.py` and `bash scripts/verify.sh`.

- [ ] **Step 1: Update user docs, `CHANGELOG.md`, and `CLAUDE.md`**

- Document:
  - `machinist harnesses [--json]` in `docs/harnesses.md` and `docs/local-workflow.md`.
  - `machinist kaizen close (--index N | --task T1 [--station S]) [--json]` and `kaizen add --json` in `docs/local-workflow.md` and `docs/operator-runbook.md`.
  - `machinist integrate [--queue] --json`, `machinist clean --json`, `machinist config validate --local [--json]`, and `machinist amend --feedback-file -` in `docs/local-workflow.md` and `docs/operator-runbook.md`.
  - Additive `inspect --json`, `status --json`, and `doctor --local --json` contract additions, plus all 6 bug fixes (`B1`–`B6`) in `CHANGELOG.md` (`## Unreleased`) and `CLAUDE.md`.
  - Remember `tests/test_docs.py` conventions: never write bare lowercase words after `machinist ` unless they are registered subcommands, and keep all YAML snippets valid against `MachinistConfig`.

- [ ] **Step 2: Run documentation drift tests**

Run: `uv run pytest tests/test_docs.py -v`
Expected: PASS (0 failures).

- [ ] **Step 3: Run full canonical verification gate**

Run: `bash scripts/verify.sh`
Expected: PASS — workflow drift clean, Ruff format/lint clean, mypy clean, full pytest suite with coverage passing, `uv build` + installed-package smoke checks passing.

- [ ] **Step 4: Commit**

```bash
git add docs/ README.md CHANGELOG.md CLAUDE.md
git commit -m "docs: document CLI parity contracts, harnesses discovery, and kaizen close"
```
