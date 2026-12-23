"""Safe atomic projections for per-Task local artifacts under .machinist/runs/local/<task>/.

``LocalTaskStore`` and ``TaskLifecycle`` remain the sole authoritative state.
This module projects bounded JSON and Markdown artifacts (``run.json``,
``review.json``, ``review.md``, ``risk.json``) into the per-Task directory so
CLI commands, analytics, and external tooling share one stable layout without
introducing a second mutable source of truth.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from machinist.criteria import parse_spec_criteria
from machinist.evidence import TaskEvidence
from machinist.lifecycle import Phase, RunRecord, RunStatus, TaskLifecycle
from machinist.local_tasks import LocalTask, LocalTaskError
from machinist.runtime_paths import (
    RuntimeDirectory,
    RuntimePathError,
    atomic_write_text_file,
    read_text_file,
    regular_file_exists,
)

_MAX_ARTIFACT_BYTES = 8 * 1024 * 1024


def task_artifact_dir(repo_root: Path, task_id: str) -> Path:
    """Return the validated per-Task artifact directory path without creating it."""
    return _runtime_dir(repo_root, task_id).path


def write_task_json_artifact(
    repo_root: Path, task_id: str, filename: str, payload: Mapping[str, Any]
) -> Path:
    """Atomically write one bounded JSON artifact inside ``.machinist/runs/local/<task>/``."""
    runtime = _runtime_dir(repo_root, task_id)
    try:
        runtime.ensure(create=True)
        encoded = (
            json.dumps(
                dict(payload),
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n"
        )
        if len(encoded.encode("utf-8")) > _MAX_ARTIFACT_BYTES:
            raise LocalTaskError(f"local artifact {filename} exceeds byte limit")
        target = runtime.path / filename
        atomic_write_text_file(target, encoded)
        return target
    except (RuntimePathError, TypeError, ValueError) as exc:
        raise LocalTaskError(f"cannot write local artifact {filename}: {exc}") from exc


def write_task_text_artifact(
    repo_root: Path, task_id: str, filename: str, text: str
) -> Path:
    """Atomically write one bounded UTF-8 text artifact inside ``.machinist/runs/local/<task>/``."""
    runtime = _runtime_dir(repo_root, task_id)
    try:
        runtime.ensure(create=True)
        if len(text.encode("utf-8")) > _MAX_ARTIFACT_BYTES:
            raise LocalTaskError(f"local artifact {filename} exceeds byte limit")
        target = runtime.path / filename
        atomic_write_text_file(target, text)
        return target
    except RuntimePathError as exc:
        raise LocalTaskError(f"cannot write local artifact {filename}: {exc}") from exc


def read_task_json_artifact(
    repo_root: Path, task_id: str, filename: str
) -> dict[str, Any] | None:
    """Read one JSON artifact if present, without creating runtime directories."""
    runtime = _runtime_dir(repo_root, task_id)
    try:
        runtime.ensure(create=False)
        target = runtime.path / filename
        if not regular_file_exists(target):
            return None
        parsed = json.loads(read_text_file(target, max_bytes=_MAX_ARTIFACT_BYTES))
    except (RuntimePathError, ValueError, UnicodeError) as exc:
        raise LocalTaskError(f"cannot read local artifact {filename}: {exc}") from exc
    if not isinstance(parsed, dict):
        raise LocalTaskError(f"local artifact {filename} must be a JSON object")
    return parsed


def build_run_ledger(
    repo_root: Path,
    task: LocalTask,
    *,
    lifecycle: TaskLifecycle,
    spec_text: str | None = None,
    review_override: Mapping[str, Any] | None = None,
    risk_override: Mapping[str, Any] | None = None,
    completed_at: str | None = None,
) -> dict[str, Any]:
    """Deterministically project ``run.json`` from Task state and lifecycle history."""
    resolved_root = Path(repo_root).resolve()
    repo_hash = hashlib.sha256(str(resolved_root).encode("utf-8")).hexdigest()

    advisory_notes: list[str] = []
    if spec_text is not None:
        parsed_criteria = parse_spec_criteria(spec_text)
        if parsed_criteria.legacy_unstructured:
            advisory_notes.append("legacy_unstructured_spec")
        for warning in parsed_criteria.warnings:
            if warning not in advisory_notes and not (
                parsed_criteria.legacy_unstructured and "0 structured" in warning
            ):
                advisory_notes.append(warning)

    records = {phase: lifecycle.record(task.number, phase) for phase in Phase}
    review_source = (
        dict(review_override)
        if review_override is not None
        else (
            dict(task.review_report) if isinstance(task.review_report, dict) else None
        )
    )
    risk_source = (
        dict(risk_override)
        if risk_override is not None
        else (dict(task.risk_report) if isinstance(task.risk_report, dict) else None)
    )

    review_record = records.get(Phase.REVIEW)
    review_parse_status: str | None = None
    review_verdict: str | None = None
    if review_source is not None:
        if isinstance(review_source.get("review_parse_status"), str):
            review_parse_status = review_source["review_parse_status"]
        if isinstance(review_source.get("verdict"), str):
            review_verdict = review_source["verdict"]
    elif review_record is not None:
        review_ev = TaskEvidence.load(review_record.evidence)
        review_parse_status = review_ev.review_parse_status
        review_verdict = review_ev.review_verdict

    integrated_sha: str | None = None
    reverified_base_sha: str | None = None
    integration_status: str | None = None
    integration_failed_gates: list[str] = []
    if isinstance(task.integration, dict):
        if isinstance(task.integration.get("status"), str):
            integration_status = task.integration["status"]
        if isinstance(task.integration.get("integrated_sha"), str):
            integrated_sha = task.integration["integrated_sha"]
        elif isinstance(task.integration.get("observed_sha"), str):
            integrated_sha = task.integration["observed_sha"]
        if isinstance(task.integration.get("reverified_base_sha"), str):
            reverified_base_sha = task.integration["reverified_base_sha"]
        integ_report = task.integration.get("verification_report")
        if isinstance(integ_report, dict):
            integration_failed_gates = _failing_gate_commands(integ_report)

    if completed_at is None and integrated_sha is not None:
        completed_at = task.updated_at

    outcome = _derive_outcome(
        task,
        records=records,
        integrated_sha=integrated_sha,
        review_verdict=review_verdict,
        review_parse_status=review_parse_status,
    )
    rounds = _build_rounds(lifecycle, task, review_override=review_override)
    phase_durations = _phase_durations(lifecycle, task)

    rework_state = getattr(task, "rework", None)
    needs_human_reason: str | None = None
    if isinstance(rework_state, dict) and rework_state.get("status") == "needs_human":
        if isinstance(rework_state.get("reason"), str):
            needs_human_reason = rework_state["reason"]

    review_override_reasons: list[str] = []
    if review_source is not None and isinstance(
        review_source.get("override_reasons"), list
    ):
        review_override_reasons = [
            str(item) for item in review_source["override_reasons"]
        ]

    return {
        "schema_version": 1,
        "task_id": task.id,
        "repo_root_hash": f"sha256:{repo_hash}",
        "created_at": task.created_at,
        "completed_at": completed_at,
        "spec_sha": task.spec_sha,
        "base_sha": task.base_sha,
        "candidate_sha": task.candidate_sha,
        "reverified_base_sha": reverified_base_sha,
        "integrated_sha": integrated_sha,
        "integration_status": integration_status,
        "integration_failed_gates": integration_failed_gates,
        "outcome": outcome,
        "needs_human_reason": needs_human_reason,
        "rework": dict(rework_state) if isinstance(rework_state, dict) else None,
        "advisory_notes": advisory_notes,
        "review_parse_status": review_parse_status,
        "review_verdict": review_verdict,
        "review_override_reasons": review_override_reasons,
        "risk_tier": risk_source.get("tier") if risk_source else None,
        "tripwires": list(risk_source.get("tripwires", ())) if risk_source else [],
        "rounds": rounds,
        "phase_durations_seconds": phase_durations,
    }


def sync_run_ledger(
    repo_root: Path,
    task: LocalTask,
    *,
    lifecycle: TaskLifecycle,
    spec_text: str | None = None,
    review_override: Mapping[str, Any] | None = None,
    risk_override: Mapping[str, Any] | None = None,
    completed_at: str | None = None,
) -> Path:
    """Project and atomically persist ``.machinist/runs/local/<task>/run.json``."""
    payload = build_run_ledger(
        repo_root,
        task,
        lifecycle=lifecycle,
        spec_text=spec_text,
        review_override=review_override,
        risk_override=risk_override,
        completed_at=completed_at,
    )
    return write_task_json_artifact(repo_root, task.id, "run.json", payload)


def extract_review_json(
    review_report: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """Project the canonical ``review.json`` view from a persisted review report."""
    if not isinstance(review_report, Mapping):
        return None
    if "verdict" not in review_report or "schema_version" not in review_report:
        return None
    return {
        "schema_version": int(review_report["schema_version"]),
        "task_id": review_report.get("task_id"),
        "round": review_report.get("round"),
        "spec_sha": review_report.get("spec_sha"),
        "candidate_sha": review_report.get("candidate_sha"),
        "verdict": review_report.get("verdict"),
        "criteria": list(review_report.get("criteria", ())),
        "findings": list(review_report.get("findings", ())),
        "summary": review_report.get("summary"),
        "override_reasons": list(review_report.get("override_reasons", ())),
        "missing_criteria": list(review_report.get("missing_criteria", ())),
        "review_parse_status": review_report.get("review_parse_status"),
    }


def _runtime_dir(repo_root: Path, task_id: str) -> RuntimeDirectory:
    raw_root = Path(repo_root).expanduser().absolute()
    try:
        return RuntimeDirectory.bind(
            raw_root / ".machinist/runs/local" / task_id,
            repo_root=raw_root,
        )
    except (RuntimePathError, OSError, ValueError) as exc:
        raise LocalTaskError(f"unsafe local artifact directory: {exc}") from exc


def _derive_outcome(
    task: LocalTask,
    *,
    records: Mapping[Phase, RunRecord | None],
    integrated_sha: str | None,
    review_verdict: str | None,
    review_parse_status: str | None,
) -> str:
    if isinstance(getattr(task, "abandoned", None), dict):
        return "abandoned"
    if isinstance(task.integration, dict):
        integ_status = task.integration.get("status")
        if integ_status == "needs_rebase":
            return "needs_rebase"
        if integ_status == "integration_gate_failed":
            return "integration_gate_failed"
    if integrated_sha is not None:
        return "integrated"
    rework_state = getattr(task, "rework", None)
    if isinstance(rework_state, dict) and rework_state.get("status") == "needs_human":
        return "needs_human"
    if review_parse_status == "invalid" or review_verdict == "NEEDS_HUMAN":
        return "needs_human"
    for phase in (Phase.SPEC, Phase.EXECUTE, Phase.REVIEW):
        record = records.get(phase)
        if record is not None and record.status in {
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.ABANDONED,
        }:
            return f"{phase.value}_{record.status.value}"
    if (
        task.candidate_sha
        and task.review_report
        and task.review_report.get("completed")
    ):
        return "ready_to_integrate"
    if task.approval and task.spec_sha:
        return "approved"
    if task.spec_sha:
        return "awaiting_approval"
    return "created"


def collect_round_records(
    lifecycle: TaskLifecycle,
    task_number: int,
    *,
    review_override: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Pair Execute and Review attempts into ordered round summaries."""
    execute_attempts = list(lifecycle.history(task_number, Phase.EXECUTE))
    review_attempts = list(lifecycle.history(task_number, Phase.REVIEW))
    if not execute_attempts and not review_attempts:
        return []

    paired: list[tuple[int, RunRecord | None, RunRecord | None]] = []
    used_reviews: set[int] = set()

    for idx, exec_rec in enumerate(execute_attempts):
        exec_ev = TaskEvidence.load(exec_rec.evidence)
        round_num = exec_ev.rework_round or (idx + 1)
        matched_idx: int | None = None
        for r_idx, rev_rec in enumerate(review_attempts):
            if r_idx in used_reviews:
                continue
            rev_ev = TaskEvidence.load(rev_rec.evidence)
            if rev_ev.rework_round is not None:
                if rev_ev.rework_round == round_num:
                    matched_idx = r_idx
                    break
            elif (
                exec_ev.implementation_sha is not None
                and rev_ev.reviewed_sha is not None
                and exec_ev.implementation_sha == rev_ev.reviewed_sha
            ):
                matched_idx = r_idx
                break
        if (
            matched_idx is None
            and exec_rec.status is RunStatus.SUCCEEDED
            and idx < len(review_attempts)
            and idx not in used_reviews
        ):
            rev_ev = TaskEvidence.load(review_attempts[idx].evidence)
            if rev_ev.rework_round is None and (
                exec_ev.implementation_sha is None
                or rev_ev.reviewed_sha is None
                or exec_ev.implementation_sha == rev_ev.reviewed_sha
            ):
                matched_idx = idx
        rev_match = None
        if matched_idx is not None:
            used_reviews.add(matched_idx)
            rev_match = review_attempts[matched_idx]
        paired.append((round_num, exec_rec, rev_match))

    next_round = (max((r for r, _, _ in paired), default=0)) + 1
    for r_idx, rev_rec in enumerate(review_attempts):
        if r_idx in used_reviews:
            continue
        rev_ev = TaskEvidence.load(rev_rec.evidence)
        round_num = rev_ev.rework_round or next_round
        next_round = max(next_round, round_num + 1)
        paired.append((round_num, None, rev_rec))

    paired.sort(key=lambda item: item[0])

    rounds: list[dict[str, Any]] = []
    for pos, (round_num, execute_rec, review_rec) in enumerate(paired):
        round_exec_ev = TaskEvidence.load(execute_rec.evidence) if execute_rec else None
        round_rev_ev = TaskEvidence.load(review_rec.evidence) if review_rec else None

        impl_harness = (
            round_exec_ev.harness.get("name")
            if round_exec_ev and isinstance(round_exec_ev.harness, dict)
            else None
        )
        rev_harness = (
            round_rev_ev.harness.get("name")
            if round_rev_ev and isinstance(round_rev_ev.harness, dict)
            else None
        )
        gate_status = None
        verification_report = (
            dict(round_exec_ev.verification_report)
            if round_exec_ev and isinstance(round_exec_ev.verification_report, dict)
            else None
        )
        if verification_report is not None:
            gate_status = (
                "pass" if verification_report.get("success") is True else "fail"
            )

        verdict = None
        criteria_total = 0
        criteria_passed = 0
        failed_criteria: list[str] = []
        raw_review = (
            dict(review_override)
            if review_override is not None and pos == len(paired) - 1
            else (
                review_rec.evidence.get("review_report")
                if review_rec
                and isinstance(review_rec.evidence.get("review_report"), dict)
                else None
            )
        )
        if isinstance(raw_review, dict):
            if isinstance(raw_review.get("verdict"), str):
                verdict = raw_review["verdict"]
            raw_criteria = raw_review.get("criteria")
            if isinstance(raw_criteria, list):
                criteria_total = sum(
                    1
                    for item in raw_criteria
                    if isinstance(item, dict) and isinstance(item.get("id"), str)
                )
                criteria_passed = sum(
                    1
                    for item in raw_criteria
                    if isinstance(item, dict) and item.get("met") is True
                )
                failed_criteria = [
                    str(item["id"])
                    for item in raw_criteria
                    if isinstance(item, dict)
                    and item.get("met") is False
                    and isinstance(item.get("id"), str)
                ]
        elif round_rev_ev and round_rev_ev.review_verdict:
            verdict = round_rev_ev.review_verdict

        duration = 0.0
        has_duration = False
        for rec in (execute_rec, review_rec):
            if rec is not None and rec.duration_seconds is not None:
                duration += float(rec.duration_seconds)
                has_duration = True

        rounds.append(
            {
                "round": round_num,
                "implement_harness": impl_harness,
                "review_harness": rev_harness,
                "gate_status": gate_status,
                "failing_gates": (
                    _failing_gate_commands(verification_report)
                    if verification_report is not None
                    else []
                ),
                "verification_report": verification_report,
                "review_verdict": verdict,
                "criteria_total": criteria_total,
                "criteria_passed": criteria_passed,
                "failed_criteria": failed_criteria,
                "duration_seconds": round(duration, 3) if has_duration else None,
            }
        )
    return rounds


def build_task_rounds(
    lifecycle: TaskLifecycle,
    task: LocalTask,
    *,
    review_override: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Project ordered round summaries shared by ``run.json`` and ``inspect --json``."""
    return _build_rounds(lifecycle, task, review_override=review_override)


def _build_rounds(
    lifecycle: TaskLifecycle,
    task: LocalTask,
    *,
    review_override: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    details = collect_round_records(
        lifecycle, task.number, review_override=review_override
    )
    return [
        {
            "round": item["round"],
            "implement_harness": item["implement_harness"],
            "review_harness": item["review_harness"],
            "gate_status": item["gate_status"],
            "failing_gates": item["failing_gates"],
            "review_verdict": item["review_verdict"],
            "failed_criteria": item["failed_criteria"],
            "duration_seconds": item["duration_seconds"],
        }
        for item in details
    ]


def _failing_gate_commands(report: Mapping[str, Any]) -> list[str]:
    gates = report.get("gates")
    if not isinstance(gates, list):
        return []
    commands: list[str] = []
    for gate in gates:
        if not isinstance(gate, Mapping):
            continue
        if gate.get("required", True) and gate.get("status") != "passed":
            cmd = gate.get("command") or gate.get("name")
            if isinstance(cmd, str) and cmd.strip():
                commands.append(cmd.strip())
    return commands


def _phase_durations(lifecycle: TaskLifecycle, task: LocalTask) -> dict[str, float]:
    totals: dict[str, float] = {}
    verify_total = 0.0
    has_verify = False
    for phase in Phase:
        history = lifecycle.history(task.number, phase)
        durations = [
            float(record.duration_seconds)
            for record in history
            if record.duration_seconds is not None
        ]
        if durations:
            totals[phase.value] = round(sum(durations), 3)
        if phase is Phase.EXECUTE:
            for record in history:
                report = record.evidence.get("verification_report")
                if isinstance(report, dict):
                    dur = report.get("duration_seconds")
                    if isinstance(dur, (int, float)) and not isinstance(dur, bool):
                        verify_total += float(dur)
                        has_verify = True
    if has_verify:
        totals["verify"] = round(verify_total, 3)
    if isinstance(task.integration, dict):
        integ_dur = task.integration.get("duration_seconds")
        if isinstance(integ_dur, (int, float)) and not isinstance(integ_dur, bool):
            totals["integrate"] = round(float(integ_dur), 3)
    return totals
