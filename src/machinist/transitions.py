"""Canonical Phase and Task transition decisions.

Remote GitHub facts and durable local Task Run facts enter here as primitives.
Callers receive one state, ordering priority, optional dispatch Phase, and exact
operator action without interpreting status strings themselves.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING

from machinist.evidence import EvidenceError, TaskEvidence
from machinist.lifecycle import Phase, RunRecord, RunStatus

if TYPE_CHECKING:
    from machinist.local_tasks import LocalTask


@dataclass(frozen=True)
class LocalTransitionDecision:
    state: str
    next_action: str


def local_retry_command(
    task_id: str, phase: Phase, evidence: Mapping[str, object] | None = None
) -> str:
    """The explicit retry a stopped local Phase needs before it can rerun.

    Resuming Execute skips a completed Harness and reruns Verification on the
    same bytes, so it only helps when Verification never produced a failure.
    """
    command = f"machinist retry {task_id} --phase {phase.value}"
    if (
        phase is Phase.EXECUTE
        and evidence is not None
        and _resume_cannot_help(evidence)
    ):
        return local_fresh_execute_command(task_id)
    return command


def local_fresh_execute_command(task_id: str) -> str:
    """The Execute retry that provisions a new Workshop and reruns the Harness."""
    return f"machinist retry {task_id} --phase execute --fresh"


def _resume_cannot_help(evidence: Mapping[str, object]) -> bool:
    try:
        typed = TaskEvidence.load(dict(evidence))
    except EvidenceError:
        return True
    report = typed.verification_report
    return (
        typed.harness_completed
        and report is not None
        and report.get("success") is False
    )


def initial_spec_action(task_id: str, *, configured: bool) -> str:
    command = f"machinist continue {task_id}"
    return command if configured else f"machinist setup --local && {command}"


def classify_local_task(
    task: LocalTask,
    *,
    records: dict[Phase, RunRecord | None],
    claim_held: bool,
    configured: bool = True,
) -> LocalTransitionDecision:
    """Project the local delivery cycle without relying on forge state."""
    if isinstance(getattr(task, "abandoned", None), dict):
        return LocalTransitionDecision(
            "abandoned", "Task abandoned. History remains on disk."
        )

    def phase_state(phase: Phase) -> LocalTransitionDecision | None:
        record = records.get(phase)
        if record is None or record.status is RunStatus.SUCCEEDED:
            return None
        if record.status is RunStatus.RETRYABLE:
            return LocalTransitionDecision(
                f"{phase.value} retryable", f"machinist continue {task.id}"
            )
        state = classify_run(record, claim_held=claim_held).state.value
        if (
            phase is Phase.SPEC
            and record.status is RunStatus.FAILED
            and _baseline_failed(record.evidence)
        ):
            state = "baseline failed"
        action = (
            f"machinist cancel {task.id}"
            if claim_held
            else local_retry_command(task.id, phase, record.evidence)
        )
        return LocalTransitionDecision(state, action)

    pending = phase_state(Phase.SPEC)
    if pending:
        return pending
    if task.spec_sha is None:
        return LocalTransitionDecision(
            "awaiting spec", initial_spec_action(task.id, configured=configured)
        )
    if not task.approval or any(
        task.approval.get(key) != value
        for key, value in {
            "repository": task.repository,
            "task_id": task.id,
            "spec_sha": task.spec_sha,
        }.items()
    ):
        return LocalTransitionDecision(
            "awaiting approval",
            f"machinist approve {task.id} --spec-sha {task.spec_sha}",
        )
    rework_state = getattr(task, "rework", None)
    if (
        not claim_held
        and isinstance(rework_state, dict)
        and rework_state.get("status") == "needs_human"
    ):
        return LocalTransitionDecision(
            "needs_human",
            local_fresh_execute_command(task.id),
        )
    pending = phase_state(Phase.EXECUTE)
    if pending:
        return pending
    execute = records.get(Phase.EXECUTE)
    if (
        execute is None
        or execute.evidence.get("approved_sha") != task.spec_sha
        or not task.candidate_sha
        or execute.evidence.get("implementation_sha") != task.candidate_sha
    ):
        return LocalTransitionDecision("approved", f"machinist continue {task.id}")
    pending = phase_state(Phase.REVIEW)
    if pending:
        return pending
    review = records.get(Phase.REVIEW)
    if (
        review is None
        or review.evidence.get("reviewed_sha") != task.candidate_sha
        or not task.review_report
        or task.review_report.get("completed") is not True
        or task.review_report.get("reviewed_sha") != task.candidate_sha
    ):
        return LocalTransitionDecision(
            "awaiting review", f"machinist continue {task.id}"
        )
    if isinstance(task.integration, dict):
        integration_status = task.integration.get("status")
        if integration_status == "needs_rebase":
            return LocalTransitionDecision(
                "needs_rebase",
                f"machinist retry {task.id} --phase execute --onto-head",
            )
        if integration_status == "integration_gate_failed":
            return LocalTransitionDecision(
                "integration_gate_failed",
                f"machinist retry {task.id} --phase execute --onto-head",
            )
        if (
            integration_status == "integrated"
            and isinstance(
                task.integration.get("integrated_sha")
                or task.integration.get("observed_sha"),
                str,
            )
        ) or task.integration.get("observed_sha") == task.candidate_sha:
            return LocalTransitionDecision(
                "integrated", "Local integration complete. Publication is optional."
            )
    return LocalTransitionDecision(
        "ready to integrate", f"machinist integrate {task.id}"
    )


# Next actions that start a Phase without clearing a pending cancellation.
# retry clears the marker itself, so it is not listed.
_CANCELLABLE_ACTIONS = ("machinist approve ", "machinist continue ")


def with_pending_cancellation(
    decision: LocalTransitionDecision,
    task_id: str,
    *,
    pending: bool,
    claim_held: bool,
) -> LocalTransitionDecision:
    """Name the clear command when a saved cancellation would stop the next Phase.

    A cancellation requested while nothing runs stays pending and stops the
    next Phase at its first checkpoint, so approve or continue would fail.
    """
    if (
        pending
        and not claim_held
        and decision.next_action.startswith(_CANCELLABLE_ACTIONS)
    ):
        return LocalTransitionDecision(
            decision.state, f"machinist cancel {task_id} --clear"
        )
    return decision


def _baseline_failed(evidence: Mapping[str, object]) -> bool:
    """True when the Spec attempt stopped at baseline Verification, before any Harness."""
    report = evidence.get("baseline_report")
    if isinstance(report, dict) and report.get("success") is False:
        return True
    return bool(evidence.get("baseline_workshop_changes"))


class PipelineState(StrEnum):
    AWAITING_SPEC = "awaiting spec"
    AWAITING_APPROVAL = "awaiting approval"
    APPROVAL_PENDING = "approval pending"
    APPROVAL_STALE = "approval stale"
    APPROVED = "approved"
    AWAITING_REVIEW = "awaiting review"
    IN_REVIEW = "in review"
    SPEC_RUNNING = "spec running"
    SPEC_INTERRUPTED = "spec interrupted"
    SPEC_FAILED = "spec failed"
    SPEC_CANCELLED = "spec cancelled"
    SPEC_ABANDONED = "spec abandoned"
    SPEC_CLOSED = "spec closed"
    EXECUTE_RUNNING = "execute running"
    EXECUTE_INTERRUPTED = "execute interrupted"
    EXECUTE_FAILED = "execute failed"
    EXECUTE_CANCELLED = "execute cancelled"
    EXECUTE_ABANDONED = "execute abandoned"
    REVIEW_RUNNING = "review running"
    REVIEW_INTERRUPTED = "review interrupted"
    REVIEW_FAILED = "review failed"
    REVIEW_CANCELLED = "review cancelled"
    REVIEW_ABANDONED = "review abandoned"


@dataclass(frozen=True)
class TransitionDecision:
    state: PipelineState
    priority: int
    dispatch_phase: Phase | None = None
    next_action: str | None = None


@dataclass(frozen=True)
class RunDisposition:
    """Canonical operator-facing meaning of a Task Run projection."""

    display: str
    next_action: str | None


_DISPATCH_PHASE = {
    PipelineState.AWAITING_REVIEW: Phase.REVIEW,
    PipelineState.APPROVED: Phase.EXECUTE,
    PipelineState.AWAITING_SPEC: Phase.SPEC,
}
_RUN_STATES = {
    (Phase.SPEC, RunStatus.RUNNING): PipelineState.SPEC_RUNNING,
    (Phase.SPEC, RunStatus.FAILED): PipelineState.SPEC_FAILED,
    (Phase.SPEC, RunStatus.CANCELLED): PipelineState.SPEC_CANCELLED,
    (Phase.SPEC, RunStatus.ABANDONED): PipelineState.SPEC_ABANDONED,
    (Phase.EXECUTE, RunStatus.RUNNING): PipelineState.EXECUTE_RUNNING,
    (Phase.EXECUTE, RunStatus.FAILED): PipelineState.EXECUTE_FAILED,
    (Phase.EXECUTE, RunStatus.CANCELLED): PipelineState.EXECUTE_CANCELLED,
    (Phase.EXECUTE, RunStatus.ABANDONED): PipelineState.EXECUTE_ABANDONED,
    (Phase.REVIEW, RunStatus.RUNNING): PipelineState.REVIEW_RUNNING,
    (Phase.REVIEW, RunStatus.FAILED): PipelineState.REVIEW_FAILED,
    (Phase.REVIEW, RunStatus.CANCELLED): PipelineState.REVIEW_CANCELLED,
    (Phase.REVIEW, RunStatus.ABANDONED): PipelineState.REVIEW_ABANDONED,
}
_INTERRUPTED_STATES = {
    Phase.SPEC: PipelineState.SPEC_INTERRUPTED,
    Phase.EXECUTE: PipelineState.EXECUTE_INTERRUPTED,
    Phase.REVIEW: PipelineState.REVIEW_INTERRUPTED,
}
_RETRY_PHASE = {
    PipelineState.SPEC_INTERRUPTED: Phase.SPEC,
    PipelineState.SPEC_FAILED: Phase.SPEC,
    PipelineState.SPEC_CANCELLED: Phase.SPEC,
    PipelineState.SPEC_ABANDONED: Phase.SPEC,
    PipelineState.EXECUTE_INTERRUPTED: Phase.EXECUTE,
    PipelineState.EXECUTE_FAILED: Phase.EXECUTE,
    PipelineState.EXECUTE_CANCELLED: Phase.EXECUTE,
    PipelineState.EXECUTE_ABANDONED: Phase.EXECUTE,
    PipelineState.REVIEW_INTERRUPTED: Phase.REVIEW,
    PipelineState.REVIEW_FAILED: Phase.REVIEW,
    PipelineState.REVIEW_CANCELLED: Phase.REVIEW,
    PipelineState.REVIEW_ABANDONED: Phase.REVIEW,
}


def transition_for(
    state: PipelineState | str,
    *,
    issue: int | None = None,
    spec_source: str = "local",
) -> TransitionDecision:
    """Return canonical behavior for one pipeline state."""
    try:
        resolved = PipelineState(state)
    except ValueError as exc:
        raise ValueError(f"unknown pipeline state {state!r}") from exc
    dispatch_phase = _DISPATCH_PHASE.get(resolved)
    priority = _priority(resolved)
    action = _next_action(resolved, issue, spec_source=spec_source)
    return TransitionDecision(resolved, priority, dispatch_phase, action)


def classify_issue(
    record: RunRecord | None,
    *,
    claim_held: bool | None = None,
) -> TransitionDecision:
    """Classify one trigger-labeled Task with no open Task PR."""
    if record is None or record.status is RunStatus.RETRYABLE:
        return transition_for(PipelineState.AWAITING_SPEC, issue=_issue(record))
    if record.status is RunStatus.SUCCEEDED:
        return transition_for(PipelineState.SPEC_CLOSED, issue=record.issue)
    return classify_run(record, claim_held=claim_held)


def classify_pull_request(
    *,
    issue: int | None,
    is_draft: bool,
    labels: tuple[str, ...] | list[str],
    approved_label: str,
    approval_sha: str | None,
    head_sha: str,
    review_enabled: bool,
    execute_record: RunRecord | None = None,
    latest_record: RunRecord | None = None,
    claim_held: bool | None = None,
) -> TransitionDecision:
    """Classify one exact same-repository Task PR."""
    state = _remote_pr_state(
        is_draft=is_draft,
        labels=labels,
        approved_label=approved_label,
        approval_sha=approval_sha,
        head_sha=head_sha,
    )
    if _review_is_ready(
        review_enabled=review_enabled,
        is_draft=is_draft,
        head_sha=head_sha,
        execute_record=execute_record,
    ):
        state = PipelineState.AWAITING_REVIEW
    if latest_record is not None and latest_record.status in {
        RunStatus.RUNNING,
        RunStatus.FAILED,
        RunStatus.CANCELLED,
        RunStatus.ABANDONED,
    }:
        return classify_run(latest_record, claim_held=claim_held)
    return transition_for(state, issue=issue)


def classify_run(
    record: RunRecord,
    *,
    claim_held: bool | None = None,
) -> TransitionDecision:
    """Project an active or terminal Task Run into a pipeline decision."""
    state: PipelineState | None
    if record.status is RunStatus.RUNNING and claim_held is False:
        state = _INTERRUPTED_STATES[record.phase]
    else:
        state = _RUN_STATES.get((record.phase, record.status))
    if state is None:
        raise ValueError(
            f"Task Run {record.phase.value}/{record.status.value} has no pipeline state"
        )
    return transition_for(state, issue=record.issue)


def describe_run(
    record: RunRecord,
    *,
    claim_held: bool | None = None,
) -> RunDisposition:
    """Map persistence vocabulary to one stable operator-facing state."""
    if record.status is RunStatus.RETRYABLE:
        return _retryable_disposition(record)
    if record.status is RunStatus.SUCCEEDED:
        return _succeeded_disposition(record)

    decision = classify_run(record, claim_held=claim_held)
    if record.status is RunStatus.RUNNING and claim_held is not False:
        return _running_disposition(record, decision, claim_held)
    return RunDisposition(decision.state.value, decision.next_action)


def _retryable_disposition(record: RunRecord) -> RunDisposition:
    return RunDisposition(
        f"{record.phase.value} retryable", "machinist watch --once -v"
    )


def _succeeded_disposition(record: RunRecord) -> RunDisposition:
    action = (
        f"machinist approve --issue {record.issue}"
        if record.phase is Phase.SPEC
        else None
    )
    return RunDisposition(f"{record.phase.value} succeeded", action)


def _running_disposition(
    record: RunRecord,
    decision: TransitionDecision,
    claim_held: bool | None,
) -> RunDisposition:
    return RunDisposition(decision.state.value, f"machinist cancel {record.issue}")


def _remote_pr_state(
    *,
    is_draft: bool,
    labels: tuple[str, ...] | list[str],
    approved_label: str,
    approval_sha: str | None,
    head_sha: str,
) -> PipelineState:
    if not is_draft:
        return PipelineState.IN_REVIEW
    if approved_label not in labels:
        return PipelineState.AWAITING_APPROVAL
    if approval_sha is None:
        return PipelineState.APPROVAL_PENDING
    if approval_sha != head_sha:
        return PipelineState.APPROVAL_STALE
    return PipelineState.APPROVED


def _review_is_ready(
    *,
    review_enabled: bool,
    is_draft: bool,
    head_sha: str,
    execute_record: RunRecord | None,
) -> bool:
    return bool(
        review_enabled
        and is_draft
        and execute_record is not None
        and execute_record.status is RunStatus.SUCCEEDED
        and TaskEvidence.load(execute_record.evidence).pushed_sha == head_sha
    )


def _priority(state: PipelineState) -> int:
    if state is PipelineState.AWAITING_REVIEW:
        return 0
    if state is PipelineState.APPROVED:
        return 1
    if state is PipelineState.AWAITING_SPEC:
        return 2
    return 3


def _next_action(
    state: PipelineState, issue: int | None, *, spec_source: str
) -> str | None:
    if state is PipelineState.APPROVAL_PENDING or (
        state is PipelineState.AWAITING_SPEC and spec_source == "github-actions"
    ):
        return None if issue is None else f"machinist explain {issue}"
    if state in {PipelineState.AWAITING_SPEC, PipelineState.APPROVED}:
        return "machinist watch --once -v"
    if state in {
        PipelineState.AWAITING_APPROVAL,
        PipelineState.APPROVAL_STALE,
    }:
        return None if issue is None else f"machinist approve --issue {issue}"
    if state is PipelineState.AWAITING_REVIEW:
        return None if issue is None else f"machinist review {issue}"
    retry_phase = _RETRY_PHASE.get(state)
    if retry_phase is not None and issue is not None:
        return f"machinist retry {issue} --phase {retry_phase.value}"
    return None


def _issue(record: RunRecord | None) -> int | None:
    return None if record is None else record.issue
