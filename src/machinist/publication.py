"""Publish a completed local candidate with durable, recoverable Git intent.

Publication is an explicit controller operation. It never starts a Harness,
reruns a Gate, mints Approval, or changes the local implementation candidate.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from machinist.evidence import EvidenceError, TaskEvidence
from machinist.forge import (
    ForgeClient,
    ForgeError,
    PublishedChange,
    normalize_host,
    normalize_repository,
    publish_change,
    validate_sha,
)
from machinist.lifecycle import LifecycleError, Phase, RunStatus, TaskLifecycle
from machinist.local_artifacts import collect_round_records, read_task_json_artifact
from machinist.local_tasks import effective_base_sha
from machinist.risk import format_risk_banner
from machinist.visual_evidence import load_visual_evidence
from machinist.workspace import WorkspaceError

if TYPE_CHECKING:
    from machinist.local_tasks import LocalTask, LocalTaskStore
    from machinist.local_workspace import LocalWorkspace


class PublicationError(Exception):
    """The exact local candidate or remote publication cannot be proven."""


def publish_task(
    task_id: str | int,
    *,
    store: LocalTaskStore,
    workspace: LocalWorkspace,
    forge: ForgeClient,
    lifecycle: TaskLifecycle | None = None,
) -> LocalTask:
    """Publish one reviewed Task; retries reconcile the same intent and change."""
    with store.claim(task_id) as task:
        candidate = ready_candidate(task, workspace, lifecycle)
        origin = workspace.origin_url()
        binding = _publication_binding(task, forge, origin)
        previous = _previous_publication(task.publication, binding)
        workspace.bind_publication_auth(forge.provider, origin_url=origin)
        # Let the authenticated forge API refresh OAuth before Git reads the
        # stored credential. This is the same lookup needed for change custody.
        existing = forge.find_change(task.branch)
        remote = workspace.remote_sha(task.branch, origin_url=origin)
        expected_remote = _expected_remote(previous, candidate, remote)
        expected_number = _change_number(previous)
        if existing is not None:
            _verify_existing(existing, binding, remote, expected_number)
        elif expected_number is not None:
            raise PublicationError(
                "publication change number is missing from the forge"
            )

        intent: dict[str, Any] = {
            **(previous or {}),
            **binding,
            "stage": "publishing",
            "intended_sha": candidate,
            "expected_remote_sha": expected_remote,
        }
        if existing is not None:
            intent["change_number"] = existing.number
        task = store.update(task, publication=intent)
        if remote != candidate:
            pushed = workspace.push_candidate(
                task.branch,
                expected_candidate_sha=candidate,
                expected_remote_sha=expected_remote,
                origin_url=origin,
            )
            if pushed != candidate:
                raise PublicationError("push did not deliver the reviewed candidate")
        _verify_delivery(workspace, task.branch, candidate, origin)

        runs = lifecycle or TaskLifecycle(
            Path(task.repository) / ".machinist/runs/local"
        )
        body = _publication_body(
            task,
            provider=forge.provider,
            workspace=workspace,
            lifecycle=runs,
        )
        change = publish_change(
            forge,
            branch=task.branch,
            base=task.base_branch,
            head_sha=candidate,
            title=task.title,
            body=body,
            draft=False,
            expected_number=intent.get("change_number"),
        )
        _verify_delivery(workspace, task.branch, candidate, origin)
        return store.update(
            task,
            publication={
                **intent,
                "stage": "published",
                "published_sha": candidate,
                "change_number": change.number,
                "url": change.url,
            },
        )


def ready_candidate(
    task: LocalTask, workspace: LocalWorkspace, lifecycle: TaskLifecycle | None
) -> str:
    if Path(task.repository) != workspace.repo_root:
        raise PublicationError("Task repository does not match the local Workshop")
    if isinstance(getattr(task, "abandoned", None), dict):
        raise PublicationError(f"Task {task.id} was abandoned.")
    candidate = task.candidate_sha
    try:
        validate_sha(candidate)  # type: ignore[arg-type]
        validate_sha(task.spec_sha)  # type: ignore[arg-type]
    except ForgeError as exc:
        raise PublicationError("Task has no complete Spec and candidate") from exc
    approval = task.approval
    if not isinstance(approval, dict) or any(
        approval.get(key) != value
        for key, value in {
            "repository": task.repository,
            "task_id": task.id,
            "spec_sha": task.spec_sha,
        }.items()
    ):
        raise PublicationError(
            "Task needs Approval of its exact Spec before publication"
        )
    report = task.review_report
    if (
        not isinstance(report, dict)
        or report.get("completed") is not True
        or report.get("reviewed_sha") != candidate
    ):
        raise PublicationError("Task needs completed Review of its exact candidate")
    rework_state = getattr(task, "rework", None)
    if isinstance(rework_state, dict) and rework_state.get("status") == "needs_human":
        raise PublicationError(
            "Task is in needs_human state and requires explicit retry before delivery"
        )
    runs = lifecycle or TaskLifecycle(Path(task.repository) / ".machinist/runs/local")
    try:
        for phase in (Phase.EXECUTE, Phase.REVIEW):
            record = runs.record(task.number, phase)
            if record is None or record.status is not RunStatus.SUCCEEDED:
                raise PublicationError(
                    f"Task needs successful {phase.value.title()} Evidence"
                )
            evidence = TaskEvidence.load(record.evidence)
            if phase is Phase.EXECUTE:
                valid = (
                    evidence.implementation_sha == candidate
                    and evidence.approved_sha == task.spec_sha
                )
            else:
                valid = evidence.reviewed_sha == candidate
            if not valid:
                raise PublicationError(
                    f"{phase.value.title()} Evidence does not match the reviewed candidate"
                )
    except (LifecycleError, EvidenceError) as exc:
        raise PublicationError(f"cannot prove local Phase Evidence: {exc}") from exc
    if workspace.branch_sha(task.branch) != candidate:
        raise PublicationError("local candidate branch changed since Review")
    assert candidate is not None
    return candidate


def _publication_binding(
    task: LocalTask, forge: ForgeClient, origin: str
) -> dict[str, Any]:
    try:
        host, repository = origin_target(origin)
        if (
            host != normalize_host(forge.host)
            or repository != normalize_repository(forge.repository)
            or forge.provider not in {"github", "gitlab"}
        ):
            raise PublicationError("Git origin does not match the configured forge")
    except (ForgeError, ValueError) as exc:
        raise PublicationError(f"cannot bind publication to Git origin: {exc}") from exc
    return {
        "version": 1,
        "provider": forge.provider,
        "host": host,
        "repository": repository,
        "branch": task.branch,
        "base_branch": task.base_branch,
    }


def origin_target(origin: str) -> tuple[str, str]:
    """Resolve supported Git transports to a forge host and repository identity."""
    if not isinstance(origin, str) or any(ord(char) < 33 for char in origin):
        raise PublicationError("Git origin contains invalid characters")
    if "://" not in origin:
        match = re.fullmatch(r"(?:[A-Za-z0-9_.-]+@)?([^/:]+):(.+)", origin)
        if match is None:
            raise PublicationError("Git origin must use HTTPS, SSH, or SCP transport")
        raw_host, path = match.groups()
    else:
        parsed = urlsplit(origin)
        if (
            parsed.scheme not in {"https", "ssh"}
            or parsed.query
            or parsed.fragment
            or parsed.password is not None
            or (parsed.scheme == "https" and parsed.username is not None)
            or parsed.hostname is None
        ):
            raise PublicationError("Git origin has unsafe transport or credentials")
        raw_host = parsed.hostname
        # An SSH transport port is not the forge's HTTPS API port. Git keeps
        # using the exact original URL; only API identity omits that SSH port.
        if parsed.scheme == "https" and parsed.port is not None:
            raw_host += f":{parsed.port}"
        path = parsed.path.removeprefix("/")
    return normalize_host(raw_host), normalize_repository(path)


def _previous_publication(
    publication: dict[str, Any] | None, binding: dict[str, Any]
) -> dict[str, Any] | None:
    if publication is None:
        return None
    if any(publication.get(key) != value for key, value in binding.items()):
        raise PublicationError(
            "publication binding changed; refusing a different destination"
        )
    if publication.get("stage") not in {"publishing", "published"}:
        raise PublicationError("publication intent has an invalid stage")
    try:
        validate_sha(publication.get("intended_sha"))
        for key in ("expected_remote_sha", "published_sha"):
            if publication.get(key) is not None:
                validate_sha(publication[key])
    except ForgeError as exc:
        raise PublicationError(
            "publication intent contains invalid commit Evidence"
        ) from exc
    return publication


def _expected_remote(
    previous: dict[str, Any] | None, candidate: str, remote: str | None
) -> str | None:
    if previous is None:
        if remote is not None:
            raise PublicationError("refusing to overwrite an unowned remote branch")
        return None
    if previous["stage"] == "published":
        published = previous.get("published_sha")
        if published is None or remote != published:
            raise PublicationError("remote branch changed since publication")
        return published
    if previous["intended_sha"] != candidate:
        raise PublicationError(
            "reconcile the pending publication before changing its candidate"
        )
    expected = previous.get("expected_remote_sha")
    if remote not in (expected, candidate):
        raise PublicationError("remote branch changed during publication")
    return expected


def _change_number(previous: dict[str, Any] | None) -> int | None:
    if previous is None or "change_number" not in previous:
        return None
    number = previous["change_number"]
    if type(number) is not int or number <= 0:
        raise PublicationError("publication intent contains an invalid change number")
    return number


def _verify_existing(
    change: PublishedChange,
    binding: dict[str, Any],
    remote: str | None,
    expected_number: int | None,
) -> None:
    expected = {
        "provider": binding["provider"],
        "host": binding["host"],
        "repository": binding["repository"],
        "branch": binding["branch"],
        "base": binding["base_branch"],
        "state": "OPEN",
        "head_sha": remote,
    }
    if expected_number is not None:
        expected["number"] = expected_number
    mismatches = [
        key for key, value in expected.items() if getattr(change, key) != value
    ]
    if mismatches:
        raise PublicationError("publication custody mismatch: " + ", ".join(mismatches))


def _verify_delivery(
    workspace: LocalWorkspace, branch: str, candidate: str, origin: str
) -> None:
    if workspace.branch_sha(branch) != candidate:
        raise PublicationError("local candidate branch changed during publication")
    if workspace.remote_sha(branch, origin_url=origin) != candidate:
        raise PublicationError("remote branch changed during publication")


def render_publication_body(
    task: Any,
    *,
    provider: str | None = None,
    lifecycle: TaskLifecycle | None = None,
    risk_report: Mapping[str, Any] | None = None,
    review_report: Mapping[str, Any] | None = None,
    product_diff_stat: str | None = None,
    visual_evidence: Mapping[str, Any] | None = None,
) -> str:
    """Render deterministic evidence-first Markdown for GitHub PRs and GitLab MRs."""
    del provider  # Both forges receive the same deterministic Markdown contract.
    sections: list[str] = []
    body_text = (getattr(task, "body", "") or "").rstrip()
    if body_text:
        sections.append(body_text)

    effective_review = (
        dict(review_report)
        if isinstance(review_report, Mapping)
        else (
            dict(task.review_report)
            if isinstance(getattr(task, "review_report", None), Mapping)
            else {}
        )
    )
    effective_risk = (
        dict(risk_report)
        if isinstance(risk_report, Mapping)
        else (
            dict(task.risk_report)
            if isinstance(getattr(task, "risk_report", None), Mapping)
            else None
        )
    )

    harnesses = _phase_harnesses(lifecycle, task.number)
    risk_line = (
        format_risk_banner(effective_risk).removeprefix("Risk: ")
        if effective_risk is not None
        else "UNKNOWN (not evaluated)"
    )

    # 1. Risk & Traceability Header
    sections.append(
        "\n".join(
            [
                "## Risk & Traceability",
                "",
                f"- **Task:** `{task.id}`",
                f"- **Approved Spec SHA:** `{task.spec_sha}`",
                f"- **Candidate SHA:** `{task.candidate_sha}`",
                f"- **Risk Tier:** {risk_line}",
                (
                    "- **Harnesses:** "
                    f"spec=`{harnesses['spec']}`, "
                    f"implement=`{harnesses['implement']}`, "
                    f"review=`{harnesses['review']}`"
                ),
            ]
        )
    )

    # 2. Gate & Round Summary Table
    round_rows = _format_round_rows(lifecycle, task.number, effective_review)
    sections.append(
        "\n".join(
            [
                "## Gate & Round Summary",
                "",
                "| Phase / Round | Harness | Gate Result | Review Verdict | Duration |",
                "| :--- | :--- | :--- | :--- | :--- |",
                *round_rows,
            ]
        )
    )

    # 3. Acceptance Criteria Evidence Table
    sections.append(_render_criteria_section(effective_review))

    # 4. Product Files Changed
    raw_stat = product_diff_stat or ""
    cleaned_stat = raw_stat.strip("\n") if raw_stat.strip() else ""
    if cleaned_stat:
        diff_block = f"```text\n{cleaned_stat}\n```"
    else:
        diff_block = "_No product files changed._"
    sections.append(f"## Product Files Changed\n\n{diff_block}")

    # 5. Visual Evidence (Optional)
    visual_section = _render_visual_section(task.id, visual_evidence)
    if visual_section is not None:
        sections.append(visual_section)

    return "\n\n".join(sections) + "\n"


def _publication_body(
    task: LocalTask,
    *,
    provider: str | None = None,
    workspace: LocalWorkspace | None = None,
    lifecycle: TaskLifecycle | None = None,
) -> str:
    repo_root = Path(task.repository)
    risk_report: Mapping[str, Any] | None = (
        getattr(task, "risk_report", None)
        if isinstance(getattr(task, "risk_report", None), Mapping)
        else None
    )
    if risk_report is None:
        try:
            risk_report = read_task_json_artifact(repo_root, task.id, "risk.json")
        except Exception:  # noqa: BLE001 - best-effort read for legacy fakes
            risk_report = None

    review_report: Mapping[str, Any] | None = (
        task.review_report if isinstance(task.review_report, Mapping) else None
    )
    if review_report is None:
        try:
            review_report = read_task_json_artifact(repo_root, task.id, "review.json")
        except Exception:  # noqa: BLE001 - best-effort read for legacy fakes
            review_report = None

    diff_stat: str | None = None
    if (
        workspace is not None
        and hasattr(workspace, "product_diff_stat")
        and isinstance(getattr(task, "base_sha", None), str)
        and isinstance(task.candidate_sha, str)
    ):
        try:
            diff_stat = workspace.product_diff_stat(
                effective_base_sha(task), task.candidate_sha
            )
        except WorkspaceError:
            diff_stat = None

    visual = load_visual_evidence(repo_root, task.id)
    return render_publication_body(
        task,
        provider=provider,
        lifecycle=lifecycle,
        risk_report=risk_report,
        review_report=review_report,
        product_diff_stat=diff_stat,
        visual_evidence=visual,
    )


def _phase_harnesses(
    lifecycle: TaskLifecycle | None, task_number: int
) -> dict[str, str]:
    result = {"spec": "unknown", "implement": "unknown", "review": "unknown"}
    if lifecycle is None:
        return result
    mapping = (
        (Phase.SPEC, "spec"),
        (Phase.EXECUTE, "implement"),
        (Phase.REVIEW, "review"),
    )
    for phase, key in mapping:
        try:
            record = lifecycle.record(task_number, phase)
        except LifecycleError:
            record = None
        if record is None:
            continue
        try:
            ev = TaskEvidence.load(record.evidence)
        except EvidenceError:
            continue
        if isinstance(ev.harness, dict) and isinstance(ev.harness.get("name"), str):
            result[key] = str(ev.harness["name"])
    return result


def _format_round_rows(
    lifecycle: TaskLifecycle | None,
    task_number: int,
    review_report: Mapping[str, Any],
) -> list[str]:
    rounds = (
        collect_round_records(lifecycle, task_number) if lifecycle is not None else []
    )
    if not rounds:
        verdict = _format_review_verdict_cell(
            review_report.get("verdict")
            if isinstance(review_report.get("verdict"), str)
            else "PASS",
            criteria_total=len(review_report.get("criteria") or ()),
            criteria_passed=sum(
                1
                for item in (review_report.get("criteria") or ())
                if isinstance(item, Mapping) and item.get("met") is True
            ),
            failed_criteria=[
                str(item["id"])
                for item in (review_report.get("criteria") or ())
                if isinstance(item, Mapping)
                and item.get("met") is False
                and isinstance(item.get("id"), str)
            ],
        )
        return [f"| Round 1 | — | — | {verdict} | — |"]

    rows: list[str] = []
    for item in rounds:
        impl_h = item.get("implement_harness")
        rev_h = item.get("review_harness")
        if impl_h and rev_h and impl_h != rev_h:
            harness_cell = f"`{impl_h}` / `{rev_h}`"
        elif impl_h:
            harness_cell = f"`{impl_h}`"
        elif rev_h:
            harness_cell = f"`{rev_h}`"
        else:
            harness_cell = "—"

        gate_cell = _format_gate_cell(
            item.get("gate_status"), item.get("verification_report")
        )
        verdict_cell = _format_review_verdict_cell(
            item.get("review_verdict"),
            criteria_total=int(item.get("criteria_total") or 0),
            criteria_passed=int(item.get("criteria_passed") or 0),
            failed_criteria=list(item.get("failed_criteria") or ()),
        )
        duration_cell = _format_duration_cell(item.get("duration_seconds"))
        rows.append(
            f"| Round {item['round']} | {harness_cell} | {gate_cell} "
            f"| {verdict_cell} | {duration_cell} |"
        )
    return rows


def _format_gate_cell(
    gate_status: Any, verification_report: Mapping[str, Any] | None
) -> str:
    if gate_status not in {"pass", "fail"}:
        return "—"
    label = "PASS" if gate_status == "pass" else "FAIL"
    gates = (
        verification_report.get("gates")
        if isinstance(verification_report, Mapping)
        else None
    )
    if not isinstance(gates, list) or not gates:
        return label
    if gate_status == "fail":
        names = [
            f"`{_escape_table_cell(str(g.get('name') or 'gate'))}`"
            for g in gates
            if isinstance(g, Mapping)
            and g.get("required", True)
            and g.get("status") != "passed"
        ]
    else:
        names = [
            f"`{_escape_table_cell(str(g.get('name') or 'gate'))}`"
            for g in gates
            if isinstance(g, Mapping)
        ]
    if not names:
        return label
    return f"{label} ({', '.join(names)})"


def _format_review_verdict_cell(
    verdict: Any,
    *,
    criteria_total: int,
    criteria_passed: int,
    failed_criteria: list[str],
) -> str:
    if not isinstance(verdict, str) or not verdict:
        return "—"
    if verdict == "FAIL" and failed_criteria:
        return f"FAIL ({', '.join(_escape_table_cell(c) for c in failed_criteria)})"
    if verdict == "PASS" and criteria_total > 0:
        return f"PASS ({criteria_passed}/{criteria_total})"
    return _escape_table_cell(verdict)


def _format_duration_cell(seconds: Any) -> str:
    if not isinstance(seconds, (int, float)) or seconds < 0:
        return "—"
    total = int(round(seconds))
    if total >= 60:
        return f"{total // 60}m {total % 60:02d}s"
    return f"{total}s"


def _render_criteria_section(review_report: Mapping[str, Any]) -> str:
    lines = ["## Acceptance Criteria Evidence", ""]
    raw_criteria = review_report.get("criteria")
    criteria = (
        [item for item in raw_criteria if isinstance(item, Mapping)]
        if isinstance(raw_criteria, list)
        else []
    )
    if criteria:
        lines.extend(
            [
                "| Criterion | Verify | Result | Evidence |",
                "| :--- | :--- | :--- | :--- |",
            ]
        )
        for item in criteria:
            cid = _escape_table_cell(str(item.get("id") or ""))
            verify = _escape_table_cell(str(item.get("verify") or ""))
            met = item.get("met") is True
            status = "PASS" if met else "FAIL"
            evidence_text = str(item.get("evidence") or "").strip()
            gap = item.get("gap")
            if not met and isinstance(gap, str) and gap.strip():
                evidence_text = (
                    f"{evidence_text} (Gap: {gap.strip()})"
                    if evidence_text
                    else f"Gap: {gap.strip()}"
                )
            lines.append(
                f"| {cid} | `{verify}` | {status} | "
                f"{_escape_table_cell(evidence_text or '—')} |"
            )
    else:
        lines.append("No structured acceptance criteria recorded (legacy Spec/Review).")

    findings = review_report.get("findings")
    if isinstance(findings, list) and findings:
        counts = {
            level: sum(
                1
                for item in findings
                if isinstance(item, Mapping) and item.get("severity") == level
            )
            for level in ("high", "medium", "low")
        }
        lines.append("")
        lines.append(
            f"Advisory Review findings: {len(findings)} "
            f"({counts['high']} high, {counts['medium']} medium, {counts['low']} low)."
        )
    summary = review_report.get("summary")
    if isinstance(summary, str) and summary.strip():
        lines.append("")
        lines.append(f"**Review Summary:** {summary.strip()}")
    return "\n".join(lines)


def _render_visual_section(
    task_id: str, visual_evidence: Mapping[str, Any] | None
) -> str | None:
    if not isinstance(visual_evidence, Mapping):
        return None
    paired = [str(item) for item in (visual_evidence.get("paired_files") or ())]
    before_only = [str(item) for item in (visual_evidence.get("before_only") or ())]
    after_only = [str(item) for item in (visual_evidence.get("after_only") or ())]
    if not paired and not before_only and not after_only:
        return None
    prefix = f".machinist/runs/local/{task_id}/evidence"
    lines = [
        "## Visual Evidence",
        "",
        "Captured deterministically outside Git under "
        f"`{prefix}/` (binary artifacts are not committed to the repository):",
        "",
        "| Artifact | Before (`base_sha`) | After (`candidate_sha`) |",
        "| :--- | :--- | :--- |",
    ]
    for name in paired:
        safe = _escape_table_cell(name)
        lines.append(
            f"| `{safe}` | `{prefix}/before/{safe}` | `{prefix}/after/{safe}` |"
        )
    for name in before_only:
        safe = _escape_table_cell(name)
        lines.append(f"| `{safe}` | `{prefix}/before/{safe}` | — |")
    for name in after_only:
        safe = _escape_table_cell(name)
        lines.append(f"| `{safe}` | — | `{prefix}/after/{safe}` |")
    return "\n".join(lines)


def _escape_table_cell(value: str) -> str:
    return " ".join(value.replace("|", "\\|").splitlines()).strip()
