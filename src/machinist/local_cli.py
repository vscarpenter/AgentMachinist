"""Foreground commands for local Tasks and explicit forge publication."""

from __future__ import annotations

import getpass
import json
import re
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import urlsplit

import click
from click.core import ParameterSource

from machinist.cancellation import CancellationError
from machinist.config import (
    ConfigError,
    MachinistConfig,
    NotificationEvent,
    WorkspaceConfig,
    harness_identifier,
)
from machinist.criteria import format_criteria_checklist
from machinist.diagnostics import (
    describe_hidden_characters,
    display_hidden_characters,
    hidden_characters,
    sanitize_diagnostic,
)
from machinist.forge import (
    ExternalTask,
    ForgeClient,
    ForgeError,
    GitHubForgeClient,
    normalize_host,
    normalize_repository,
)
from machinist.gitlab import GitLabClient
from machinist.harness import HarnessError
from machinist.init_wizard import BUILT_IN_HARNESSES, HarnessChoice
from machinist.integration_queue import IntegrationLockError
from machinist.kaizen import (
    ALLOWED_KAIZEN_STATIONS,
    KaizenError,
    append_kaizen_entry,
    close_kaizen_entry,
    load_kaizen_entries,
)
from machinist.lifecycle import LifecycleError, Phase, TaskLifecycle
from machinist.local_config_cli import LOCAL_CONFIG_CHANGE_NOTICE
from machinist.local_inspection import (
    LocalInspectionError,
    build_local_inspection,
    format_local_inspection,
)
from machinist.local_setup import (
    AGENTS_FILE,
    apply_model_override,
    ensure_local_config,
    find_repository_root,
    issue_capture_config,
    load_local_config,
    local_setup_pending,
    resolve_local_config,
    retry_local_config,
    setup_local_config,
)
from machinist.local_tasks import LocalTaskError, LocalTaskStore
from machinist.local_workflow import LocalWorkflow, LocalWorkflowError
from machinist.local_workspace import LocalWorkspace
from machinist.managed_paths import ManagedPathError
from machinist.notify import notify_event
from machinist.phases.execute import ExecutePhaseError
from machinist.phases.local import LocalPhaseError
from machinist.phases.review import ReviewPhaseError
from machinist.portfolio import partition_abandoned_tasks
from machinist.process import ProcessSupervisionError
from machinist.publication import PublicationError, origin_target, publish_task
from machinist.risk import format_risk_banner
from machinist.runtime_paths import RuntimePathError, read_text_file
from machinist.stats import (
    StatsError,
    build_stats_report,
    load_run_ledgers,
    render_stats_report,
)
from machinist.task_drafts import save_task_draft
from machinist.transitions import initial_spec_action
from machinist.verification import VerificationError
from machinist.visual_evidence import VisualEvidenceError
from machinist.workspace import WorkspaceError

_TASK_ID = re.compile(r"T[1-9][0-9]*")
_SHA = re.compile(r"[0-9a-fA-F]{40}")
_MAX_BODY_BYTES = 50_000
_ISSUE_PROVIDERS = ("local", "github", "gitlab")


def _workflow(
    config: MachinistConfig, root: Path, *, progress: bool = True
) -> LocalWorkflow:
    return LocalWorkflow(
        config, repo_root=root, progress=click.echo if progress else None
    )


@contextmanager
def local_errors() -> Iterator[None]:
    try:
        yield
    except BrokenPipeError:
        # Click suppresses the final stdout flush when the reader exits early.
        raise
    except (
        ConfigError,
        LocalInspectionError,
        LocalTaskError,
        LocalWorkflowError,
        WorkspaceError,
        LifecycleError,
        CancellationError,
        ForgeError,
        IntegrationLockError,
        KaizenError,
        PublicationError,
        StatsError,
        HarnessError,
        RuntimePathError,
        OSError,
        ValueError,
        LocalPhaseError,
        ExecutePhaseError,
        ReviewPhaseError,
        ManagedPathError,
        VerificationError,
        VisualEvidenceError,
        ProcessSupervisionError,
    ) as exc:
        raise click.ClickException(str(exc)) from exc


def is_task_id(value: str) -> bool:
    """Return whether a CLI target token looks like a local Task ID (T1)."""
    return _TASK_ID.fullmatch(value) is not None


def validate_task_id(value: str) -> str:
    if not is_task_id(value):
        raise click.UsageError("local Task identifier must look like T1")
    return value


def resolve_cli_target(
    target: str | None,
    task_target: str | None,
    *,
    allow_issue_number: bool = True,
    min_issue_number: int = 1,
) -> tuple[int | None, str | None]:
    """Split an optional positional issue-or-Task target from ``--task``."""
    if target is None:
        return None, task_target
    if is_task_id(target):
        if task_target is not None:
            raise click.UsageError(
                "pass the Task ID either positionally or with --task, not both"
            )
        return None, target
    if not allow_issue_number:
        raise click.UsageError("local Task identifier must look like T1")
    try:
        issue_number = int(target)
    except ValueError as exc:
        raise click.UsageError(
            f"'{target}' is not a valid issue number or local Task ID (such as T1)"
        ) from exc
    if issue_number < min_issue_number:
        raise click.UsageError(
            f"issue number must be >= {min_issue_number} or a local Task ID (such as T1)"
        )
    if task_target is not None:
        raise click.UsageError("--task cannot be combined with an issue number")
    return issue_number, task_target


def stdin_is_interactive() -> bool:
    """Return True when both stdin and stdout are interactive terminals."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def read_body_file(value: str, *, max_bytes: int = _MAX_BODY_BYTES) -> str:
    """Read bounded UTF-8 body input; '-' deliberately consumes standard input."""
    try:
        if value == "-":
            text = sys.stdin.read(max_bytes + 1)
        else:
            text = read_text_file(Path(value).expanduser(), max_bytes=max_bytes)
    except (OSError, UnicodeError, RuntimePathError) as exc:
        raise click.ClickException(f"cannot read task body: {exc}") from exc
    return _checked_body(text, max_bytes=max_bytes)


def _checked_body(text: str, *, max_bytes: int) -> str:
    if len(text.encode("utf-8")) > max_bytes:
        raise click.ClickException(f"task body exceeds {max_bytes} bytes")
    if not text.strip() or "\x00" in text:
        raise click.ClickException(
            "task body must be nonempty UTF-8 text without NUL bytes"
        )
    return text


def _one_line(value: object, limit: int = 100) -> str:
    return " ".join(sanitize_diagnostic(value, limit=limit).split())


def _progress_line(progress: dict[str, Any]) -> str:
    parts = [progress.get(key) for key in ("stage", "detail", "updated_at")]
    return " · ".join(_one_line(part, 160) for part in parts if part)


def format_status_line(task: dict[str, Any], *, portfolio: bool = False) -> str:
    """Point to the evidence before suggesting an Approval or integration."""
    task_id, state = task["id"], task["state"]
    heading = f"{task_id} {state}" if portfolio else f"{task_id}: {state}"
    parts = [heading, _one_line(task["title"])]
    action = task["next_action"]
    if action.startswith("machinist approve "):
        action = f"machinist status {task_id}"
    elif state == "ready to integrate":
        action = f"machinist inspect {task_id}"
    elif state in {"integrated", "abandoned"}:
        action = ""
    elif state.endswith(" running"):
        action = f"machinist status {task_id} --watch"
    tier = task.get("risk_tier")
    if task.get("risk") is not None:
        tier = task["risk"].get("tier") or "unknown"
    if tier:
        parts.append(f"Risk: {_one_line(tier).upper()}")
    if (task.get("review") or {}).get("verdict"):
        parts.append(f"Review: {_one_line(task['review']['verdict'])}")
    if task.get("progress"):
        parts.append(_progress_line(task["progress"]))
    if task.get("cancellation"):
        parts.append("Cancellation pending")
    if task.get("error"):
        parts.append(_one_line(task["error"]))
    return " · ".join(parts) + (f" → {action}" if action else "")


def _render_status(
    payload: dict[str, Any], *, as_json: bool = False, show_spec: bool = False
) -> None:
    if as_json:
        click.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    click.echo(f"{payload['id']}: {_one_line(payload['title'], 500)}")
    click.echo(f"State: {payload['state']}")
    if payload.get("progress"):
        click.echo(f"Progress: {_progress_line(payload['progress'])}")
    risk = payload.get("risk")
    if isinstance(risk, dict):
        click.echo(format_risk_banner(risk))
    description = {
        "awaiting approval": "Plan ready for your approval.",
        "approved": "Plan approved. Implementation is ready to continue.",
        "execute running": "Implementation running.",
        "review running": "Review running against the saved change.",
        "awaiting review": "Checks complete. A separate Review is still required.",
        "ready to integrate": "Change ready for your review and acceptance.",
        "integrated": "Change accepted into your local project.",
        "abandoned": "Task abandoned. History remains on disk.",
        "baseline failed": "Project checks failed before any model work.",
        "needs_human": "Automated rework stopped and requires human intervention.",
        "needs_rebase": "Rebase onto current base hit merge conflicts; base left untouched.",
        "integration_gate_failed": "Rebase succeeded, but Verification failed on the combined tree; base left untouched.",
    }.get(payload["state"])
    if description:
        click.echo(description)
    revision = payload.get("spec_revision")
    if show_spec and revision:
        click.echo("\nPlan changes")
        click.echo(f"Previous Spec: {revision['previous_sha']}")
        click.echo(f"Revised Spec: {revision['current_sha']}")
        if revision["error"]:
            click.echo(revision["error"])
        elif revision["unchanged"]:
            click.echo(
                "Spec text unchanged; this revision still requires fresh Approval."
            )
        else:
            click.echo(display_hidden_characters(revision["text"]))
        if (
            revision["truncated"]
            or revision["error"]
            or revision.get("line_endings_only")
        ):
            click.echo(f"Full Spec comparison: {revision['command']}")
    if show_spec and payload.get("spec"):
        click.echo(
            "\n" + display_hidden_characters(payload["spec"]).rstrip("\r\n") + "\n"
        )
    for label, key in (
        ("Spec SHA", "spec_sha"),
        ("Candidate", "candidate_sha"),
        ("Review report", "report"),
    ):
        if payload.get(key):
            click.echo(f"{label}: {payload[key]}")
    review = payload.get("review")
    if isinstance(review, dict) and isinstance(review.get("verdict"), str):
        overrides = review.get("override_reasons") or []
        suffix = (
            f" (override: {', '.join(str(reason) for reason in overrides)})"
            if overrides
            else ""
        )
        click.echo(f"Review verdict: {review['verdict']}{suffix}")
        for item in format_criteria_checklist(review):
            click.echo(f"  {item}")
    rework = payload.get("rework")
    if isinstance(rework, dict):
        if rework.get("status") == "needs_human":
            reason = rework.get("reason") or "needs_human"
            summary = rework.get("summary") or ""
            click.echo(f"Rework escalated ({reason}): {summary}".rstrip())
        elif rework.get("rounds_used"):
            click.echo(
                f"Rework: {rework.get('status')} after {rework['rounds_used']} "
                f"of {rework.get('max_rounds')} rework round(s)."
            )
    visual = payload.get("visual_evidence")
    if isinstance(visual, dict):
        paired = visual.get("paired_files")
        before = visual.get("before_files")
        after = visual.get("after_files")
        paired_count = len(paired) if isinstance(paired, list) else 0
        before_count = len(before) if isinstance(before, list) else 0
        after_count = len(after) if isinstance(after, list) else 0
        click.echo(
            f"Visual evidence: {paired_count} paired "
            f"({before_count} before, {after_count} after)"
        )
    cancellation = payload.get("cancellation")
    if cancellation:
        click.echo(f"Cancellation pending: {cancellation['reason']}")
    abandoned = payload.get("abandoned")
    if isinstance(abandoned, dict):
        prev = abandoned.get("previous_state") or "unknown"
        reason = abandoned.get("reason")
        detail = f"from {prev}"
        if isinstance(reason, str) and reason.strip():
            detail += f" ({reason})"
        click.echo(f"Abandoned: {detail}")
    if payload.get("error"):
        click.echo(f"Error: {payload['error']}")
    if payload.get("log_dir"):
        click.echo(f"Logs: {payload['log_dir']}")
    if payload["state"] == "awaiting approval":
        click.echo("Read the Spec before approving it.")
        _render_spec_check(payload)
        if payload.get("candidate_sha"):
            # revise refuses once implementation exists, so do not offer it.
            branch = payload.get("branch") or "its Task branch"
            click.echo(
                "This plan amends the reviewed candidate. Approve it to implement "
                f"the change. The reviewed candidate stays on {branch}."
            )
        else:
            click.echo(
                f"Need a different plan? machinist revise {payload['id']} --feedback 'Describe the change'"
            )
    elif payload["state"] == "ready to integrate":
        click.echo("Inspect the Review report and candidate diff before integrating.")
    elif payload["state"] == "baseline failed":
        click.echo(
            "Baseline Verification failed before any Harness work. Fix the "
            "verification command or its dependencies and retry, or commit a "
            "baseline change and start a new Task from that commit."
        )
    if payload["state"] == "ready to integrate":
        click.echo(f"Next: machinist inspect {payload['id']}")
        click.echo(f"Accept after review: machinist integrate {payload['id']}")
        click.echo(
            f"Request changes: machinist amend {payload['id']} --feedback 'Describe the change'"
        )
    elif payload.get("next_action"):
        click.echo(f"Next: {payload['next_action']}")
    if payload["state"] == "integrated":
        click.echo(
            "Optional: share this candidate through your chosen forge:\n"
            f"  machinist publish {payload['id']} --provider github\n"
            "Or, for GitLab:\n"
            f"  machinist publish {payload['id']} --provider gitlab"
        )


# States a long foreground command can end in that are worth a notification.
_FINISHED_NOTICES = {
    "awaiting approval": (
        NotificationEvent.SPEC_READY,
        "plan ready",
        "{id}: the plan is ready for your approval.",
    ),
    "ready to integrate": (
        NotificationEvent.PR_READY,
        "change ready",
        "{id}: the change passed its checks and Review. Inspect it before integrating.",
    ),
}


def _notify_finished(workflow: LocalWorkflow, task_id: str, state: str) -> None:
    """Best-effort note that a foreground Phase ended; filtered by config."""
    notice = _FINISHED_NOTICES.get(state)
    if notice is None:
        return
    event, label, message = notice
    notify_event(
        workflow.config.notifications,
        event,
        f"AgentMachinist: {task_id} {label}",
        message.format(id=task_id),
    )


@contextmanager
def _notify_if_stopped(workflow: LocalWorkflow, task_id: str | None) -> Iterator[None]:
    try:
        yield
    except Exception as exc:
        notify_event(
            workflow.config.notifications,
            NotificationEvent.FAILURE,
            f"AgentMachinist: {task_id or 'Task'} stopped",
            str(exc),
        )
        raise


def _finish(
    workflow: LocalWorkflow, task_id: str, *, show_spec: bool = False
) -> dict[str, Any]:
    payload = workflow.status(task_id)
    _render_status(payload, show_spec=show_spec)
    _notify_finished(workflow, task_id, payload["state"])
    return payload


def _render_spec_check(payload: dict[str, Any]) -> None:
    """One advisory receipt line for an unfinished plan; Approval stays open."""
    check = payload.get("spec_check")
    if not check:
        return
    if check.get("open_questions"):
        click.echo(
            "The plan still lists open questions. Settle them before approving, "
            "or the implementation may stop where the plan is silent."
        )
    if check.get("missing_sections"):
        click.echo(f"The plan is missing: {', '.join(check['missing_sections'])}.")
    if check.get("hidden_characters"):
        click.echo(
            _hidden_text_line("The plan", check["hidden_characters"])
            + " The Harness reads hidden text, so check where it starts before approving."
        )
    criteria = check.get("criteria")
    if isinstance(criteria, dict):
        for warning in criteria.get("warnings") or ():
            click.echo(f"Spec criteria warning: {warning}")


def _hidden_text_line(subject: str, found: dict[str, Any]) -> str:
    """Say how many characters of one text a terminal does not show."""
    count = found["count"]
    return (
        f"{subject} carries {count} character{'' if count == 1 else 's'} "
        f"a terminal does not show: {describe_hidden_characters(found)}."
    )


def _warn_hidden_text(label: str, text: str) -> None:
    """Name hidden characters in text bound for the Harness; never alter it."""
    found = hidden_characters(text)
    if found:
        click.echo(
            _hidden_text_line(f"The {label}", found)
            + " The Harness reads hidden text as written."
        )


def _existing_workflow() -> LocalWorkflow:
    root = find_repository_root(Path.cwd())
    return _workflow(load_local_config(root), root)


def approve_local_missing_sha_hint(task_id: str) -> str:
    """Build an exact-SHA Approval hint for a missing ``--spec-sha`` flag."""
    try:
        root = find_repository_root(Path.cwd())
        task = LocalTaskStore(root).get(task_id)
    except (ConfigError, LocalTaskError, OSError, ValueError):
        task = None
    if task is not None and task.spec_sha and _SHA.fullmatch(task.spec_sha):
        return (
            "local Approval requires --spec-sha from the displayed Spec.\n"
            f"Read the plan with 'machinist status {task_id}', then run:\n"
            f"  machinist approve {task_id} --spec-sha {task.spec_sha}"
        )
    return (
        "local Approval requires --spec-sha from the displayed Spec "
        f"(find it with 'machinist status {task_id}')."
    )


def approve_local(
    task_id: str, spec_sha: str, *, capture_evidence: bool = False
) -> None:
    validate_task_id(task_id)
    if _SHA.fullmatch(spec_sha) is None:
        raise click.UsageError(
            "--spec-sha must be the full 40-character Spec SHA shown by start/status"
        )
    with local_errors():
        _approve_spec(
            _existing_workflow(),
            task_id,
            spec_sha.lower(),
            capture_evidence=capture_evidence,
        )


def _approve_spec(
    workflow: LocalWorkflow,
    task_id: str,
    spec_sha: str,
    *,
    capture_evidence: bool = False,
    inspect_after: bool = False,
) -> None:
    with _notify_if_stopped(workflow, task_id):
        task = workflow.approve(
            task_id,
            expected_sha=spec_sha,
            actor=getpass.getuser(),
            capture_evidence=capture_evidence,
        )
    if inspect_after:
        inspection = build_local_inspection(workflow.repo_root, task.id)
        click.echo(format_local_inspection(inspection, displayed_spec_sha=spec_sha))
        _notify_finished(workflow, task.id, inspection["state"])
    else:
        _finish(workflow, task.id)


def retry_local(
    task_id: str,
    phase: str | None,
    *,
    resume: bool,
    harness_name: str | None = None,
    model: str | None = None,
    onto_head: bool = False,
) -> None:
    validate_task_id(task_id)
    with local_errors():
        root = find_repository_root(Path.cwd())
        if phase is None:
            stored_task = None
            try:
                stored_task = LocalTaskStore(root).get(task_id)
            except LocalTaskError:
                stored_task = None
            if (
                onto_head
                or (
                    stored_task is not None
                    and isinstance(stored_task.rework, dict)
                    and stored_task.rework.get("status") == "needs_human"
                )
                or (
                    stored_task is not None
                    and isinstance(stored_task.integration, dict)
                    and stored_task.integration.get("status")
                    in {"needs_rebase", "integration_gate_failed"}
                )
            ):
                resolved_phase = Phase.EXECUTE
            else:
                lifecycle = TaskLifecycle(
                    root / ".machinist/runs/local", repo_root=root
                )
                latest = lifecycle.latest(int(task_id[1:]))
                if latest is None:
                    raise click.UsageError(
                        f"{task_id} has no recorded Phase to retry; "
                        "pass --phase spec, execute, or review"
                    )
                resolved_phase = latest.phase
        else:
            resolved_phase = Phase(phase)
        # Re-check after phase inference: a resumed Execute must never mix
        # one Harness's retained edits with another Harness or model.
        if (
            (harness_name is not None or model is not None)
            and resolved_phase is Phase.EXECUTE
            and resume
            and not onto_head
        ):
            raise click.UsageError(
                "--harness and --model with --phase execute require --fresh"
            )
        config = retry_local_config(root, harness_name=harness_name, model=model)
        workflow = _workflow(config, root)
        with _notify_if_stopped(workflow, task_id):
            task = (
                workflow.retry(
                    task_id, phase=resolved_phase, resume=resume, onto_head=True
                )
                if onto_head
                else workflow.retry(task_id, phase=resolved_phase, resume=resume)
            )
        _finish(workflow, task.id, show_spec=resolved_phase is Phase.SPEC)


def amend_local(task_id: str, feedback: str) -> None:
    validate_task_id(task_id)
    _warn_hidden_text("feedback", feedback)
    with local_errors():
        workflow = _existing_workflow()
        with _notify_if_stopped(workflow, task_id):
            task = workflow.amend(task_id, feedback)
        _finish(workflow, task.id, show_spec=True)


def withdraw_amend_local(task_id: str, *, as_json: bool = False) -> None:
    validate_task_id(task_id)
    with local_errors():
        root = find_repository_root(Path.cwd())
        workflow = _workflow(load_local_config(root), root, progress=not as_json)
        receipt = workflow.withdraw_amendment(task_id)
        if as_json:
            click.echo(json.dumps(receipt, indent=2, sort_keys=True))
            return
        click.echo(
            f"{receipt['task_id']}: amendment withdrawn; restored to "
            f"{receipt['restored_state']}."
        )
        if receipt["candidate_sha"]:
            click.echo(f"Candidate: {receipt['candidate_sha']}")
        click.echo(f"Next: machinist inspect {receipt['task_id']}")


@click.command("revise")
@click.argument("task_id")
@click.option("--feedback", help="Changes to make to the initial written plan.")
@click.option(
    "--feedback-file", help="Read plan feedback from UTF-8 text, or '-' for stdin."
)
def revise_command(
    task_id: str, feedback: str | None, feedback_file: str | None
) -> None:
    """Revise an initial local plan and stop for fresh exact-SHA Approval."""
    validate_task_id(task_id)
    if (feedback is None) == (feedback_file is None):
        raise click.UsageError("provide exactly one of --feedback or --feedback-file")
    if feedback_file is not None:
        feedback = read_body_file(feedback_file)
    assert feedback is not None
    if not feedback.strip() or "\x00" in feedback or len(feedback) > _MAX_BODY_BYTES:
        raise click.UsageError(
            f"feedback must be nonempty text without NUL bytes and at most {_MAX_BODY_BYTES} characters"
        )
    _warn_hidden_text("feedback", feedback)
    with local_errors():
        workflow = _existing_workflow()
        with _notify_if_stopped(workflow, task_id):
            task = workflow.revise(task_id, feedback)
        _finish(workflow, task.id, show_spec=True)


def cancel_local(task_id: str, reason: str, *, clear: bool) -> None:
    validate_task_id(task_id)
    with local_errors():
        workflow = _existing_workflow()
        workflow.cancel(task_id, reason, clear=clear)
        if clear:
            click.echo(f"{task_id}: cancellation cleared.")
        elif workflow.phase_running(task_id):
            click.echo(f"{task_id}: cancellation requested.")
        else:
            click.echo(
                f"{task_id}: No Phase is running. The cancellation stays pending and "
                "stops the next Phase at its first checkpoint. Clear it with: "
                f"machinist cancel {task_id} --clear"
            )


def has_local_configuration(*, include_tasks: bool = False) -> bool:
    """Status also needs to find Tasks captured before setup."""
    try:
        root = find_repository_root(Path.cwd())
    except (ConfigError, OSError, RuntimeError, ValueError):
        return False
    local = root / ".machinist/runs/local"
    return (local / "config.yaml").is_file() or (
        include_tasks and (local / "tasks/index.json").is_file()
    )


def local_status(
    task_id: str | None,
    *,
    as_json: bool,
    verbose: bool = False,
    watch: bool = False,
    interval: float = 2.0,
    include_abandoned: bool = False,
) -> None:
    if task_id is not None:
        validate_task_id(task_id)
    with local_errors():
        root = find_repository_root(Path.cwd())
        setup_pending = local_setup_pending(root, task_id)
        config = MachinistConfig() if setup_pending else load_local_config(root)
        previous: dict[str, Any] | None = None
        try:
            while True:
                if (
                    setup_pending
                    and (root / ".machinist/runs/local/config.yaml").is_file()
                ):
                    config = load_local_config(root)
                    setup_pending = False
                workflow = _workflow(config, root, progress=False)
                payload: dict[str, Any] = (
                    workflow.status(task_id)
                    if task_id
                    else {
                        "configured": not setup_pending,
                        "tasks": workflow.statuses(summary=not (as_json or verbose)),
                    }
                )
                if payload != previous:
                    if as_json:
                        click.echo(
                            json.dumps(
                                payload, indent=None if watch else 2, sort_keys=True
                            )
                        )
                    elif task_id:
                        if (
                            previous
                            and payload.get("progress")
                            and {**previous, "progress": payload["progress"]} == payload
                        ):
                            click.echo(
                                f"{task_id}: {_progress_line(payload['progress'])}"
                            )
                        else:
                            _render_status(payload, show_spec=True)
                    else:
                        _render_status_list(
                            payload["tasks"],
                            previous["tasks"] if previous else [],
                            verbose=verbose,
                            include_abandoned=include_abandoned,
                        )
                    previous = payload
                if not watch:
                    return
                time.sleep(interval)
        except KeyboardInterrupt:
            return


def _render_status_list(
    tasks: list[dict[str, Any]],
    previous: list[dict[str, Any]],
    *,
    verbose: bool,
    include_abandoned: bool,
) -> None:
    if not tasks:
        click.echo("No local Tasks. Start one with machinist start OBJECTIVE.")
        return
    visible, hidden = partition_abandoned_tasks(
        tasks, include_abandoned=include_abandoned
    )
    prior = {task["id"]: task for task in previous}
    for task in visible:
        if task == prior.get(task["id"]):
            continue
        if verbose:
            _render_status(task)
        else:
            click.echo(format_status_line(task))
    if hidden and hidden != sum(task["state"] == "abandoned" for task in previous):
        click.echo(
            f"{hidden} abandoned Task(s) hidden. "
            "Run 'machinist status --include-abandoned' to include them."
        )


def _forge_client(provider: str, repository: str, host: str) -> ForgeClient:
    if provider == "github":
        return GitHubForgeClient(repository, host=host)
    return GitLabClient(repository, host=host)


@click.group("issue")
def issue_group() -> None:
    """Create issues locally or on the GitHub or GitLab project at origin."""


@issue_group.command("new")
@click.option(
    "-i",
    "--interactive",
    is_flag=True,
    help="Prompt for missing fields even when --title is supplied.",
)
@click.option("--title", help="One-line issue title. Omit in a terminal for prompts.")
@click.option(
    "--provider",
    type=click.Choice(_ISSUE_PROVIDERS),
    default="local",
    show_default=True,
    help="Save a local Task or open an issue on the selected forge.",
)
@click.option("--body", help="Optional Markdown description.")
@click.option(
    "--body-file", help="Read the description from a UTF-8 file or '-' for stdin."
)
@click.option(
    "--host", help="Confirm a self-hosted origin here or at the interactive prompt."
)
@click.option("--json", "as_json", is_flag=True, help="Print a JSON receipt.")
@click.pass_context
def issue_new(
    ctx: click.Context,
    interactive: bool,
    title: str | None,
    provider: str,
    body: str | None,
    body_file: str | None,
    host: str | None,
    as_json: bool,
) -> None:
    """Save an issue for later without running a Harness or applying labels.

    Run 'machinist issue new' in a terminal to choose a destination, enter a
    title, and optionally add a description. Local issues use IDs such as T1.
    Interactive mode asks before submitting to the Git origin via gh or glab.

    For scripts, --json, or --body-file -, supply --title and omit -i.
    """
    if body is not None and body_file is not None:
        raise click.UsageError("--body and --body-file are mutually exclusive")
    interactive = interactive or title is None
    if interactive and (as_json or body_file == "-" or not stdin_is_interactive()):
        raise click.UsageError(
            "Provide --title and omit --interactive for scripts, --json, or "
            "--body-file -. Prompts need an interactive terminal."
        )
    if title is not None:
        title = _issue_title(title)
    with local_errors():
        root = find_repository_root(Path.cwd())
        if (
            interactive
            and ctx.get_parameter_source("provider") is ParameterSource.DEFAULT
        ):
            provider = click.prompt(
                "Destination",
                type=click.Choice(_ISSUE_PROVIDERS, case_sensitive=False),
                default="local",
            )
        if provider == "local" and host is not None:
            raise click.UsageError(
                "--host requires --provider github or --provider gitlab"
            )
        if title is None:
            title = click.prompt("Title", value_proc=_issue_title)
        receipt: dict[str, Any] = {
            "schema_version": 1,
            "provider": provider,
            "title": title,
        }
        if provider == "local":
            config, configured = issue_capture_config(root)
            limit = config.limits.max_issue_body_chars
            description = _issue_body(body, body_file, limit, interactive=interactive)
            if not description and len(title) > limit:
                raise click.UsageError(f"local Task body exceeds {limit} characters")
            task = _workflow(config, root, progress=False).create_task(
                title, description
            )
            action = initial_spec_action(task.id, configured=configured)
            receipt.update(
                task_id=task.id, base_branch=task.base_branch, base_sha=task.base_sha
            )
            message = (
                f"Saved local Task {task.id} on {_one_line(task.base_branch)} "
                f"at {task.base_sha[:12]}."
            )
        else:
            issue = _create_remote_issue(
                root, provider, host, title, body, body_file, interactive=interactive
            )
            if issue is None:
                click.echo("Cancelled. No issue created.")
                return
            receipt.update(
                host=issue.host,
                repository=issue.repository,
                number=issue.number,
                url=issue.url,
            )
            message = f"Created issue #{issue.number} at {issue.url}"
            action = f"machinist start --from-issue {issue.url}"
        if as_json:
            click.echo(
                json.dumps({**receipt, "next_action": action}, indent=2, sort_keys=True)
            )
        else:
            click.echo(message)
            click.echo(f"To plan this issue later, run {action}")


def _issue_title(value: str) -> str:
    title = value.strip()
    if not title or len(title) > 500 or any(ord(c) < 32 for c in title):
        raise click.UsageError(
            "--title must be one nonempty line of at most 500 characters"
        )
    return title


def _issue_body(
    body: str | None, body_file: str | None, limit: int, *, interactive: bool
) -> str:
    if body_file is not None:
        return read_body_file(body_file, max_bytes=limit)
    if body is not None:
        return _checked_body(body, max_bytes=limit)
    if not interactive:
        return ""

    def validate_description(value: str) -> str:
        if not value.strip():
            return ""
        try:
            return _checked_body(value, max_bytes=limit)
        except click.ClickException as exc:
            # Click repeats only the current prompt on a UsageError.
            raise click.UsageError(exc.message) from exc

    return click.prompt(
        "Description (optional, Enter to skip)",
        default="",
        show_default=False,
        value_proc=validate_description,
    )


def _create_remote_issue(
    root: Path,
    provider: str,
    host: str | None,
    title: str,
    body: str | None,
    body_file: str | None,
    *,
    interactive: bool,
) -> ExternalTask | None:
    workspace = LocalWorkspace(root, WorkspaceConfig())
    origin_host, repository = origin_target(workspace.origin_url())
    expected = _KNOWN_FORGE_HOSTS.get(origin_host.split(":")[0])
    if expected and expected != provider:
        raise ForgeError(
            f"Git origin uses {expected}. Check origin or pass --provider {expected}."
        )
    if host is None and origin_host not in _KNOWN_FORGE_HOSTS:
        if not interactive:
            raise ForgeError(
                f"Confirm the self-hosted destination with --host {origin_host}"
            )
        host = click.prompt(
            f"Type {origin_host} to confirm the self-hosted destination"
        ).strip()
    if host is not None and normalize_host(host) != origin_host:
        raise ForgeError("--host does not match the Git origin host")
    description = _issue_body(body, body_file, _MAX_BODY_BYTES, interactive=interactive)
    if interactive:
        forge_name = "GitHub" if provider == "github" else "GitLab"
        click.echo(f"Title: {display_hidden_characters(title)}")
        if not click.confirm(
            f"Create {forge_name} issue at {origin_host}/{repository}?", default=False
        ):
            return None
    forge = _forge_client(provider, repository, origin_host)
    draft = None
    if description:
        workspace.ensure_runtime_ignored()
        draft = save_task_draft(root, description)
    try:
        return forge.create_issue(title=title, body=description)
    except (ForgeError, OSError, ValueError) as exc:
        recovery = f"\nDraft saved at {draft}" if draft else ""
        raise click.ClickException(
            f"{exc}{recovery}\nCheck {origin_host}/{repository} for the issue before retrying."
        ) from exc


def parse_issue_url(
    url: str, *, provider: str | None, host: str | None
) -> tuple[str, str, str, int]:
    try:
        parsed = urlsplit(url)
    except ValueError as exc:
        raise ForgeError("invalid issue URL") from exc
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise ForgeError(
            "issue URL must use HTTPS without credentials, query, or fragment"
        )
    bound_host = normalize_host(parsed.netloc)
    if host is not None and normalize_host(host) != bound_host:
        raise ForgeError("--host must match the issue URL host")
    resolved_provider = provider or (
        "gitlab" if "/-/issues/" in parsed.path else "github"
    )
    pattern = (
        r"/(.+)/-/issues/([1-9][0-9]*)"
        if resolved_provider == "gitlab"
        else r"/([^/]+/[^/]+)/issues/([1-9][0-9]*)"
    )
    match = re.fullmatch(pattern, parsed.path)
    if match is None:
        raise ForgeError(f"issue URL does not identify a {resolved_provider} issue")
    repository = normalize_repository(match.group(1))
    return resolved_provider, repository, bound_host, int(match.group(2))


@click.command("setup")
@click.option(
    "--local",
    "local_mode",
    is_flag=True,
    help="Create or validate saved settings for local Tasks.",
)
@click.option(
    "--harness",
    "harness_name",
    type=HarnessChoice(),
    help=(
        f"Use an installed full-pipeline Harness: {BUILT_IN_HARNESSES}, "
        "or an installed plugin."
    ),
)
@click.option(
    "--test-cmd",
    help="Required verification command for this local repository.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def setup_command(
    local_mode: bool,
    harness_name: str | None,
    test_cmd: str | None,
    as_json: bool,
) -> None:
    """Configure repository-local settings before starting the first Task."""
    if not local_mode:
        raise click.UsageError(
            "pass --local to configure local Tasks ('machinist setup --local'), "
            "or run 'machinist init' for GitHub Actions"
        )
    with local_errors():
        root = find_repository_root(Path.cwd())
        result = setup_local_config(
            root, harness_name=harness_name, test_command=test_cmd
        )
        if as_json:
            payload = {
                "schema_version": 1,
                "workflow": "local",
                "created": result.created,
                "updated": result.updated,
                "path": str(result.path),
                "configuration": {
                    "workflow": "local",
                    "source": "saved",
                    "path": str(result.path),
                    "changes_apply": LOCAL_CONFIG_CHANGE_NOTICE,
                },
                **result.config.effective_projection(),
            }
            click.echo(json.dumps(payload, indent=2, sort_keys=True))
            return
        status_label = (
            "Created" if result.created else "Updated" if result.updated else "Verified"
        )
        phase_harnesses = {
            phase: harness_identifier(result.config.harness_for(phase).name)
            for phase in ("spec", "execute", "review")
        }
        gates = [
            gate
            for gate in result.config.resolved_verification_gates()
            if gate.required
        ]
        gate_summary = ", ".join(f"{gate.name} ({gate.command})" for gate in gates)
        click.echo(f"{status_label} local configuration: {result.path}")
        if len(set(phase_harnesses.values())) == 1:
            click.echo(f"Harness: {phase_harnesses['execute']}")
        else:
            click.echo(
                "Harnesses: "
                + ", ".join(
                    f"{phase}={name}" for phase, name in phase_harnesses.items()
                )
            )
        click.echo(f"Required gates: {gate_summary}")
        click.echo("Next: machinist config show --local")
        click.echo('Start a Task: machinist start "Describe your change"')


@click.command("start")
@click.argument("objective", required=False)
@click.option(
    "--guided",
    is_flag=True,
    help="In a terminal, ask for exact Spec Approval and show the reviewed diff. Integration stays separate.",
)
@click.option(
    "--body",
    "body_text",
    help="Inline UTF-8 task detail (mutually exclusive with --body-file and --from-issue).",
)
@click.option(
    "--body-file", help="Read task detail from a UTF-8 file, or '-' for stdin."
)
@click.option(
    "--model",
    help="Use this model for the initial Spec run only; not saved to config.yaml.",
)
@click.option(
    "--harness",
    "harness_name",
    type=HarnessChoice(),
    help=(
        f"Use an installed full-pipeline Harness: {BUILT_IN_HARNESSES}, "
        "or an installed plugin."
    ),
)
@click.option(
    "--test-cmd", help="Required verification command for this local repository."
)
@click.option("--from-issue", help="Explicitly import a GitHub or GitLab issue URL.")
@click.option(
    "--provider",
    type=click.Choice(["github", "gitlab"]),
    help="Provider for issue import.",
)
@click.option("--host", help="Expected host for issue import; must match its URL.")
def start_command(
    objective: str | None,
    guided: bool,
    body_text: str | None,
    body_file: str | None,
    model: str | None,
    harness_name: str | None,
    test_cmd: str | None,
    from_issue: str | None,
    provider: str | None,
    host: str | None,
) -> None:
    """Save a local Task and its Spec. By default, stop for exact-SHA Approval."""
    if guided and (body_file == "-" or not stdin_is_interactive()):
        raise click.UsageError(
            "--guided needs an interactive terminal for Approval. Omit --guided "
            "when piping input or output, or use a file path with --body-file."
        )
    if body_text is not None and body_file is not None:
        raise click.UsageError("--body and --body-file are mutually exclusive")
    if from_issue and (objective or body_file or body_text is not None):
        raise click.UsageError(
            "--from-issue cannot be combined with OBJECTIVE, --body, or --body-file"
        )
    if body_text is not None and "\x00" in body_text:
        raise click.UsageError("--body must not contain NUL bytes")
    if model is not None:
        if "\x00" in model:
            raise click.UsageError("--model must not contain NUL bytes")
        model = model.strip()
        if not model:
            raise click.UsageError("--model must be a non-empty string")
    if not from_issue and (provider or host):
        raise click.UsageError("--provider and --host require --from-issue")
    if not from_issue and (objective is None or not objective.strip()):
        if objective is None and body_file != "-" and stdin_is_interactive():
            objective = click.prompt(
                "What should this Task change? (objective)", type=str
            )
        if objective is None or not objective.strip():
            raise click.UsageError("provide an OBJECTIVE or --from-issue URL")
    with local_errors():
        source_target = (
            parse_issue_url(from_issue, provider=provider, host=host)
            if from_issue
            else None
        )
        root = find_repository_root(Path.cwd())
        first_setup = not (root / ".machinist/runs/local/config.yaml").is_file()
        # Check the checkout with unsaved settings first, so a refused start
        # leaves no local configuration behind.
        try:
            config = resolve_local_config(
                root, harness_name=harness_name, test_command=test_cmd
            )
        except ConfigError as exc:
            if (
                test_cmd is None
                and body_file != "-"
                and "--test-cmd" in str(exc)
                and stdin_is_interactive()
            ):
                click.echo("No test command was auto-detected for this repository.")
                test_cmd = click.prompt(
                    "Test command to verify changes (for example: pytest, npm test)",
                    type=str,
                ).strip()
                config = resolve_local_config(
                    root, harness_name=harness_name, test_command=test_cmd
                )
            else:
                raise
        if (
            body_text is not None
            and len(body_text) > config.limits.max_issue_body_chars
        ):
            raise click.UsageError(
                f"--body exceeds {config.limits.max_issue_body_chars} characters"
            )
        if model is not None:
            apply_model_override(config, model=model)
        _workflow(config, root).require_clean_base()
        saved_config = ensure_local_config(
            root, harness_name=harness_name, test_command=test_cmd
        )
        config = (
            apply_model_override(saved_config, model=model)
            if model is not None
            else saved_config
        )
        if first_setup:
            click.echo(
                "Verification runs in an isolated Workshop. Include dependency setup "
                "in --test-cmd when needed, for example 'npm ci && npm test'."
            )
            if AGENTS_FILE in config.instructions.execute.paths:
                click.echo(
                    f"Using {AGENTS_FILE} as instructions for every Phase. "
                    "Change it with machinist config set --local."
                )
        if body_file is not None:
            body = read_body_file(
                body_file, max_bytes=config.limits.max_issue_body_chars
            )
        elif body_text is not None:
            body = body_text
        else:
            body = ""
        _warn_hidden_text("objective", objective or "")
        _warn_hidden_text("Task body", body)
        workflow = _workflow(config, root)
        for waiting in workflow.open_candidates():
            click.echo(
                f"{waiting} is ready to integrate. This new plan starts from the "
                "current base and will not include that change."
            )
        click.echo(
            "Uses your coding assistant's model quota for planning, implementation, and Review."
        )
        if source_target:
            source_provider, repository, source_host, number = source_target
            issue = _forge_client(source_provider, repository, source_host).get_issue(
                number
            )
            _warn_hidden_text("imported issue title", issue.title)
            _warn_hidden_text("imported issue body", issue.body)
            with _notify_if_stopped(workflow, None):
                task = workflow.start(
                    issue.title,
                    issue.body,
                    source={
                        "provider": issue.provider,
                        "host": issue.host,
                        "repository": issue.repository,
                        "number": issue.number,
                        "url": issue.url,
                    },
                )
        else:
            assert objective is not None
            with _notify_if_stopped(workflow, None):
                task = workflow.start(objective, body)
        plan = _finish(workflow, task.id, show_spec=True)
        if not guided:
            return
        sha = plan.get("spec_sha")
        if (
            plan["state"] != "awaiting approval"
            or plan.get("cancellation")
            or not (plan.get("spec") or "").strip()
            or not isinstance(sha, str)
            or not _SHA.fullmatch(sha)
            or sha != task.spec_sha
        ):
            click.echo(
                f"Paused. Check the current plan with machinist status {task.id}."
            )
            return
        if not click.confirm(
            f"Approve {task.id} at {sha} for implementation, Verification, and Review?",
            default=False,
        ):
            click.echo(
                f"Paused before Approval. Return with machinist status {task.id}."
            )
            return
        # The one-time --model selection belongs to the initial Spec only.
        if model is not None:
            workflow = _workflow(saved_config, root)
        _approve_spec(workflow, task.id, sha, inspect_after=True)


@click.command("continue")
@click.argument("task_id")
@click.option(
    "--capture-evidence",
    is_flag=True,
    help="Capture before/after visual evidence with evidence.screenshot_cmd before Review.",
)
def continue_command(task_id: str, capture_evidence: bool = False) -> None:
    """Continue the next eligible local Phase; never bypass human Approval."""
    validate_task_id(task_id)
    with local_errors():
        workflow = _existing_workflow()
        with _notify_if_stopped(workflow, task_id):
            task = (
                workflow.continue_task(task_id, capture_evidence=True)
                if capture_evidence
                else workflow.continue_task(task_id)
            )
        _finish(workflow, task.id, show_spec=True)


@click.command("integrate")
@click.argument("task_id", required=False)
@click.option(
    "--ack-elevated",
    is_flag=True,
    help="Acknowledge elevated risk tripwires before local integration.",
)
@click.option(
    "--rebase",
    is_flag=True,
    help="Rebase onto current base HEAD in an ephemeral Workshop and re-run Verification gates.",
)
@click.option(
    "--queue",
    is_flag=True,
    help="Drain all ready-to-integrate Tasks FIFO through serialized rebase-and-reverify.",
)
@click.option(
    "--keep-going",
    is_flag=True,
    help="With --queue, continue draining remaining Tasks after a failure.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
@click.pass_context
def integrate_command(
    ctx: click.Context,
    task_id: str | None,
    ack_elevated: bool,
    rebase: bool = False,
    queue: bool = False,
    keep_going: bool = False,
    as_json: bool = False,
) -> None:
    """Explicitly integrate reviewed local candidate(s) into the local base branch."""
    if queue and task_id is not None:
        raise click.UsageError("--queue cannot be combined with a TASK_ID")
    if not queue and task_id is None:
        raise click.UsageError("provide a TASK_ID (such as T1) or pass --queue")
    if keep_going and not queue:
        raise click.UsageError("--keep-going requires --queue")

    def _open_workflow() -> LocalWorkflow:
        if as_json:
            root = find_repository_root(Path.cwd())
            return _workflow(load_local_config(root), root, progress=False)
        return _existing_workflow()

    if queue:
        with local_errors():
            workflow = _open_workflow()
            result = workflow.integrate_queue(
                ack_elevated=ack_elevated, keep_going=keep_going
            )
            if as_json:
                click.echo(
                    json.dumps(
                        {"schema_version": 1, **result.as_dict()},
                        indent=2,
                        sort_keys=True,
                    )
                )
                if result.failed:
                    ctx.exit(1)
                return
            if (
                not result.integrated
                and not result.skipped_elevated
                and not result.failed
            ):
                click.echo("No Tasks are ready to integrate.")
                return
            if result.integrated:
                click.echo("Integrated: " + ", ".join(result.integrated))
            for skipped_id, reason in result.skipped_elevated:
                click.echo(f"Skipped elevated {skipped_id}: {reason}")
            for failed_id, error in result.failed:
                click.echo(f"Failed {failed_id}: {error}")
            if result.failed:
                raise click.ClickException(
                    f"Integration queue stopped with {len(result.failed)} failure(s)."
                )
        return

    assert task_id is not None
    validate_task_id(task_id)
    with local_errors():
        workflow = _open_workflow()
        if (
            not as_json
            and not ack_elevated
            and workflow.config.risk_policy.require_elevated_ack
        ):
            snapshot = workflow.status(task_id)
            risk = snapshot.get("risk")
            if (
                isinstance(risk, dict)
                and risk.get("tier") == "elevated"
                and stdin_is_interactive()
            ):
                click.echo(format_risk_banner(risk))
                if not click.confirm(
                    f"Acknowledge elevated risk and integrate {task_id}?",
                    default=False,
                ):
                    raise click.ClickException(
                        f"Elevated-risk integration of {task_id} declined."
                    )
                ack_elevated = True
        kwargs: dict[str, Any] = {}
        if ack_elevated:
            kwargs["ack_elevated"] = True
        if rebase:
            kwargs["rebase"] = True
        if not as_json and stdin_is_interactive():

            def _confirm_elevated(risk: dict[str, Any]) -> bool:
                click.echo(format_risk_banner(risk))
                return click.confirm(
                    f"Acknowledge elevated risk and integrate {task_id}?",
                    default=False,
                )

            kwargs["confirm_elevated"] = _confirm_elevated
        task = workflow.integrate(task_id, **kwargs)
        _render_status(workflow.status(task.id), as_json=as_json)


_KNOWN_FORGE_HOSTS = {
    "github.com": "github",
    "gitlab.com": "gitlab",
}


def _resolve_publication_provider(
    origin_host: str, explicit_provider: str | None
) -> str:
    """Resolve explicit provider or infer github.com/gitlab.com from origin."""
    if explicit_provider is not None:
        return explicit_provider
    inferred = _KNOWN_FORGE_HOSTS.get(origin_host)
    if inferred is None:
        raise PublicationError(
            f"cannot infer forge provider for origin host '{origin_host}'; "
            "pass --provider github or --provider gitlab"
        )
    return inferred


@click.command("publish")
@click.argument("task_id")
@click.option(
    "--provider",
    type=click.Choice(["github", "gitlab"]),
    help="Forge provider (inferred automatically for github.com and gitlab.com).",
)
@click.option("--host", help="Expected publication host; must match Git origin.")
def publish_command(task_id: str, provider: str | None, host: str | None) -> None:
    """Publish a reviewed local Task to your Git forge."""
    validate_task_id(task_id)
    with local_errors():
        workflow = _existing_workflow()
        origin_host, repository = origin_target(workflow.workspace.origin_url())
        if host is not None and normalize_host(host) != origin_host:
            raise ForgeError("--host does not match the Git origin host")
        resolved_provider = _resolve_publication_provider(origin_host, provider)
        forge = _forge_client(resolved_provider, repository, origin_host)
        task = publish_task(
            task_id,
            store=workflow.store,
            workspace=workflow.workspace,
            forge=forge,
            lifecycle=workflow.lifecycle,
        )
        assert task.publication is not None
        click.echo(f"Published {task.id}: {task.publication['url']}")


@click.command("stats")
@click.option(
    "--since",
    help="Limit to local Tasks within a recent window (e.g. 24h, 30d, 4w).",
)
@click.option(
    "--harness",
    "harness_name",
    help="Filter yield, failures, and phase latency to a Harness (e.g. claude-code, codex).",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def stats_command(since: str | None, harness_name: str | None, as_json: bool) -> None:
    """Aggregate local run-ledger analytics and surface recurring Kaizen items."""
    with local_errors():
        root = find_repository_root(Path.cwd())
        ledgers = load_run_ledgers(root)
        kaizen_entries = load_kaizen_entries(root)
        report = build_stats_report(
            ledgers,
            since=since,
            harness=harness_name,
            kaizen_entries=kaizen_entries,
        )
        if as_json:
            click.echo(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        else:
            click.echo(render_stats_report(report))


@click.group("kaizen")
def kaizen_group() -> None:
    """Record and inspect tracked process improvements in .machinist/kaizen.md."""


@kaizen_group.command("add")
@click.argument("target", required=False)
@click.option("--task", "task_id", help="Local Task ID such as T1.")
@click.option(
    "--station",
    required=True,
    type=click.Choice(list(ALLOWED_KAIZEN_STATIONS), case_sensitive=False),
    help="Pipeline station where the recurring defect occurred.",
)
@click.option("--symptom", required=True, help="Observed recurring defect or symptom.")
@click.option(
    "--fix", required=True, help="Process or deterministic gate fix to apply."
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def kaizen_add_command(
    target: str | None,
    task_id: str | None,
    station: str,
    symptom: str,
    fix: str,
    as_json: bool,
) -> None:
    """Append a dated entry to .machinist/kaizen.md without mutating the Git index."""
    _, resolved = resolve_cli_target(target, task_id, allow_issue_number=False)
    if resolved is None:
        raise click.UsageError("provide a local Task ID (such as T1) or --task T1")
    validate_task_id(resolved)
    with local_errors():
        root = find_repository_root(Path.cwd())
        path, entry = append_kaizen_entry(
            root,
            task_id=resolved,
            station=station,
            symptom=symptom,
            fix=fix,
        )
        if as_json:
            click.echo(
                json.dumps(
                    {
                        "schema_version": 1,
                        "path": str(path),
                        "entry": entry.as_dict(),
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        click.echo(
            f"Appended Kaizen entry for {entry.task_id} [{entry.station}] to {path} "
            "(not staged or committed)."
        )


@kaizen_group.command("close")
@click.option(
    "--index",
    "entry_index",
    type=int,
    help="1-based entry index from machinist kaizen list.",
)
@click.option("--task", "task_id", help="Local Task ID such as T1.")
@click.option(
    "--station",
    type=click.Choice(list(ALLOWED_KAIZEN_STATIONS), case_sensitive=False),
    help="Optional station filter when closing by --task.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def kaizen_close_command(
    entry_index: int | None,
    task_id: str | None,
    station: str | None,
    as_json: bool,
) -> None:
    """Mark one open entry closed in .machinist/kaizen.md without staging."""
    if entry_index is not None and task_id is not None:
        raise click.UsageError("Pass either --index or --task, not both.")
    if entry_index is None and task_id is None:
        raise click.UsageError("Pass --index or --task.")
    if station is not None and task_id is None:
        raise click.UsageError("--station can only be used with --task.")
    if task_id is not None:
        validate_task_id(task_id)
    with local_errors():
        root = find_repository_root(Path.cwd())
        path, entry = close_kaizen_entry(
            root,
            index=entry_index,
            task_id=task_id,
            station=station,
        )
        if as_json:
            click.echo(
                json.dumps(
                    {
                        "schema_version": 1,
                        "path": str(path),
                        "entry": entry.as_dict(),
                    },
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        click.echo(
            f"Closed Kaizen entry #{entry.index} for {entry.task_id} "
            f"[{entry.station}] in {path} (not staged or committed)."
        )


@kaizen_group.command("list")
@click.option(
    "--status",
    "status_filter",
    type=click.Choice(["open", "closed", "all"]),
    default="open",
    show_default=True,
    help="Filter entries by status.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def kaizen_list_command(status_filter: str, as_json: bool) -> None:
    """List tracked process improvements from .machinist/kaizen.md."""
    with local_errors():
        root = find_repository_root(Path.cwd())
        entries = [
            entry
            for entry in load_kaizen_entries(root)
            if status_filter == "all" or entry.status == status_filter
        ]
        if as_json:
            click.echo(
                json.dumps(
                    {"entries": [entry.as_dict() for entry in entries]},
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        if not entries:
            click.echo("No Kaizen entries found.")
            return
        for entry in entries:
            click.echo(
                f"#{entry.index} {entry.date} — {entry.task_id} [{entry.station}] "
                f"({entry.status}): {entry.symptom} -> {entry.fix}"
            )


@click.command("abandon")
@click.argument("target", required=False)
@click.option("--task", "task_id", help="Local Task ID such as T1.")
@click.option(
    "--reason", help="Optional reason for abandoning this Task (max 500 chars)."
)
@click.option(
    "--clean",
    is_flag=True,
    help="Remove retained Workshop directories for this Task after safety checks.",
)
@click.option(
    "--force",
    is_flag=True,
    help="With --clean, allow removing dirty or unretained Workshops.",
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def abandon_command(
    target: str | None,
    task_id: str | None,
    reason: str | None,
    clean: bool,
    force: bool,
    as_json: bool,
) -> None:
    """Mark a local Task abandoned without deleting its Git branch or history."""
    _, resolved = resolve_cli_target(target, task_id, allow_issue_number=False)
    if resolved is None:
        raise click.UsageError("provide a local Task ID (such as T1) or --task T1")
    validate_task_id(resolved)
    if force and not clean:
        raise click.UsageError("--force requires --clean")
    with local_errors():
        root = find_repository_root(Path.cwd())
        config = (
            MachinistConfig()
            if not clean and local_setup_pending(root, resolved)
            else load_local_config(root)
        )
        workflow = _workflow(config, root, progress=not as_json)
        receipt = workflow.abandon(resolved, reason=reason, clean=clean, force=force)
        if as_json:
            click.echo(json.dumps(receipt, indent=2, sort_keys=True))
            return
        click.echo(
            f"{receipt['task_id']}: abandoned (was {receipt['previous_state']})."
        )
        if receipt["reason"]:
            click.echo(f"Reason: {receipt['reason']}")
        if receipt["cleaned_workshops"]:
            click.echo(
                f"Removed {len(receipt['cleaned_workshops'])} retained Workshop(s)."
            )
        if receipt["branch_preserved"]:
            click.echo(f"Preserved Git branch: {receipt['branch_preserved']}")


def register_local_commands(group: click.Group) -> None:
    for command in (
        setup_command,
        issue_group,
        start_command,
        revise_command,
        continue_command,
        integrate_command,
        publish_command,
        abandon_command,
        stats_command,
        kaizen_group,
    ):
        group.add_command(command)
