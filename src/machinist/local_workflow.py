"""Foreground local Task journey with explicit Approval and integration."""

from __future__ import annotations

import copy
import getpass
import re
import shlex
import time
from collections.abc import Callable
from contextlib import nullcontext
from datetime import UTC, datetime
from difflib import unified_diff
from pathlib import Path
from typing import Any

from machinist.cancellation import CancellationStore
from machinist.config import MachinistConfig
from machinist.criteria import check_spec_criteria
from machinist.diagnostics import (
    describe_hidden_characters,
    hidden_characters,
    sanitize_diagnostic,
)
from machinist.dispatch import TaskDispatcher
from machinist.evidence import TaskEvidence
from machinist.integration_queue import (
    IntegrationConflictError,
    IntegrationGateFailedError,
    IntegrationLock,
    QueueDrainResult,
    rebase_and_reverify,
)
from machinist.lifecycle import (
    LifecycleError,
    Phase,
    RunRecord,
    RunStatus,
    TaskLifecycle,
)
from machinist.local_artifacts import (
    extract_review_json,
    read_task_json_artifact,
    sync_run_ledger,
    task_artifact_dir,
    write_task_json_artifact,
)
from machinist.local_tasks import (
    LocalTask,
    LocalTaskError,
    LocalTaskStore,
    effective_base_sha,
)
from machinist.local_workspace import LocalWorkspace
from machinist.phases.execute import ExecutePhaseError
from machinist.phases.review import ReviewPhaseError
from machinist.process import run_supervised
from machinist.publication import ready_candidate
from machinist.rework import (
    ReworkPromptContext,
    extract_gate_failure_details,
    failure_fingerprint,
    is_rework_eligible_gate_failure,
    rework_branch_name,
)
from machinist.risk import evaluate_git_risk, format_risk_banner
from machinist.transitions import (
    LocalTransitionDecision,
    classify_local_task,
    local_fresh_execute_command,
    local_retry_command,
    with_pending_cancellation,
)
from machinist.visual_evidence import load_visual_evidence
from machinist.workspace import WorkspaceError

_MAX_REVISION_CHARS = 20_000
# Sections the Spec prompt asks for, in its order.
_SPEC_SECTIONS = (
    "Summary",
    "Requirements",
    "Proposed approach",
    "Risks",
    "Testing plan",
    "Out of scope",
    "Open questions",
)
_SPEC_HEADING = re.compile(r"^#{2,3}\s+(.+?)\s*#*\s*$")


def check_spec(text: str) -> dict[str, Any]:
    """Report an unfinished plan: unsettled open questions and missing sections.

    The implement prompt tells the Harness to stop where the Spec is silent, so
    approving a plan with open questions pays for work that will stall. The
    Harness also reads characters a terminal does not show, so the check counts
    them in the exact text. This is advisory: Approval stays available.
    """
    sections: dict[str, list[str]] = {}
    current: list[str] | None = None
    for line in text.splitlines():
        heading = _SPEC_HEADING.match(line)
        if heading:
            current = sections.setdefault(heading.group(1).strip().lower(), [])
        elif current is not None:
            current.append(line)
    body = "\n".join(sections.get("open questions", [])).strip()
    settled = body.lstrip("-* ").rstrip(".").strip().lower() in {"", "none", "n/a"}
    return {
        "open_questions": None if settled else body,
        "missing_sections": [
            name for name in _SPEC_SECTIONS if name.lower() not in sections
        ],
        "hidden_characters": hidden_characters(text),
        "criteria": check_spec_criteria(text),
    }


class LocalWorkflowError(Exception):
    """A local Task needs an explicit operator decision before proceeding."""


class LocalWorkflow:
    def __init__(
        self,
        config: MachinistConfig,
        *,
        repo_root: Path,
        harness_factory: Callable[[Phase, int], object] | None = None,
        store: LocalTaskStore | None = None,
        workspace: LocalWorkspace | None = None,
        test_runner: Callable[..., object] = run_supervised,
        progress: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self._progress = progress
        self._test_runner = test_runner
        self.repo_root = repo_root.resolve()
        self.store = store or LocalTaskStore(self.repo_root)
        self.workspace = workspace or LocalWorkspace(self.repo_root, config.workspace)
        if (
            self.store.repo_root != self.repo_root
            or self.workspace.repo_root != self.repo_root
        ):
            raise LocalWorkflowError(
                "local collaborators must belong to this repository"
            )
        runs = self.repo_root / ".machinist/runs/local"
        self.lifecycle = TaskLifecycle(runs, repo_root=self.repo_root)
        self.cancellation = CancellationStore(runs, repo_root=self.repo_root)
        self.dispatcher = TaskDispatcher(
            config,
            repo_root=self.repo_root,
            lifecycle=self.lifecycle,
            cancellation=self.cancellation,
            harness_factory=harness_factory,
            workspace_factory=lambda: self.workspace,
            test_runner=test_runner,
            progress=progress,
        )

    def start(
        self, title: str, body: str = "", *, source: dict[str, Any] | None = None
    ) -> LocalTask:
        """Record a local Task and produce its Spec; stop for exact-SHA Approval."""
        self._require_verification()
        task = self.create_task(title, body.strip(), source=source, require_clean=True)
        if self._progress is not None:
            self._progress(
                f"Created {task.id}. Recover with machinist status {task.id}."
            )
        with self.store.claim(task.id) as task:
            delivered = self.dispatcher.run_local_spec(task, store=self.store)
            self._sync_task_ledger(delivered)
            return delivered

    def create_task(
        self,
        title: str,
        body: str = "",
        *,
        source: dict[str, Any] | None = None,
        require_clean: bool = False,
    ) -> LocalTask:
        """Save the objective against committed HEAD without starting a Phase."""
        if not title.strip():
            raise LocalWorkflowError("a Task objective is required")
        base_branch = self._base_branch(require_clean=require_clean)
        try:
            base_sha = self.workspace.resolve_commit()
        except WorkspaceError as exc:
            raise LocalWorkflowError(
                f"A local Task needs a branch with an initial commit. {exc}"
            ) from exc
        return self.store.create(
            title.strip(),
            body or title.strip(),
            base_branch,
            base_sha,
            self.config.workspace.branch_prefix,
            source=source,
        )

    def _require_verification(self) -> None:
        if not any(gate.required for gate in self.config.resolved_verification_gates()):
            raise LocalWorkflowError(
                "configure a verification command before starting a local Task"
            )

    def require_clean_base(self) -> str:
        """Refuse a dirty or detached checkout before any local state is saved."""
        return self._base_branch(require_clean=True)

    def _base_branch(self, *, require_clean: bool) -> str:
        self.workspace.ensure_runtime_ignored()
        changed = self.workspace.changed_files(self.repo_root) if require_clean else []
        if changed:
            listed = ", ".join(changed[:5])
            more = f" and {len(changed) - 5} more" if len(changed) > 5 else ""
            raise LocalWorkflowError(
                f"Planning needs a clean committed checkout. Commit or stash changes in {listed}{more}."
            )
        base_branch = self.workspace.current_branch()
        if not base_branch:
            raise LocalWorkflowError("a local Task needs a checked-out base branch")
        return base_branch

    def approve(
        self,
        task_id: str | int,
        *,
        expected_sha: str,
        actor: str | None = None,
        capture_evidence: bool = False,
    ) -> LocalTask:
        """Approve the displayed immutable Spec, then execute and review locally."""
        with self.store.claim(task_id) as task:
            self._refuse_abandoned(task)
            spec = self.lifecycle.record(task.number, Phase.SPEC)
            if (
                task.spec_sha is None
                or expected_sha != task.spec_sha
                or spec is None
                or spec.status is not RunStatus.SUCCEEDED
                or spec.evidence.get("spec_sha") != task.spec_sha
            ):
                raise LocalWorkflowError(
                    "Spec changed or does not match successful Spec Evidence"
                )
            # Once complete, repeated Approval is an idempotent continuation.
            expected_branch = (
                task.candidate_sha if self._executed(task) else task.spec_sha
            )
            if self.workspace.branch_sha(task.branch) != expected_branch:
                raise LocalWorkflowError("Spec branch changed; refusing stale Approval")
            self._refuse_needs_human(task)
            self._refuse_pending_cancellation(task)
            task = self.store.update(
                task,
                approval={
                    "repository": task.repository,
                    "task_id": task.id,
                    "spec_sha": task.spec_sha,
                    "actor": actor or getpass.getuser(),
                    "approved_at": datetime.now(UTC).isoformat(),
                },
                amendment_restore=None,
            )
            return self._continue(task, capture_evidence=capture_evidence)

    def continue_task(
        self, task_id: str | int, *, capture_evidence: bool = False
    ) -> LocalTask:
        with self.store.claim(task_id) as task:
            return self._continue(task, capture_evidence=capture_evidence)

    def _continue(
        self,
        task: LocalTask,
        *,
        resume: bool = False,
        capture_evidence: bool = False,
        force_execute: bool = False,
        expected_branch_override: str | None = None,
    ) -> LocalTask:
        self._refuse_abandoned(task)
        spec = self.lifecycle.record(task.number, Phase.SPEC)
        if task.spec_sha is None and spec is None:
            self._require_verification()
            self.require_clean_base()
            if self._progress is not None:
                self._progress(
                    f"Planning {task.id} from saved commit {task.base_sha[:12]} using your Harness."
                )
                hidden = hidden_characters(f"{task.title}\n{task.body}")
                if hidden:
                    self._progress(
                        f"The Harness reads hidden text as written. Found {describe_hidden_characters(hidden)}."
                    )
        if (
            task.spec_sha is None
            or spec is None
            or spec.status is not RunStatus.SUCCEEDED
            or spec.evidence.get("spec_sha") != task.spec_sha
        ):
            task = self.dispatcher.run_local_spec(task, store=self.store)
            self._sync_task_ledger(task)
            if not self._approved(task):
                return task
        if not self._approved(task):
            raise LocalWorkflowError(
                f"Approval required: inspect the Spec, then run machinist approve "
                f"{task.id} --spec-sha {task.spec_sha}"
            )
        self._refuse_needs_human(task)

        rework_cfg = self.config.rework
        if rework_cfg.max_rounds == 0:
            if force_execute or not self._executed(task):
                task = self.dispatcher.run_local_execute(
                    task,
                    store=self.store,
                    resume=resume,
                    rework_round=(
                        self._next_rework_round_number(task, force_execute=True)
                        if force_execute
                        else 1
                    ),
                    repeat_succeeded=force_execute,
                    expected_branch_override=expected_branch_override,
                )
                self._sync_task_ledger(task)
            review = self.lifecycle.record(task.number, Phase.REVIEW)
            if (
                review is None
                or review.status is not RunStatus.SUCCEEDED
                or review.evidence.get("reviewed_sha") != task.candidate_sha
            ):
                task = self.dispatcher.run_local_review(
                    task, store=self.store, capture_evidence=capture_evidence
                )
                self._sync_task_ledger(task)
            ready_candidate(task, self.workspace, self.lifecycle)
            return task

        return self._continue_with_rework(
            task,
            resume=resume,
            capture_evidence=capture_evidence,
            force_execute=force_execute,
            expected_branch_override=expected_branch_override,
        )

    def _continue_with_rework(
        self,
        task: LocalTask,
        *,
        resume: bool,
        capture_evidence: bool,
        force_execute: bool,
        expected_branch_override: str | None,
    ) -> LocalTask:
        rework_cfg = self.config.rework
        rework_rounds_used = 0
        previous_fingerprint: str | None = None
        round_branches: list[str] = []
        rework_context: ReworkPromptContext | None = None
        round_number = self._next_rework_round_number(task, force_execute=force_execute)
        first_iteration = True

        while True:
            need_execute = (
                rework_context is not None
                or (first_iteration and force_execute)
                or not self._executed(task)
            )
            if need_execute:
                try:
                    task = self.dispatcher.run_local_execute(
                        task,
                        store=self.store,
                        resume=resume and first_iteration and rework_context is None,
                        rework_context=rework_context,
                        rework_round=round_number,
                        preserve_failed_round=rework_cfg.trigger_on_gate_fail,
                        repeat_succeeded=(
                            rework_context is not None
                            or (first_iteration and force_execute)
                        ),
                        expected_branch_override=(
                            expected_branch_override
                            if first_iteration and rework_context is None
                            else None
                        ),
                    )
                    self._sync_task_ledger(task)
                except ExecutePhaseError as exc:
                    if not rework_cfg.trigger_on_gate_fail:
                        raise
                    task = self.store.get(task.id)
                    exec_rec = self.lifecycle.record(task.number, Phase.EXECUTE)
                    if exec_rec is None:
                        raise
                    exec_ev = TaskEvidence.load(exec_rec.evidence)
                    failed_sha = exec_ev.rework_failed_sha
                    v_report = exec_ev.verification_report
                    if (
                        failed_sha is None
                        or not isinstance(v_report, dict)
                        or not is_rework_eligible_gate_failure(v_report)
                    ):
                        raise
                    round_branch = exec_ev.rework_branch or rework_branch_name(
                        self.config.workspace.branch_prefix, task.id, round_number
                    )
                    if round_branch not in round_branches:
                        round_branches.append(round_branch)
                    failing_gates, gate_tail = extract_gate_failure_details(v_report)
                    fp = exec_ev.rework_fingerprint or failure_fingerprint(
                        trigger="gate_fail", failing_gates=failing_gates
                    )
                    if (
                        rework_cfg.stop_on_repeat_failure
                        and previous_fingerprint is not None
                        and fp == previous_fingerprint
                    ):
                        return self._escalate_needs_human(
                            task,
                            reason="repeated_failure_signature",
                            summary=(
                                f"Round {round_number} repeated the exact same "
                                f"Verification gate failure: {exc}"
                            ),
                            rounds_used=rework_rounds_used,
                            round_branches=round_branches,
                            last_fingerprint=fp,
                        )
                    if rework_rounds_used >= rework_cfg.max_rounds:
                        return self._escalate_needs_human(
                            task,
                            reason="rework_round_cap_reached",
                            summary=(
                                f"Verification gate still failed after "
                                f"{rework_rounds_used} rework round(s): {exc}"
                            ),
                            rounds_used=rework_rounds_used,
                            round_branches=round_branches,
                            last_fingerprint=fp,
                        )
                    rework_rounds_used += 1
                    previous_fingerprint = fp
                    next_round = round_number + 1
                    diff_stat = self.workspace.product_diff_stat(
                        effective_base_sha(task), failed_sha
                    )
                    rework_context = ReworkPromptContext(
                        round_number=next_round,
                        trigger="gate_fail",
                        parent_sha=failed_sha,
                        round_branch=round_branch,
                        diff_stat=diff_stat,
                        gate_failure_tail=gate_tail,
                    )
                    if self._progress is not None:
                        self._progress(
                            f"{task.id}: Verification failed on round {round_number} "
                            f"(preserved at {round_branch}); starting fresh-session "
                            f"rework round {next_round} "
                            f"({rework_rounds_used}/{rework_cfg.max_rounds})."
                        )
                    self.lifecycle.retry(task.number, Phase.EXECUTE)
                    round_number = next_round
                    first_iteration = False
                    continue

            review_rec = self.lifecycle.record(task.number, Phase.REVIEW)
            if (
                review_rec is None
                or review_rec.status is not RunStatus.SUCCEEDED
                or review_rec.evidence.get("reviewed_sha") != task.candidate_sha
            ):
                try:
                    task = self.dispatcher.run_local_review(
                        task,
                        store=self.store,
                        capture_evidence=capture_evidence,
                        rework_round=round_number,
                    )
                    self._sync_task_ledger(task)
                except ReviewPhaseError as exc:
                    task = self.store.get(task.id)
                    return self._escalate_needs_human(
                        task,
                        reason="review_parse_invalid",
                        summary=str(exc),
                        rounds_used=rework_rounds_used,
                        round_branches=round_branches,
                        last_fingerprint=previous_fingerprint,
                    )

            report = task.review_report if isinstance(task.review_report, dict) else {}
            verdict = report.get("verdict")
            if verdict == "NEEDS_HUMAN":
                overrides = report.get("override_reasons")
                reason = (
                    str(overrides[0])
                    if isinstance(overrides, list) and overrides
                    else "review_needs_human"
                )
                return self._escalate_needs_human(
                    task,
                    reason=reason,
                    summary=str(
                        report.get("summary")
                        or "Independent Review returned NEEDS_HUMAN."
                    ),
                    rounds_used=rework_rounds_used,
                    round_branches=round_branches,
                    last_fingerprint=previous_fingerprint,
                )

            if verdict == "FAIL" and rework_cfg.trigger_on_review_fail:
                assert task.candidate_sha is not None
                round_branch = rework_branch_name(
                    self.config.workspace.branch_prefix, task.id, round_number
                )
                self.workspace.retain_commit_ref(task.candidate_sha, round_branch)
                if round_branch not in round_branches:
                    round_branches.append(round_branch)

                raw_criteria = report.get("criteria")
                unmet = tuple(
                    dict(item)
                    for item in (raw_criteria or ())
                    if isinstance(item, dict) and item.get("met") is False
                )
                raw_findings = report.get("findings")
                findings = tuple(
                    dict(item)
                    for item in (raw_findings or ())
                    if isinstance(item, dict)
                )
                failing_ids = [
                    str(item["id"]) for item in unmet if isinstance(item.get("id"), str)
                ]
                fp = failure_fingerprint(
                    trigger="review_fail", failing_criterion_ids=failing_ids
                )
                if (
                    rework_cfg.stop_on_repeat_failure
                    and previous_fingerprint is not None
                    and fp == previous_fingerprint
                ):
                    return self._escalate_needs_human(
                        task,
                        reason="repeated_failure_signature",
                        summary=(
                            f"Round {round_number} repeated the exact same Review "
                            f"failure ({', '.join(failing_ids) or 'FAIL'})."
                        ),
                        rounds_used=rework_rounds_used,
                        round_branches=round_branches,
                        last_fingerprint=fp,
                    )
                if rework_rounds_used >= rework_cfg.max_rounds:
                    return self._escalate_needs_human(
                        task,
                        reason="rework_round_cap_reached",
                        summary=(
                            f"Review returned FAIL ({', '.join(failing_ids) or 'FAIL'}) "
                            f"after {rework_rounds_used} rework round(s)."
                        ),
                        rounds_used=rework_rounds_used,
                        round_branches=round_branches,
                        last_fingerprint=fp,
                    )
                rework_rounds_used += 1
                previous_fingerprint = fp
                next_round = round_number + 1
                diff_stat = self.workspace.product_diff_stat(
                    effective_base_sha(task), task.candidate_sha
                )
                rework_context = ReworkPromptContext(
                    round_number=next_round,
                    trigger="review_fail",
                    parent_sha=task.candidate_sha,
                    round_branch=round_branch,
                    diff_stat=diff_stat,
                    unmet_criteria=unmet,
                    findings=findings,
                    review_summary=(
                        str(report.get("summary"))
                        if isinstance(report.get("summary"), str)
                        else None
                    ),
                )
                if self._progress is not None:
                    self._progress(
                        f"{task.id}: Review returned FAIL on round {round_number} "
                        f"(preserved at {round_branch}); starting fresh-session "
                        f"rework round {next_round} "
                        f"({rework_rounds_used}/{rework_cfg.max_rounds})."
                    )
                round_number = next_round
                first_iteration = False
                continue

            if rework_rounds_used > 0 or task.rework is not None:
                task = self.store.update(
                    task,
                    rework={
                        "status": "recovered"
                        if rework_rounds_used > 0
                        else "completed",
                        "rounds_used": rework_rounds_used,
                        "max_rounds": rework_cfg.max_rounds,
                        "round_branches": list(round_branches),
                    },
                )
                self._sync_task_ledger(task)
            ready_candidate(task, self.workspace, self.lifecycle)
            return task

    def _next_rework_round_number(
        self, task: LocalTask, *, force_execute: bool = False
    ) -> int:
        existing_attempts = len(self.lifecycle.history(task.number, Phase.EXECUTE))
        candidate_round = max(1, existing_attempts + 1)
        # If Round 1 Execute already succeeded and we are only running Review now,
        # align with the latest Execute round rather than advancing early.
        if not force_execute and self._executed(task) and existing_attempts > 0:
            latest_exec = self.lifecycle.record(task.number, Phase.EXECUTE)
            if latest_exec is not None:
                ev_round = TaskEvidence.load(latest_exec.evidence).rework_round
                candidate_round = ev_round or existing_attempts
        while (force_execute or not self._executed(task)) and self.workspace.branch_sha(
            rework_branch_name(
                self.config.workspace.branch_prefix, task.id, candidate_round
            )
        ) is not None:
            candidate_round += 1
        return candidate_round

    def _escalate_needs_human(
        self,
        task: LocalTask,
        *,
        reason: str,
        summary: str,
        rounds_used: int,
        round_branches: list[str],
        last_fingerprint: str | None,
    ) -> LocalTask:
        retry_cmd = local_fresh_execute_command(task.id)
        rework_payload: dict[str, Any] = {
            "status": "needs_human",
            "reason": reason,
            "summary": summary,
            "rounds_used": rounds_used,
            "max_rounds": self.config.rework.max_rounds,
            "round_branches": list(round_branches),
            "retry_command": retry_cmd,
        }
        if last_fingerprint is not None:
            rework_payload["last_fingerprint"] = last_fingerprint
        task = self.store.update(task, rework=rework_payload)
        self._sync_task_ledger(task)
        if self._progress is not None:
            self._progress(
                f"{task.id}: escalated to needs_human ({reason}): {summary}\n"
                f"Next: {retry_cmd}"
            )
        return task

    @staticmethod
    def _refuse_abandoned(task: LocalTask) -> None:
        if isinstance(task.abandoned, dict):
            raise LocalWorkflowError(f"Task {task.id} was abandoned.")

    @staticmethod
    def _refuse_needs_human(task: LocalTask) -> None:
        if isinstance(task.rework, dict) and task.rework.get("status") == "needs_human":
            reason = str(task.rework.get("reason") or "needs_human")
            retry_cmd = str(
                task.rework.get("retry_command") or local_fresh_execute_command(task.id)
            )
            raise LocalWorkflowError(
                f"{task.id} is escalated to needs_human ({reason}); "
                f"ordinary continuation is blocked until explicit retry: {retry_cmd}"
            )

    def revise(self, task_id: str | int, feedback: str) -> LocalTask:
        """Refine an initial saved Spec; keep history and require fresh Approval."""
        if (
            not feedback.strip()
            or "\x00" in feedback
            or len(feedback) > self.config.limits.max_issue_body_chars
        ):
            raise LocalWorkflowError(
                "revision feedback must be nonempty text without NUL bytes "
                f"and at most {self.config.limits.max_issue_body_chars} characters"
            )
        with self.store.claim(task_id) as task:
            self._refuse_abandoned(task)
            self._refuse_pending_cancellation(task)
            if task.candidate_sha or any(
                self.lifecycle.record(task.number, phase)
                or self.lifecycle.history(task.number, phase)
                for phase in (Phase.EXECUTE, Phase.REVIEW)
            ):
                raise LocalWorkflowError(
                    "implementation has started; use explicit retry for failed work "
                    "or amend a completed candidate"
                )
            if task.approval is not None:
                raise LocalWorkflowError(
                    "Approval has already been recorded; continue or retry the approved work"
                )
            if task.integration is not None or task.publication is not None:
                raise LocalWorkflowError("delivery has started; create a new Task")
            if task.review_report is not None:
                raise LocalWorkflowError(
                    "Review already exists; use amend for a completed candidate"
                )
            spec = self.lifecycle.record(task.number, Phase.SPEC)
            if (
                not task.spec_sha
                or spec is None
                or spec.status is not RunStatus.SUCCEEDED
                or spec.evidence.get("spec_sha") != task.spec_sha
            ):
                raise LocalWorkflowError(
                    "revision needs a saved successful Spec; continue or explicitly retry Spec first"
                )
            if self.workspace.branch_sha(task.branch) != task.spec_sha:
                raise LocalWorkflowError("Spec branch changed; refusing revision")
            # Intent and Approval invalidation are durable before any model call.
            # The old commit remains the exact input and expected ref for recovery.
            task = self.store.update(
                task,
                feedback=feedback.strip(),
                spec_base_sha=task.spec_sha,
                spec_sha=None,
                approval=None,
                review_report=None,
                risk_report=None,
                rework=None,
            )
            delivered = self.dispatcher.run_local_spec(
                task, store=self.store, revise=True
            )
            self._sync_task_ledger(delivered)
            return delivered

    def amend(self, task_id: str | int, feedback: str) -> LocalTask:
        if not feedback.strip():
            raise LocalWorkflowError("amendment feedback must not be empty")
        with self.store.claim(task_id) as task:
            self._refuse_abandoned(task)
            self._refuse_pending_cancellation(task)
            ready_candidate(task, self.workspace, self.lifecycle)
            if task.integration is not None:
                if task.integration.get("observed_sha") or not self._base_unmoved(task):
                    raise LocalWorkflowError(
                        "Task integration has started; create a new Task from the current base"
                    )
                # Intent saved by a refused integration that never moved the base.
                task = self.store.update(task, integration=None)
            if task.publication and task.publication.get("stage") == "publishing":
                raise LocalWorkflowError(
                    "finish or reconcile pending publication before amendment"
                )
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
            task = self.store.update(
                task,
                feedback=feedback.strip(),
                spec_base_sha=task.candidate_sha,
                spec_sha=None,
                approval=None,
                review_report=None,
                risk_report=None,
                rework=None,
                amendment_restore=amendment_restore,
            )
            delivered = self.dispatcher.run_local_spec(
                task, store=self.store, revise=True
            )
            self._sync_task_ledger(delivered)
            return delivered

    @staticmethod
    def is_amendment_withdrawable(
        task: LocalTask,
        *,
        records: dict[Phase, RunRecord | None],
        claim_held: bool,
        branch_sha: str | None,
    ) -> bool:
        """Return True when an unapproved amendment can safely roll back."""
        if task.abandoned is not None or claim_held or task.approval is not None:
            return False
        if isinstance(task.publication, dict) and (
            task.publication.get("stage") == "publishing"
        ):
            return False
        restore = task.amendment_restore
        if (
            not isinstance(restore, dict)
            or not isinstance(task.candidate_sha, str)
            or not isinstance(restore.get("spec_sha"), str)
            or restore.get("candidate_sha") != task.candidate_sha
            or task.spec_base_sha != task.candidate_sha
        ):
            return False
        restore_spec_sha = restore["spec_sha"]
        execute = records.get(Phase.EXECUTE)
        review = records.get(Phase.REVIEW)
        if (
            execute is None
            or execute.status is not RunStatus.SUCCEEDED
            or execute.evidence.get("implementation_sha") != task.candidate_sha
            or execute.evidence.get("approved_sha") != restore_spec_sha
        ):
            return False
        if (
            review is None
            or review.status is not RunStatus.SUCCEEDED
            or review.evidence.get("reviewed_sha") != task.candidate_sha
        ):
            return False
        if task.spec_sha is not None:
            return branch_sha == task.spec_sha
        return branch_sha == task.candidate_sha

    def withdraw_amendment(self, task_id: str | int) -> dict[str, Any]:
        """Withdraw an unapproved amendment and restore the prior reviewed candidate."""
        with self.store.claim(task_id) as task:
            self._refuse_abandoned(task)
            if self.lifecycle.claim_held(task.number):
                raise LocalWorkflowError(
                    f"Task {task.id} has an active Claim; cancel or wait for it first."
                )
            restore = task.amendment_restore
            if not isinstance(restore, dict):
                raise LocalWorkflowError(
                    f"{task.id} has no unapproved amendment to withdraw."
                )
            if task.approval is not None:
                raise LocalWorkflowError(
                    f"{task.id} amendment has already been approved and cannot be withdrawn."
                )
            if isinstance(task.publication, dict) and (
                task.publication.get("stage") == "publishing"
            ):
                raise LocalWorkflowError(
                    f"finish or reconcile pending publication before withdrawing {task.id} amendment"
                )
            records = {
                phase: self.lifecycle.record(task.number, phase) for phase in Phase
            }
            branch_sha = self.workspace.branch_sha(task.branch)
            if task.spec_sha is None and branch_sha != task.candidate_sha:
                raise LocalWorkflowError(
                    f"{task.id} branch moved before amendment Spec was recorded; "
                    f"run 'machinist retry {task.id} --phase spec' or inspect "
                    f"'{task.branch}' before withdrawing."
                )
            if task.spec_sha is not None and branch_sha != task.spec_sha:
                raise LocalWorkflowError(
                    f"candidate branch changed since amendment Spec for {task.id}; "
                    f"run 'git log --oneline {task.branch}' or "
                    f"'machinist retry {task.id} --phase spec' to inspect before withdrawing."
                )
            if not self.is_amendment_withdrawable(
                task,
                records=records,
                claim_held=False,
                branch_sha=branch_sha,
            ):
                raise LocalWorkflowError(
                    f"{task.id} cannot withdraw this amendment because the prior "
                    "reviewed candidate Evidence no longer matches."
                )
            restore_spec_sha = restore["spec_sha"]
            candidate_sha = task.candidate_sha
            assert isinstance(restore_spec_sha, str) and isinstance(candidate_sha, str)
            spec_record = records[Phase.SPEC]
            needs_spec_restore = (
                spec_record is None
                or spec_record.status is not RunStatus.SUCCEEDED
                or spec_record.evidence.get("spec_sha") != restore_spec_sha
            )
            if needs_spec_restore and not any(
                item.status is RunStatus.SUCCEEDED
                and item.evidence.get("spec_sha") == restore_spec_sha
                for item in self.lifecycle.history(task.number, Phase.SPEC)
            ):
                raise LocalWorkflowError(
                    f"{task.id} cannot restore prior Spec attempt {restore_spec_sha[:12]}; "
                    f"run 'machinist retry {task.id} --phase spec' instead."
                )
            if task.spec_sha is not None and task.spec_sha != candidate_sha:
                try:
                    self.workspace.reset_branch_cas(
                        task.branch,
                        new_sha=candidate_sha,
                        expected_sha=task.spec_sha,
                    )
                except WorkspaceError as exc:
                    raise LocalWorkflowError(
                        f"candidate branch changed since amendment Spec: {exc}"
                    ) from exc
            if needs_spec_restore:
                self.lifecycle.restore_succeeded_attempt(
                    task.number,
                    Phase.SPEC,
                    spec_sha=restore_spec_sha,
                    reason="amendment withdrawn",
                )
            restored = self.store.update(
                task,
                spec_sha=restore_spec_sha,
                spec_base_sha=restore.get("spec_base_sha"),
                approval=copy.deepcopy(restore.get("approval")),
                review_report=copy.deepcopy(restore.get("review_report")),
                risk_report=copy.deepcopy(restore.get("risk_report")),
                rework=copy.deepcopy(restore.get("rework")),
                feedback=restore.get("feedback"),
                integration=None,
                amendment_restore=None,
            )
            self.cancellation.clear(task.number)
            self._sync_task_ledger(restored)
            restored_status = self.status(restored.id)
            return {
                "schema_version": 1,
                "task_id": restored.id,
                "withdrawn": True,
                "restored_state": restored_status["state"],
                "spec_sha": restored.spec_sha,
                "candidate_sha": restored.candidate_sha,
            }

    def retry(
        self,
        task_id: str | int,
        *,
        phase: Phase,
        resume: bool = True,
        onto_head: bool = False,
    ) -> LocalTask:
        with self.store.claim(task_id) as task:
            self._refuse_abandoned(task)
            if onto_head:
                if phase is not Phase.EXECUTE:
                    raise LocalWorkflowError(
                        "--onto-head applies only to the Execute phase"
                    )
                if not task.spec_sha or not task.approval:
                    raise LocalWorkflowError(
                        f"{task.id} requires an approved Spec before retrying --onto-head"
                    )
                if task.integration and task.integration.get("observed_sha"):
                    raise LocalWorkflowError(
                        f"{task.id} is already integrated; create a new Task instead"
                    )
                base_branch = self.require_clean_base()
                if base_branch != task.base_branch:
                    raise LocalWorkflowError(
                        f"check out base branch {task.base_branch!r} before retrying --onto-head"
                    )
                new_base_sha = self.workspace.branch_sha(task.base_branch)
                if new_base_sha is None:
                    raise LocalWorkflowError(
                        f"base branch {task.base_branch!r} has no commit"
                    )
                spec_text = self.workspace.read_at_commit(
                    task.spec_sha,
                    f".machinist/specs/task-{task.number}-spec.md",
                    max_bytes=self.config.limits.max_spec_chars * 4,
                )
                expected_branch_sha = task.candidate_sha or task.spec_sha
                old_spec_sha = task.spec_sha
                replayed_spec_sha = self.workspace.replay_spec_onto(
                    task_number=task.number,
                    branch=task.branch,
                    expected_branch_sha=expected_branch_sha,
                    new_base_sha=new_base_sha,
                    spec_text=spec_text,
                )
                self.lifecycle.run(
                    task.number,
                    Phase.SPEC,
                    lambda claim: claim.checkpoint(
                        spec_sha=replayed_spec_sha,
                        local_task_id=task.id,
                        local_repository=task.repository,
                        local_delivery_completed=True,
                    ),
                    repeat_succeeded=True,
                )
                for retry_phase in (Phase.EXECUTE, Phase.REVIEW):
                    phase_rec = self.lifecycle.record(task.number, retry_phase)
                    if phase_rec is not None and phase_rec.status in {
                        RunStatus.FAILED,
                        RunStatus.CANCELLED,
                        RunStatus.ABANDONED,
                    }:
                        self.lifecycle.retry(task.number, retry_phase)
                self.cancellation.clear(task.number)
                task = self.store.update(
                    task,
                    spec_sha=replayed_spec_sha,
                    onto_base_sha=new_base_sha,
                    candidate_sha=None,
                    approval={
                        **task.approval,
                        "spec_sha": replayed_spec_sha,
                        "replayed_from_spec_sha": old_spec_sha,
                    },
                    integration=None,
                    rework=None,
                    review_report=None,
                    risk_report=None,
                )
                return self._continue(task, resume=False, force_execute=True)

            rework_needs_human = (
                isinstance(task.rework, dict)
                and task.rework.get("status") == "needs_human"
            )
            if rework_needs_human and phase is Phase.EXECUTE:
                for retry_phase in (Phase.EXECUTE, Phase.REVIEW):
                    phase_rec = self.lifecycle.record(task.number, retry_phase)
                    if phase_rec is not None and phase_rec.status in {
                        RunStatus.FAILED,
                        RunStatus.CANCELLED,
                        RunStatus.ABANDONED,
                    }:
                        self.lifecycle.retry(task.number, retry_phase)
                self.cancellation.clear(task.number)
                prior_branch = task.candidate_sha or task.spec_sha
                task = self.store.update(
                    task,
                    rework=None,
                    review_report=None,
                    risk_report=None,
                )
                return self._continue(
                    task,
                    resume=False,
                    force_execute=True,
                    expected_branch_override=prior_branch,
                )
            latest = self.lifecycle.latest(task.number)
            if latest is None or latest.status in {
                RunStatus.SUCCEEDED,
                RunStatus.RETRYABLE,
            }:
                raise LocalWorkflowError(self._nothing_to_retry(task, latest))
            if latest.phase is not phase:
                raise LocalWorkflowError(
                    f"{task.id} stopped in {latest.phase.value}, not {phase.value}. "
                    "Retry that Phase: "
                    f"{local_retry_command(task.id, latest.phase)}"
                )
            self.lifecycle.retry(task.number, phase)
            self.cancellation.clear(task.number)
            if rework_needs_human:
                task = self.store.update(
                    task,
                    rework=None,
                    review_report=None,
                    risk_report=None,
                )
            if phase is Phase.SPEC:
                delivered = self.dispatcher.run_local_spec(task, store=self.store)
                self._sync_task_ledger(delivered)
                return delivered
            return self._continue(task, resume=resume)

    def integrate(
        self,
        task_id: str | int,
        *,
        ack_elevated: bool = False,
        rebase: bool = False,
        confirm_elevated: Callable[[dict[str, Any]], bool] | None = None,
        _lock_held: bool = False,
    ) -> LocalTask:
        started_at = time.monotonic()
        lock_ctx = (
            nullcontext()
            if _lock_held
            else IntegrationLock(self.repo_root).acquire(task_id=str(task_id))
        )
        with lock_ctx, self.store.claim(task_id) as task:
            self._refuse_abandoned(task)
            candidate = ready_candidate(task, self.workspace, self.lifecycle)
            effective_base = effective_base_sha(task)
            risk = evaluate_git_risk(
                self.repo_root,
                self.workspace,
                base_sha=effective_base,
                spec_sha=task.spec_sha,
                candidate_sha=candidate,
                task_spec_path=f".machinist/specs/task-{task.number}-spec.md",
                policy=self.config.risk_policy,
            ).as_dict()
            if (
                risk["tier"] == "elevated"
                and self.config.risk_policy.require_elevated_ack
                and not ack_elevated
            ):
                if confirm_elevated is not None:
                    if not confirm_elevated(risk):
                        raise LocalWorkflowError(
                            f"Elevated-risk integration of {task.id} declined."
                        )
                    ack_elevated = True
                else:
                    flag_hint = (
                        f"machinist integrate {task.id} --rebase --ack-elevated"
                        if rebase
                        else f"machinist integrate {task.id} --ack-elevated"
                    )
                    raise LocalWorkflowError(
                        f"{format_risk_banner(risk)}. Elevated risk requires explicit "
                        f"acknowledgement: rerun '{flag_hint}'."
                    )

            actual_base = self.workspace.branch_sha(task.base_branch)
            if actual_base not in (effective_base, candidate):
                if not rebase:
                    raise LocalWorkflowError(
                        self._moved_base_message(task, actual_base)
                    )
                if actual_base is None:
                    raise LocalWorkflowError(
                        f"base branch {task.base_branch!r} has no commit to rebase onto"
                    )
                return self._integrate_rebased(
                    task,
                    candidate=candidate,
                    old_base_sha=effective_base,
                    new_base_sha=actual_base,
                    ack_elevated=ack_elevated,
                    started_at=started_at,
                    confirm_elevated=confirm_elevated,
                )

            intent = {
                "base_branch": task.base_branch,
                "base_sha": effective_base,
                "candidate_sha": candidate,
            }
            if (
                task.integration is not None
                and task.integration.get("status")
                not in {"needs_rebase", "integration_gate_failed"}
                and any(
                    task.integration.get(key) != value for key, value in intent.items()
                )
            ):
                raise LocalWorkflowError("integration intent changed")
            task = self.store.update(task, integration=intent)
            try:
                observed = self.workspace.integrate(
                    task.branch,
                    base_branch=task.base_branch,
                    expected_base_sha=effective_base,
                    expected_candidate_sha=candidate,
                )
            except WorkspaceError:
                # A refusal before the ref update integrated nothing. Dropping
                # the intent keeps amend available after the checkout is fixed.
                if self.workspace.branch_sha(task.base_branch) == effective_base:
                    self.store.update(task, integration=None)
                raise
            elapsed = round(max(0.0, time.monotonic() - started_at), 3)
            task = self.store.update(
                task,
                integration={
                    **intent,
                    "status": "integrated",
                    "reverified_base_sha": effective_base,
                    "integrated_sha": observed,
                    "observed_sha": observed,
                    "duration_seconds": elapsed,
                },
                risk_report=risk,
            )
            write_task_json_artifact(self.repo_root, task.id, "risk.json", risk)
            self._sync_task_ledger(task, completed_at=task.updated_at)
            return task

    def _integrate_rebased(
        self,
        task: LocalTask,
        *,
        candidate: str,
        old_base_sha: str,
        new_base_sha: str,
        ack_elevated: bool,
        started_at: float,
        confirm_elevated: Callable[[dict[str, Any]], bool] | None = None,
    ) -> LocalTask:
        assert task.spec_sha is not None
        self.workspace.assert_clean_base_for_integration(task.base_branch, new_base_sha)
        expected_spec = self.workspace.read_at_commit(
            task.spec_sha,
            f".machinist/specs/task-{task.number}-spec.md",
            max_bytes=self.config.limits.max_spec_chars * 4,
        )
        try:
            rebased = rebase_and_reverify(
                repo_root=self.repo_root,
                workspace=self.workspace,
                config=self.config,
                task_id=task.id,
                task_number=task.number,
                old_base_sha=old_base_sha,
                new_base_sha=new_base_sha,
                candidate_sha=candidate,
                expected_spec=expected_spec,
                test_runner=self._test_runner,
                cancel_check=self.cancellation.check(task.number),
            )
        except IntegrationConflictError as exc:
            task = self.store.update(
                task,
                integration={
                    "status": "needs_rebase",
                    "base_branch": task.base_branch,
                    "base_sha": old_base_sha,
                    "target_base_sha": new_base_sha,
                    "candidate_sha": candidate,
                    "conflicting_paths": list(exc.conflicting_paths),
                },
            )
            self._sync_task_ledger(task)
            listed = ", ".join(exc.conflicting_paths) or "(unknown)"
            raise LocalWorkflowError(
                f"{task.id} rebase conflicted on: {listed}. Base checkout left "
                f"untouched. Re-implement onto current HEAD with: "
                f"machinist retry {task.id} --phase execute --onto-head"
            ) from exc
        except IntegrationGateFailedError as exc:
            task = self.store.update(
                task,
                integration={
                    "status": "integration_gate_failed",
                    "base_branch": task.base_branch,
                    "base_sha": old_base_sha,
                    "reverified_base_sha": new_base_sha,
                    "candidate_sha": candidate,
                    "rebased_sha": exc.rebased_sha,
                    "verification_report": exc.verification_report,
                    "log_dir": exc.log_dir,
                },
            )
            self._sync_task_ledger(task)
            raise LocalWorkflowError(
                f"{task.id}: {exc}. Base checkout left untouched. Re-implement "
                f"onto current HEAD with: "
                f"machinist retry {task.id} --phase execute --onto-head"
            ) from exc

        rebased_risk = evaluate_git_risk(
            self.repo_root,
            self.workspace,
            base_sha=new_base_sha,
            spec_sha=None,
            candidate_sha=rebased.rebased_sha,
            task_spec_path=f".machinist/specs/task-{task.number}-spec.md",
            policy=self.config.risk_policy,
        ).as_dict()
        if (
            rebased_risk["tier"] == "elevated"
            and self.config.risk_policy.require_elevated_ack
            and not ack_elevated
        ):
            if confirm_elevated is not None:
                if not confirm_elevated(rebased_risk):
                    raise LocalWorkflowError(
                        f"Elevated-risk integration of {task.id} declined."
                    )
            else:
                raise LocalWorkflowError(
                    f"{format_risk_banner(rebased_risk)}. Rebased diff is elevated "
                    f"risk and requires explicit acknowledgement: rerun "
                    f"'machinist integrate {task.id} --rebase --ack-elevated'."
                )

        intent = {
            "base_branch": task.base_branch,
            "base_sha": old_base_sha,
            "reverified_base_sha": new_base_sha,
            "candidate_sha": candidate,
            "rebased_sha": rebased.rebased_sha,
        }
        task = self.store.update(task, integration=intent)
        try:
            observed = self.workspace.integrate_commit(
                rebased.rebased_sha,
                base_branch=task.base_branch,
                expected_base_sha=new_base_sha,
            )
        except WorkspaceError:
            if self.workspace.branch_sha(task.base_branch) == new_base_sha:
                self.store.update(task, integration=None)
            raise
        elapsed = round(max(0.0, time.monotonic() - started_at), 3)
        task = self.store.update(
            task,
            integration={
                **intent,
                "status": "integrated",
                "integrated_sha": observed,
                "observed_sha": observed,
                "duration_seconds": elapsed,
            },
            risk_report=rebased_risk,
        )
        write_task_json_artifact(self.repo_root, task.id, "risk.json", rebased_risk)
        self._sync_task_ledger(task, completed_at=task.updated_at)
        return task

    def integrate_queue(
        self, *, ack_elevated: bool = False, keep_going: bool = False
    ) -> QueueDrainResult:
        """Drain all ``ready to integrate`` Tasks FIFO under ``integration.lock``."""
        with IntegrationLock(self.repo_root).acquire(task_id="queue"):
            ready_tasks = self._ready_tasks()
            ready_tasks.sort(
                key=lambda item: (
                    (
                        str(item.approval.get("approved_at"))
                        if isinstance(item.approval, dict)
                        and isinstance(item.approval.get("approved_at"), str)
                        else item.created_at
                    ),
                    item.number,
                )
            )

            integrated: list[str] = []
            skipped_elevated: list[tuple[str, str]] = []
            failed: list[tuple[str, str]] = []

            for task in ready_tasks:
                effective_base = effective_base_sha(task)
                if task.candidate_sha is None:
                    continue
                risk = evaluate_git_risk(
                    self.repo_root,
                    self.workspace,
                    base_sha=effective_base,
                    spec_sha=task.spec_sha,
                    candidate_sha=task.candidate_sha,
                    task_spec_path=f".machinist/specs/task-{task.number}-spec.md",
                    policy=self.config.risk_policy,
                ).as_dict()
                if risk["tier"] == "elevated" and not ack_elevated:
                    banner = format_risk_banner(risk)
                    skipped_elevated.append((task.id, banner))
                    if self._progress is not None:
                        self._progress(
                            f"Skipping {task.id} ({banner}); integrate manually "
                            f"with 'machinist integrate {task.id} --rebase --ack-elevated'."
                        )
                    continue
                try:
                    self.integrate(
                        task.id,
                        ack_elevated=ack_elevated,
                        rebase=True,
                        _lock_held=True,
                    )
                    integrated.append(task.id)
                    if self._progress is not None:
                        self._progress(f"Integrated {task.id}.")
                except (LocalWorkflowError, WorkspaceError) as exc:
                    failed.append((task.id, str(exc)))
                    if self._progress is not None:
                        self._progress(f"Failed to integrate {task.id}: {exc}")
                    if not keep_going:
                        break

            return QueueDrainResult(
                integrated=tuple(integrated),
                skipped_elevated=tuple(skipped_elevated),
                failed=tuple(failed),
            )

    @staticmethod
    def _nothing_to_retry(task: LocalTask, latest: RunRecord | None) -> str:
        if latest is None:
            return (
                f"{task.id} has no Phase attempt to retry. "
                f"Run 'machinist status {task.id}' for the next step"
            )
        if latest.status is RunStatus.RETRYABLE:
            return (
                f"{task.id} {latest.phase.value} is already marked for retry. "
                f"Run 'machinist continue {task.id}'"
            )
        return (
            f"{task.id} has no failed Phase to retry; its latest attempt, "
            f"{latest.phase.value}, succeeded. Run 'machinist status {task.id}' "
            "for the next step"
        )

    def _refuse_pending_cancellation(self, task: LocalTask) -> None:
        """Stop before recording Approval or starting a Spec the marker would cancel.

        revise and amend clear the saved Spec before their Phase starts, so a
        cancelled run would leave the Task without its plan or candidate.
        """
        pending = self.cancellation.get(task.number)
        if pending is not None:
            raise LocalWorkflowError(
                f"{task.id} has a pending cancellation: {pending.reason}. Clear it "
                f"first with machinist cancel {task.id} --clear"
            )

    def _base_unmoved(self, task: LocalTask) -> bool:
        return self.workspace.branch_sha(task.base_branch) == effective_base_sha(task)

    @staticmethod
    def _moved_base_message(task: LocalTask, actual_base: str | None) -> str:
        found = actual_base[:12] if actual_base else "no commit"
        expected = effective_base_sha(task)[:12]
        return (
            f"base branch {task.base_branch} moved since {task.id} started "
            f"(expected {expected}, found {found}), so the candidate "
            f"cannot fast-forward. To rebase and re-run Verification gates safely: "
            f"machinist integrate {task.id} --rebase. To take the reviewed change "
            f"yourself: git merge {task.branch}. To share it for review: "
            f"machinist publish {task.id} --provider github. To plan against "
            "the current base: machinist start OBJECTIVE"
        )

    def abandon(
        self,
        task_id: str | int,
        *,
        reason: str | None = None,
        clean: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Mark a local Task terminally abandoned without deleting Git branches."""
        if force and not clean:
            raise LocalWorkflowError("--force requires --clean")
        normalized_reason: str | None = None
        if reason is not None:
            if "\x00" in reason:
                raise LocalWorkflowError(
                    "abandonment reason must not contain NUL bytes"
                )
            trimmed = reason.strip()
            if len(trimmed) > 500:
                raise LocalWorkflowError(
                    "abandonment reason must be at most 500 characters"
                )
            normalized_reason = trimmed or None
        with self.store.claim(task_id) as task:
            if self.lifecycle.claim_held(task.number):
                raise LocalWorkflowError(
                    f"Task {task.id} has an active Claim; cancel or wait for it first."
                )
            if isinstance(task.abandoned, dict):
                raise LocalWorkflowError(f"Task {task.id} is already abandoned.")
            records = {
                phase: self.lifecycle.record(task.number, phase) for phase in Phase
            }
            decision = classify_local_task(task, records=records, claim_held=False)
            if decision.state == "integrated":
                raise LocalWorkflowError(
                    f"Task {task.id} is already integrated and cannot be abandoned."
                )
            if (
                isinstance(task.publication, dict)
                and task.publication.get("stage") == "publishing"
            ):
                raise LocalWorkflowError(
                    f"Task {task.id} has a publication in flight; finish or reconcile "
                    "it before abandoning."
                )
            if isinstance(task.integration, dict) and task.integration.get(
                "status"
            ) not in {"needs_rebase", "integration_gate_failed"}:
                raise LocalWorkflowError(
                    f"Task {task.id} has an integration in progress or already recorded; "
                    "reconcile it before abandoning."
                )
            if task.candidate_sha and (
                self.workspace.branch_sha(task.base_branch) == task.candidate_sha
                or self.workspace.is_ancestor(
                    task.candidate_sha, f"refs/heads/{task.base_branch}"
                )
            ):
                raise LocalWorkflowError(
                    f"Task {task.id} candidate is already on {task.base_branch} "
                    "and cannot be abandoned."
                )
            workshops: list[Path] = []
            if clean:
                workshops = self.workspace.list_task_workspaces(task.number)
                for ws in workshops:
                    self.workspace.check_removable_workspace(ws, force=force)
            abandoned_at = datetime.now(UTC).isoformat()
            abandoned_record = {
                "abandoned_at": abandoned_at,
                "previous_state": decision.state,
                "reason": normalized_reason,
            }
            task = self.store.update(
                task, abandoned=abandoned_record, amendment_restore=None
            )
            self.cancellation.clear(task.number)
            self._sync_task_ledger(task, completed_at=abandoned_at)
            cleaned: list[str] = []
            for ws in workshops:
                self.workspace.remove_workspace(ws, force=force)
                cleaned.append(str(ws))
            return {
                "schema_version": 1,
                "task_id": task.id,
                "state": "abandoned",
                "previous_state": decision.state,
                "reason": normalized_reason,
                "abandoned_at": abandoned_at,
                "cleaned_workshops": cleaned,
                "branch_preserved": task.branch,
            }

    def cancel(
        self,
        task_id: str | int,
        reason: str = "operator requested cancellation",
        *,
        clear: bool = False,
    ) -> object:
        # Cancellation must remain available while the foreground operation Claim is held.
        task = self.store.get(task_id)
        self._refuse_abandoned(task)
        return (
            self.cancellation.clear(task.number)
            if clear
            else self.cancellation.request(task.number, reason)
        )

    def _ready_tasks(self) -> list[LocalTask]:
        ready = []
        for task in self.store.list():
            if not task.candidate_sha or task.abandoned is not None:
                continue
            decision = classify_local_task(
                task,
                records={
                    phase: self.lifecycle.record(task.number, phase) for phase in Phase
                },
                claim_held=self.lifecycle.claim_held(task.number),
            )
            if decision.state == "ready to integrate":
                ready.append(task)
        return ready

    def open_candidates(self) -> list[str]:
        """Warn about waiting candidates without reading their plans or reports."""
        ready = self._ready_tasks()
        heads = self.workspace.branch_shas(task.branch for task in ready)
        return [
            task.id for task in ready if heads.get(task.branch) == task.candidate_sha
        ]

    def phase_running(self, task_id: str | int) -> bool:
        """True while some process holds this Task's Claim."""
        return self.lifecycle.claim_held(self.store.get(task_id).number)

    def status(self, task_id: str | int) -> dict[str, Any]:
        return self._status_snapshot(self.store.get(task_id))

    def statuses(self, *, summary: bool = False) -> list[dict[str, Any]]:
        """Take one read-only snapshot for the local list or portfolio."""
        tasks = self.store.list()
        heads = self.workspace.branch_shas(
            task.branch
            for task in tasks
            if task.abandoned is None and (task.spec_sha or task.candidate_sha)
        )
        specs = (
            None
            if summary
            else self.workspace.read_task_specs(
                {task.number: task.spec_sha for task in tasks if task.spec_sha},
                max_bytes=self.config.limits.max_spec_chars * 4,
            )
        )
        return [
            self._status_snapshot(task, heads=heads, summary=summary, specs=specs)
            for task in tasks
        ]

    def _status_snapshot(
        self,
        task: LocalTask,
        *,
        heads: dict[str, str] | None = None,
        summary: bool = False,
        specs: dict[int, str] | None = None,
    ) -> dict[str, Any]:
        records = {phase: self.lifecycle.record(task.number, phase) for phase in Phase}
        claim_held = self.lifecycle.claim_held(task.number)
        decision = classify_local_task(
            task,
            records=records,
            claim_held=claim_held,
            configured=bool(task.spec_sha or self.config.resolved_verification_gates()),
        )
        failure = self._failed_record(records)
        pending_cancel = self.cancellation.get(task.number)
        decision = with_pending_cancellation(
            decision,
            task.id,
            pending=pending_cancel is not None,
            claim_held=claim_held,
        )
        executed = self._matches_execute(task, records[Phase.EXECUTE])
        expected_ref = task.candidate_sha if executed else task.spec_sha
        check_branch = decision.state in {
            "awaiting approval",
            "approved",
            "ready to integrate",
        } and bool(expected_ref)
        check_withdraw = task.abandoned is None and isinstance(
            task.amendment_restore, dict
        )
        branch_sha = None
        if check_branch or check_withdraw:
            branch_sha = (
                self.workspace.branch_sha(task.branch)
                if heads is None
                else heads.get(task.branch)
            )
        if check_branch and branch_sha != expected_ref:
            # An integrated Task's change lives on its base branch, so a later
            # edit or deletion of the Task branch does not undo the outcome.
            decision = LocalTransitionDecision(
                "candidate changed", f"git log --oneline {task.branch}"
            )
        snapshot = {
            "id": task.id,
            "title": task.title,
            "state": decision.state,
            "progress": self._live_progress(records, claim_held=claim_held),
            "cancellation": {
                "reason": pending_cancel.reason,
                "requested_at": pending_cancel.requested_at,
            }
            if pending_cancel
            else None,
            "next_action": decision.next_action,
            "review": self._status_review(task, records[Phase.REVIEW]),
            "risk": self._status_risk(task) if executed else None,
            "error": failure.error if failure else None,
        }
        if summary:
            return snapshot

        amendment_withdrawable = self.is_amendment_withdrawable(
            task,
            records=records,
            claim_held=claim_held,
            branch_sha=branch_sha,
        )
        spec = None
        if task.spec_sha:
            spec = (
                specs[task.number]
                if specs is not None
                else self.workspace.read_at_commit(
                    task.spec_sha,
                    f".machinist/specs/task-{task.number}-spec.md",
                    max_bytes=self.config.limits.max_spec_chars * 4,
                )
            )
        visual_payload = load_visual_evidence(self.repo_root, task.id)
        ledger_path = task_artifact_dir(self.repo_root, task.id) / "run.json"
        return {
            **snapshot,
            "base_branch": task.base_branch,
            "base_sha": task.base_sha,
            "onto_base_sha": task.onto_base_sha,
            "branch": task.branch,
            "source": dict(task.source) if isinstance(task.source, dict) else None,
            "spec_sha": task.spec_sha,
            "candidate_sha": task.candidate_sha,
            "spec": spec,
            "spec_check": check_spec(spec) if spec is not None else None,
            "rework": dict(task.rework) if isinstance(task.rework, dict) else None,
            "visual_evidence": visual_payload,
            "run_ledger": str(ledger_path) if ledger_path.is_file() else None,
            "report": str(self.store.report_path(task)) if task.review_report else None,
            "publication": task.publication,
            "integration": task.integration,
            "abandoned": dict(task.abandoned)
            if isinstance(task.abandoned, dict)
            else None,
            "amendment_withdrawable": amendment_withdrawable,
            "log_dir": str(
                self.lifecycle.attempt_log_directory(
                    task.number, failure.phase, failure.attempt
                )
            )
            if failure
            else None,
            "spec_revision": self._spec_revision(task, records[Phase.SPEC]),
        }

    def _sync_task_ledger(
        self, task: LocalTask, *, completed_at: str | None = None
    ) -> None:
        spec_text = None
        if task.spec_sha:
            try:
                spec_text = self.workspace.read_at_commit(
                    task.spec_sha,
                    f".machinist/specs/task-{task.number}-spec.md",
                    max_bytes=self.config.limits.max_spec_chars * 4,
                )
            except WorkspaceError:
                spec_text = None
        sync_run_ledger(
            self.repo_root,
            task,
            lifecycle=self.lifecycle,
            spec_text=spec_text,
            completed_at=completed_at,
        )

    def _status_review(
        self, task: LocalTask, record: RunRecord | None
    ) -> dict[str, Any] | None:
        if (
            task.candidate_sha
            and isinstance(task.review_report, dict)
            and task.review_report.get("reviewed_sha") == task.candidate_sha
        ):
            extracted = extract_review_json(task.review_report)
            if extracted is not None:
                return extracted
        if record is not None and record.status is not RunStatus.SUCCEEDED:
            ev = TaskEvidence.load(record.evidence)
            if ev.review_parse_status == "invalid":
                try:
                    return read_task_json_artifact(
                        self.repo_root, task.id, "review.json"
                    )
                except LocalTaskError:
                    return None
        return None

    def _status_risk(self, task: LocalTask) -> dict[str, Any] | None:
        if not task.candidate_sha:
            return None
        if isinstance(task.risk_report, dict):
            return dict(task.risk_report)
        try:
            return evaluate_git_risk(
                self.repo_root,
                self.workspace,
                base_sha=effective_base_sha(task),
                spec_sha=task.spec_sha,
                candidate_sha=task.candidate_sha,
                task_spec_path=f".machinist/specs/task-{task.number}-spec.md",
                policy=self.config.risk_policy,
            ).as_dict()
        except WorkspaceError:
            return None

    def _spec_revision(
        self, task: LocalTask, record: RunRecord | None
    ) -> dict[str, Any] | None:
        if not task.spec_base_sha or not task.spec_sha or task.candidate_sha:
            return None
        path = f".machinist/specs/task-{task.number}-spec.md"
        result: dict[str, Any] = {
            "previous_sha": task.spec_base_sha,
            "current_sha": task.spec_sha,
            "text": None,
            "unchanged": False,
            "line_endings_only": False,
            "truncated": False,
            "command": shlex.join(
                [
                    "git",
                    "diff",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-color",
                    task.spec_base_sha,
                    task.spec_sha,
                    "--",
                    path,
                ]
            ),
            "error": None,
        }
        try:
            prior = any(
                attempt.status is RunStatus.SUCCEEDED
                and TaskEvidence.load(attempt.evidence).spec_sha == task.spec_base_sha
                for attempt in self.lifecycle.history(task.number, Phase.SPEC)
            )
            if (
                record is None
                or record.status is not RunStatus.SUCCEEDED
                or TaskEvidence.load(record.evidence).spec_sha != task.spec_sha
                or not prior
                or self.workspace.branch_sha(task.branch) != task.spec_sha
            ):
                raise WorkspaceError("saved Spec commits do not match current Evidence")
            texts = [
                self.workspace.read_at_commit(
                    sha, path, max_bytes=self.config.limits.max_spec_chars * 4
                )
                for sha in (task.spec_base_sha, task.spec_sha)
            ]
            # Compare raw text so redaction cannot turn a real change into
            # an unchanged-text receipt. Line-ending-only revisions stay out of
            # the unified diff: sanitizing CR bytes would display them as a
            # full rewrite of identical lines.
            if texts[0] != texts[1] and texts[0].splitlines() == texts[1].splitlines():
                result.update(
                    text=(
                        "Spec text differs only by line endings; "
                        "this revision still requires fresh Approval."
                    ),
                    unchanged=False,
                    line_endings_only=True,
                )
            else:
                lines = unified_diff(
                    texts[0].splitlines(keepends=True),
                    texts[1].splitlines(keepends=True),
                    fromfile=f"{task.spec_base_sha}/{path}",
                    tofile=f"{task.spec_sha}/{path}",
                )
                raw = "".join(
                    line
                    if line.endswith(("\n", "\r"))
                    else line + "\n\\ No newline at end of file\n"
                    for line in lines
                )
                sanitized = sanitize_diagnostic(raw, limit=len(raw))
                result.update(
                    text=sanitize_diagnostic(raw, limit=_MAX_REVISION_CHARS),
                    unchanged=texts[0] == texts[1],
                    truncated=len(sanitized) > _MAX_REVISION_CHARS,
                )
        except (WorkspaceError, LifecycleError, ValueError, OSError) as exc:
            result["error"] = sanitize_diagnostic(f"Spec comparison unavailable: {exc}")
        return result

    @staticmethod
    def _live_progress(
        records: dict[Phase, RunRecord | None], *, claim_held: bool
    ) -> dict[str, str | None] | None:
        """The live stage of a Phase this process or another one still owns."""
        if not claim_held:
            return None
        for phase in Phase:
            record = records.get(phase)
            if record is None or record.status is not RunStatus.RUNNING:
                continue
            evidence = TaskEvidence.load(record.evidence)
            if evidence.current_stage is None:
                return None
            return {
                "phase": phase.value,
                "stage": evidence.current_stage,
                "detail": evidence.progress_detail,
                "updated_at": evidence.last_progress_at,
            }
        return None

    @staticmethod
    def _failed_record(records: dict[Phase, RunRecord | None]) -> RunRecord | None:
        """The earliest Phase attempt that stopped with a recorded error, if any."""
        for phase in Phase:
            record = records.get(phase)
            if record and record.status is not RunStatus.SUCCEEDED and record.error:
                return record
        return None

    def _executed(self, task: LocalTask) -> bool:
        return self._matches_execute(
            task, self.lifecycle.record(task.number, Phase.EXECUTE)
        )

    @staticmethod
    def _matches_execute(task: LocalTask, record: RunRecord | None) -> bool:
        return bool(
            record
            and record.status is RunStatus.SUCCEEDED
            and record.evidence.get("approved_sha") == task.spec_sha
            and task.candidate_sha is not None
            and record.evidence.get("implementation_sha") == task.candidate_sha
        )

    @staticmethod
    def _approved(task: LocalTask) -> bool:
        return bool(
            task.spec_sha
            and task.approval
            and all(
                task.approval.get(key) == value
                for key, value in {
                    "repository": task.repository,
                    "task_id": task.id,
                    "spec_sha": task.spec_sha,
                }.items()
            )
        )
