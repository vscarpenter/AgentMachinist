"""Table-driven contracts for pipeline transition decisions."""

import pytest

from machinist.lifecycle import Phase, RunRecord, RunStatus
from machinist.transitions import (
    LocalTransitionDecision,
    PipelineState,
    classify_issue,
    classify_pull_request,
    transition_for,
    with_pending_cancellation,
)


def record(phase: Phase, status: RunStatus, *, evidence=None) -> RunRecord:
    return RunRecord(
        issue=42,
        phase=phase,
        status=status,
        attempt=1,
        started_at="2026-09-02T00:00:00+00:00",
        updated_at="2026-09-02T00:00:00+00:00",
        evidence=evidence or {},
    )


@pytest.mark.parametrize(
    ("state", "priority", "phase", "action"),
    [
        (PipelineState.AWAITING_REVIEW, 0, Phase.REVIEW, "machinist review 42"),
        (PipelineState.APPROVED, 1, Phase.EXECUTE, "machinist watch --once -v"),
        (PipelineState.AWAITING_SPEC, 2, Phase.SPEC, "machinist watch --once -v"),
        (PipelineState.AWAITING_APPROVAL, 3, None, "machinist approve --issue 42"),
        (PipelineState.APPROVAL_PENDING, 3, None, "machinist explain 42"),
        (PipelineState.SPEC_FAILED, 3, None, "machinist retry 42 --phase spec"),
        (PipelineState.IN_REVIEW, 3, None, None),
    ],
)
def test_transition_table_owns_priority_dispatch_and_next_action(
    state, priority, phase, action
):
    decision = transition_for(state, issue=42)

    assert decision.priority == priority
    assert decision.dispatch_phase is phase
    assert decision.next_action == action


def test_issue_transition_projects_retryable_back_to_awaiting_spec():
    decision = classify_issue(record(Phase.SPEC, RunStatus.RETRYABLE))

    assert decision.state is PipelineState.AWAITING_SPEC
    assert decision.dispatch_phase is Phase.SPEC


def test_hosted_spec_guidance_checks_progress_without_changing_dispatch():
    decision = transition_for(
        PipelineState.AWAITING_SPEC, issue=42, spec_source="github-actions"
    )

    assert decision.state is PipelineState.AWAITING_SPEC
    assert decision.priority == 2
    assert decision.dispatch_phase is Phase.SPEC
    assert decision.next_action == "machinist explain 42"


def test_hosted_guidance_does_not_change_local_execute_dispatch():
    decision = transition_for(
        PipelineState.APPROVED, issue=42, spec_source="github-actions"
    )

    assert decision.next_action == "machinist watch --once -v"
    assert decision.dispatch_phase is Phase.EXECUTE


@pytest.mark.parametrize(
    "state", [PipelineState.AWAITING_SPEC, PipelineState.APPROVAL_PENDING]
)
def test_waiting_guidance_does_not_invent_an_issue_number(state):
    decision = transition_for(state, spec_source="github-actions")

    assert decision.next_action is None


def test_issue_transition_distinguishes_running_from_interrupted_claim():
    active = classify_issue(record(Phase.SPEC, RunStatus.RUNNING), claim_held=True)
    interrupted = classify_issue(
        record(Phase.SPEC, RunStatus.RUNNING), claim_held=False
    )

    assert active.state is PipelineState.SPEC_RUNNING
    assert interrupted.state is PipelineState.SPEC_INTERRUPTED


def test_pull_request_transition_prioritizes_review_delivery_evidence():
    decision = classify_pull_request(
        issue=42,
        is_draft=True,
        labels=("machinist:approved",),
        approved_label="machinist:approved",
        approval_sha="a" * 40,
        head_sha="b" * 40,
        review_enabled=True,
        execute_record=record(
            Phase.EXECUTE,
            RunStatus.SUCCEEDED,
            evidence={"push_observed_sha": "b" * 40},
        ),
    )

    assert decision.state is PipelineState.AWAITING_REVIEW
    assert decision.dispatch_phase is Phase.REVIEW


def test_unknown_pipeline_state_fails_closed():
    with pytest.raises(ValueError, match="unknown pipeline state"):
        transition_for("mystery", issue=42)


@pytest.mark.parametrize(
    "status", [RunStatus.FAILED, RunStatus.CANCELLED, RunStatus.RUNNING]
)
def test_local_failed_phase_uses_explicit_local_retry_selector(tmp_path, status):
    from machinist.local_tasks import LocalTaskStore
    from machinist.transitions import classify_local_task

    store = LocalTaskStore(tmp_path)
    task = store.create("Intent", "Detailed intent", "main", "a" * 40, "agent/")
    decision = classify_local_task(
        task,
        records={Phase.SPEC: record(Phase.SPEC, status)},
        claim_held=False,
    )
    assert decision.next_action == "machinist retry --task T1 --phase spec"
    assert decision.state != "awaiting approval"


def test_local_stale_approval_always_displays_new_exact_sha(tmp_path):
    from machinist.local_tasks import LocalTaskStore
    from machinist.transitions import classify_local_task

    store = LocalTaskStore(tmp_path)
    task = store.create("Intent", "Detailed intent", "main", "a" * 40, "agent/")
    task = store.update(
        task,
        spec_sha="b" * 40,
        approval={
            "repository": task.repository,
            "task_id": task.id,
            "spec_sha": "a" * 40,
        },
    )
    decision = classify_local_task(
        task,
        records={Phase.SPEC: record(Phase.SPEC, RunStatus.SUCCEEDED)},
        claim_held=False,
    )
    assert decision.state == "awaiting approval"
    assert decision.next_action == f"machinist approve --task T1 --spec-sha {'b' * 40}"


def test_integrated_local_task_reports_completion_without_incomplete_command(tmp_path):
    from dataclasses import replace

    from machinist.local_tasks import LocalTaskStore
    from machinist.transitions import classify_local_task

    store = LocalTaskStore(tmp_path)
    task = store.create("Intent", "Detailed intent", "main", "a" * 40, "agent/")
    task = replace(
        task,
        spec_sha="b" * 40,
        candidate_sha="c" * 40,
        approval={
            "repository": task.repository,
            "task_id": task.id,
            "spec_sha": "b" * 40,
        },
        review_report={"completed": True, "reviewed_sha": "c" * 40},
        integration={"observed_sha": "c" * 40},
    )
    decision = classify_local_task(
        task,
        records={
            Phase.SPEC: record(Phase.SPEC, RunStatus.SUCCEEDED),
            Phase.EXECUTE: record(
                Phase.EXECUTE,
                RunStatus.SUCCEEDED,
                evidence={"approved_sha": "b" * 40, "implementation_sha": "c" * 40},
            ),
            Phase.REVIEW: record(
                Phase.REVIEW,
                RunStatus.SUCCEEDED,
                evidence={"reviewed_sha": "c" * 40},
            ),
        },
        claim_held=False,
    )

    assert decision.state == "integrated"
    assert (
        decision.next_action == "Local integration complete. Publication is optional."
    )


def _record(status, *, phase=Phase.SPEC):
    return RunRecord(
        issue=42,
        phase=phase,
        status=status,
        attempt=1,
        started_at="2026-09-03T00:00:00+00:00",
        updated_at="2026-09-03T00:01:00+00:00",
        evidence={},
    )


def test_run_disposition_carries_only_what_operators_see():
    from dataclasses import fields

    from machinist.transitions import RunDisposition

    assert [field.name for field in fields(RunDisposition)] == [
        "display",
        "next_action",
    ]


def test_describe_run_names_the_state_and_next_action():
    from machinist.transitions import describe_run

    retryable = describe_run(_record(RunStatus.RETRYABLE))
    assert retryable.display == "spec retryable"
    assert retryable.next_action == "machinist watch --once -v"

    succeeded = describe_run(_record(RunStatus.SUCCEEDED))
    assert succeeded.display == "spec succeeded"
    assert succeeded.next_action == "machinist approve --issue 42"

    executed = describe_run(_record(RunStatus.SUCCEEDED, phase=Phase.EXECUTE))
    assert executed.next_action is None


@pytest.mark.parametrize(
    "evidence",
    [
        {"baseline_report": {"success": False}},
        {
            "baseline_report": {"success": True},
            "baseline_workshop_changes": ["uv.lock"],
        },
    ],
)
def test_local_baseline_failure_is_named_and_keeps_the_retry_action(tmp_path, evidence):
    from machinist.local_tasks import LocalTaskStore
    from machinist.transitions import classify_local_task

    store = LocalTaskStore(tmp_path)
    task = store.create("Intent", "Detailed intent", "main", "a" * 40, "agent/")
    decision = classify_local_task(
        task,
        records={Phase.SPEC: record(Phase.SPEC, RunStatus.FAILED, evidence=evidence)},
        claim_held=False,
    )
    assert decision.state == "baseline failed"
    assert decision.next_action == "machinist retry --task T1 --phase spec"


def test_local_spec_failure_after_a_passing_baseline_stays_spec_failed(tmp_path):
    from machinist.local_tasks import LocalTaskStore
    from machinist.transitions import classify_local_task

    store = LocalTaskStore(tmp_path)
    task = store.create("Intent", "Detailed intent", "main", "a" * 40, "agent/")
    decision = classify_local_task(
        task,
        records={
            Phase.SPEC: record(
                Phase.SPEC,
                RunStatus.FAILED,
                evidence={"baseline_report": {"success": True}},
            )
        },
        claim_held=False,
    )
    assert decision.state == "spec failed"


@pytest.mark.parametrize(
    ("action", "pending", "claim_held", "expected"),
    [
        ("machinist approve --task T1 --spec-sha abc", True, False, "clear"),
        ("machinist continue T1", True, False, "clear"),
        ("machinist retry --task T1 --phase execute", True, False, "keep"),
        ("machinist integrate T1", True, False, "keep"),
        ("machinist continue T1", True, True, "keep"),
        ("machinist continue T1", False, False, "keep"),
    ],
)
def test_a_pending_cancellation_names_the_clear_command_only_where_it_blocks(
    action, pending, claim_held, expected
):
    decision = LocalTransitionDecision("approved", action)

    result = with_pending_cancellation(
        decision, "T1", pending=pending, claim_held=claim_held
    )

    cleared = LocalTransitionDecision("approved", "machinist cancel --task T1 --clear")
    assert result == (cleared if expected == "clear" else decision)
