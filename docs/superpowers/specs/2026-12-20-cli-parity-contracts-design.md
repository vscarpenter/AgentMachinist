# CLI Parity Contracts and Bug-Fix Pass (Track 1)

> [!IMPORTANT]
> **Historical design record.** Preserved implementation context, not current
> operating instructions. See [Getting Started](../../getting-started.md),
> [Architecture and lifecycle](../../architecture.md), and
> [Local workflow](../../local-workflow.md) for current behavior.

Status: Draft for review (Track 1 of 3: CLI Contract & Bug-Fix Pass → Mac App Full Local Parity → Cross-Surface Usability Pass).

---

## 1. Intent and Why

`AgentMachinist-Mac` (`v0.2.0`) is a strict thin client of the `machinist` CLI: every state read comes from CLI JSON and every mutation runs an argv-only `machinist` command. It never reads `.machinist/` internals as a source of truth and never reimplements controller logic.

Between `v0.22.0` and `v0.24.0`, `AgentMachinist` shipped Deterministic Factory Hardening Phases 1–6 (structured `AC-n` acceptance criteria & Review verdicts, `risk_policy` tripwires & `--ack-elevated`, visual evidence capture, bounded fresh-session rework & `needs_human`, serialized `integrate --rebase`/`--queue` & `retry --onto-head`, `stats`, and `kaizen`). A comprehensive cross-repo audit revealed two classes of CLI-side obstacles blocking clean full local parity in `AgentMachinist-Mac`:

1. **Six verified `HEAD` (`v0.24.0`) bugs** in the local workflow: a `config set --local` migration deadlock (`tests.command` ↔ `verification.gates`), five sites ignoring `onto_base_sha` after `retry --onto-head`, `inspect T1` failing on integrated Tasks whose branch was later deleted or moved, `status --local`/`--all` ignoring unconfigured or local Tasks, `reporting.py` undercounting rebased integrations, and interactive TTY elevated-risk prompting missing after a rebase escalates risk.
2. **Missing additive JSON contracts and local verbs** that would otherwise force `AgentMachinist-Mac` (and CLI scripts) to scrape human prose or read `.machinist/` files directly: `inspect --json` omits `0.24` sections (`rework`, `visual_evidence`, `integration`, `publication`, `rounds`, invalid-parse `review`), `doctor --local --json` omits fix hints and structured detected settings, `integrate --queue` and `clean` lack `--json`, plugin Harnesses cannot be discovered via CLI, `kaizen` has no `close` command, `config validate` has no `--local` mode, and `amend --feedback-file` rejects `-` stdin.

This track resolves all six bugs and lands the additive `v1` CLI contracts in `AgentMachinist` (`v0.25.0` target) so Track 2 (`AgentMachinist-Mac` full local parity) builds exclusively on clean, tested CLI JSON.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- Fix all 6 `HEAD` bugs in `AgentMachinist` with failing-first TDD contract tests.
- Enrich existing `schema_version: 1` JSON payloads (`inspect T1 --json`, `status --json`, `doctor --local --json`) strictly additively so `AgentMachinist-Mac` `v0.2.0` and existing scripts remain 100% compatible.
- Add missing `--json` outputs (`integrate [--queue] --json`, `clean --json`, `kaizen add --json`, `kaizen close --json`) and missing local commands/flags (`harnesses [--json]`, `kaizen close`, `config validate --local`, `amend --feedback-file -`).
- Update `CLAUDE.md`, `CHANGELOG.md`, `README.md`, and user docs (`docs/local-workflow.md`, `docs/getting-started.md`, `docs/harnesses.md`, `docs/operator-runbook.md`) so `tests/test_docs.py` and `bash scripts/verify.sh` pass cleanly.

### Non-Goals
- **No `schema_version: 2` or breaking renames.** Existing keys (`id` vs `task_id`, space vs `snake_case` state names) stay unchanged.
- **No Proposal U5 (`--json` receipts on all 8 foreground write commands).** Commands like `start` and `approve` run for minutes; clients still discover new Task IDs mid-run from streamed output and track state via `status --watch --json`.
- **No changes to legacy GitHub Actions workflows or `machinist.yaml` `version: 1` schema.**
- **No Track 3 ergonomics work in this track:** local `abandon` Task command, amendment withdrawal, pre-start `setup --local`, `start --body`/`--model`, and uniform positional/`--task` harmonization across all commands belong to Track 3.
- **No changes to `AgentMachinist-Mac` in this track** (handled in Track 2).

### Anti-Goals
- Never weaken any of the 9 Core Invariants in `CLAUDE.md` (Git custody, SHA-bound Approval, explicit retry, explicit human integration, leased pushes, single dispatcher, credential reduction, fail-closed Review validation).
- Never weaken `integrate --queue`'s batch safety rail: `--queue` must continue skipping elevated-risk Tasks unless `--ack-elevated` is explicitly passed.
- Never make `doctor --local` mutate the repository or execute project commands without `--run-gates` or `--fresh-workshop`.
- Never break `AgentMachinist-Mac` `v0.2.0` decoding (especially `TaskInspection`'s strict `schema_version == 1` check and required fields on `Review`, `Diff`, `TaskChanges`, `Verification`).

---

## 3. Constraints

- **Runtime & tooling:** Python 3.12–3.14, Pydantic >= 2.7, Click CLI, Hatchling build.
- **Offline tests only:** No network calls; fake Harnesses and `gh`/`glab` via injected runners; real Git tests in `tmp_path` with explicit Git identity (`user.useConfigOnly`) and `maintenance.auto=false` where `.git` is snapshotted.
- **Documentation drift gate:** `tests/test_docs.py` asserts every documented `machinist` subcommand and `--flag` exists in Click, every YAML block validates against `MachinistConfig`, and every file under `docs/superpowers/` carries the historical design record header.
- **Canonical verification gate:** `bash scripts/verify.sh` (workflow drift, Ruff format/lint, mypy, pytest with coverage, `uv build`, installed-package smoke checks) must pass.

---

## 4. Approaches Considered and Decision

Three approaches were evaluated and presented to the user:

1. **Approach 1 — Additive `v1` Contract & Bug-Fix Pass *(Selected)*:** Fix the 6 `HEAD` bugs, enrich existing `schema_version: 1` JSON payloads additively, and add targeted `--json` flags and local verbs (`integrate --queue --json`, `clean --json`, `harnesses --json`, `kaizen close`, `config validate --local`, `amend --feedback-file -`). Zero breaking changes to `AgentMachinist-Mac` `v0.2.0`, keeps the CLI diff cohesive and testable on Linux, and gives Track 2 clean JSON everywhere without prose scraping.
2. **Approach 2 — Minimal Bug-Fix Only:** Fix only the 6 bugs and let `AgentMachinist-Mac` stitch `status` + `inspect`, scrape `clean`/`doctor`/`integrate --queue` prose, and hardcode built-in Harnesses. Rejected because it weakens the Mac app's thin-client JSON contract and leaves `kaizen` without a close verb.
3. **Approach 3 — Full Protocol Overhaul (U5 + `schema_version: 2`):** Add write-command `--json` receipts and unify naming under `schema_version: 2`. Rejected because `AgentMachinist-Mac` `v0.2.0` refuses `schema_version != 1`, and foreground write commands still require streaming stdout discovery mid-run anyway.

**Decision:** Proceed with **Approach 1** (user approved on 2026-12-20).

---

## 5. Detailed Design

### Part A — Bug Fixes (`B1`–`B6`)

#### B1. Resolve `config set --local` deadlock (`tests.command` ↔ `verification.gates`)
- **Problem:** `machinist start` writes legacy `tests.command`. Later, `machinist config set verification.gates '[...]' --local` fails because `MachinistConfig` forbids setting both `tests.command` and `verification.gates`, while `machinist config set tests.command null --local` first fails because `_validate_local_config` requires at least one required verification gate.
- **Design (`src/machinist/local_config_cli.py`):**
  - Inside `_updated_configuration(dotted_key, value_text, ...)`:
    - When `dotted_key == "verification.gates"` and the parsed YAML value is a non-empty `list`, if `raw.get("tests")` is a `dict` containing `"command"`, clear `"command"` from `raw["tests"]` (and remove `"tests"` from `raw` if empty) before `MachinistConfig.model_validate(raw)` and `_validate_local_config`.
    - Symmetrically, when `dotted_key == "tests.command"` and the parsed YAML value is a non-empty `str`, if `raw.get("verification")` is a `dict` whose `"gates"` is empty or contains solely a single gate named `"legacy-tests"`, clear `"gates"` (and remove empty `"verification"` if no other keys) before validation. If `verification.gates` holds custom named gates, keep refusing with the validation error so a user cannot accidentally wipe multi-gate definitions.
    - Setting `verification.gates` to `[]` or an invalid structure still fails validation cleanly without modifying disk.
  - Keep mutual exclusivity between `rework.max_rounds > 0` and `verification.repair.max_attempts > 0` strict (do not silently disable one when setting the other; two sequential `config set` calls already work without deadlock).

#### B2. Use effective base (`onto_base_sha or base_sha`) everywhere after `retry --onto-head`
- **Problem:** After `machinist retry T1 --phase execute --onto-head`, commits live on `task.onto_base_sha`, not original `task.base_sha`. Five sites still pass `task.base_sha`, polluting risk evaluation, `task_changes`, PR diffstats, and before-screenshots with unrelated commits merged onto `main`.
- **Design:**
  - Add a shared helper `effective_base_sha(task: LocalTask) -> str` (returning `task.onto_base_sha or task.base_sha`) in `local_tasks.py` (or `local_workflow.py` imported by callers; `local_tasks.py` avoids circular imports).
  - Use `effective_base_sha(task)` in all 6 sites:
    1. `local_workflow.py` (`integrate` and `integrate_queue`, replacing inline `task.onto_base_sha or task.base_sha`)
    2. `local_workflow.py:_status_risk`
    3. `local_inspection.py:build_local_inspection` (`evaluate_git_risk`)
    4. `local_inspection.py:_exact_diffs` (`resolve_commit`, `task_refs`, and `task_changes["base_sha"]`)
    5. `publication.py:_render_body_for_task` (`product_diff_stat`)
    6. `phases/local.py:run_local_review` (`capture_visual_evidence`)
  - Top-level `status["base_sha"]` and `inspect["base_sha"]` continue to report the immutable original `task.base_sha` for historical traceability, while additive `onto_base_sha` reports `task.onto_base_sha` (`str | None`).

#### B3. Allow `inspect T1` on integrated Tasks (after branch deletion/move) and `needs_human` Tasks
- **Problem:**
  1. `local_workflow.status()` keeps an integrated Task in state `"integrated"` even after its Task branch (`agent/task-1`) is deleted or moved (`v0.22.0` fix), but `local_inspection.py` still checks `workspace.branch_sha(task.branch) != task.candidate_sha` unconditionally and degrades the Task to `"evidence unavailable"`.
  2. `build_local_inspection` (`local_inspection.py:140-142, 173-174`) calls `ready_candidate(task, workspace, lifecycle)` whenever `review is not None and not issues`. Because `ready_candidate` raises `PublicationError` when `task.rework["status"] == "needs_human"`, `inspect T1` currently crashes with `LocalInspectionError` on every `needs_human` Task escalated after a completed Review (`verdict == "NEEDS_HUMAN"`, `rework_round_cap_reached` on Review `FAIL`, or `repeated_failure_signature` on Review `FAIL`).
  3. When Round 1 produced a candidate (`task.candidate_sha` set) and a Round 2 rework Execute failed a gate and escalated to `needs_human`, `records[Phase.EXECUTE]` is `FAILED`, so `_bound_execute` returns `False` — wiping `verification` to `None` and adding a misleading `"Execute Evidence does not match this Spec and candidate."` issue instead of surfacing the failed Round 2 gate report.
- **Design (`src/machinist/local_inspection.py`):**
  - **Integrated Tasks (`decision.state == "integrated"`):**
    - Do not require `workspace.branch_sha(task.branch) == task.candidate_sha` at either the initial verification check (`~L122`) or the post-read consistency recheck (`~L168`).
    - Verify `workspace.resolve_commit(task.candidate_sha) == task.candidate_sha` (the reviewed candidate commit object still exists in Git). If missing, record an issue and degrade as before.
    - Skip the `ready_candidate(...)` branch-head assertion (`candidate["verified"]` and `candidate["reviewed"]` remain `True` when exact commits, verification report, and review report match).
    - *(Design call)* When `task.integration` records a rebased integration (`reverified_base_sha` and `rebased_sha`), evaluate `inspect["risk"]` on `(reverified_base_sha, rebased_sha)` (falling back to `task.risk_report` if the rebased commit cannot be diffed) so `inspect --json`, `status --json`, and `run.json` agree on the integrated Task's risk tier.
  - **Escalated `needs_human` Tasks (`decision.state == "needs_human"`):**
    - Exempt `decision.state == "needs_human"` from `ready_candidate(...)` so `inspect T1 [--json]` succeeds and returns `review`, `risk`, `diff`, `task_changes`, `verification`, and `rework`.
    - Keep `candidate["reviewed"] = False` for `needs_human` (because `candidate["reviewed"]` denotes delivery/amendment eligibility in `local_inspection.py` and in `AgentMachinist-Mac` `v0.2.0`'s `DecisionPolicy`).
    - *(Design call)* When `decision.state == "needs_human"` and `records[Phase.EXECUTE]` is `FAILED` with a `verification_report` matching `approved_sha == task.spec_sha`, preserve that failed Execute `verification` report in `inspect["verification"]` instead of wiping it to `None` or appending an unbound-Evidence mismatch issue.
  - For all other states (`awaiting approval`, `approved`, `ready to integrate`, etc.), keep the exact `workspace.branch_sha(task.branch)` and `ready_candidate` checks unchanged.

#### B4. Fix `status --local --json` (unconfigured) and `status --all --json` (local Tasks)
- **Problem:**
  1. In a clean repository with neither `machinist.yaml`, `.machinist/runs/local/config.yaml`, nor legacy `.machinist/runs/` files, `machinist status --local --json` bypasses the unconfigured branch (`cli.py:3174`) and emits an empty legacy `RunReport` JSON instead of `{"configured": false, "tasks": []}`.
  2. `machinist status --all --json` (`portfolio.py:290`) only reads legacy `.machinist/runs` and ignores `.machinist/runs/local`.
- **Design:**
  - **`status --local`** (`src/machinist/cli.py`):
    - Preserve existing legacy offline behavior whenever `machinist.yaml` exists OR `.machinist/runs` already contains legacy artifacts (so `test_cli.py`'s legacy offline `status --local` tests remain untouched).
    - When `local_only=True` and there is NO `.machinist/runs/local/config.yaml`, NO `machinist.yaml`, and NO legacy `.machinist/runs` directory/artifacts: treat as unconfigured local repo — emit `{"configured": false, "tasks": []}` for `--json`, or the standard `"No local Tasks..."` message for text.
  - **`status --all`** (`src/machinist/portfolio.py`, `src/machinist/cli.py`):
    - Keep `RepositoryStatus.report` (legacy `RunReport`) intact for backwards compatibility.
    - Add read-only local Task discovery to `RepositoryStatus`:
      - `local_configured: bool` (`(path / ".machinist/runs/local/config.yaml").is_file()`)
      - `local_tasks: tuple[dict[str, Any], ...]` (when `local_configured` is True, collect lightweight per-Task summaries `{"id", "title", "state", "next_action", "risk_tier"}` via `LocalTaskStore` + `LocalWorkflow.status()` without running Harnesses or mutating files; catch local errors into `local_error: str | None` so one corrupt repo never hides others).
    - *(Design call)* `RepositoryStatus.ok` becomes `self.error is None and self.local_error is None` so a corrupt local-only repo truthfully reports `"ok": false`; decouple `"error"` in `to_dict()` (`None if self.error is None else {"type": self.error_type, "message": self.error}`) from `self.ok`, and always emit `"local_configured"`, `"local_tasks"`, and `"local_error"` (`null` when healthy, matching `"error": null`). In plain-text `status --all`, render legacy `report` whenever `item.error is None` and render local Tasks or `local_error` independently so a local failure never hides a healthy legacy report (and vice versa).

#### B5. Count rebased local integrations in `reporting.py`
- **Problem:** `reporting.py:_local_delivery` checks `task.integration.get("observed_sha") == task.candidate_sha`, which is `False` when `integrate --rebase` sets `observed_sha == rebased_sha != candidate_sha`.
- **Design (`src/machinist/reporting.py`):**
  - Count a reviewed local Task as integrated when `isinstance(task.integration, dict)` and `task.integration.get("candidate_sha") == task.candidate_sha` AND either:
    - `task.integration.get("status") == "integrated"` and a 40-char `integrated_sha` or `observed_sha` is present, OR
    - legacy pre-0.24 shape (no `"status"` key) where `task.integration.get("observed_sha") == task.candidate_sha`.

#### B6. Interactive post-rebase elevated-risk confirmation on `integrate T1 --rebase`
- **Problem:** If a candidate is `standard` risk before rebase, `local_cli.py:883-899` does not prompt `click.confirm`; if rebasing onto a moved base causes post-rebase `evaluate_git_risk` to become `elevated` with `require_elevated_ack: True`, `workflow.integrate` raises an error even in an interactive TTY.
- **Design (`src/machinist/local_workflow.py`, `src/machinist/local_cli.py`):**
  - Add an optional `confirm_elevated: Callable[[dict[str, Any]], bool] | None = None` callback parameter to `LocalWorkflow.integrate(...)`.
  - When `require_elevated_ack` is `True`, `not ack_elevated`, and `post_risk["tier"] == "elevated"`:
    - If `confirm_elevated` is provided, call `confirm_elevated(post_risk)`. If it returns `True`, proceed with fast-forward; if `False`, leave base untouched and raise `LocalWorkflowError(f"Elevated-risk integration of {task.id} declined.")`.
    - If `confirm_elevated` is `None` (non-TTY / GUI / library calls), keep refusing with the exact `--ack-elevated` error message.
  - In `local_cli.py`, pass a TTY-only `click.confirm` callback when `stdin_is_interactive()` is `True`.
  - **Explicitly preserve `integrate --queue` safety rail:** `integrate --queue` continues to skip elevated-risk Tasks unless `--ack-elevated` is explicitly passed (documented as a batch safety default).

---

### Part B — Additive `v1` JSON Contracts & Missing Local Verbs (`C1`–`C7`)

#### C1. Enrich `inspect T1 --json` and `status --json` (`schema_version: 1`)
- **`inspect T1 --json` (`src/machinist/local_inspection.py`)** — add 8 strictly additive top-level keys (keep all 23 existing keys and `schema_version: 1` unchanged):
  1. `"onto_base_sha": task.onto_base_sha` (`str | None`)
  2. `"source"`: sanitized external issue provenance dict (`provider`, `host`, `repository`, `number`, `url`) or `None`
  3. `"approval"`: sanitized dict (`spec_sha`, `actor`, `approved_at`, optional `replayed_from_spec_sha`) or `None`
  4. `"rework"`: sanitized `task.rework` dict (`status`, `rounds_used`, `max_rounds`, `round_branches`, plus optional `reason`, `summary`, `retry_command`, `last_fingerprint`) or `None`
  5. `"visual_evidence"`: `load_visual_evidence(root, task.id)` manifest dict (same shape as `status --json`) or `None`
  6. `"integration"`: sanitized `task.integration` dict or `None` — preserves `status`, `base_branch`, `base_sha`, `target_base_sha`, `reverified_base_sha`, `candidate_sha`, `rebased_sha`, `integrated_sha`, `observed_sha`, `duration_seconds`, `conflicting_paths` (bounded to `_MAX_ITEMS`), `log_dir`, and projects any nested `verification_report` through the same bounded gate formatter used by `_verification` (instead of dumping unbounded raw gate logs)
  7. `"publication"`: sanitized `task.publication` dict or `None`
  8. `"rounds"`: bounded list (up to `_MAX_HISTORY`) from `local_artifacts._build_rounds(lifecycle, task)` (`round`, `implement_harness`, `review_harness`, `gate_status`, `failing_gates`, `review_verdict`, `failed_criteria`, `duration_seconds`)
- **Invalid-parse `review` in `inspect T1 --json`:**
  - Currently, when Review fails with `review_parse_status == "invalid"`, `inspect` returns `"review": None`.
  - Change `_exact_review` (or fallback in `build_local_inspection`) so that if `records[Phase.REVIEW]` is non-succeeded and `TaskEvidence.load(record.evidence).review_parse_status == "invalid"`, `inspect` reads `.machinist/runs/local/<task>/review.json` (matching `local_workflow._status_review`) and projects:
    ```json
    {
      "completed": false,
      "reviewed_sha": "<candidate_sha>",
      "summary": "<sanitized summary>",
      "findings": [],
      "finding_count": 0,
      "severity_counts": {"high": 0, "medium": 0, "low": 0},
      "high_findings": [],
      "verdict": "NEEDS_HUMAN",
      "criteria": [],
      "override_reasons": ["invalid_review_json"],
      "missing_criteria": [],
      "review_parse_status": "invalid"
    }
    ```
  - Note: all 4 required fields of `AgentMachinist-Mac` `v0.2.0`'s `TaskInspection.Review` (`completed`, `summary`, `findings`, `finding_count`) are present and typed identically, and `candidate["reviewed"]` stays `False`.
- **Human `inspect T1` text:** add concise, bounded summary lines for `Rework`, `Visual evidence` (paired/before/after counts + dir), and `Integration` (status, rebased SHA, conflicting paths, or post-rebase failed gates) when present.
- **`status --json` (`src/machinist/local_workflow.py`)** — add 2 strictly additive keys:
  1. `"onto_base_sha": task.onto_base_sha` (`str | None`)
  2. `"source"`: `dict(task.source)` if `isinstance(task.source, dict)` else `None`
  - Human `status T1` text: print a one-line `Visual evidence: <n> paired (<before> before, <after> after)` line when `visual_evidence` is present.

#### C2. Structured `doctor --local --json` (`fix_hint`, `detected`, always-on read-only `visual evidence`)
- **Per-check `fix_hint` (`src/machinist/doctor.py`, `src/machinist/local_doctor.py`):**
  - Add optional `fix_hint: str | None = None` field to `DoctorCheck` (or compute in `DoctorReport.to_dict()` using a stored hint resolver).
  - Better: attach `fix_hint: str | None = None` on `DoctorCheck` (sanitized like `detail`) and populate it automatically for every `FAIL` check via `local_fix_hint_for_check_name` (in `run_local_doctor`) or `fix_hint_for_check_name` (in `run_doctor`).
  - Include `"fix_hint": check.fix_hint` on every check dict in `DoctorReport.to_dict()` (additive key; `AgentMachinist-Mac` `v0.2.0` ignores unknown keys).
- **Structured top-level `"detected"` block on `run_local_doctor`:**
  - Add optional `detected: dict[str, Any] | None = None` field on `DoctorReport`; emit `"detected"` in `to_dict()` when non-`None` (so legacy `doctor --json` is unchanged unless needed, while `doctor --local --json` always includes `"detected"`):
    ```json
    "detected": {
      "config_source": "saved" | "discovered" | "root" | null,
      "harness": "claude-code" | null,
      "test_command": "uv run pytest" | null,
      "gates": [
        {"name": "legacy-tests", "command": "uv run pytest", "required": true}
      ],
      "screenshot_cmd": "scripts/capture.sh {output_dir}" | null
    }
    ```
  - `test_command` is populated when resolved gates consist of a single required gate (e.g. `legacy-tests` or single named gate) so first-task forms can prefill directly; `gates` always lists all resolved gates; `config_source` is `"saved"` when `.machinist/runs/local/config.yaml` exists, `"root"` when resolved from root `machinist.yaml`, `"discovered"` when auto-detected from project manifests/PATH, or `null` when config resolution failed (in which case `harness`/`test_command` still fill in best-effort manifest/PATH discovery if available, or `null`).
- **Read-only `visual evidence` probe:**
  - Move `probe_screenshot_command(config, root, which)` out of `if run_gates or fresh_workshop:` in `local_doctor.py:415` so it runs whenever `config.evidence.screenshot_cmd` is configured (it only resolves the executable on PATH and never runs the command).

#### C3. `integrate [--queue] --json`
- **Design (`src/machinist/local_cli.py`):**
  - Add `@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")` to `integrate`.
  - **With `--queue --json`:**
    - Suppress human progress lines (`progress=False` on `_workflow` so stdout is pure JSON).
    - Print `{"schema_version": 1, **result.as_dict()}` (keys: `schema_version`, `integrated`, `skipped_elevated`, `failed`).
    - If `result.failed` is non-empty, exit with code `1` (via `ctx.exit(1)`) **after** printing the valid JSON payload on stdout (matching `doctor --json` and `update-check --json` exit semantics, so callers always get structured per-task outcomes!).
    - Lock contention (`IntegrationLockError`) or usage errors keep existing error behavior (exit 1/2, message on stderr, empty stdout).
  - **With single-task `integrate T1 --json`:**
    - Suppress progress lines and print `workflow.status(task.id)` as JSON (`_render_status(..., as_json=True)`).
    - If `as_json` is `True` and `require_elevated_ack` triggers without `--ack-elevated`, skip interactive `click.confirm` (never corrupt stdout with a prompt!) and fail cleanly on stderr with the `--ack-elevated` hint.

#### C4. `clean --json`
- **Design (`src/machinist/cli.py`):**
  - Add `@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")` to `clean`.
  - **Read-only listing (`machinist clean --json`, no selector flags):**
    ```json
    {
      "schema_version": 1,
      "action": "list",
      "configured": true,
      "workspaces": [
        {"kind": "task", "id": "T1", "path": "/abs/path/to/workshop", "claimed": false}
      ],
      "removed": []
    }
    ```
    - `kind` is `"task"` or `"issue"`; `id` is `"T1"` (for local task), `"#7"` (for legacy issue), or `null` if unparsable; `claimed` reflects `local_lifecycle.claim_held` / `lifecycle.claim_held`.
    - Works cleanly even when zero workspaces exist (`"workspaces": [], "removed": []`).
    - *(Design call)* When neither `machinist.yaml` nor `.machinist/runs/local/config.yaml` exists inside a Git repository, read-only `machinist clean --json` (no `--task`, `--issue`, or `--all` selector) returns `{"schema_version": 1, "action": "list", "configured": false, "workspaces": [], "removed": []}` with exit code `0` (matching `status --json`, `stats --json`, and `kaizen list --json` for thin clients). Removal commands (`clean T1`, `clean --all`) and non-JSON `clean` keep raising `ConfigError` with exit `1` when unconfigured.
  - **Removal (`machinist clean T1 --json`, `machinist clean --issue 7 --json`, `machinist clean --all --json`):**
    - Emits `{"schema_version": 1, "action": "remove", "configured": true, "workspaces": [...targeted entries before removal or empty], "removed": [{"kind": ..., "id": ..., "path": ...}]}` (or `removed: []` when none found).
    - Active-Claim refusal or removal failure exits 1 with `Error: ...` on stderr and empty stdout.

#### C5. `harnesses [--json]` read-only discovery command
- **Design (`src/machinist/cli.py`, helper in `src/machinist/harness/__init__.py`):**
  - Add top-level command `machinist harnesses [--json]` (placed in the diagnostics/setup help group).
  - Calls `discover_harnesses()` and probes `shutil.which(adapter.default_command)` (read-only; never invokes any Harness binary).
  - Ordering: built-ins in canonical order (`claude-code`, `codex`, `opencode`, `pi`, `goose`) followed by healthy plugin adapters sorted alphabetically.
  - JSON payload:
    ```json
    {
      "schema_version": 1,
      "harnesses": [
        {
          "name": "claude-code",
          "display_name": "Claude Code",
          "builtin": true,
          "default_command": "claude",
          "executable_path": "/Users/dev/.local/bin/claude",
          "installed": true,
          "auto_select": true,
          "phases": ["spec", "execute", "review"],
          "spec_custody": "cli-enforced",
          "supports_ci_spec": true,
          "documentation_url": "https://..."
        }
      ],
      "plugin_failures": [
        {"entry_point": "broken", "value": "pkg:Cls", "message": "..."}
      ]
    }
    ```
  - Human output: compact readable list showing name, installed path (or `"not on PATH"`), built-in/plugin tag, phases, and any plugin failures.
  - `spec_custody` derives from `adapter.descriptor` (or adapter class metadata: `"cli-enforced"` for `claude-code`, `codex`, `pi`; `"advisory"` for `opencode`, `goose`, and plugins unless declared on `HarnessDescriptor`).

#### C6. `kaizen close` and `--json` on `kaizen add` / `kaizen close`
- **Design (`src/machinist/kaizen.py`, `src/machinist/local_cli.py`):**
  - **Stable 1-based entry index:**
    - Add `index: int` (1-based order across all entries in `.machinist/kaizen.md`, regardless of `--status` filter) to `KaizenEntry.as_dict()` in `kaizen list --json` and `kaizen add/close --json`.
  - **`machinist kaizen close`:**
    - Options:
      - `--index INT` (`click.IntRange(min=1)`): exact 1-based entry index from `kaizen list`.
      - `--task TEXT`: local Task ID (e.g. `T1`); mutually exclusive with `--index`.
      - `--station CHOICE`: optional filter alongside `--task` (rejected if used with `--index` or without `--task`).
      - `--json`: emit `{"schema_version": 1, "path": "<path>", "entry": {...}}`.
    - Requires exactly one of `--index` or `--task`.
    - Resolution rules:
      - By `--index`: locate that entry; fail cleanly (`KaizenError`) if out of range or already `"closed"`.
      - By `--task` (and optional `--station`): match all `"open"` entries matching the filter. If 0 match, fail cleanly (noting if matching entries are already closed). If >1 match, fail cleanly listing their `--index` numbers and stations so the user picks one unambiguously.
    - Mutation safety: rewrites `.machinist/kaizen.md` via `write_managed_text` updating **only** the targeted entry's heading `(open)` → `(closed)` and `- **Status:** open` → `- **Status:** closed`, preserving all surrounding prose/formatting, without staging or touching the Git index.
  - **`machinist kaizen add --json`:**
    - Add `--json` flag emitting `{"schema_version": 1, "path": "<path>", "entry": {...}}` (with `"index"` set to the newly appended entry's 1-based index).
  - Plain-text `kaizen list`: prefix each line with `#<index>` (e.g. `#1 2026-12-12 — T1 [verify] (open): ...`) so CLI users can see the `--index` directly.

#### C7. `config validate --local` and `amend --feedback-file -`
- **`config validate --local` (`src/machinist/cli.py`, `src/machinist/local_config_cli.py`, `src/machinist/config_cli.py`):**
  - Add `@click.option("--local", "local_only", is_flag=True, help="Validate saved local configuration.")` to `config validate`.
  - Mutually exclusive with `--path` (`UsageError`).
  - Add a `validate_local_config(repo_root: Path) -> ConfigValidationResult` helper that reuses the exact existing `ConfigValidationResult` / `ConfigValidationError` / `ConfigValidationErrorKind` (`not_found` | `yaml` | `validation` | `io`) types so `--json` renders the exact same schema as `config validate --json`:
    ```json
    {
      "ok": false,
      "path": "/repo/.machinist/runs/local/config.yaml",
      "error": {
        "kind": "not_found" | "yaml" | "validation" | "io",
        "path": "/repo/.machinist/runs/local/config.yaml",
        "message": "..."
      }
    }
    ```
  - Validates both `MachinistConfig` schema AND `_validate_local_config` local workflow invariants, exiting `1` on failure.
  - *(Design call)* Pre-read failures under `--local --json` (invoked outside a Git repository, missing `.machinist/runs/local/config.yaml`, or unsafe symlink at `local_config_path`) map into `ConfigValidationResult(ok=False, ...)` (`kind`: `"not_found"` for absent config, `"io"` for symlink/unsafe path or non-Git directory) and emit valid JSON on stdout with exit `1`, matching how `config validate --json` already handles unreadable/missing files.
- **`amend --feedback-file -` (`src/machinist/cli.py`):**
  - Change `--feedback-file` option type from `click.Path(path_type=Path, exists=True, dir_okay=False)` to `str`.
  - When `feedback_file == "-"`: read bounded UTF-8 text from `sys.stdin` up to `MAX_FEEDBACK_FILE_BYTES` (rejecting empty/whitespace-only, NUL bytes, invalid UTF-8, or oversized input with the same error shapes as real files).
  - When `feedback_file != "-"`: pass `Path(feedback_file)` to existing `_read_feedback_file` (preserving `O_NOFOLLOW`, `S_ISREG`, and `MAX_FEEDBACK_FILE_BYTES` security checks; missing files raise `ClickException` cleanly).

---

## 6. What's Left to the Builder

- Exact helper decomposition and function signatures inside `local_inspection.py`, `local_doctor.py`, `local_config_cli.py`, `kaizen.py`, and `harness/__init__.py`, provided all public CLI flags, exit codes, and JSON shapes above are honored.
- Where `spec_custody` metadata lives on `Harness` / `HarnessDescriptor` (e.g. an optional field with default `"advisory"` on `HarnessDescriptor`, set to `"cli-enforced"` on `ClaudeCode`, `Codex`, and `Pi` so `harnesses --json` does not hardcode adapter names).
- Exact wording of human-readable text lines for `harnesses`, `kaizen close`, and new `inspect`/`status` summary lines, as long as they follow `CONTEXT.md` domain language and pass `tests/test_docs.py`.
- Ordering of commits and test organization across existing test modules (`tests/test_local_cli.py`, `tests/test_local_inspection.py`, `tests/test_local_doctor.py`, `tests/test_local_config_cli.py`, `tests/test_integration_queue.py`, `tests/test_kaizen.py`, `tests/test_harness.py`, `tests/test_reporting.py`, `tests/test_cli.py`, `tests/test_docs.py`).
- Release version bump (`0.25.0`) is **not** part of implementation unless explicitly requested later; update `CHANGELOG.md` under an `## Unreleased` heading (or target version if requested) and verify with `bash scripts/verify.sh`.
