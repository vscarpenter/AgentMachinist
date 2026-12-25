"""Read-only inspection of one local Task and its exact saved candidate.

This view reads committed files and controller-owned Evidence. It never adopts
configuration, provisions a Workshop, invokes a Harness, or contacts a forge.
Display text is bounded and sanitized; it is not a replacement for the exact
committed source or raw logs.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import asdict
from functools import partial
from pathlib import Path, PurePosixPath
from typing import Any

from machinist.cancellation import CancellationError, CancellationStore
from machinist.config import (
    CONFIG_FILENAME,
    ConfigError,
    HarnessPhase,
    MachinistConfig,
)
from machinist.criteria import check_spec_criteria, format_criteria_checklist
from machinist.diagnostics import (
    describe_hidden_characters,
    hidden_characters,
    sanitize_diagnostic,
)
from machinist.evidence import EvidenceError, TaskEvidence
from machinist.lifecycle import (
    LifecycleError,
    Phase,
    RunRecord,
    RunStatus,
    TaskLifecycle,
)
from machinist.local_artifacts import build_task_rounds, read_task_json_artifact
from machinist.local_setup import load_local_config, local_setup_pending
from machinist.local_tasks import (
    LocalTask,
    LocalTaskError,
    LocalTaskStore,
    effective_base_sha,
)
from machinist.local_workflow import LocalWorkflow
from machinist.local_workspace import LocalWorkspace
from machinist.observability import build_run_report
from machinist.phases.review import ReviewPhaseError, parse_review_report
from machinist.process import run_supervised
from machinist.publication import PublicationError, ready_candidate
from machinist.risk import evaluate_git_risk, format_risk_banner
from machinist.transitions import classify_local_task, with_pending_cancellation
from machinist.verification import GateStatus
from machinist.visual_evidence import load_visual_evidence
from machinist.workspace import Workspace, WorkspaceError

_MAX_DIFF_BYTES = 2 * 1024 * 1024
_MAX_SPEC_BYTES = 8 * 1024 * 1024
_MAX_SPEC_CHARS = 20_000
_MAX_DIFF_CHARS = 40_000
_MAX_ITEMS = 30
_MAX_HISTORY = 50
_MAX_SUMMARY_ITEMS = 8
_FULL_SHA = re.compile(r"[0-9a-fA-F]{40}")


class LocalInspectionError(Exception):
    """A local Task cannot be safely read for inspection."""


def build_local_inspection(repo_root: Path, task_id: str) -> dict[str, Any]:
    """Build a bounded, JSON-safe decision view without changing local state.

    Incomplete and corrupt Evidence stays visible. A changed branch, mismatched
    Evidence, or failed read removes delivery eligibility from this view rather
    than showing an actionable integration command for an unproven candidate.
    """
    try:
        root = Path(repo_root).resolve()
        store = LocalTaskStore(root)
        task = store.get(task_id)
        setup_pending = local_setup_pending(root, task_id)
        config = MachinistConfig() if setup_pending else load_local_config(root)
        lifecycle = TaskLifecycle(root / ".machinist/runs/local", repo_root=root)
        runs = build_run_report(lifecycle, issue=task.number)
        records: dict[Phase, RunRecord | None] = {phase: None for phase in Phase}
        records.update({record.phase: record for record in runs.current})
        claim_held = lifecycle.claim_held(task.number)
        decision = with_pending_cancellation(
            classify_local_task(
                task,
                records=records,
                claim_held=claim_held,
                configured=not setup_pending,
            ),
            task.id,
            pending=CancellationStore(
                root / ".machinist/runs/local", repo_root=root
            ).requested(task.number),
            claim_held=claim_held,
        )
        is_integrated = decision.state == "integrated"
        is_abandoned = decision.state == "abandoned"
        is_terminal = is_integrated or is_abandoned
        is_needs_human = decision.state == "needs_human"
        workspace = LocalWorkspace(root, config.workspace)
        issues: list[str] = []
        spec = _saved_spec(task, records[Phase.SPEC], workspace, issues)
        candidate: dict[str, Any] = {"sha": None, "verified": False, "reviewed": False}
        verification = _verification(records[Phase.SPEC], "baseline")
        execute = records[Phase.EXECUTE]
        execute_evidence = (
            TaskEvidence.load(execute.evidence) if execute is not None else None
        )
        failed_rework_execute = (
            is_needs_human
            and _current_approval(task)
            and execute is not None
            and execute.status is RunStatus.FAILED
            and execute_evidence is not None
            and execute_evidence.approved_sha == task.spec_sha
            and isinstance(execute.evidence.get("verification_report"), dict)
        )
        if (
            _current_approval(task)
            and execute is not None
            and execute_evidence is not None
            and execute_evidence.approved_sha == task.spec_sha
            and isinstance(execute.evidence.get("verification_report"), dict)
            and (
                not task.candidate_sha
                or execute_evidence.implementation_sha == task.candidate_sha
            )
        ):
            verification = _verification(execute, "execute")
        diff = None
        task_changes = None
        risk = None
        review = None

        if task.candidate_sha and _current_approval(task):
            candidate["sha"] = task.candidate_sha
            if _bound_execute(task, execute) and spec["verified"]:
                verification = _verification(execute, "execute")
                candidate_ref_ok = False
                if verification is None or verification["success"] is not True:
                    issues.append("Candidate has no successful Verification report.")
                elif is_integrated:
                    try:
                        if (
                            workspace.resolve_commit(task.candidate_sha)
                            != task.candidate_sha
                        ):
                            issues.append("Integrated candidate commit is unavailable.")
                        else:
                            candidate_ref_ok = True
                    except WorkspaceError as exc:
                        issues.append(
                            f"Cannot inspect the integrated candidate commit: {exc}"
                        )
                elif is_abandoned:
                    try:
                        if (
                            workspace.resolve_commit(task.candidate_sha)
                            == task.candidate_sha
                        ):
                            candidate_ref_ok = True
                    except WorkspaceError:
                        pass
                elif workspace.branch_sha(task.branch) != task.candidate_sha:
                    issues.append("Local candidate branch changed since Execute.")
                else:
                    candidate_ref_ok = True
                if candidate_ref_ok:
                    candidate["verified"] = True
                    try:
                        diff, task_changes = _exact_diffs(root, workspace, task, config)
                        risk = _inspection_risk(
                            root,
                            workspace,
                            task,
                            config,
                            is_integrated=is_integrated,
                        )
                    except WorkspaceError as exc:
                        issues.append(f"Cannot inspect the exact candidate diff: {exc}")
                    review = _exact_review(task, records[Phase.REVIEW], issues)
                    if review is None:
                        review = _invalid_review(root, task, records[Phase.REVIEW])
                    if (
                        review is not None
                        and review.get("completed") is True
                        and not issues
                        and not is_needs_human
                    ):
                        if not is_terminal:
                            ready_candidate(task, workspace, lifecycle)
                        candidate["reviewed"] = True
            elif failed_rework_execute:
                verification = _verification(execute, "execute")
            else:
                issues.append(
                    "Execute Evidence does not match this Spec and candidate."
                )
                # An unbound Execute report is not this candidate's check.
                verification = None
        elif task.spec_sha and spec["verified"] and not is_abandoned:
            if workspace.branch_sha(task.branch) != task.spec_sha:
                issues.append("Local Spec branch changed since the saved plan.")

        # Recheck after collecting text: a concurrent Phase or Task change must
        # not combine the old plan with a new candidate or findings.
        if store.get(task.id) != task:
            issues.append("Task changed during inspection; inspect it again.")
        try:
            if any(
                lifecycle.record(task.number, phase) != record
                for phase, record in records.items()
            ):
                issues.append(
                    "Phase Evidence changed during inspection; inspect again."
                )
        except LifecycleError:
            issues.append("Current Phase Evidence is corrupt or unavailable.")
        expected_branch = (
            task.candidate_sha
            if candidate["verified"] or (failed_rework_execute and task.candidate_sha)
            else task.spec_sha
        )
        if (
            not is_terminal
            and expected_branch
            and workspace.branch_sha(task.branch) != expected_branch
        ):
            issues.append("Local Task branch changed; inspect its commit history.")
            diff = None
            task_changes = None
            candidate["verified"] = False
        if (
            not is_terminal
            and not is_needs_human
            and task.candidate_sha
            and candidate["reviewed"]
            and not issues
        ):
            ready_candidate(store.get(task.id), workspace, lifecycle)

        corrupt = [
            {
                "path": _text(artifact.path),
                "kind": _text(artifact.kind),
                "phase": artifact.phase,
                "attempt": artifact.attempt,
            }
            for artifact in runs.corrupt[:_MAX_ITEMS]
        ]
        if any(artifact.kind == "projection" for artifact in runs.corrupt):
            issues.append(
                "A current Task Run projection is corrupt; restore valid Evidence."
            )
        if issues:
            candidate["reviewed"] = False
        # Clearing a pending cancellation does not repair Evidence, so it must
        # not hide the problem the way a retry or a running Phase's cancel does.
        recovery_action = decision.next_action.startswith(
            (
                "machinist retry ",
                "machinist continue ",
                "machinist cancel ",
            )
        ) and not decision.next_action.endswith(" --clear")
        state = (
            "evidence unavailable"
            if issues and not recovery_action and not is_abandoned
            else decision.state
        )
        action = (
            shlex.join(["git", "log", "--oneline", task.branch])
            if issues and not recovery_action and not is_abandoned
            else decision.next_action
        )
        next_actions = [] if is_abandoned else [_text(action)]
        if (
            state == "ready to integrate"
            and candidate["reviewed"]
            and task.integration is None
            and not (task.publication and task.publication.get("stage") == "publishing")
        ):
            next_actions.append(
                shlex.join(
                    [
                        "machinist",
                        "amend",
                        task.id,
                        "--feedback",
                        "Describe the changes you want.",
                    ]
                )
            )
        # The run report groups attempts by Phase name; the trim below must
        # keep the newest attempts across Phases, so order them by time first.
        history = sorted(
            runs.history,
            key=lambda record: (record.started_at, record.phase.value, record.attempt),
        )
        amend_branch_sha = (
            workspace.branch_sha(task.branch)
            if not is_terminal and isinstance(task.amendment_restore, dict)
            else None
        )
        amendment_withdrawable = LocalWorkflow.is_amendment_withdrawable(
            task,
            records=records,
            claim_held=claim_held,
            branch_sha=amend_branch_sha,
        )
        return {
            "schema_version": 1,
            "task_id": task.id,
            "title": _text(task.title, limit=500),
            "base_branch": _text(task.base_branch, limit=500),
            "base_sha": task.base_sha,
            "onto_base_sha": task.onto_base_sha,
            "branch": _text(task.branch, limit=500),
            "objective": _text(task.body, limit=4_000),
            "state": state,
            "source": _sanitize_source(task.source),
            "approval": _sanitize_approval(task.approval),
            "spec": spec,
            "candidate": candidate,
            "diff": diff,
            "task_changes": task_changes,
            "risk": risk,
            "rework": _sanitize_rework(task.rework),
            "visual_evidence": _sanitize_visual_evidence(
                load_visual_evidence(root, task.id)
            ),
            "integration": _sanitize_integration(task.integration),
            "publication": _sanitize_publication(task.publication),
            "abandoned": _sanitize_abandoned(task.abandoned),
            "amendment_withdrawable": amendment_withdrawable,
            "unplanned_paths": _unplanned_paths(spec, diff),
            "verification": verification,
            "review": review,
            "rounds": _sanitize_rounds(
                build_task_rounds(lifecycle, task)[-_MAX_HISTORY:]
            ),
            "history": [
                _attempt(record, lifecycle) for record in history[-_MAX_HISTORY:]
            ],
            "history_total": len(runs.history),
            "corrupt": corrupt,
            "corrupt_total": len(runs.corrupt),
            "issues": [_text(issue) for issue in dict.fromkeys(issues)],
            "next_action": _text(action),
            "next_actions": next_actions,
        }
    except (
        CancellationError,
        ConfigError,
        LocalTaskError,
        LifecycleError,
        WorkspaceError,
        PublicationError,
        EvidenceError,
        OSError,
        ValueError,
    ) as exc:
        raise LocalInspectionError(
            sanitize_diagnostic(f"Cannot inspect local Task {task_id}: {exc}")
        ) from exc


def render_local_inspection(
    repo_root: Path, task_id: str, *, as_json: bool = False
) -> str:
    """Return human text or JSON for the CLI to print; no files are written."""
    payload = build_local_inspection(repo_root, task_id)
    if as_json:
        return json.dumps(payload, indent=2, sort_keys=True)
    return format_local_inspection(payload)


def format_local_inspection(
    payload: dict[str, Any], *, displayed_spec_sha: str | None = None
) -> str:
    """Render the decision, skipping only a verified plan already shown in full."""
    lines = [
        f"{payload['task_id']}: {payload['title']}",
        f"State: {payload['state']}",
        "",
        *_decision_summary(payload),
        "",
        "Objective",
        payload["objective"],
        "",
        "Saved plan",
    ]
    spec = payload["spec"]
    if spec["sha"]:
        lines.append(f"Spec commit: {spec['sha']}")
    if displayed_spec_sha and spec["verified"] and spec["sha"] == displayed_spec_sha:
        lines.append("You approved the plan shown above.")
    else:
        lines.append(spec["text"] or "No verified saved plan is available yet.")
    if spec["truncated"] and spec["command"] and spec["sha"] != displayed_spec_sha:
        lines.extend(
            [
                "Read the complete plan before approving; this preview is truncated.",
                f"Full plan: {spec['command']}",
            ]
        )
    candidate = payload["candidate"]
    if candidate["sha"]:
        lines.extend(["", f"Candidate commit: {candidate['sha']}"])
    diff = payload["diff"]
    if diff is not None:
        lines.extend(
            [
                "",
                "Changed files (latest Execute)",
                *diff["changed_files"],
                "",
                "Candidate diff (latest Execute: Spec to candidate)",
                diff["text"],
            ]
        )
        if diff["truncated"]:
            lines.append(f"Full diff: {diff['command']}")
    verification = payload["verification"]
    lines.extend(["", "Check results"])
    if verification is None:
        lines.append("No Verification report is available for this Task yet.")
    else:
        lines.append(f"Source: {verification['phase']}")
        for gate in verification["gates"]:
            requirement = "required" if gate["required"] else "advisory"
            lines.append(f"  {gate['name']}: {gate['status']} ({requirement})")
            if gate.get("error"):
                lines.append(f"    {gate['error']}")
            if gate.get("stderr_excerpt"):
                lines.append(f"    {gate['stderr_excerpt']}")
        if verification["gate_count"] > len(verification["gates"]):
            lines.append(
                f"Showing the first {len(verification['gates'])} of {verification['gate_count']} Gates."
            )
    lines.extend(["", "Independent Review"])
    review = payload["review"]
    if review is None:
        lines.append("No completed Review is bound to this exact candidate.")
    elif (
        review.get("completed") is False
        or review.get("review_parse_status") == "invalid"
    ):
        if review.get("review_parse_status") == "invalid":
            lines.append("Review incomplete (invalid review JSON).")
        else:
            lines.append("Review incomplete.")
        if review.get("reviewed_sha"):
            lines.append(f"Candidate commit: {review['reviewed_sha']}")
        if review.get("verdict"):
            lines.append(f"Verdict: {review['verdict']}")
        lines.append(review["summary"])
    else:
        lines.append(f"Reviewed commit: {review['reviewed_sha']}")
        if review.get("verdict"):
            lines.append(f"Verdict: {review['verdict']}")
        lines.append(review["summary"])
        checklist = format_criteria_checklist(review)
        if checklist:
            lines.append("Criteria:")
            lines.extend(f"  {item}" for item in checklist)
        for finding in review["findings"]:
            lines.extend(
                [
                    f"  {finding['severity']} / {finding['confidence']} confidence: {finding['file']}:{finding['line']}",
                    f"    Requirement: {finding['requirement']}",
                    f"    {finding['message']}",
                    f"    Suggested fix: {finding['remediation']}",
                ]
            )
        if review["finding_count"] == 0:
            lines.append("No findings reported.")
        if review["finding_count"] > len(review["findings"]):
            lines.append(
                f"Showing the first {len(review['findings'])} of {review['finding_count']} findings."
            )
        lines.append(
            "Findings are advisory; accepting this change remains your decision."
        )
    lines.extend(["", "Attempt history"])
    for attempt in payload["history"]:
        lines.append(
            f"  {attempt['phase']} attempt {attempt['attempt']}: {attempt['status']}"
        )
        if attempt["phase"] == "spec":
            if attempt["spec_sha"]:
                lines.append(f"    Plan commit: {attempt['spec_sha']}")
            if attempt["local_feedback"]:
                lines.append(f"    Requested plan change: {attempt['local_feedback']}")
        if attempt["error"]:
            lines.extend([f"    {attempt['error']}", f"    Logs: {attempt['log_dir']}"])
    if payload["history_total"] > len(payload["history"]):
        lines.append(
            f"Showing the latest {len(payload['history'])} of {payload['history_total']} attempts."
        )
    for artifact in payload["corrupt"]:
        lines.append(
            f"Corrupt Task Run artifact ({artifact['kind']}): {artifact['path']}"
        )
    for issue in payload["issues"]:
        lines.append(f"Inspection issue: {issue}")
    lines.extend(["", *_next_actions(payload)])
    return "\n".join(lines)


def _next_actions(payload: dict[str, Any]) -> list[str]:
    actions = payload["next_actions"]
    if not actions:
        return []
    return [f"Next: {actions[0]}"] + [f"Or amend: {action}" for action in actions[1:]]


def _summary_text(value: object, *, limit: int) -> str:
    """Render each header field on one physical line after bounded sanitizing."""
    return " ".join(_text(value, limit=limit).split())


def _decision_summary(payload: dict[str, Any]) -> list[str]:
    """Keep the decision visible above large plans, diffs, and advisory reports."""
    lines = ["Decision summary"]
    candidate = payload["candidate"]
    if candidate["sha"]:
        lines.append(f"Candidate commit: {candidate['sha']}")
    abandoned = payload.get("abandoned")
    if isinstance(abandoned, dict):
        prev = _summary_text(abandoned.get("previous_state") or "unknown", limit=100)
        reason = abandoned.get("reason")
        at = _summary_text(abandoned.get("abandoned_at") or "", limit=100)
        detail = f"from {prev}"
        if isinstance(reason, str) and reason.strip():
            detail += f" ({_summary_text(reason, limit=300)})"
        if at:
            detail += f" at {at}"
        lines.append(f"Abandoned: {detail}")
    risk = payload.get("risk")
    if isinstance(risk, dict):
        lines.append(format_risk_banner(risk))
    rework = payload.get("rework")
    if isinstance(rework, dict):
        status = _summary_text(rework.get("status") or "unknown", limit=100)
        if status == "needs_human":
            reason = _summary_text(rework.get("reason") or "needs_human", limit=100)
            summary = _summary_text(rework.get("summary") or "", limit=300)
            lines.append(
                f"Rework: needs_human ({reason}): {summary}"
                if summary
                else f"Rework: needs_human ({reason})"
            )
        elif (
            rework.get("rounds_used") is not None
            and rework.get("max_rounds") is not None
        ):
            lines.append(
                f"Rework: {status} ({rework['rounds_used']}/{rework['max_rounds']} rounds used)"
            )
        else:
            lines.append(f"Rework: {status}")
    visual = payload.get("visual_evidence")
    if isinstance(visual, dict):
        paired = visual.get("paired_files")
        before = visual.get("before_files")
        after = visual.get("after_files")
        paired_count = len(paired) if isinstance(paired, list) else 0
        before_count = len(before) if isinstance(before, list) else 0
        after_count = len(after) if isinstance(after, list) else 0
        lines.append(
            f"Visual evidence: {paired_count} paired "
            f"({before_count} before, {after_count} after)"
        )
    integration = payload.get("integration")
    if isinstance(integration, dict):
        integ_status = _summary_text(integration.get("status") or "pending", limit=100)
        conflicts = integration.get("conflicting_paths")
        if isinstance(conflicts, list) and conflicts:
            shown = ", ".join(
                _summary_text(path, limit=200)
                for path in conflicts[:_MAX_SUMMARY_ITEMS]
            )
            total = integration.get("conflicting_path_count", len(conflicts))
            more = total - len(conflicts[:_MAX_SUMMARY_ITEMS])
            lines.append(
                f"Integration: {integ_status} (conflicts: {shown}"
                + (f" and {more} more)" if more > 0 else ")")
            )
        elif integration.get("integrated_sha") or integration.get("observed_sha"):
            sha = _summary_text(
                integration.get("integrated_sha") or integration.get("observed_sha"),
                limit=64,
            )
            lines.append(f"Integration: {integ_status} ({sha})")
        elif isinstance(integration.get("verification_report"), dict):
            outcome = (
                "passed"
                if integration["verification_report"].get("success") is True
                else "failed"
            )
            lines.append(f"Integration: {integ_status} (rebased gates {outcome})")
        else:
            lines.append(f"Integration: {integ_status}")
    changes = payload["task_changes"]
    if changes is None:
        lines.append("Task changes: no verified candidate diff is available.")
    else:
        paths = changes["changed_files"][:_MAX_SUMMARY_ITEMS]
        base_label = (
            "replayed base" if payload.get("onto_base_sha") else "original base"
        )
        lines.append(
            f"Task changes ({base_label} to candidate): {changes['changed_file_count']} files"
        )
        lines.extend(f"  {_summary_text(path, limit=200)}" for path in paths)
        if changes["changed_file_count"] > len(paths):
            lines.extend(
                [
                    f"Showing {len(paths)} of {changes['changed_file_count']} Task paths in this summary.",
                    f"Full file list: {changes['command']}",
                ]
            )
    verification = payload["verification"]
    if verification is None:
        lines.append("Verification: no valid report is available.")
    else:
        counts = ", ".join(
            f"{verification['status_counts'][status.value]} {status.value}"
            for status in GateStatus
            if status.value in verification["status_counts"]
        )
        outcome = "requirements passed" if verification["success"] else "blocked"
        lines.append(f"Verification ({verification['phase']}): {outcome}; {counts}")
        gates = verification["summary_gates"]
        for gate in gates:
            requirement = "required" if gate["required"] else "advisory"
            lines.append(
                f"  {_summary_text(gate['name'], limit=120)}: {gate['status']} ({requirement})"
            )
        if verification["gate_count"] > len(gates):
            lines.append(
                f"Showing {len(gates)} of {verification['gate_count']} Gates in this summary."
            )
    review = payload["review"]
    if review is None:
        lines.append("Independent Review: no completed exact-candidate report.")
    elif (
        review.get("completed") is False
        or review.get("review_parse_status") == "invalid"
    ):
        detail = (
            "invalid review JSON"
            if review.get("review_parse_status") == "invalid"
            else "not completed"
        )
        verdict_suffix = (
            f" Verdict: {review['verdict']}." if review.get("verdict") else ""
        )
        lines.append(f"Independent Review: incomplete ({detail}).{verdict_suffix}")
    else:
        counts = review["severity_counts"]
        verdict_suffix = (
            f" Verdict: {review['verdict']}." if review.get("verdict") else ""
        )
        lines.append(
            f"Independent Review: {review['finding_count']} findings "
            f"({counts['high']} high, {counts['medium']} medium, {counts['low']} low); advisory."
            f"{verdict_suffix}"
        )
        for item in format_criteria_checklist(review)[:_MAX_SUMMARY_ITEMS]:
            lines.append(f"  {item}")
        for finding in review["high_findings"]:
            lines.append(
                f"  High: {_summary_text(finding['file'], limit=120)}:"
                f"{_summary_text(finding['line'], limit=20)}: "
                f"{_summary_text(finding['message'], limit=200)}"
            )
        if counts["high"] > len(review["high_findings"]):
            lines.append(
                f"Showing {len(review['high_findings'])} of {counts['high']} high findings in this summary."
            )
    control = (changes or {}).get("control_paths")
    if control:
        shown = ", ".join(
            f"{_summary_text(entry['path'], limit=200)} ({entry['role']})"
            for entry in control[:_MAX_SUMMARY_ITEMS]
        )
        more = changes["control_path_count"] - _MAX_SUMMARY_ITEMS
        lines.append(
            f"Control files changed (advisory): {shown}"
            + (f" and {more} more" if more > 0 else "")
        )
    hidden = (payload.get("spec") or {}).get("hidden_characters")
    if hidden:
        lines.append(
            "Hidden characters in the plan (advisory): "
            + describe_hidden_characters(hidden)
        )
    unplanned = payload.get("unplanned_paths")
    if unplanned:
        shown = ", ".join(
            _summary_text(path, limit=200) for path in unplanned[:_MAX_SUMMARY_ITEMS]
        )
        more = len(unplanned) - _MAX_SUMMARY_ITEMS
        lines.append(
            f"Not named in the plan (advisory): {shown}"
            + (f" and {more} more" if more > 0 else "")
        )
    lines.extend(_next_actions(payload))
    return lines


# A file name has a stem of two or more characters and a short extension, so
# "e.g." and version numbers such as 0.21.0 do not count as named files.
_FILE_NAME = re.compile(r"[A-Za-z0-9_\-]{2,}\.[A-Za-z][A-Za-z0-9]{0,7}$")
_PATH_TOKEN = re.compile(r"[A-Za-z0-9_.\-]+(?:/[A-Za-z0-9_.\-]+)*")


def _unplanned_paths(
    spec: dict[str, Any], diff: dict[str, Any] | None
) -> list[str] | None:
    """Changed paths the plan never mentioned, by full path or file name.

    Advisory only: an extra test file should not fail Execute. A plan that
    names no files says nothing, so this stays quiet rather than flag everything.
    """
    text = spec.get("text") if isinstance(spec, dict) else None
    if not text or diff is None:
        return None
    tokens = {
        token.strip(".")
        for token in _PATH_TOKEN.findall(text)
        if "/" in token or _FILE_NAME.search(token.strip("."))
    }
    if not tokens:
        return None
    names = {PurePosixPath(token).name for token in tokens}
    return [
        path
        for path in diff["changed_files"]
        if path not in tokens and PurePosixPath(path).name not in names
    ]


# Shell punctuation and quotes that may sit beside a path in a gate command.
_COMMAND_BREAKS = frozenset(" \t\n;&|()<>\"'`=")
_SHELL_ESCAPE = re.compile(r"\\(.)")


def _names_path(command: str, path: str) -> bool:
    """True when a gate command names this path: bare, quoted, or escaped.

    The path must stand between shell breaks, so a path that only ends or
    starts a longer one does not count. Matching the text instead of shell
    words finds a quoted path with spaces at any nesting depth.
    """
    for text in (command, _SHELL_ESCAPE.sub(r"\1", command)):
        start = text.find(path)
        while start != -1:
            end = start + len(path)
            before = text[:start].removesuffix("./")
            if (not before or before[-1] in _COMMAND_BREAKS) and (
                end == len(text) or text[end] in _COMMAND_BREAKS
            ):
                return True
            start = text.find(path, start + 1)
    return False


def _control_paths(config: MachinistConfig, paths: list[str]) -> list[dict[str, str]]:
    """Changed files that define the checks or instruct later Phases.

    Advisory only. Gates run in the Workshop, so a candidate that edits a gate
    script was checked by its own edit. A gate file is one a gate command names
    as a path. A gate that runs through a manifest, such as ``npm test``, is not
    traced to that manifest, because flagging every manifest edit would be noise.
    """
    commands = [gate.command for gate in config.resolved_verification_gates()]
    instruction_files = {
        path
        for phase in HarnessPhase
        for path in config.instructions.for_phase(phase).paths
    }
    found = []
    for path in paths:
        if any(_names_path(command, path) for command in commands):
            role = "gate"
        elif path in instruction_files:
            role = "instructions"
        elif path == CONFIG_FILENAME:
            role = "configuration"
        elif path.startswith(".github/workflows/") or path == ".gitlab-ci.yml":
            role = "workflow"
        else:
            continue
        found.append({"path": path, "role": role})
    return found


def _text(value: object, *, limit: int = 1_000) -> str:
    return sanitize_diagnostic(value, limit=limit)


def _saved_spec(
    task: LocalTask,
    record: RunRecord | None,
    workspace: LocalWorkspace,
    issues: list[str],
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "sha": task.spec_sha,
        "verified": False,
        "text": None,
        "truncated": False,
        "command": None,
        "hidden_characters": None,
        "criteria": None,
    }
    if task.spec_sha is None:
        return result
    if record is None or TaskEvidence.load(record.evidence).spec_sha != task.spec_sha:
        issues.append("Saved Spec does not match successful Spec Evidence.")
        return result
    if record.status is not RunStatus.SUCCEEDED:
        issues.append(
            "Saved Spec delivery is incomplete; retry the Spec Phase before Approval."
        )
    try:
        raw = workspace.read_at_commit(
            task.spec_sha,
            f".machinist/specs/task-{task.number}-spec.md",
            max_bytes=_MAX_SPEC_BYTES,
        )
    except WorkspaceError as exc:
        issues.append(f"Cannot read the exact saved Spec: {exc}")
        return result
    result.update(
        verified=record.status is RunStatus.SUCCEEDED,
        text=_text(raw, limit=_MAX_SPEC_CHARS),
        truncated=len(sanitize_diagnostic(raw, limit=len(raw))) > _MAX_SPEC_CHARS,
        command=shlex.join(
            [
                "git",
                "show",
                f"{task.spec_sha}:.machinist/specs/task-{task.number}-spec.md",
            ]
        ),
        # Counted in the committed text: the preview above is sanitized.
        hidden_characters=hidden_characters(raw),
        criteria=check_spec_criteria(raw),
    )
    return result


def _current_approval(task: LocalTask) -> bool:
    approval = task.approval
    if approval is None:
        return False
    return all(
        approval.get(key) == value
        for key, value in {
            "repository": task.repository,
            "task_id": task.id,
            "spec_sha": task.spec_sha,
        }.items()
    )


def _bound_execute(task: LocalTask, record: RunRecord | None) -> bool:
    if record is None or record.status is not RunStatus.SUCCEEDED:
        return False
    evidence = TaskEvidence.load(record.evidence)
    return (
        evidence.approved_sha == task.spec_sha
        and evidence.implementation_sha == task.candidate_sha
    )


def _inspection_risk(
    root: Path,
    workspace: LocalWorkspace,
    task: LocalTask,
    config: MachinistConfig,
    *,
    is_integrated: bool,
) -> dict[str, Any]:
    task_spec_path = f".machinist/specs/task-{task.number}-spec.md"
    if is_integrated and isinstance(task.integration, dict):
        reverified_base = task.integration.get("reverified_base_sha")
        rebased_sha = task.integration.get("rebased_sha")
        if (
            isinstance(reverified_base, str)
            and _FULL_SHA.fullmatch(reverified_base)
            and isinstance(rebased_sha, str)
            and _FULL_SHA.fullmatch(rebased_sha)
        ):
            try:
                return evaluate_git_risk(
                    root,
                    workspace,
                    base_sha=reverified_base,
                    spec_sha=None,
                    candidate_sha=rebased_sha,
                    task_spec_path=task_spec_path,
                    policy=config.risk_policy,
                ).as_dict()
            except WorkspaceError:
                if isinstance(task.risk_report, dict):
                    return dict(task.risk_report)
                raise
    assert task.candidate_sha is not None
    return evaluate_git_risk(
        root,
        workspace,
        base_sha=effective_base_sha(task),
        spec_sha=task.spec_sha,
        candidate_sha=task.candidate_sha,
        task_spec_path=task_spec_path,
        policy=config.risk_policy,
    ).as_dict()


def _exact_diffs(
    root: Path, local: LocalWorkspace, task: LocalTask, config: MachinistConfig
) -> tuple[dict[str, Any], dict[str, Any]]:
    assert task.spec_sha and task.candidate_sha
    base_sha = effective_base_sha(task)
    # Resolution validates exact commit references through the Workshop's
    # custody boundary. Git receives no caller-supplied flags or external tools.
    for sha in (base_sha, task.spec_sha, task.candidate_sha):
        if local.resolve_commit(sha) != sha:
            raise WorkspaceError("Task diff reference is not its exact commit")
    git = Workspace(
        root,
        local.config,
        runner=partial(run_supervised, max_output_bytes=_MAX_DIFF_BYTES),
    )
    controls = (
        "--no-optional-locks",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-color",
    )
    refs = (task.spec_sha, task.candidate_sha, "--")
    names = git._git(root, *controls, "--name-only", "-z", *refs)
    raw = git._git(root, *controls, "--no-renames", *refs)
    changed_files = [name for name in names.split("\0") if name]
    task_refs = (base_sha, task.candidate_sha, "--")
    task_names = git._git(root, *controls, "--name-only", "-z", *task_refs)
    task_files = [name for name in task_names.split("\0") if name]
    # Classified over every Task path, before the display list is trimmed.
    control = _control_paths(config, task_files)
    text = _text(raw, limit=_MAX_DIFF_CHARS)
    diff = {
        "base_sha": task.spec_sha,
        "candidate_sha": task.candidate_sha,
        "changed_files": [
            _text(name, limit=500) for name in changed_files[:_MAX_ITEMS]
        ],
        "changed_file_count": len(changed_files),
        "text": text,
        "truncated": len(sanitize_diagnostic(raw, limit=len(raw))) > _MAX_DIFF_CHARS,
        "command": shlex.join(["git", "diff", "--no-ext-diff", "--no-textconv", *refs]),
    }
    task_changes = {
        "base_sha": base_sha,
        "candidate_sha": task.candidate_sha,
        "changed_files": [_text(name, limit=500) for name in task_files[:_MAX_ITEMS]],
        "changed_file_count": len(task_files),
        "command": shlex.join(
            ["git", "diff", "--no-ext-diff", "--no-textconv", "--name-only", *task_refs]
        ),
        "control_paths": [
            {"path": _text(entry["path"], limit=500), "role": entry["role"]}
            for entry in control[:_MAX_ITEMS]
        ],
        "control_path_count": len(control),
    }
    return diff, task_changes


def _sanitize_fields(
    data: dict[str, Any],
    *,
    str_limits: dict[str, int] | None = None,
    int_keys: tuple[str, ...] = (),
    float_keys: tuple[str, ...] = (),
    nullable_str_limits: dict[str, int] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, limit in (str_limits or {}).items():
        value = data.get(key)
        if isinstance(value, str):
            result[key] = _text(value, limit=limit)
    for key, limit in (nullable_str_limits or {}).items():
        if key in data:
            value = data[key]
            if value is None:
                result[key] = None
            elif isinstance(value, str):
                result[key] = _text(value, limit=limit)
    for key in int_keys:
        value = data.get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            result[key] = value
    for key in float_keys:
        value = data.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            result[key] = value
    return result


def _sanitize_source(source: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(source, dict):
        return None
    return _sanitize_fields(
        source,
        str_limits={
            "provider": 100,
            "host": 255,
            "repository": 500,
            "url": 1_000,
        },
        int_keys=("number",),
    )


def _sanitize_approval(approval: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(approval, dict):
        return None
    return _sanitize_fields(
        approval,
        str_limits={
            "repository": 500,
            "task_id": 40,
            "spec_sha": 64,
            "replayed_from_spec_sha": 64,
            "actor": 200,
            "approved_at": 100,
        },
    )


def _sanitize_rework(rework: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(rework, dict):
        return None
    result = _sanitize_fields(
        rework,
        str_limits={
            "status": 100,
            "reason": 200,
            "summary": 2_000,
            "retry_command": 500,
            "last_fingerprint": 200,
        },
        int_keys=("rounds_used", "max_rounds"),
    )
    branches = rework.get("round_branches")
    if isinstance(branches, list):
        result["round_branches"] = [
            _text(branch, limit=500)
            for branch in branches[:_MAX_ITEMS]
            if isinstance(branch, str)
        ]
    return result


def _sanitize_visual_evidence(
    manifest: dict[str, Any] | None,
) -> dict[str, Any] | None:
    if not isinstance(manifest, dict):
        return None
    result = _sanitize_fields(
        manifest,
        str_limits={
            "base_sha": 64,
            "candidate_sha": 64,
            "command": 1_000,
            "before_dir": 500,
            "after_dir": 500,
            "captured_at": 100,
        },
        int_keys=("schema_version",),
    )
    for key in (
        "before_files",
        "after_files",
        "paired_files",
        "before_only",
        "after_only",
    ):
        value = manifest.get(key)
        if isinstance(value, list):
            result[key] = [
                _text(item, limit=500)
                for item in value[:_MAX_ITEMS]
                if isinstance(item, str)
            ]
    return result


def _sanitize_integration(integration: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(integration, dict):
        return None
    result = _sanitize_fields(
        integration,
        str_limits={
            "status": 100,
            "base_branch": 500,
            "base_sha": 64,
            "target_base_sha": 64,
            "reverified_base_sha": 64,
            "candidate_sha": 64,
            "rebased_sha": 64,
            "integrated_sha": 64,
            "observed_sha": 64,
            "log_dir": 500,
        },
        float_keys=("duration_seconds",),
    )
    conflicts = integration.get("conflicting_paths")
    if isinstance(conflicts, list):
        str_conflicts = [path for path in conflicts if isinstance(path, str)]
        result["conflicting_paths"] = [
            _text(path, limit=500) for path in str_conflicts[:_MAX_ITEMS]
        ]
        result["conflicting_path_count"] = len(str_conflicts)
    if "verification_report" in integration:
        result["verification_report"] = _verification_from_report(
            integration["verification_report"], phase="integration"
        )
    return result


def _sanitize_publication(publication: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(publication, dict):
        return None
    return _sanitize_fields(
        publication,
        str_limits={
            "provider": 100,
            "host": 255,
            "repository": 500,
            "branch": 500,
            "base_branch": 500,
            "stage": 100,
            "intended_sha": 64,
            "published_sha": 64,
            "url": 1_000,
        },
        nullable_str_limits={"expected_remote_sha": 64},
        int_keys=("version", "change_number"),
    )


def _sanitize_abandoned(abandoned: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(abandoned, dict):
        return None
    return _sanitize_fields(
        abandoned,
        str_limits={
            "abandoned_at": 100,
            "previous_state": 100,
        },
        nullable_str_limits={"reason": 500},
    )


def _sanitize_rounds(rounds: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sanitized: list[dict[str, Any]] = []
    for item in rounds:
        failing_gates = item.get("failing_gates")
        failed_criteria = item.get("failed_criteria")
        duration = item.get("duration_seconds")
        sanitized.append(
            {
                "round": item["round"],
                "implement_harness": _text(item["implement_harness"], limit=100)
                if isinstance(item.get("implement_harness"), str)
                else None,
                "review_harness": _text(item["review_harness"], limit=100)
                if isinstance(item.get("review_harness"), str)
                else None,
                "gate_status": _text(item["gate_status"], limit=40)
                if isinstance(item.get("gate_status"), str)
                else None,
                "failing_gates": [
                    _text(cmd, limit=500)
                    for cmd in failing_gates[:_MAX_ITEMS]
                    if isinstance(cmd, str)
                ]
                if isinstance(failing_gates, list)
                else [],
                "review_verdict": _text(item["review_verdict"], limit=40)
                if isinstance(item.get("review_verdict"), str)
                else None,
                "failed_criteria": [
                    _text(cid, limit=40)
                    for cid in failed_criteria[:_MAX_ITEMS]
                    if isinstance(cid, str)
                ]
                if isinstance(failed_criteria, list)
                else [],
                "duration_seconds": duration
                if isinstance(duration, (int, float)) and not isinstance(duration, bool)
                else None,
            }
        )
    return sanitized


def _invalid_review(
    root: Path, task: LocalTask, record: RunRecord | None
) -> dict[str, Any] | None:
    if record is None or record.status is RunStatus.SUCCEEDED:
        return None
    if TaskEvidence.load(record.evidence).review_parse_status != "invalid":
        return None
    try:
        raw = read_task_json_artifact(root, task.id, "review.json")
    except LocalTaskError:
        return None
    if not isinstance(raw, dict):
        return None
    artifact_sha = raw.get("candidate_sha")
    if not isinstance(artifact_sha, str) or artifact_sha != task.candidate_sha:
        return None
    raw_summary = raw.get("summary")
    summary = (
        raw_summary
        if isinstance(raw_summary, str) and raw_summary.strip()
        else "Review output could not be parsed as valid JSON."
    )
    raw_verdict = raw.get("verdict")
    verdict = (
        raw_verdict
        if isinstance(raw_verdict, str) and raw_verdict.strip()
        else "NEEDS_HUMAN"
    )
    override_reasons = raw.get("override_reasons")
    missing_criteria = raw.get("missing_criteria")
    return {
        "completed": False,
        "reviewed_sha": _text(artifact_sha, limit=64),
        "summary": _text(summary, limit=2_000),
        "criteria": [],
        "findings": [],
        "finding_count": 0,
        "severity_counts": {"high": 0, "medium": 0, "low": 0},
        "high_findings": [],
        "verdict": _text(verdict, limit=40),
        "override_reasons": [
            _text(reason, limit=100)
            for reason in override_reasons[:_MAX_ITEMS]
            if isinstance(reason, str)
        ]
        if isinstance(override_reasons, list)
        else ["invalid_review_json"],
        "missing_criteria": [
            _text(cid, limit=40)
            for cid in missing_criteria[:_MAX_ITEMS]
            if isinstance(cid, str)
        ]
        if isinstance(missing_criteria, list)
        else [],
        "review_parse_status": "invalid",
    }


def _verification(record: RunRecord | None, phase: str) -> dict[str, Any] | None:
    if record is None:
        return None
    evidence = TaskEvidence.load(record.evidence)
    report = (
        evidence.verification_report
        if phase == "execute"
        else record.evidence.get("baseline_report")
    )
    return _verification_from_report(report, phase=phase)


def _verification_from_report(report: object, *, phase: str) -> dict[str, Any] | None:
    if not isinstance(report, dict):
        return None
    gates = report.get("gates")
    if not isinstance(gates, list) or not gates:
        return None
    displayed = []
    status_counts: dict[str, int] = {}
    passed: list[dict[str, Any]] = []
    other_outcomes: list[dict[str, Any]] = []
    success = report.get("success") is True
    for index, gate in enumerate(gates):
        if not isinstance(gate, dict):
            return None
        name = gate.get("name")
        command = gate.get("command")
        status_value = gate.get("status")
        if (
            not isinstance(name, str)
            or not name.strip()
            or not isinstance(command, str)
            or type(gate.get("required")) is not bool
            or not isinstance(status_value, str)
        ):
            return None
        try:
            status = GateStatus(status_value)
        except ValueError:
            return None
        if gate.get("blocking") is True:
            success = False
        if gate["required"] and status is not GateStatus.PASSED:
            success = False
        status_counts[status.value] = status_counts.get(status.value, 0) + 1
        summary_group = passed if status is GateStatus.PASSED else other_outcomes
        if len(summary_group) < _MAX_SUMMARY_ITEMS:
            summary_group.append(
                {
                    "name": _text(name),
                    "status": status.value,
                    "required": gate["required"],
                }
            )
        if index >= _MAX_ITEMS:
            continue
        displayed.append(
            {
                key: _text(gate[key])
                for key in (
                    "name",
                    "command",
                    "status",
                    "error",
                    "stdout_excerpt",
                    "stderr_excerpt",
                )
                if isinstance(gate.get(key), str)
            }
            | {"required": gate.get("required") is True}
        )
    return {
        "phase": phase,
        "success": success,
        "gates": displayed,
        "gate_count": len(gates),
        "status_counts": status_counts,
        "summary_gates": (other_outcomes + passed)[:_MAX_SUMMARY_ITEMS],
    }


def _exact_review(
    task: LocalTask, record: RunRecord | None, issues: list[str]
) -> dict[str, Any] | None:
    if record is None or record.status is not RunStatus.SUCCEEDED:
        return None
    evidence = TaskEvidence.load(record.evidence)
    raw = record.evidence.get("review_report")
    if not isinstance(raw, dict):
        issues.append("Review report is missing from successful Review Evidence.")
        return None
    if (
        evidence.reviewed_sha != task.candidate_sha
        or raw.get("reviewed_sha") != task.candidate_sha
        or raw.get("completed") is not True
        or raw != task.review_report
    ):
        issues.append(
            "Review report does not match successful exact-candidate Evidence."
        )
        return None
    try:
        parsed = parse_review_report(json.dumps(raw))
    except ReviewPhaseError as exc:
        issues.append(f"Stored Review report is invalid: {exc}")
        return None
    findings = []
    for finding in parsed.findings[:_MAX_ITEMS]:
        findings.append(
            {
                key: _text(value) if isinstance(value, str) else value
                for key, value in asdict(finding).items()
            }
        )
    high_findings = [
        {
            key: _text(value) if isinstance(value, str) else value
            for key, value in asdict(finding).items()
        }
        for finding in parsed.findings
        if finding.severity == "high"
    ][:_MAX_SUMMARY_ITEMS]
    result_review: dict[str, Any] = {
        "completed": True,
        "reviewed_sha": task.candidate_sha,
        "summary": _text(parsed.summary, limit=2_000),
        "findings": findings,
        "finding_count": len(parsed.findings),
        "severity_counts": {
            severity: sum(finding.severity == severity for finding in parsed.findings)
            for severity in ("high", "medium", "low")
        },
        "high_findings": high_findings,
    }
    assert isinstance(raw, dict)
    verdict = raw.get("verdict")
    if isinstance(verdict, str):
        result_review["verdict"] = verdict
    raw_criteria = raw.get("criteria")
    if isinstance(raw_criteria, list):
        result_review["criteria"] = [
            {
                "id": _text(item.get("id"), limit=40),
                "verify": _text(item.get("verify"), limit=40),
                "met": bool(item.get("met")),
                "evidence": _text(item.get("evidence"), limit=1_000),
                "gap": _text(item["gap"], limit=500)
                if isinstance(item.get("gap"), str)
                else None,
            }
            for item in raw_criteria[:_MAX_ITEMS]
            if isinstance(item, dict)
        ]
    override_reasons = raw.get("override_reasons")
    if isinstance(override_reasons, list):
        result_review["override_reasons"] = [
            _text(reason, limit=100) for reason in override_reasons
        ]
    missing_criteria = raw.get("missing_criteria")
    if isinstance(missing_criteria, list):
        result_review["missing_criteria"] = [
            _text(cid, limit=40) for cid in missing_criteria
        ]
    parse_status = raw.get("review_parse_status")
    if isinstance(parse_status, str):
        result_review["review_parse_status"] = parse_status
    return result_review


def _attempt(record: RunRecord, lifecycle: TaskLifecycle) -> dict[str, Any]:
    evidence = TaskEvidence.load(record.evidence)
    feedback = record.evidence.get("local_feedback")
    return {
        "phase": record.phase.value,
        "attempt": record.attempt,
        "status": record.status.value,
        "started_at": _text(record.started_at, limit=100),
        "updated_at": _text(record.updated_at, limit=100),
        "error": _text(record.error, limit=700) if record.error else None,
        "spec_sha": evidence.spec_sha,
        "local_feedback": _text(feedback) if isinstance(feedback, str) else None,
        "log_dir": _text(
            lifecycle.attempt_log_directory(record.issue, record.phase, record.attempt),
            limit=500,
        ),
    }
