"""Claimed local Phases using the production custody and Verification modules.

Local delivery retains an exact Git ref and Task projection. Durable checkpoints
separate paid Harness work from ref/report delivery so retry can reconcile the
latter without repeating completed work.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, cast

from machinist.config import InstructionResolutionError, MachinistConfig
from machinist.criteria import (
    AcceptanceCriterion,
    StructuredReviewParseError,
    evaluate_structured_review,
    invalid_review_verdict,
    parse_spec_criteria,
    render_review_markdown,
)
from machinist.evidence import EvidenceError, TaskEvidence, validate_repair_evidence
from machinist.harness import harness_evidence
from machinist.lifecycle import Phase, RunStatus, TaskLifecycle
from machinist.local_artifacts import (
    sync_run_ledger,
    write_task_json_artifact,
    write_task_text_artifact,
)
from machinist.local_tasks import LocalTask, LocalTaskStore, effective_base_sha
from machinist.local_workspace import LocalWorkspace
from machinist.managed_paths import read_managed_text, write_managed_text
from machinist.phases.execute import (
    ExecutePhaseError,
    _capture_harness_report,
    _enforce_change_limits,
    _run_verification,
    _run_verification_report,
    _verification_resume_blocker,
    render_implement_prompt,
)
from machinist.phases.progress import bind_harness_progress, report_progress
from machinist.phases.review import (
    _MAX_DIFF_BYTES,
    ReviewPhaseError,
    _prompt_sections,
)
from machinist.phases.spec import render_spec_prompt
from machinist.phases.workshop_cleanup import finish_workshop_cleanup
from machinist.process import run_supervised
from machinist.repair import RepairCancelled, RepairError, verify_with_repair
from machinist.rework import (
    ReworkPromptContext,
    extract_gate_failure_details,
    failure_fingerprint,
    is_rework_eligible_gate_failure,
    render_rework_prompt,
    rework_branch_name,
)
from machinist.risk import evaluate_git_risk
from machinist.runtime_paths import RuntimePathError, write_text_file
from machinist.transitions import local_fresh_execute_command
from machinist.verification import (
    GateStatus,
    VerificationError,
    VerificationFailed,
    run_verification_gates,
)
from machinist.visual_evidence import (
    VisualEvidenceError,
    VisualEvidenceSummary,
    capture_visual_evidence,
    format_review_visual_evidence_section,
    should_capture_visual_evidence,
    snapshot_visual_evidence,
)
from machinist.workspace import WorkspaceError

_FULL_SHA = re.compile(r"[0-9a-f]{40}")


class LocalPhaseError(Exception):
    """A local Phase could not prove its input or safely deliver its result."""


class LocalPhaseCancelled(LocalPhaseError):
    """A local Phase stopped at a controller-owned cancellation point."""

    cancelled = True


def run_local_spec(
    task: LocalTask,
    config: MachinistConfig,
    *,
    store: LocalTaskStore,
    workspace: LocalWorkspace,
    harness,
    claim,
    cancel_check=None,
    test_runner=run_supervised,
) -> LocalTask:
    """Baseline-check, generate and retain a Spec without a forge dependency."""
    start = task.spec_base_sha or task.candidate_sha or task.base_sha
    previous = _begin(
        task, config, store, workspace, harness, claim, Phase.SPEC, start, cancel_check
    )
    expected_ref = task.candidate_sha or task.spec_base_sha
    recovered_sha = _sha(previous.get("spec_sha"))
    if not recovered_sha and previous.get("local_commit_intent"):
        baseline = previous.get("baseline_report")
        if not isinstance(baseline, dict) or baseline.get("success") is not True:
            raise LocalPhaseError(
                "Spec commit recovery lacks successful baseline Evidence"
            )
        if not isinstance(previous.get("local_spec_digest"), str):
            raise LocalPhaseError("Spec commit recovery lacks its content digest")
        recovered_sha = _recover_commit(
            workspace,
            task,
            previous,
            start,
            cancel_check,
            allow_empty=bool(task.spec_base_sha),
        )
        claim.checkpoint(spec_sha=recovered_sha)
    if recovered_sha:
        path = _recover_delivery(workspace, task, previous, recovered_sha, expected_ref)
        spec = workspace.read_at_commit(
            recovered_sha, spec_path(task), max_bytes=config.limits.max_spec_chars * 4
        )
        _validate_spec(spec, config)
        if _digest(spec) != previous.get("local_spec_digest"):
            raise LocalPhaseError(
                "checkpointed Spec content changed; refusing recovery"
            )
        _cancel(cancel_check, "before Spec Task delivery")
        delivered = _deliver_spec(store, task, recovered_sha)
        claim.checkpoint(spec_sha=recovered_sha, local_delivery_completed=True)
        _sync_ledger(store, delivered, spec_text=spec)
        _cleanup(workspace, path, claim)
        return delivered
    if workspace.branch_sha(task.branch) != expected_ref:
        raise LocalPhaseError(
            "local Task branch changed before Spec; refusing overwrite"
        )
    if len(task.title) > 500 or len(task.body) > config.limits.max_issue_body_chars:
        raise LocalPhaseError("local Task input exceeds the configured Spec limits")
    path = _provision(workspace, task, claim, Phase.SPEC, start)
    # Failed Phases deliberately retain the Workshop, even under cleanup=always.
    # It is the only recoverable home for a clone's not-yet-delivered objects.
    _baseline(path, config, workspace, claim, test_runner, cancel_check)
    instructions = config.resolve_instructions("spec", path)
    claim.checkpoint(**config.instructions.evidence("spec", instructions))
    before = workspace.capture_harness_state(path)
    _cancel(cancel_check, "before Spec Harness")
    claim.checkpoint(harness=harness_evidence(harness, profile="spec"))
    report_progress(claim, "generate local Spec", task.id)
    bind_harness_progress(harness, claim, stage="spec")
    # The template contract is shared; only its forge-specific target wording changes.
    prompt = (
        render_spec_prompt(cast(Any, task), instructions)
        .replace(f"GitHub issue #{task.number}", f"Local Task {task.id}")
        .replace(f"(#{task.number})", f"({task.id})")
    )
    if task.feedback:
        prompt += (
            f"\n\n## Human amendment feedback\n\n{task.feedback}\n"
            f"\nRevise the existing Spec at {spec_path(task)} to address this feedback. "
            "Return the complete replacement Spec; the controller will commit it "
            "and require fresh human Approval.\n"
        )
    try:
        spec = harness.generate_spec(prompt, cwd=path)
    finally:
        workspace.assert_harness_state(path, before, read_only=True)
    _validate_spec(spec, config)
    _cancel(cancel_check, "before committing Spec")
    write_managed_text(path, spec_path(task), spec)
    message = f"docs(spec): local Task {task.id} implementation contract"
    intent = _prepare_commit(
        workspace, path, claim, start, message, local_spec_digest=_digest(spec)
    )
    if task.spec_base_sha:
        # A revision or amendment needs a new exact approval SHA even if the
        # model returns identical text. The controller alone creates this commit.
        workspace.commit_all(path, message, allow_empty=True)
    else:
        workspace.commit_all(path, message)
    _verify_commit(workspace, path, intent)
    if workspace.has_changes(path):
        raise LocalPhaseError("Workshop changed while committing the local Spec")
    committed = workspace.head_sha(path)
    claim.checkpoint(spec_sha=committed, local_spec_digest=_digest(spec))
    _cancel(cancel_check, "before retaining Spec")
    workspace.retain_candidate(path, task.branch, expected_sha=expected_ref)
    if workspace.branch_sha(task.branch) != committed:
        raise LocalPhaseError("local Spec ref does not match its committed SHA")
    delivered = _deliver_spec(store, task, committed)
    claim.checkpoint(local_delivery_completed=True)
    _sync_ledger(store, delivered, spec_text=spec)
    _cleanup(workspace, path, claim)
    return delivered


def run_local_execute(
    task: LocalTask,
    config: MachinistConfig,
    *,
    store: LocalTaskStore,
    workspace: LocalWorkspace,
    harness,
    claim,
    cancel_check=None,
    test_runner=run_supervised,
    resume: bool = False,
    rework_context: ReworkPromptContext | None = None,
    rework_round: int = 1,
    preserve_failed_round: bool = False,
    expected_branch_override: str | None = None,
) -> LocalTask:
    """Implement one exact local Approval with custody, limits and Verification."""
    _require_approval(task)
    assert task.spec_sha is not None
    spec_sha = task.spec_sha
    start_sha = rework_context.parent_sha if rework_context is not None else spec_sha
    expected_branch_sha = (
        expected_branch_override
        if expected_branch_override is not None
        else (
            task.candidate_sha
            if (rework_context is not None and task.candidate_sha)
            else spec_sha
        )
    )
    previous = _begin(
        task,
        config,
        store,
        workspace,
        harness,
        claim,
        Phase.EXECUTE,
        start_sha,
        cancel_check,
        rework_round=rework_round
        if rework_context is not None or rework_round > 1
        else None,
    )
    if resume and previous.get("repair") is not None:
        try:
            validate_repair_evidence(previous["repair"])
        except EvidenceError as exc:
            raise LocalPhaseError(f"{exc}; {_fresh_hint(task)}") from exc
    claim.checkpoint(approved_sha=spec_sha, rework_round=rework_round)
    if rework_context is not None:
        claim.checkpoint(
            rework_parent_sha=rework_context.parent_sha,
            rework_branch=rework_context.round_branch,
            rework_trigger=rework_context.trigger,
        )
    spec = workspace.read_at_commit(
        spec_sha, spec_path(task), max_bytes=config.limits.max_spec_chars * 4
    )
    _validate_spec(spec, config)
    implementation_sha = _sha(previous.get("implementation_sha"))
    if not implementation_sha and previous.get("local_commit_intent"):
        report = previous.get("verification_report")
        if not isinstance(report, dict) or report.get("success") is not True:
            raise LocalPhaseError(
                "commit recovery lacks successful Verification Evidence"
            )
        implementation_sha = _recover_commit(
            workspace, task, previous, start_sha, cancel_check
        )
        claim.checkpoint(implementation_sha=implementation_sha)
    if implementation_sha:
        report = previous.get("verification_report")
        if not isinstance(report, dict) or report.get("success") is not True:
            raise LocalPhaseError(
                "committed implementation lacks successful Verification Evidence"
            )
        path = _recover_delivery(
            workspace, task, previous, implementation_sha, expected_branch_sha
        )
        if (
            workspace.read_at_commit(
                implementation_sha,
                spec_path(task),
                max_bytes=config.limits.max_spec_chars * 4,
            )
            != spec
        ):
            raise LocalPhaseError("recovered implementation changed its approved Spec")
        _cancel(cancel_check, "before candidate Task delivery")
        risk = evaluate_git_risk(
            store.repo_root,
            workspace,
            base_sha=task.onto_base_sha or task.base_sha,
            spec_sha=spec_sha,
            candidate_sha=implementation_sha,
            task_spec_path=spec_path(task),
            policy=config.risk_policy,
        ).as_dict()
        claim.checkpoint(risk_report=risk)
        delivered = _deliver_candidate(
            store, task, implementation_sha, risk_report=risk
        )
        write_task_json_artifact(store.repo_root, delivered.id, "risk.json", risk)
        claim.checkpoint(
            implementation_sha=implementation_sha, local_delivery_completed=True
        )
        _sync_ledger(store, delivered, spec_text=spec, risk_override=risk)
        _cleanup(workspace, path, claim)
        return delivered
    if workspace.branch_sha(task.branch) != expected_branch_sha:
        raise LocalPhaseError("Spec branch changed after Approval")
    if resume and rework_context is None:
        try:
            path = _resume_execute_workshop(workspace, task, previous, start_sha)
        except (LocalPhaseError, WorkspaceError) as exc:
            raise LocalPhaseError(f"{exc}; {_fresh_hint(task)}") from exc
        claim.checkpoint(
            workspace_path=str(path), git_custody=workspace.git_custody(path)
        )
    else:
        path = _provision(workspace, task, claim, Phase.EXECUTE, start_sha)
        previous = {}
        claim.checkpoint(
            harness_completed=False,
            verification_report=None,
            local_verified_snapshot=None,
            repair=None,
            risk_report=None,
            rework_failed_sha=None,
        )
    if _read_spec(path, task, config) != spec:
        raise LocalPhaseError(
            "retained Workshop does not contain the exact approved Spec"
        )
    instructions = None
    if previous.get("harness_completed") is not True:
        instructions = config.resolve_instructions("execute", path)
        claim.checkpoint(**config.instructions.evidence("execute", instructions))
        allowed = (
            config.resolved_verification_gates()
            if config.verification.harness_may_run_gates
            else ()
        )
        harness.allowed_commands = tuple(gate.command for gate in allowed)
        before = workspace.capture_harness_state(path)
        _cancel(cancel_check, "before Execute Harness")
        claim.checkpoint(harness=harness_evidence(harness, profile="execute"))
        report_progress(
            claim,
            f"rework local Task (round {rework_round})"
            if rework_context is not None
            else "implement local Task",
            task.id,
        )
        bind_harness_progress(harness, claim, stage="execute")
        if rework_context is not None:
            prompt = render_rework_prompt(
                task_id=task.id,
                spec_sha=spec_sha,
                spec=spec,
                context=rework_context,
                instructions=instructions,
                gates=allowed,
            )
        else:
            prompt = render_implement_prompt(
                task.number, spec, task.feedback, instructions, gates=allowed
            ).replace(f"GitHub issue #{task.number}", f"Local Task {task.id}")
        try:
            output = harness.implement(prompt, cwd=path)
        except BaseException:
            workspace.assert_harness_state(path, before)
            claim.checkpoint(
                local_changes_snapshot=workspace.change_snapshot(path),
                harness_completed=False,
            )
            raise
        workspace.assert_harness_state(path, before)
        _capture_harness_report(claim, output)
        if not workspace.has_changes(path):
            raise LocalPhaseError("Execute Harness made no implementation changes")
        summary = _enforce_change_limits(path, workspace=workspace, config=config)
        claim.checkpoint(
            harness_completed=True,
            change_summary=summary,
            local_changes_snapshot=workspace.change_snapshot(path),
        )
    if not workspace.has_changes(path):
        raise LocalPhaseError("no implementation changes remain to verify")
    summary = _enforce_change_limits(path, workspace=workspace, config=config)
    verified = (
        previous.get("harness_completed") is True
        and isinstance(previous.get("verification_report"), dict)
        and previous["verification_report"].get("success") is True
        and previous.get("local_verified_snapshot") == workspace.change_snapshot(path)
    )
    if not verified:
        before = workspace.capture_harness_state(path)
        _cancel(cancel_check, "before Verification")
        try:
            try:
                _verify_local_implementation(
                    path,
                    config=config,
                    workspace=workspace,
                    claim=claim,
                    harness=harness,
                    task=task,
                    spec=spec,
                    instructions=instructions,
                    previous=previous,
                    change_summary=summary,
                    test_runner=test_runner,
                    cancel_check=cancel_check,
                )
            finally:
                workspace.assert_harness_state(path, before)
                claim.checkpoint(local_changes_snapshot=workspace.change_snapshot(path))
        except ExecutePhaseError as exc:
            if preserve_failed_round:
                cause = exc.__cause__
                report_dict = (
                    cause.report.as_dict()
                    if isinstance(cause, VerificationFailed)
                    else None
                )
                if is_rework_eligible_gate_failure(report_dict):
                    assert report_dict is not None
                    _preserve_failed_rework_round(
                        path,
                        task=task,
                        config=config,
                        workspace=workspace,
                        claim=claim,
                        spec=spec,
                        rework_round=rework_round,
                        verification_report=report_dict,
                    )
            raise
        if not workspace.has_changes(path):
            raise LocalPhaseError("Verification removed all implementation changes")
        summary = _enforce_change_limits(path, workspace=workspace, config=config)
        claim.checkpoint(
            change_summary=summary,
            local_verified_snapshot=workspace.change_snapshot(path),
        )
    if _read_spec(path, task, config) != spec:
        raise LocalPhaseError("local implementation modified its approved Spec")
    _cancel(cancel_check, "before committing implementation")
    message = (
        f"feat(agent): rework local Task {task.id} (round {rework_round}) per approved Spec"
        if rework_context is not None
        else f"feat(agent): implement local Task {task.id} per approved Spec"
    )
    intent = _prepare_commit(workspace, path, claim, start_sha, message)
    workspace.commit_all(path, message)
    _verify_commit(workspace, path, intent)
    if workspace.has_changes(path):
        raise LocalPhaseError(
            "Workshop changed while committing the local implementation"
        )
    implementation_sha = workspace.head_sha(path)
    claim.checkpoint(approved_sha=spec_sha, implementation_sha=implementation_sha)
    _cancel(cancel_check, "before retaining local candidate")
    workspace.retain_candidate(path, task.branch, expected_sha=expected_branch_sha)
    if workspace.branch_sha(task.branch) != implementation_sha:
        raise LocalPhaseError(
            "local candidate ref does not match the verified implementation"
        )
    risk = evaluate_git_risk(
        store.repo_root,
        workspace,
        base_sha=task.onto_base_sha or task.base_sha,
        spec_sha=spec_sha,
        candidate_sha=implementation_sha,
        task_spec_path=spec_path(task),
        policy=config.risk_policy,
    ).as_dict()
    claim.checkpoint(risk_report=risk)
    delivered = _deliver_candidate(store, task, implementation_sha, risk_report=risk)
    write_task_json_artifact(store.repo_root, delivered.id, "risk.json", risk)
    claim.checkpoint(local_delivery_completed=True)
    _sync_ledger(store, delivered, spec_text=spec, risk_override=risk)
    _cleanup(workspace, path, claim)
    return delivered


def _preserve_failed_rework_round(
    path: Path,
    *,
    task: LocalTask,
    config: MachinistConfig,
    workspace: LocalWorkspace,
    claim,
    spec: str,
    rework_round: int,
    verification_report: dict[str, Any],
) -> None:
    """Commit and retain a failed round's workshop state onto an auditable branch."""
    if _read_spec(path, task, config) != spec:
        raise LocalPhaseError("failed implementation modified its approved Spec")
    round_branch = rework_branch_name(
        config.workspace.branch_prefix, task.id, rework_round
    )
    message = f"chore(agent): preserve failed round {rework_round} state for {task.id}"
    workspace.commit_all(path, message, allow_empty=not workspace.has_changes(path))
    failed_sha = workspace.retain_rework_round(path, round_branch)
    failing_gates, _ = extract_gate_failure_details(verification_report)
    fp = failure_fingerprint(trigger="gate_fail", failing_gates=failing_gates)
    claim.checkpoint(
        rework_round=rework_round,
        rework_failed_sha=failed_sha,
        rework_branch=round_branch,
        rework_trigger="gate_fail",
        rework_fingerprint=fp,
    )
    _cleanup(workspace, path, claim)


def _verify_local_implementation(
    path,
    *,
    config,
    workspace,
    claim,
    harness,
    task,
    spec,
    instructions,
    previous,
    change_summary,
    test_runner,
    cancel_check,
):
    """Bind the shared repair coordinator to local custody and retained bytes."""
    if not config.verification.repair.max_attempts and previous.get("repair") is None:
        return _run_verification(
            path,
            config=config,
            workspace=workspace,
            claim=claim,
            test_runner=test_runner,
            cancel_check=cancel_check,
        )

    gates = (
        config.resolved_verification_gates()
        if config.verification.harness_may_run_gates
        else ()
    )

    def prompt():
        resolved = instructions
        if resolved is None:
            try:
                resolved = config.resolve_instructions("execute", path)
            except InstructionResolutionError as exc:
                raise LocalPhaseError(
                    "retained implementation instructions cannot be read for repair; "
                    "use --fresh to start a new approved Execute attempt"
                ) from exc
            digest = config.instructions.evidence("execute", resolved)[
                "instructions_sha256"
            ]
            if digest != previous.get("instructions_sha256"):
                raise LocalPhaseError(
                    "retained implementation instructions changed or lack saved "
                    "provenance; use --fresh to start a new approved Execute attempt"
                )
        return render_implement_prompt(
            task.number, spec, task.feedback, resolved, gates=gates
        ).replace(f"GitHub issue #{task.number}", f"Local Task {task.id}")

    def guarded_runner(*args, **kwargs):
        before = workspace.capture_harness_state(path)
        _enforce_change_limits(path, workspace=workspace, config=config)
        runner = run_supervised if test_runner is subprocess.run else test_runner
        try:
            return runner(*args, **kwargs)
        finally:
            workspace.assert_harness_state(path, before)
            _enforce_change_limits(path, workspace=workspace, config=config)

    def verify(round_number, bounded_cancel):
        before = workspace.capture_harness_state(path)
        try:
            return _run_verification_report(
                path,
                config=config,
                workspace=workspace,
                claim=claim,
                test_runner=guarded_runner,
                cancel_check=bounded_cancel,
                round=round_number,
            )
        finally:
            workspace.assert_harness_state(path, before)
            summary = _enforce_change_limits(path, workspace=workspace, config=config)
            claim.checkpoint(
                change_summary=summary,
                local_changes_snapshot=workspace.change_snapshot(path),
            )

    def implement(repair_prompt, bounded_cancel):
        before = workspace.capture_harness_state(path)
        old_cancel = getattr(harness, "cancel_check", None)
        old_progress = getattr(harness, "on_progress", None)
        harness.cancel_check = bounded_cancel
        harness.allowed_commands = tuple(gate.command for gate in gates)
        report_progress(claim, "repair local implementation", task.id)
        bind_harness_progress(harness, claim, stage="repair")
        try:
            output = harness.implement(repair_prompt, cwd=path)
        finally:
            harness.cancel_check = old_cancel
            harness.on_progress = old_progress
            workspace.assert_harness_state(path, before)
            summary = _enforce_change_limits(path, workspace=workspace, config=config)
            claim.checkpoint(
                change_summary=summary,
                local_changes_snapshot=workspace.change_snapshot(path),
            )
        _capture_harness_report(claim, output, repair=True)
        return "" if output is None else str(output)

    try:
        report = verify_with_repair(
            policy=config.verification.repair,
            evidence=TaskEvidence.load(previous),
            checkpoint=lambda values: claim.checkpoint(**values),
            verify=verify,
            implement=implement,
            approved_prompt=prompt,
            change_summary=change_summary,
            cancel_check=cancel_check,
        )
    except RepairCancelled as exc:
        raise LocalPhaseCancelled(str(exc)) from exc
    except RepairError as exc:
        raise LocalPhaseError(str(exc)) from exc
    except VerificationFailed as exc:
        if any(gate.status is GateStatus.CANCELLED for gate in exc.report.gates):
            raise LocalPhaseCancelled(str(exc)) from exc
        raise LocalPhaseError(str(exc)) from exc
    except VerificationError as exc:
        raise LocalPhaseError(f"verification could not run safely: {exc}") from exc
    return report.as_dict()


def run_local_review(
    task: LocalTask,
    config: MachinistConfig,
    *,
    store: LocalTaskStore,
    workspace: LocalWorkspace,
    harness,
    claim,
    cancel_check=None,
    test_runner=run_supervised,
    execute_evidence: dict[str, Any] | None = None,
    capture_evidence: bool = False,
    rework_round: int | None = None,
) -> LocalTask:
    """Review the exact local candidate; findings stay visible and advisory."""
    _require_approval(task)
    candidate = _sha(task.candidate_sha)
    if candidate is None:
        raise LocalPhaseError("local Review requires a delivered candidate")
    previous = _begin(
        task,
        config,
        store,
        workspace,
        harness,
        claim,
        Phase.REVIEW,
        candidate,
        cancel_check,
    )
    if workspace.branch_sha(task.branch) != candidate:
        raise LocalPhaseError("local candidate changed before Review")
    evidence = _execute_evidence(task, store, execute_evidence)
    old_report = previous.get("review_report")
    assert task.spec_sha is not None
    if previous.get("reviewed_sha") == candidate and isinstance(old_report, dict):
        spec = workspace.read_at_commit(
            task.spec_sha, spec_path(task), max_bytes=config.limits.max_spec_chars * 4
        )
        spec_criteria = parse_spec_criteria(spec).criteria
        verdict, _prose = evaluate_structured_review(
            json.dumps(old_report),
            task_id=task.id,
            round_number=claim.attempt,
            spec_sha=task.spec_sha,
            candidate_sha=candidate,
            spec_criteria=spec_criteria,
        )
        report = verdict.as_task_review_report()
        path = _recover_delivery(workspace, task, previous, candidate, candidate)
        _cancel(cancel_check, "before Review report delivery")
        delivered = _deliver_review(
            store,
            task,
            report,
            claim,
            review_json=verdict.as_review_json(),
            spec_text=spec,
        )
        _cleanup(workspace, path, claim)
        return delivered
    path = _provision(workspace, task, claim, Phase.REVIEW, candidate)
    spec = _read_spec(path, task, config)
    if spec != workspace.read_at_commit(
        task.spec_sha, spec_path(task), max_bytes=config.limits.max_spec_chars * 4
    ):
        raise LocalPhaseError("local candidate changed its approved Spec")
    spec_criteria = parse_spec_criteria(spec).criteria
    round_number = rework_round or claim.attempt
    if rework_round is not None:
        claim.checkpoint(rework_round=rework_round)
    visual_summary: VisualEvidenceSummary | None = None
    visual_snapshot: dict[str, str] | None = None
    try:
        should_capture = should_capture_visual_evidence(
            config, spec_criteria, force=capture_evidence
        )
    except VisualEvidenceError as exc:
        raise LocalPhaseError(str(exc)) from exc
    if should_capture:
        report_progress(claim, "capture visual evidence", task.id)
        try:
            visual_summary = capture_visual_evidence(
                store.repo_root,
                config,
                task_id=task.id,
                base_sha=effective_base_sha(task),
                candidate_sha=candidate,
                runner=test_runner,
                cancel_check=cancel_check,
            )
            claim.checkpoint(visual_evidence=visual_summary.as_dict())
            visual_snapshot = snapshot_visual_evidence(store.repo_root, task.id)
        except VisualEvidenceError as exc:
            raise LocalPhaseError(str(exc)) from exc
    diff = workspace.diff_against(path, task.spec_sha, max_bytes=_MAX_DIFF_BYTES)
    instructions = config.resolve_instructions("review", path)
    claim.checkpoint(**config.instructions.evidence("review", instructions))
    prompt = _local_review_prompt(
        task,
        spec=spec,
        spec_criteria=spec_criteria,
        evidence=json.dumps(evidence, sort_keys=True),
        diff=diff,
        instructions=instructions,
        visual_evidence=visual_summary,
    )
    before = workspace.capture_harness_state(path)
    _cancel(cancel_check, "before independent Review")
    claim.checkpoint(harness=harness_evidence(harness, profile="review"))
    report_progress(claim, "independent local Review", task.id)
    bind_harness_progress(harness, claim, stage="review")
    try:
        output = harness.review(prompt, path)
    finally:
        workspace.assert_harness_state(path, before, read_only=True)
        if visual_snapshot is not None:
            try:
                current_visual = snapshot_visual_evidence(store.repo_root, task.id)
            except VisualEvidenceError as exc:
                raise LocalPhaseError(
                    f"Review Harness corrupted read-only visual evidence: {exc}"
                ) from exc
            if current_visual != visual_snapshot:
                raise LocalPhaseError(
                    "Review Harness modified read-only visual evidence"
                )
    saved = _save_review_output(claim, output)
    try:
        verdict, prose = evaluate_structured_review(
            "" if output is None else str(output),
            task_id=task.id,
            round_number=round_number,
            spec_sha=task.spec_sha,
            candidate_sha=candidate,
            spec_criteria=spec_criteria,
        )
    except StructuredReviewParseError as exc:
        raw_text = "" if output is None else str(output)
        invalid = invalid_review_verdict(
            task_id=task.id,
            round_number=round_number,
            spec_sha=task.spec_sha,
            candidate_sha=candidate,
            error=str(exc),
        )
        write_task_text_artifact(store.repo_root, task.id, "review.md", raw_text)
        write_task_json_artifact(
            store.repo_root, task.id, "review.json", invalid.as_review_json()
        )
        claim.checkpoint(
            review_verdict="NEEDS_HUMAN",
            review_parse_status="invalid",
        )
        _sync_ledger(
            store,
            task,
            spec_text=spec,
            review_override=invalid.as_review_json(),
        )
        raise ReviewPhaseError(f"{exc}; raw Review output saved at {saved}") from exc
    report = verdict.as_task_review_report()
    claim.checkpoint(
        reviewed_sha=candidate,
        review_report=report,
        review_verdict=verdict.verdict,
        review_parse_status=verdict.review_parse_status,
        finding_counts={
            level: sum(item["severity"] == level for item in report["findings"])
            for level in ("high", "medium", "low")
        },
    )
    if workspace.branch_sha(task.branch) != candidate:
        raise LocalPhaseError("local candidate changed during Review")
    _cancel(cancel_check, "before Review report delivery")
    delivered = _deliver_review(
        store,
        task,
        report,
        claim,
        review_json=verdict.as_review_json(),
        prose=prose,
        spec_text=spec,
    )
    _cleanup(workspace, path, claim)
    return delivered


def spec_path(task: LocalTask) -> str:
    return f".machinist/specs/task-{task.number}-spec.md"


def _begin(
    task,
    config,
    store,
    workspace,
    harness,
    claim,
    phase,
    input_sha,
    cancel_check,
    *,
    rework_round: int | None = None,
):
    if (
        task.repository != str(store.repo_root)
        or workspace.repo_root != store.repo_root
    ):
        raise LocalPhaseError(
            "Task, store and Workshop must belong to the same repository"
        )
    if claim.issue != task.number or claim.phase is not phase:
        raise LocalPhaseError("local Phase requires the exact Task and Phase Claim")
    current = store.get(task.id)
    if current != task:
        raise LocalPhaseError("local Task changed before the Phase began")
    if _sha(input_sha) is None:
        raise LocalPhaseError("local Phase input must be an exact commit SHA")
    gates = config.resolved_verification_gates()
    if not any(gate.required for gate in gates):
        raise LocalPhaseError(
            "local Phases require a required Verification Gate; configure one before continuing"
        )
    workspace.cancel_check = cancel_check
    harness.cancel_check = cancel_check
    _cancel(cancel_check, "before local Phase")
    request_hash = _digest(
        json.dumps(
            {
                "task_id": task.id,
                "repository": task.repository,
                "branch": task.branch,
                "phase": phase.value,
                "input_sha": input_sha,
                "title": task.title,
                "body": task.body,
                "feedback": task.feedback,
                "verification": [gate.model_dump(mode="json") for gate in gates],
                "limits": config.limits.model_dump(mode="json"),
                "instructions": config.instructions.model_dump(mode="json"),
                **({"rework_round": rework_round} if rework_round is not None else {}),
                **(
                    {"repair": config.verification.repair.model_dump(mode="json")}
                    if phase is Phase.EXECUTE
                    and config.verification.repair.max_attempts
                    else {}
                ),
            },
            sort_keys=True,
        )
    )
    previous = TaskEvidence.load(claim.previous_evidence).as_dict()
    if previous.get("local_request_hash") != request_hash:
        previous = {}
        clearing = {
            "workspace_path": None,
            "git_custody": None,
            "local_changes_snapshot": None,
            "local_verified_snapshot": None,
            "local_delivery_completed": False,
            "local_commit_intent": None,
            "local_commit_snapshot": None,
            "harness": None,
        }
        if phase is Phase.SPEC:
            clearing.update(spec_sha=None, local_spec_digest=None, baseline_report=None)
        elif phase is Phase.EXECUTE:
            clearing.update(
                implementation_sha=None,
                verification_report=None,
                harness_completed=False,
                change_summary=None,
                repair=None,
                risk_report=None,
            )
        else:
            clearing.update(
                reviewed_sha=None,
                review_report=None,
                review_verdict=None,
                review_parse_status=None,
                finding_counts=None,
                visual_evidence=None,
            )
        claim.checkpoint(**clearing)
    claim.checkpoint(
        local_task_id=task.id,
        local_repository=task.repository,
        local_input_sha=input_sha,
        local_request_hash=request_hash,
        local_feedback=task.feedback,
    )
    return previous


def _provision(workspace, task, claim, phase, start):
    report_progress(claim, f"provision local {phase.value} Workshop", task.id)
    path = workspace.provision(
        f"task-{task.number}-{phase.value}", task.branch, start, attempt=claim.attempt
    )
    claim.checkpoint(
        workspace_path=str(path),
        git_custody=workspace.git_custody(path),
        local_changes_snapshot=workspace.change_snapshot(path),
    )
    return path


def _fresh_hint(task) -> str:
    return f"run '{local_fresh_execute_command(task.id)}'"


def _resume_execute_workshop(workspace, task, previous, spec_sha):
    if not previous:
        raise LocalPhaseError("no matching Execute checkpoint is available to resume")
    path = _resume(workspace, task, previous, spec_sha)
    if workspace.change_snapshot(path) != previous.get("local_changes_snapshot"):
        raise LocalPhaseError(
            "retained Workshop bytes changed since the failed Task Run"
        )
    old_report = previous.get("verification_report")
    if isinstance(old_report, dict) and (
        blocker := _verification_resume_blocker(old_report)
    ):
        raise LocalPhaseError(f"cannot resume retained Workshop: {blocker}")
    return path


def _resume(workspace, task, previous, sha):
    path = previous.get("workspace_path")
    custody = previous.get("git_custody")
    if not isinstance(path, str) or not isinstance(custody, dict):
        raise LocalPhaseError("retained Workshop has no valid custody checkpoint")
    return workspace.resume(
        Path(path), branch=task.branch, expected_sha=sha, git_custody=custody
    )


def _prepare_commit(workspace, path, claim, parent, message, **evidence):
    intent = {
        "parent_sha": parent,
        "tree_sha": workspace.prepare_commit(path),
        "message": message,
    }
    claim.checkpoint(
        local_commit_intent=intent,
        local_commit_snapshot=workspace.change_snapshot(path),
        **evidence,
    )
    return intent


def _verify_commit(workspace, path, intent):
    identity = workspace.commit_identity(path)
    if (
        identity["parents"] != [intent["parent_sha"]]
        or identity["tree"] != intent["tree_sha"]
        or identity["message"] != intent["message"]
        or workspace.has_changes(path)
    ):
        raise LocalPhaseError(
            "controller commit does not match its exact parent, tree and message"
        )
    return identity["sha"]


def _recover_commit(
    workspace, task, previous, parent, cancel_check, *, allow_empty=False
):
    intent = previous.get("local_commit_intent")
    raw_path = previous.get("workspace_path")
    custody = previous.get("git_custody")
    if (
        not isinstance(intent, dict)
        or intent.get("parent_sha") != parent
        or _sha(intent.get("tree_sha")) is None
        or not isinstance(intent.get("message"), str)
        or not isinstance(raw_path, str)
        or not isinstance(custody, dict)
    ):
        raise LocalPhaseError(
            "controller commit recovery has invalid checkpoint Evidence"
        )
    path = Path(raw_path)
    # Authenticate raw retained metadata before asking Git about an advanced HEAD.
    workspace.assert_git_custody(path, custody)
    observed = workspace.head_sha(path)
    workspace.resume(
        path, branch=task.branch, expected_sha=observed, git_custody=custody
    )
    if observed == parent:
        if workspace.change_snapshot(path) != previous.get("local_commit_snapshot"):
            raise LocalPhaseError("prepared commit bytes changed since Verification")
        if workspace.prepare_commit(path) != intent["tree_sha"]:
            raise LocalPhaseError("prepared commit tree changed since Verification")
        _cancel(cancel_check, "before recovering prepared commit")
        if allow_empty:
            workspace.commit_all(path, intent["message"], allow_empty=True)
        else:
            workspace.commit_all(path, intent["message"])
    return _verify_commit(workspace, path, intent)


def _recover_delivery(workspace, task, previous, sha, expected_ref):
    """Prove an immutable committed result before reconciling its local ref."""
    current_ref = workspace.branch_sha(task.branch)
    if current_ref not in (expected_ref, sha):
        raise LocalPhaseError("local delivery branch changed since its checkpoint")
    raw_path = previous.get("workspace_path")
    if isinstance(raw_path, str) and (
        Path(raw_path).exists() or Path(raw_path).is_symlink()
    ):
        path = _resume(workspace, task, previous, sha)
        if workspace.has_changes(path):
            raise LocalPhaseError("committed recovery Workshop has uncommitted changes")
        workspace.retain_candidate(path, task.branch, expected_sha=expected_ref)
        return path
    if current_ref != sha:
        raise LocalPhaseError(
            "committed Workshop is missing before local delivery; refusing to repeat paid work"
        )
    if workspace.resolve_commit(sha) != sha:
        raise LocalPhaseError("local delivered commit cannot be resolved")
    return None


def _baseline(path, config, workspace, claim, runner, cancel_check):
    report_progress(claim, "baseline Verification", "before Spec Harness")
    before = workspace.capture_harness_state(path)
    try:
        report = run_verification_gates(
            path,
            config.resolved_verification_gates(),
            log_dir=claim.log_directory("baseline-verification"),
            snapshotter=workspace.change_snapshot,
            runner=runner,
            cancel_check=cancel_check,
            on_progress=lambda index, total, name, status: report_progress(
                claim, f"baseline {index}/{total}: {name}", status
            ),
        )
    except VerificationFailed as exc:
        claim.checkpoint(baseline_report=exc.report.as_dict())
        # The Gate's own failure is the cause the user needs. Custody fields
        # are still checked; a read-only check here would hide that failure.
        workspace.assert_harness_state(path, before)
        raise
    claim.checkpoint(baseline_report=report.as_dict())
    workspace.assert_harness_state(path, before)
    changed = workspace.changed_files(path)
    if changed:
        claim.checkpoint(baseline_workshop_changes=changed)
        listed = ", ".join(changed[:5])
        raise LocalPhaseError(
            f"baseline Verification changed the Workshop ({listed}); commit "
            "generated files such as lockfiles or ignore them, then start a new "
            "Task from that commit"
        )


def _require_approval(task):
    approval = task.approval
    if (
        not task.spec_sha
        or not isinstance(approval, dict)
        or any(
            approval.get(key) != value
            for key, value in {
                "task_id": task.id,
                "repository": task.repository,
                "spec_sha": task.spec_sha,
            }.items()
        )
    ):
        raise LocalPhaseError(
            "Approval must identify this repository, Task and exact Spec SHA"
        )
    actor, timestamp = approval.get("actor"), approval.get("approved_at")
    try:
        if (
            not isinstance(actor, str)
            or not actor.strip()
            or not isinstance(timestamp, str)
        ):
            raise ValueError("missing actor or time")
        if datetime.fromisoformat(timestamp).utcoffset() is None:
            raise ValueError("missing timezone")
    except ValueError as exc:
        raise LocalPhaseError("Approval must record its human actor and time") from exc


def _read_spec(path, task, config):
    value = read_managed_text(
        path, spec_path(task), max_bytes=config.limits.max_spec_chars * 4
    )
    _validate_spec(value, config)
    return value


def _validate_spec(value, config):
    if not isinstance(value, str) or not value.strip():
        raise LocalPhaseError("Spec Harness returned no usable Markdown")
    if len(value) > config.limits.max_spec_chars:
        raise LocalPhaseError("Spec exceeds the configured character limit")


def _deliver_spec(store, task, sha):
    if task.spec_sha == sha:
        return task
    return store.update(
        task,
        spec_sha=sha,
        approval=None,
        review_report=None,
        risk_report=None,
        rework=None,
        integration=None,
    )


def _deliver_candidate(store, task, sha, *, risk_report=None):
    if task.candidate_sha == sha and task.risk_report == risk_report:
        return task
    return store.update(
        task,
        candidate_sha=sha,
        review_report=None,
        risk_report=risk_report,
        integration=None,
    )


def _execute_evidence(task, store, supplied):
    if supplied is None:
        lifecycle = TaskLifecycle(store.tasks_dir.parent, repo_root=store.repo_root)
        record = lifecycle.record(task.number, Phase.EXECUTE)
        if record is None or record.status is not RunStatus.SUCCEEDED:
            raise LocalPhaseError("Review requires a successful Execute Task Run")
        supplied = record.evidence
    evidence = TaskEvidence.load(supplied)
    if (
        evidence.approved_sha != task.spec_sha
        or evidence.implementation_sha != task.candidate_sha
    ):
        raise LocalPhaseError("Execute Evidence does not match this Spec and candidate")
    report = evidence.verification_report
    if not isinstance(report, dict) or report.get("success") is not True:
        raise LocalPhaseError("Review requires successful Verification Evidence")
    return {
        "approved_sha": evidence.approved_sha,
        "implementation_sha": evidence.implementation_sha,
        "change_summary": evidence.change_summary,
        "verification_report": report,
    }


def _save_review_output(claim, output: object) -> Path:
    """Keep the raw Review text so an unparsable report can be diagnosed."""
    saved = claim.log_path("harness-report.txt")
    try:
        write_text_file(saved, "" if output is None else str(output))
    except (OSError, RuntimePathError) as exc:
        raise LocalPhaseError(
            f"could not persist Review output at {saved}: {exc}"
        ) from exc
    claim.checkpoint(harness_report_path=str(saved))
    return saved


def _local_review_prompt(
    task: LocalTask,
    *,
    spec: str,
    spec_criteria: tuple[AcceptanceCriterion, ...],
    evidence: str,
    diff: str,
    instructions: str,
    visual_evidence: VisualEvidenceSummary | None = None,
) -> str:
    base = _prompt_sections(task.number, task, spec, evidence, diff).replace(
        f"## Task #{task.number}:", f"## Local Task {task.id}:"
    )
    criteria_guidance = (
        "\n\n## Structured Verdict Contract\n\n"
        "Inspect the code, diff, and controller Verification output independently; "
        "never trust any self-reported summary from the implementation Harness.\n"
        "Output a JSON object (either bare or inside a single ```json fenced block) "
        "containing:\n"
        '- "schema_version": 1\n'
        '- "version": 1\n'
        '- "verdict": "PASS" | "FAIL" | "NEEDS_HUMAN"\n'
        '- "criteria": array of objects {"id": "AC-1", "verify": '
        '"unit"|"e2e"|"command"|"screenshot"|"inspection", "met": true|false, '
        '"evidence": "...", "gap": null|"..."}\n'
        '- "findings": array of structured findings (same fields as above)\n'
        '- "summary": concise one-paragraph summary\n'
    )
    if spec_criteria:
        listed = "\n".join(
            f"- {item.id} (verify: {item.verify}): {item.text}"
            for item in spec_criteria
        )
        criteria_guidance += (
            "\nEvery Spec acceptance criterion below MUST appear in criteria[]:\n"
            f"{listed}\n"
        )
    prompt = base + criteria_guidance
    if visual_evidence is not None:
        prompt += "\n" + format_review_visual_evidence_section(visual_evidence)
    if instructions:
        prompt += f"\n\n## Repository Review instructions\n\n{instructions}"
    return prompt


def _deliver_review(
    store,
    task,
    report,
    claim,
    *,
    review_json: dict[str, Any],
    prose: str | None = None,
    spec_text: str | None = None,
):
    if task.review_report != report:
        task = store.update(task, review_report=report)
    assert task.candidate_sha is not None
    markdown = render_review_markdown(
        task_id=task.id,
        title=task.title,
        candidate_sha=task.candidate_sha,
        report=report,
        prose=prose,
    )
    path = store.save_report(task, markdown)
    write_task_text_artifact(store.repo_root, task.id, "review.md", markdown)
    write_task_json_artifact(store.repo_root, task.id, "review.json", review_json)
    claim.checkpoint(
        reviewed_sha=task.candidate_sha,
        review_report=report,
        local_report_path=str(path),
        local_delivery_completed=True,
    )
    _sync_ledger(store, task, spec_text=spec_text, review_override=review_json)
    return task


def _sync_ledger(
    store: LocalTaskStore,
    task: LocalTask,
    *,
    spec_text: str | None = None,
    review_override: dict[str, Any] | None = None,
    risk_override: dict[str, Any] | None = None,
) -> None:
    lifecycle = TaskLifecycle(store.tasks_dir.parent, repo_root=store.repo_root)
    sync_run_ledger(
        store.repo_root,
        task,
        lifecycle=lifecycle,
        spec_text=spec_text,
        review_override=review_override,
        risk_override=risk_override,
    )


def _cleanup(workspace, path, claim):
    if path is not None:
        finish_workshop_cleanup(workspace, path, success=True, claim=claim)


def _cancel(check, stage):
    if check is not None and check():
        raise LocalPhaseCancelled(f"local Phase cancelled {stage}")


def _sha(value):
    return value if isinstance(value, str) and _FULL_SHA.fullmatch(value) else None


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
