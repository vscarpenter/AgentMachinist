from __future__ import annotations

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys
import time
from datetime import UTC, datetime
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import click
import yaml
from pydantic import ValidationError

from machinist.admission import queue_admission
from machinist.cancellation import CancellationError, CancellationStore
from machinist.config import (
    MAX_CONFIG_BYTES,
    ConfigError,
    MachinistConfig,
    NotificationEvent,
    SpecSource,
    load_config,
    strict_yaml_load,
)
from machinist.config_cli import (
    ConfigValidationError,
    ConfigValidationErrorKind,
    ConfigValidationResult,
    render_starter_config,
    show_effective,
)
from machinist.config_cli import (
    schema as config_schema,
)
from machinist.config_cli import (
    set_value as set_config_value,
)
from machinist.config_cli import (
    validate as validate_config,
)
from machinist.config_cli import (
    write_schema as write_config_schema,
)
from machinist.diagnostics import sanitize_diagnostic
from machinist.dispatch import TaskDispatcher
from machinist.doctor import (
    CheckLevel,
    DoctorReport,
    fix_hint_for_check_name,
    run_doctor,
)
from machinist.evidence import TaskEvidence
from machinist.explain import TaskExplanation, explain_task
from machinist.github import (
    APPROVED_LABEL_COLOR,
    APPROVED_LABEL_DESCRIPTION,
    TRIGGER_LABEL_COLOR,
    GitHubClient,
    GitHubError,
    PullRequest,
)
from machinist.harness import (
    HarnessError,
    get_harness,
    get_harness_descriptor,
    list_harness_inventory,
)
from machinist.init_wizard import (
    BUILT_IN_HARNESSES,
    HarnessChoice,
    InitAnswers,
    run_init_wizard,
    validate_setup_harness,
)
from machinist.lifecycle import (
    LifecycleError,
    Phase,
    RunRecord,
    RunStatus,
    TaskLifecycle,
)
from machinist.live_status import StatusSnapshot, iter_status_snapshots
from machinist.local_cli import (
    amend_local,
    approve_local,
    approve_local_missing_sha_hint,
    cancel_local,
    has_local_configuration,
    load_local_config,
    local_status,
    read_body_file,
    register_local_commands,
    resolve_cli_target,
    retry_local,
    validate_task_id,
    withdraw_amend_local,
)
from machinist.local_config_cli import (
    LOCAL_CONFIG_CHANGE_NOTICE,
    local_config_path,
    set_local_value,
    show_local_effective,
    validate_local_config,
)
from machinist.local_doctor import local_fix_hint_for_check_name, run_local_doctor
from machinist.local_inspection import LocalInspectionError, render_local_inspection
from machinist.local_setup import detect_test_command, find_repository_root
from machinist.local_tasks import LocalTask, LocalTaskError, LocalTaskStore
from machinist.local_workspace import LocalWorkspace
from machinist.managed_paths import (
    ManagedPathError,
    managed_file_exists,
    read_managed_text,
    write_managed_text,
)
from machinist.notification_ledger import NotificationLedger
from machinist.notify import (
    NotificationStatus,
    notification_dedupe_key,
    notify_event,
)
from machinist.observability import RunReport, build_run_report, summarize_run_report
from machinist.onboarding import OnboardingError, deliver_setup_pr
from machinist.phases.execute import (
    MAX_FEEDBACK_FILE_BYTES,
    ExecutePhaseError,
    normalize_operator_feedback,
    run_execute_phase,
)
from machinist.phases.review import ReviewPhaseError, run_review_phase
from machinist.phases.spec import SpecPhaseError, preview_spec_phase, run_spec_phase
from machinist.phases.status import (
    StatusRow,
    _issue_number_from_branch,
    next_action_for_status,
    pipeline_status,
)
from machinist.phases.watch import WatchResult, WatchState, plan_watch_tasks, watch_once
from machinist.portfolio import (
    DEFAULT_REGISTRY_PATH,
    PortfolioError,
    PortfolioRegistry,
    collect_local_status,
    partition_abandoned_tasks,
)
from machinist.process import run_supervised
from machinist.queue_control import QueueControl, QueueControlError
from machinist.rehearsal import (
    RehearsalCheckpoint,
    RehearsalError,
    run_harness_rehearsal,
    run_local_rehearsal,
    simulate_rehearsal,
)
from machinist.reporting import (
    MetricsReport,
    ReportingError,
    build_metrics_report,
    parse_since_duration,
)
from machinist.repository_custody import (
    RepositoryCustodyError,
    bind_repository,
)
from machinist.risk import detect_starter_risk_policy
from machinist.runtime_paths import RuntimePathError
from machinist.service import (
    LaunchdService,
    ServiceError,
    read_log_tail,
    read_watcher_heartbeat,
    write_watcher_heartbeat,
)
from machinist.task_drafts import save_task_draft
from machinist.task_intake import (
    TASK_TEMPLATE_PATH,
    TaskLintReport,
    TaskTemplateDriftError,
    lint_task_body,
    preflight_task_template,
    render_task_body,
    sync_task_template,
)
from machinist.telemetry import build_otlp_payload, export_otlp, validate_otlp_endpoint
from machinist.transitions import classify_local_task
from machinist.updates import (
    DEFAULT_TIMEOUT_SECONDS,
    UpdateStatus,
    check_for_update,
)
from machinist.workflows import (
    WorkflowDriftError,
    expected_workflows,
    managed_workflow_paths,
    preflight_workflow_paths,
    preflight_workflow_projection,
)
from machinist.workflows import sync_workflows as project_workflows
from machinist.workspace import Workspace, WorkspaceError

_RUNTIME_IGNORE = "/.machinist/runs/"
_SUBPROCESS_TIMEOUT_SECONDS = 30
_MAX_GITIGNORE_BYTES = 1024 * 1024


def _make_harness(config, phase: Phase):
    harness = get_harness(config.harness_for(phase.value))
    harness.on_progress = lambda message: click.echo(f"  … {message}")
    return harness


def _task_dispatcher(
    config: MachinistConfig,
    *,
    repo_root: Path,
    lifecycle: TaskLifecycle | None = None,
    cancellation: CancellationStore | None = None,
    github: object | None = None,
) -> TaskDispatcher:
    """Construct Phase dispatch with CLI presentation adapters."""
    return TaskDispatcher(
        config,
        repo_root=repo_root,
        lifecycle=lifecycle,
        cancellation=cancellation,
        github=github,
        github_factory=lambda: _bound_github_client(config, repo_root=repo_root),
        progress=lambda message: click.echo(f"  … {message}"),
        spec_runner=run_spec_phase,
        preview_runner=preview_spec_phase,
        execute_runner=run_execute_phase,
        review_runner=run_review_phase,
        test_runner=run_supervised,
    )


def _installed_version() -> str:
    try:
        return version("agentmachinist")
    except PackageNotFoundError:
        return "0.0.0+local"


def _stdin_is_interactive() -> bool:
    """init prompts only when a human is attached; CI and pipes stay silent."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _detect_test_command(root: Path) -> str | None:
    return detect_test_command(root)


def _print_init_receipt(
    config: MachinistConfig,
    *,
    labels_ready: bool,
    suggested_test_command: str | None,
    workflow_paths: tuple[str, ...],
) -> None:
    gates = config.resolved_verification_gates()
    trigger = config.github.labels.trigger
    source = config.github.spec_source.value
    click.echo("\nSetup receipt:")
    click.echo(f"  Spec dispatch: {source}")
    click.echo("  Execute dispatch: local watcher")
    if gates:
        click.echo(
            "  Verification: "
            + ", ".join(
                f"{gate.name} ({'required' if gate.required else 'advisory'})"
                for gate in gates
            )
        )
    else:
        suggestion = (
            f" Suggested command: {suggested_test_command!r}."
            if suggested_test_command
            else ""
        )
        click.echo(
            "  Verification: NOT CONFIGURED — a PR can be marked ready without tests."
            + suggestion
        )
    click.echo(f"  Labels: {'ready' if labels_ready else 'setup incomplete'}")
    click.echo(
        "  Approval workflow: "
        + ("managed" if config.github.manage_workflows else "external setup required")
    )

    click.echo("\nNext steps:")
    step = 1
    if not gates:
        command = suggested_test_command or "<your test command>"
        click.echo(
            f"  {step}. Configure a required gate: machinist config set tests.command {json.dumps(command)}"
        )
        click.echo(
            f"     (or: machinist init --force --test-cmd {json.dumps(command)})"
        )
        step += 1
    if not labels_ready:
        click.echo(f"  {step}. Create/update labels: machinist sync-labels --apply")
        step += 1
    if source == "github-actions" and config.github.manage_workflows:
        descriptor = get_harness_descriptor(config.harness_for("spec").name)
        secret_name = config.github.spec_secret_env or (
            descriptor.ci_spec.secret_env if descriptor.ci_spec is not None else None
        )
        if secret_name is None:
            raise click.ClickException(
                "selected Harness has no hosted Spec CI credential metadata"
            )
        click.echo(
            f"  {step}. Configure CI authentication: gh secret set {secret_name}"
        )
        step += 1
    click.echo(f"  {step}. Commit the generated files (copy-paste):")
    click.echo("       git status --short")
    click.echo("       git add machinist.yaml .machinist/specs/.gitkeep .gitignore")
    click.echo("       git add .github/ISSUE_TEMPLATE/agentmachinist-task.yml")
    for path in workflow_paths:
        click.echo(f"       git add -- {shlex.quote(path)}")
    click.echo("       git diff --cached              # verify what will be committed")
    click.echo('       git commit -m "chore: configure AgentMachinist"')
    click.echo("       git push")
    step += 1
    click.echo(
        f"  {step}. After these files reach the default branch (merge any setup PR), "
        "verify deployment and gates: machinist doctor --run-gates"
    )
    step += 1
    click.echo(
        f"  {step}. Start dispatch: machinist watch  (or, on macOS, machinist service install)"
    )
    step += 1
    click.echo(
        f"  {step}. Create a ready Task: machinist task new --title <title> --dispatch"
    )
    click.echo(
        f"     Or lint an existing issue before applying {trigger!r}: "
        "machinist task lint <issue>"
    )
    click.echo("")
    click.echo(
        "  Visual walkthrough: https://agentmachinist.com/docs/first-run-guide.html"
    )


def _setup_receipt_workflow_paths(
    repo_root: Path, config: MachinistConfig
) -> tuple[str, ...]:
    """Name projected files and tracked removals without staging unrelated work."""
    paths = {
        f".github/workflows/{name}"
        for name in expected_workflows(config, installed_version=_installed_version())
    }
    removed_paths = {str(path) for path in managed_workflow_paths()} - paths
    if removed_paths:
        try:
            result = subprocess.run(
                ["git", "ls-files", "-z", "--", *sorted(removed_paths)],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=True,
                timeout=_SUBPROCESS_TIMEOUT_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise click.ClickException(
                "cannot inspect removed workflows in the Git index"
            ) from exc
        paths.update(removed_paths.intersection(result.stdout.split("\0")))
    return tuple(sorted(paths))


def _root_config_present() -> bool:
    """True when this checkout carries the GitHub-oriented root configuration."""
    return Path("machinist.yaml").is_file()


def _default_config_path() -> Path:
    """Root machinist.yaml when present, otherwise the saved local settings."""
    root = Path("machinist.yaml")
    if root.is_file():
        return root
    try:
        local = find_repository_root(Path.cwd()) / ".machinist/runs/local/config.yaml"
    except ConfigError:
        return root
    return local if local.is_file() else root


_NO_CONFIGURATION = (
    "no machinist.yaml or saved local configuration here; run 'machinist start' "
    "for a local Task or 'machinist onboard' for GitHub automation"
)


def _existing_config_path(path: Path | None) -> Path:
    """Return an explicit path, or the default only when that file exists."""
    resolved = path or _default_config_path()
    if path is None and not resolved.is_file():
        raise ConfigError(_NO_CONFIGURATION)
    return resolved


def _saved_local_config_root(path: Path) -> Path | None:
    """Recognize saved settings selected by default or an explicit path."""
    try:
        root = find_repository_root(Path.cwd())
    except ConfigError:
        return None
    return (
        root if path.absolute() == root / ".machinist/runs/local/config.yaml" else None
    )


def _display_path(path: Path) -> Path:
    try:
        return path.relative_to(Path.cwd())
    except ValueError:
        return path


def _repository_root(cwd: Path) -> Path:
    """Resolve and require the actual Git repository root before init writes."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=_SUBPROCESS_TIMEOUT_SECONDS,
        )
    except (FileNotFoundError, subprocess.SubprocessError) as exc:
        raise click.ClickException(f"cannot inspect Git repository: {exc}") from exc
    if result.returncode != 0:
        raise click.ClickException(
            "current directory is not a Git repository; run 'git init' or change to a repository root"
        )
    root = Path(result.stdout.strip()).resolve()
    if cwd.resolve() != root:
        raise click.ClickException(
            f"run 'machinist init' from the Git repository root: {root}"
        )
    return root


def _bound_github_client(
    config: MachinistConfig, *, repo_root: Path | None = None
) -> GitHubClient:
    """Bind every gh operation to the controller origin's exact authority."""
    root = (repo_root or Path.cwd()).resolve()
    workspace = Workspace(repo_root=root, config=config.workspace)
    github = GitHubClient()
    try:
        bind_repository(config, github, workspace)
    except RepositoryCustodyError as exc:
        raise WorkspaceError(str(exc)) from exc
    return github


def _workflow_drift_notice() -> str | None:
    """Return an upgrade advisory when managed workflows are out of date.

    A managed-workflow change ships in a projected file rather than in library
    code, so upgrading the package alone leaves the old workflow in place. That
    is how a security fix can be installed but not in effect. This runs on the
    paths an operator already walks so the gap is not silent.

    Advisory only: any failure returns None rather than blocking the caller.
    """
    try:
        config = load_config()
        if not getattr(config.github, "manage_workflows", True):
            return None
        project_workflows(
            Path.cwd(), config, installed_version=_installed_version(), check=True
        )
    except WorkflowDriftError:
        return (
            "Managed GitHub workflows do not match this installation. "
            "Run 'machinist sync-workflows' to apply them; until then this "
            "repository keeps the workflows projected by an earlier version."
        )
    except Exception:  # noqa: BLE001 - an advisory must never break a command
        return None
    return None


def _render_init_config(
    *,
    harness_name: str | None,
    test_command: str | None,
    manage_workflows: bool,
    spec_source: str | None = None,
    notification_backend: str | None = None,
    notification_events: list[str] | None = None,
    risk_policy: dict[str, Any] | None = None,
) -> str:
    """Render the model-owned sparse starter config for Click callers."""
    try:
        return render_starter_config(
            harness_name=harness_name,
            test_command=test_command,
            manage_workflows=manage_workflows,
            spec_source=spec_source,
            notification_backend=notification_backend,
            notification_events=notification_events,
            risk_policy=risk_policy,
        )
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc


def _ensure_runtime_ignore(root: Path) -> None:
    relative = Path(".gitignore")
    original = read_managed_text(root, relative, max_bytes=_MAX_GITIGNORE_BYTES) or ""
    if _RUNTIME_IGNORE in original.splitlines():
        return
    separator = "" if not original or original.endswith("\n") else "\n"
    write_managed_text(root, relative, f"{original}{separator}{_RUNTIME_IGNORE}\n")


def _load_setup_config(root: Path) -> MachinistConfig:
    """Load setup config through the no-follow managed-path reader."""
    relative = Path("machinist.yaml")
    text = read_managed_text(root, relative, max_bytes=MAX_CONFIG_BYTES)
    if text is None:
        raise ConfigError(
            "machinist.yaml not found. This repo is not configured yet. "
            "Run 'machinist onboard' (recommended) or 'machinist onboard --setup-pr' on GitHub "
            "— fallback: 'machinist init'. "
            "After setup, verify with 'machinist doctor --run-gates'. "
            "Guide: https://agentmachinist.com/docs/first-run-guide.html"
        )
    try:
        data = strict_yaml_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"machinist.yaml is not valid YAML: {exc}") from exc
    try:
        return MachinistConfig.model_validate(data or {})
    except ValidationError as exc:
        raise ConfigError(f"machinist.yaml is invalid:\n{exc}") from exc


_MACHINIST_ERRORS = (
    ConfigError,
    GitHubError,
    HarnessError,
    SpecPhaseError,
    ExecutePhaseError,
    ReviewPhaseError,
    WorkspaceError,
    LifecycleError,
    WorkflowDriftError,
    CancellationError,
    QueueControlError,
    PortfolioError,
    ServiceError,
    ManagedPathError,
    OnboardingError,
    RehearsalError,
    RepositoryCustodyError,
    TaskTemplateDriftError,
    ReportingError,
)


_COMMAND_GROUPS: list[tuple[str, list[str]]] = [
    (
        "Local Tasks — plan, check, and accept",
        [
            "start",
            "status",
            "revise",
            "approve",
            "continue",
            "inspect",
            "integrate",
            "publish",
            "amend",
            "retry",
            "cancel",
            "abandon",
        ],
    ),
    (
        "Readiness and settings",
        ["setup", "rehearse", "doctor", "harnesses", "config", "update-check"],
    ),
    (
        "GitHub automation — optional",
        [
            "task",
            "onboard",
            "init",
            "spec",
            "run",
            "review",
            "watch",
            "sync-labels",
            "sync-workflows",
            "queue",
            "service",
            "explain",
        ],
    ),
    (
        "History and maintenance",
        [
            "report",
            "stats",
            "kaizen",
            "runs",
            "clean",
            "repo",
        ],
    ),
]


class MachinistGroup(click.Group):
    """Render top-level help in workflow order instead of alphabetically."""

    def format_commands(
        self, ctx: click.Context, formatter: click.HelpFormatter
    ) -> None:
        # Show commands grouped by workflow phase so the onboarding path is obvious.
        # Hidden commands are filtered exactly as click.Group.format_commands does.
        visible = {
            name: command
            for name in self.list_commands(ctx)
            if (command := self.get_command(ctx, name)) is not None
            and not command.hidden
        }
        if not visible:
            return
        # Match Click's spacing: short help is truncated to the remaining width.
        limit = formatter.width - 6 - max(len(name) for name in visible)

        def section(label: str, names: list[str]) -> None:
            rows = [
                (name, visible[name].get_short_help_str(limit))
                for name in names
                if name in visible
            ]
            if rows:
                with formatter.section(label):
                    formatter.write_dl(rows)

        # Declaration order inside each group is the workflow order, not alphabetical.
        for label, members in _COMMAND_GROUPS:
            section(label, members)
        grouped = {name for _, members in _COMMAND_GROUPS for name in members}
        section("Other", sorted(set(visible) - grouped))


@click.group(cls=MachinistGroup)
@click.version_option(package_name="agentmachinist")
def main() -> None:
    """AgentMachinist: plan, approve, verify, and integrate local coding Tasks.

    Try 'machinist rehearse --guided' free: read a sample plan and inspect the
    checked result before accepting it.

    In your project, use 'machinist start OBJECTIVE'. Read the generated Spec,
    approve its exact SHA, then inspect and integrate the reviewed result.

    Use 'machinist onboard' for the optional GitHub issue and watcher integration.
    """


@main.command()
@click.option("--force", is_flag=True, help="Overwrite an existing machinist.yaml.")
@click.option(
    "--workflows/--no-workflows",
    "install_workflows",
    default=None,
    help="Install managed GitHub workflows (approval + optional CI dispatch).",
)
@click.option(
    "--harness",
    "harness_name",
    type=HarnessChoice(),
    help="Built-in or installed plugin Harness. The wizard prefers an executable on PATH.",
)
@click.option(
    "--test-cmd",
    help="Test command that must pass before a PR is marked ready (e.g. 'uv run pytest').",
)
@click.option(
    "--spec-source",
    type=click.Choice(["local", "github-actions"]),
    help="Who generates specs: 'local' via machinist watch, or 'github-actions' via CI.",
)
@click.option(
    "--notifications",
    type=click.Choice(["desktop", "disabled"]),
    help="Desktop notification backend.",
)
@click.option(
    "--yes",
    is_flag=True,
    help="Skip prompts and use safe defaults plus auto-detected test command (hands-free quickstart). Implies --no-input.",
)
@click.option(
    "--no-input",
    is_flag=True,
    help="Skip prompts; use flags and safe defaults (for CI or scripts). Use --yes to also auto-enable the detected test command.",
)
def init(
    force: bool,
    install_workflows: bool | None,
    harness_name: str | None = None,
    test_cmd: str | None = None,
    spec_source: str | None = None,
    notifications: str | None = None,
    no_input: bool = False,
    yes: bool = False,
    show_receipt: bool = True,
    include_risk_policy: bool = False,
) -> None:
    """Set up machinist.yaml, .machinist/, and GitHub workflows in this repository.

    Prefer 'machinist onboard' for new repositories — it wraps this command
    with a guided receipt and an optional reviewable draft PR.
    """
    repo_root = _repository_root(Path.cwd())
    config_relative = Path("machinist.yaml")
    try:
        config_exists = managed_file_exists(repo_root, config_relative)
        # Inspect every setup-managed target before the first mutation.  This
        # makes --force safe in repositories containing symlink traps and
        # avoids a partially initialized repository when a later target is
        # unsafe.
        read_managed_text(
            repo_root,
            Path(".gitignore"),
            max_bytes=_MAX_GITIGNORE_BYTES,
        )
        managed_file_exists(repo_root, Path(".machinist/specs/.gitkeep"))
        # Both modes own these two managed paths. `--no-workflows` means
        # remove prior projections, not merely stop writing new ones.
        preflight_workflow_paths(repo_root)
        preflight_task_template(repo_root)
    except (ManagedPathError, TaskTemplateDriftError) as exc:
        raise click.ClickException(str(exc)) from exc
    if config_exists and not force:
        raise click.ClickException(
            "machinist.yaml already exists (use --force to overwrite)"
        )

    detected_test_cmd = _detect_test_command(repo_root)
    interactive = not no_input and not yes and _stdin_is_interactive()
    if interactive:
        answers = run_init_wizard(
            detected_test_command=detected_test_cmd,
            spec_source=spec_source,
            harness_name=harness_name,
            test_command=test_cmd,
            install_workflows=install_workflows,
            notifications=notifications,
        )
    else:
        # --no-input skips prompts but intentionally does NOT enable auto-detected
        # test command. --yes implies --no-input plus auto-enable detected command.
        effective_test_cmd = test_cmd
        if yes and effective_test_cmd is None:
            effective_test_cmd = detected_test_cmd
        answers = InitAnswers(
            spec_source=spec_source,
            harness_name=harness_name,
            test_command=effective_test_cmd,
            install_workflows=True if install_workflows is None else install_workflows,
            notification_backend=notifications,
            notification_events=None,
        )
    starter_risk = (
        detect_starter_risk_policy(repo_root) if include_risk_policy else None
    )
    template_text = _render_init_config(
        harness_name=answers.harness_name,
        test_command=answers.test_command,
        manage_workflows=answers.install_workflows,
        spec_source=answers.spec_source,
        notification_backend=answers.notification_backend,
        notification_events=answers.notification_events,
        risk_policy=starter_risk,
    )
    planned_config = MachinistConfig.model_validate(
        strict_yaml_load(template_text) or {}
    )
    validate_setup_harness(
        planned_config.harness.name,
        spec_source=planned_config.github.spec_source.value,
        manage_workflows=planned_config.github.manage_workflows,
    )
    try:
        preflight_workflow_projection(
            repo_root,
            planned_config,
            installed_version=_installed_version(),
        )
        write_managed_text(repo_root, config_relative, template_text)
    except (ManagedPathError, WorkflowDriftError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("wrote machinist.yaml")
    if not interactive and detected_test_cmd and not test_cmd and not yes:
        click.echo(
            f"suggested test runner (not enabled): '{detected_test_cmd}'; "
            "confirm it with --test-cmd"
        )

    _complete_onboarding_files(
        repo_root, planned_config, detected_test_cmd, show_receipt=show_receipt
    )


def _complete_onboarding_files(
    repo_root: Path,
    config: MachinistConfig,
    suggested_test_command: str | None,
    *,
    show_receipt: bool = True,
) -> None:
    """Complete managed setup projections without rewriting configuration."""
    labels_ready = False
    try:
        gitkeep = Path(".machinist/specs/.gitkeep")
        if not managed_file_exists(repo_root, gitkeep):
            write_managed_text(repo_root, gitkeep, "")
        _ensure_runtime_ignore(repo_root)
    except ManagedPathError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("created .machinist/specs/")
    click.echo(f"ensured {_RUNTIME_IGNORE} is ignored by Git")

    try:
        report = project_workflows(
            repo_root, config, installed_version=_installed_version(), check=False
        )
        for name in report.written:
            click.echo(f"wrote .github/workflows/{name}")
        for name in report.removed:
            click.echo(f"removed .github/workflows/{name}")
        task_template = sync_task_template(repo_root, check=False)
        if task_template.written:
            click.echo(f"wrote {TASK_TEMPLATE_PATH}")
    except (
        ConfigError,
        WorkflowDriftError,
        TaskTemplateDriftError,
        ManagedPathError,
    ) as exc:
        raise click.ClickException(str(exc)) from exc

    try:
        github = _bound_github_client(config, repo_root=repo_root)
        github.ensure_label(
            config.github.labels.trigger,
            color=TRIGGER_LABEL_COLOR,
            description="Machinist: run the pipeline on this issue",
        )
        github.ensure_label(
            config.github.labels.approved,
            color=APPROVED_LABEL_COLOR,
            description=APPROVED_LABEL_DESCRIPTION,
        )
        click.echo(
            f"ensured GitHub labels '{config.github.labels.trigger}' "
            f"and '{config.github.labels.approved}'"
        )
        labels_ready = True
    except (GitHubError, WorkspaceError) as exc:
        click.echo(f"note: could not create GitHub labels yet ({exc})")

    if show_receipt:
        _print_init_receipt(
            config,
            labels_ready=labels_ready,
            suggested_test_command=suggested_test_command,
            workflow_paths=_setup_receipt_workflow_paths(repo_root, config),
        )


def _resume_onboarding(
    repo_root: Path,
    *,
    harness_name: str | None,
    test_cmd: str | None,
    spec_source: str | None,
    install_workflows: bool | None,
    notifications: str | None,
    show_receipt: bool,
) -> None:
    """Preserve recognized config and user files while completing managed setup."""
    try:
        config = _load_setup_config(repo_root)
        overrides = (
            ("harness.name", harness_name, config.harness.name),
            ("tests.command", test_cmd, config.tests.command),
            ("github.spec_source", spec_source, config.github.spec_source.value),
            (
                "github.manage_workflows",
                install_workflows,
                config.github.manage_workflows,
            ),
            (
                "notifications.backend",
                notifications,
                config.notifications.backend.value,
            ),
        )
        for key, requested, existing in overrides:
            if requested is not None and requested != existing:
                raise click.ClickException(
                    f"Existing machinist.yaml is preserved. To change {key}, run "
                    f"'machinist config set {key} <value>', then rerun 'machinist onboard'."
                )
        read_managed_text(repo_root, Path(".gitignore"), max_bytes=_MAX_GITIGNORE_BYTES)
        managed_file_exists(repo_root, Path(".machinist/specs/.gitkeep"))
        preflight_workflow_paths(repo_root)
        preflight_task_template(repo_root)
        preflight_workflow_projection(
            repo_root, config, installed_version=_installed_version()
        )
    except (
        ConfigError,
        ManagedPathError,
        TaskTemplateDriftError,
        WorkflowDriftError,
    ) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("preserved existing machinist.yaml")
    _complete_onboarding_files(
        repo_root, config, _detect_test_command(repo_root), show_receipt=show_receipt
    )


@main.command()
@click.argument("issue_number", type=click.IntRange(min=1))
@click.option("--json", "as_json", is_flag=True, help="Emit machine-readable policy.")
def explain(issue_number: int, as_json: bool) -> None:
    """Explain one Task's effective policy, state, and exact next action."""
    repo_root = Path.cwd()
    runs_dir = repo_root / ".machinist/runs"
    try:
        config = load_config()
        lifecycle = TaskLifecycle(runs_dir, repo_root=repo_root)
        result = explain_task(
            issue_number,
            config,
            _bound_github_client(config, repo_root=repo_root),
            lifecycle=lifecycle,
            cancellation=CancellationStore(runs_dir, repo_root=repo_root),
            workspace=Workspace(repo_root=repo_root, config=config.workspace),
        )
    except (ValueError, *_MACHINIST_ERRORS) as exc:
        raise click.ClickException(str(exc)) from exc
    payload = result.to_dict()
    if as_json:
        click.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    _print_task_explanation(result)


def _print_task_explanation(result: TaskExplanation) -> None:
    click.echo(f"Issue #{result.issue}: {result.state}")
    click.echo(f"  {result.url}")
    click.echo(f"  Next: {result.next_action or 'Human review or no action required'}")
    if result.state == "awaiting approval":
        click.echo(
            "  If you already requested Approval, wait for the workflow "
            "instead of submitting it again. Check progress:\n"
            f"    machinist explain {result.issue}"
        )
    dispatch = result.dispatch
    managed = "managed" if dispatch["managed_workflows"] else "external"
    click.echo(
        f"Dispatch: Spec via {dispatch['spec_source']} ({dispatch['spec_install']}, "
        f"{managed} workflows); ready transition: {dispatch['ready_transition_owner']}"
    )
    click.echo("Effective Harness profiles:")
    for phase, profile in result.profiles.items():
        enabled = "enabled" if profile["enabled"] else "disabled"
        model = profile["model"] or "provider default"
        click.echo(
            f"  {phase}: {profile['harness']} · {model} · "
            f"{profile['timeout_minutes']}m · {enabled}"
        )
    gates = result.verification
    click.echo("Verification:")
    if gates:
        for gate in gates:
            click.echo(f"  {gate['name']}: {gate['command']}")
    else:
        click.echo("  No gates configured.")
    click.echo("Instruction overlays:")
    for phase, policy in result.instructions.items():
        paths = ", ".join(policy["paths"]) or "none"
        append = " + inline append" if policy["inline_append"] else ""
        click.echo(f"  {phase}: {paths}{append}")
    click.echo(
        f"Workspace: {result.workspace['strategy']} · {result.workspace['branch']} · "
        f"cleanup {result.workspace['cleanup']} · retained "
        f"{len(result.workspace['retained'])}"
    )
    click.echo("Limits: " + json.dumps(result.limits, sort_keys=True))
    click.echo("Queue: " + json.dumps(result.queue, sort_keys=True))
    click.echo("Attempts:")
    for phase, attempt in result.attempts.items():
        summary = (
            "none"
            if attempt is None
            else (f"#{attempt['attempt']} {attempt['status']}")
        )
        click.echo(f"  {phase}: {summary}")
    if result.cancellation is not None:
        click.echo(f"Cancellation: requested ({result.cancellation['reason']})")
    click.echo(
        "Credentials: values hidden; allowed Harness names: "
        + ", ".join(result.credentials["allowed_names"])
    )


@main.command()
@click.option(
    "--setup-pr",
    is_flag=True,
    help="Create a draft PR with setup files for team review (recommended on GitHub).",
)
@click.option(
    "--workflows/--no-workflows",
    "install_workflows",
    default=None,
    help="Install managed GitHub workflows (approval + optional CI dispatch).",
)
@click.option(
    "--harness",
    "harness_name",
    type=HarnessChoice(),
    help="Built-in or installed plugin Harness. The wizard prefers an executable on PATH.",
)
@click.option(
    "--test-cmd",
    help="Test command that must pass before a PR is marked ready (e.g. 'uv run pytest').",
)
@click.option(
    "--spec-source",
    type=click.Choice(["local", "github-actions"]),
    help="Who generates specs: 'local' via machinist watch, or 'github-actions' via CI.",
)
@click.option(
    "--notifications",
    type=click.Choice(["desktop", "disabled"]),
    help="Desktop notification backend.",
)
@click.option(
    "--yes",
    is_flag=True,
    help="Skip prompts and use safe defaults plus auto-detected test command (hands-free quickstart). Implies --no-input.",
)
@click.option(
    "--no-input",
    is_flag=True,
    help="Skip prompts; use flags and safe defaults (for CI or scripts). Use --yes to also auto-enable the detected test command.",
)
@click.pass_context
def onboard(
    ctx: click.Context,
    setup_pr: bool,
    install_workflows: bool | None,
    harness_name: str | None,
    test_cmd: str | None,
    spec_source: str | None,
    notifications: str | None,
    no_input: bool,
    yes: bool = False,
) -> None:
    """Set up optional GitHub automation for this repository.

    Creates or resumes machinist.yaml, .machinist/specs/, the sealed task issue form,
    and managed GitHub workflows/labels. In a terminal it asks a few
    questions (dispatch mode, harness, test gate) with safe defaults — use
    flags or --no-input to pre-answer. Existing settings are preserved; use
    'machinist config set' to change them before resuming.

    Prefer 'machinist onboard --setup-pr' when setup should be reviewed
    as a draft PR rather than committed directly.

    Visual walkthrough: https://agentmachinist.com/docs/first-run-guide.html
    """
    arguments = {
        "force": False,
        "install_workflows": install_workflows,
        "harness_name": harness_name,
        "test_cmd": test_cmd,
        "spec_source": spec_source,
        "notifications": notifications,
        "no_input": no_input,
        "yes": yes,
        "show_receipt": not setup_pr,
        "include_risk_policy": True,
    }
    repo_root = _repository_root(Path.cwd())

    def initialize() -> None:
        try:
            exists = managed_file_exists(repo_root, Path("machinist.yaml"))
        except ManagedPathError as exc:
            raise click.ClickException(str(exc)) from exc
        if exists:
            _resume_onboarding(
                repo_root,
                harness_name=harness_name,
                test_cmd=test_cmd,
                spec_source=spec_source,
                install_workflows=install_workflows,
                notifications=notifications,
                show_receipt=not setup_pr,
            )
        else:
            ctx.invoke(init, **arguments)

    if not setup_pr:
        initialize()
        return

    def validate() -> None:
        config = _load_setup_config(repo_root)
        project_workflows(
            repo_root,
            config,
            installed_version=_installed_version(),
            check=True,
        )
        sync_task_template(repo_root, check=True)
        readiness = run_doctor(
            repo_root,
            config,
            installed_version=_installed_version(),
            run_gates=True,
            check_deployment=False,
        )
        failures = [
            f"{check.name}: {check.detail}"
            for check in readiness.checks
            if check.level.value == "FAIL"
        ]
        if failures:
            raise OnboardingError("setup preflight failed: " + "; ".join(failures))

    try:
        setup_config = (
            _load_setup_config(repo_root)
            if managed_file_exists(repo_root, Path("machinist.yaml"))
            else MachinistConfig()
        )
        result = deliver_setup_pr(
            repo_root,
            github=_bound_github_client(setup_config, repo_root=repo_root),
            initialize=initialize,
            validate=validate,
        )
    except (OnboardingError, *_MACHINIST_ERRORS) as exc:
        raise click.ClickException(
            f"{exc}. After resolving the cause, rerun 'machinist onboard --setup-pr' "
            "to resume; existing settings and setup work are preserved."
        ) from exc
    if result.pr is None:
        click.echo(
            "Setup files already match the default branch; no setup PR is needed."
        )
        click.echo("Next: verify deployment with machinist doctor --run-gates.")
    else:
        click.echo(f"Draft setup PR #{result.pr.number}: {result.pr.url}")
        click.echo(
            "Next: review and merge the setup PR, then run machinist doctor --run-gates."
        )


@main.command()
@click.option(
    "--guided",
    is_flag=True,
    help="Pause to read the plan, inspect the result, and accept the disposable change.",
)
@click.option(
    "--harness",
    "use_harness",
    is_flag=True,
    help="Use configured Spec, Execute, and Review Harnesses; provider usage may occur.",
)
def rehearse(use_harness: bool, guided: bool = False) -> None:
    """Exercise the production local workflow with a fake Harness by default."""
    click.echo(
        "Uses your coding assistant's model quota."
        if use_harness
        else "Free controller rehearsal. No model calls or API usage."
    )
    click.echo(
        "Rehearsing a disposable Task with real Git and verification; "
        "this can take a minute."
    )

    def reached(transition: str) -> None:
        click.echo(f"  ✓ {transition}")

    def decide(checkpoint: RehearsalCheckpoint) -> bool:
        click.echo(f"\nDisposable repository: {checkpoint.repository}")
        click.echo(f"Task: {checkpoint.task_id}; plan commit: {checkpoint.spec_sha}")
        if checkpoint.stage == "spec":
            click.echo("Read the written plan before approving its exact version:")
            click.echo(sanitize_diagnostic(checkpoint.spec, limit=20_000).rstrip())
            click.echo(f"Saved plan: {checkpoint.spec_path}")
        else:
            click.echo(f"Change ready for your review: {checkpoint.candidate_sha}")
            click.echo(
                sanitize_diagnostic(checkpoint.diff, limit=30_000).rstrip()
                or "No implementation diff."
            )
            report = checkpoint.verification_report or {}
            click.echo(
                "Checks passed."
                if report.get("success") is True
                else "Checks did not pass."
            )
            review = checkpoint.review_report or {}
            click.echo(
                f"Review: {sanitize_diagnostic(str(review.get('summary', 'No summary')), limit=4_000)}"
            )
            for finding in review.get("findings", []):
                click.echo(
                    sanitize_diagnostic(
                        f"  {finding.get('severity', 'unknown')} "
                        f"({finding.get('confidence', 'unknown')} confidence) "
                        f"{finding.get('file', 'unknown')}:{finding.get('line', '?')}: "
                        f"{finding.get('message', 'No finding message')}",
                        limit=4_000,
                    )
                )
                if finding.get("remediation"):
                    click.echo(
                        sanitize_diagnostic(
                            f"    Suggested correction: {finding['remediation']}",
                            limit=4_000,
                        )
                    )
            click.echo(f"Saved diff: {checkpoint.diff_path}")
            click.echo(f"Saved review: {checkpoint.report_path}")
            click.echo("Acceptance changes only this disposable repository.")
        click.echo(
            "You can inspect these files before answering. Declining retains the sample."
        )
        return click.confirm(checkpoint.prompt, default=False)

    try:
        if use_harness:
            config = (
                load_local_config(find_repository_root(Path.cwd()))
                if has_local_configuration()
                else load_config()
            )
            result = run_harness_rehearsal(
                config,
                harness_factory=lambda phase: _make_harness(config, Phase(phase)),
                progress=reached,
                **({"guided": True, "confirm": decide} if guided else {}),
            )
            mode = "configured Harnesses; API usage may have occurred"
        else:
            result = (
                run_local_rehearsal(guided=True, confirm=decide, progress=reached)
                if guided
                else simulate_rehearsal(review_enabled=True, progress=reached)
            )
            mode = "production local Phases with a fake Harness; no model or API usage"
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if result is not None and result.stopped_at:
        click.echo(
            f"Rehearsal paused at {result.stopped_at}; sample retained at {result.workspace}."
        )
        sample = shlex.quote(str(result.workspace / "repository"))
        click.echo(
            f"Inspect it with: cd {sample} && machinist inspect {result.task_id}"
        )
        click.echo(
            "Read commands work there. Commands that run Phases would use your "
            "configured Harness and its quota, because the fake Harness exists "
            "only inside the rehearsal."
        )
        click.echo("Rerun machinist rehearse --guided for a new sample.")
        return
    click.echo(f"Rehearsal passed ({mode}).")
    click.echo("Next: in your project, run machinist doctor --local --fresh-workshop.")
    click.echo(
        "Then: machinist start OBJECTIVE (uses your coding assistant's model quota)."
    )


@main.group()
def task() -> None:
    """Create, check, and lint AgentMachinist Tasks."""


@task.command("template")
@click.option("--write", is_flag=True, help="Write the managed issue form.")
@click.option("--check", is_flag=True, help="Check the managed issue form for drift.")
def task_template(write: bool, check: bool) -> None:
    """Project or check the managed GitHub issue form."""
    if write == check:
        raise click.UsageError("choose exactly one of --write or --check")
    try:
        report = sync_task_template(Path.cwd(), check=check)
    except (TaskTemplateDriftError, ManagedPathError) as exc:
        raise click.ClickException(str(exc)) from exc
    if check:
        click.echo("Managed task template matches AgentMachinist.")
    elif report.written:
        click.echo(f"wrote {TASK_TEMPLATE_PATH}")
    else:
        click.echo("Managed task template already matches AgentMachinist.")


@task.command("lint")
@click.argument("issue_number", type=click.IntRange(min=1))
@click.option("--json", "as_json", is_flag=True, help="Emit a machine-readable report.")
def task_lint(issue_number: int, as_json: bool) -> None:
    """Check whether a live GitHub issue is ready for dispatch."""
    try:
        config = load_config()
        issue = _bound_github_client(config).get_issue(issue_number)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    report = lint_task_body(issue.body)
    _print_task_lint(report, as_json=as_json)
    if not report.ready:
        raise click.exceptions.Exit(1)


@task.command("new")
@click.option("--title", required=True, help="GitHub issue title.")
@click.option(
    "--body-file", help="Read a Markdown task body from a UTF-8 file or '-' for stdin."
)
@click.option(
    "--dispatch",
    is_flag=True,
    help="Apply the configured trigger label after readiness lint passes.",
)
def task_new(title: str, dispatch: bool, body_file: str | None = None) -> None:
    """Create a structured GitHub issue; preserve its draft before remote writes."""
    try:
        config = load_config()
        github = _bound_github_client(config)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    body = (
        read_body_file(body_file, max_bytes=config.limits.max_issue_body_chars)
        if body_file is not None
        else _prompt_task_body()
    )
    if len(body.encode("utf-8")) > config.limits.max_issue_body_chars:
        raise click.ClickException("task body exceeds the configured size limit")
    try:
        draft = save_task_draft(Path.cwd(), body)
    except (RuntimePathError, OSError) as exc:
        raise click.ClickException(f"cannot preserve task draft: {exc}") from exc
    recovery = shlex.join(
        ["machinist", "task", "new", "--title", title, "--body-file", str(draft)]
        + (["--dispatch"] if dispatch else [])
    )
    report = lint_task_body(body)
    if not report.ready:
        _print_task_lint(report, as_json=False)
        click.echo(f"Draft saved: {draft}\nEdit the draft, then retry: {recovery}")
        raise click.exceptions.Exit(1)
    try:
        issue = github.create_issue(title=title, body=body)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(
            f"{exc}\nDraft saved: {draft}\nRetry: {recovery}"
        ) from exc
    click.echo(f"Created Task #{issue.number}: {issue.url}")
    if dispatch:
        try:
            github.add_issue_label(issue.number, config.github.labels.trigger)
        except _MACHINIST_ERRORS as exc:
            command = shlex.join(
                [
                    "gh",
                    "issue",
                    "edit",
                    str(issue.number),
                    "--add-label",
                    config.github.labels.trigger,
                ]
            )
            raise click.ClickException(
                f"Task #{issue.number} was created; dispatch failed: {exc}. "
                f"Resume dispatch: {command}\nDraft saved: {draft}"
            ) from exc
        click.echo(f"Dispatched with label {config.github.labels.trigger!r}.")
    if config.github.spec_source is SpecSource.GITHUB_ACTIONS:
        if not dispatch:
            command = shlex.join(
                [
                    "gh",
                    "issue",
                    "edit",
                    issue.url,
                    "--add-label",
                    config.github.labels.trigger,
                ]
            )
            click.echo(f"\nNext: ask GitHub Actions to generate the Spec:\n  {command}")
            click.echo(f"Then check progress:\n  machinist explain {issue.number}")
        else:
            click.echo(
                "\nNext: wait for GitHub Actions to generate the Spec. Check progress:\n"
                f"  machinist explain {issue.number}"
            )
    elif dispatch:
        click.echo(
            "\nNext: let the watcher generate the Spec. To process eligible queued Tasks now:\n"
            "  machinist watch --once -v\n"
            f"If the watcher is already running, check this Task:\n  machinist explain {issue.number}"
        )
    else:
        click.echo(
            f"\nNext: generate the Spec for this Task:\n  machinist spec {issue.number}"
        )


def _prompt_task_body() -> str:
    click.echo("Creating a structured Task — 5 prompts, then local lint before GitHub:")
    click.echo(
        "  Objective: one sentence describing the outcome (e.g. 'Make authentication errors explain the recovery command')."
    )
    click.echo(
        "  Acceptance: checkboxes the reviewer can verify (e.g. '- [ ] Error names the credential')."
    )
    click.echo(
        "  Constraints: what must not change (e.g. 'Preserve the public CLI contract')."
    )
    click.echo(
        "  Verification: how to prove it (e.g. 'Run uv run pytest tests/test_auth.py')."
    )
    click.echo("  Context: background or links (optional, default: Not provided).")
    click.echo("")
    return render_task_body(
        objective=click.prompt("Objective", prompt_suffix=" — one sentence outcome: "),
        acceptance=click.prompt(
            "Acceptance criteria", prompt_suffix=" — checkboxes to verify: "
        ),
        constraints=click.prompt(
            "Constraints", prompt_suffix=" — what must not change: "
        ),
        verification=click.prompt(
            "Verification", prompt_suffix=" — how to prove it (command): "
        ),
        context=click.prompt(
            "Context",
            default="Not provided",
            show_default=False,
            prompt_suffix=" — background/links: ",
        ),
    )


def _print_task_lint(report: TaskLintReport, *, as_json: bool) -> None:
    if as_json:
        click.echo(json.dumps(report.to_dict(), sort_keys=True))
        return
    if report.ready:
        click.echo("Task is ready for dispatch.")
        return
    click.echo("Task is not ready for dispatch:")
    for finding in report.errors:
        click.echo(f"  {finding.field}: {finding.message}")


@main.command()
@click.option(
    "--since",
    "since_text",
    default="30d",
    show_default=True,
    help="Positive integer reporting window with h, d, or w suffix.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit a machine-readable report.")
@click.option(
    "--source",
    type=click.Choice(["all", "legacy", "local"]),
    default="all",
    show_default=True,
    help="Task histories to include. Configured telemetry applies only to legacy.",
)
@click.option(
    "--otlp-endpoint",
    help="Export aggregates to this endpoint; required for local/all export.",
)
def report(
    since_text: str, as_json: bool, source: str, otlp_endpoint: str | None
) -> None:
    """Summarize Task Run reliability without configuring or adopting a repo."""
    try:
        window = parse_since_duration(since_text)
        root = find_repository_root(Path.cwd())
        # A legacy telemetry preference must never silently export local Tasks.
        # Reading reports does not resolve/adopt or create local configuration.
        config = (
            load_config(root / "machinist.yaml")
            if source == "legacy" and managed_file_exists(root, Path("machinist.yaml"))
            else MachinistConfig()
        )
        endpoint = otlp_endpoint or config.telemetry.otlp_endpoint
        if endpoint is not None:
            validate_otlp_endpoint(endpoint)
        history: tuple[RunRecord, ...] = ()
        local_history: tuple[RunRecord, ...] = ()
        local_tasks: tuple[LocalTask, ...] = ()
        if source != "local":
            lifecycle = TaskLifecycle(root / ".machinist/runs", repo_root=root)
            history = build_run_report(lifecycle).history
        if source != "legacy":
            lifecycle = TaskLifecycle(root / ".machinist/runs/local", repo_root=root)
            local_history = build_run_report(lifecycle).history
            local_tasks = LocalTaskStore(root).list()
        generated_at = datetime.now(UTC)
        metrics = build_metrics_report(
            history,
            local_records=local_history,
            local_tasks=local_tasks,
            since=generated_at - window,
            generated_at=generated_at,
        )
    except (*_MACHINIST_ERRORS, LocalTaskError) as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(metrics.to_dict(), indent=2, sort_keys=True))
    else:
        _print_metrics_report(metrics)
    if endpoint is None:
        return
    try:
        repository = (
            Workspace(repo_root=root, config=config.workspace).repository_identity()
            if source == "legacy"
            else None
        )
        export_otlp(
            endpoint,
            build_otlp_payload(metrics, repository=repository),
            timeout_seconds=config.telemetry.timeout_seconds,
        )
    except (ReportingError, WorkspaceError) as exc:
        raise click.ClickException(f"OTLP export failed: {exc}") from exc
    click.echo(f"Exported aggregate metrics to {endpoint}.", err=as_json)


def _print_metrics_report(report: MetricsReport) -> None:
    click.echo(f"Task Run report since {report.since}:")
    if not report.attempts:
        click.echo("  No Task Run attempts in this window.")
        if not report.local_delivery["tasks_updated"]:
            return
    success = "n/a" if report.success_rate is None else f"{report.success_rate:.1%}"
    click.echo(
        f"  Phase attempts: {report.attempts} · terminal Phase success: {success} · "
        f"retries: {report.retry_count} · cancellations: {report.cancellation_count}"
    )
    durations = report.duration_seconds
    if durations["median"] is not None:
        click.echo(
            f"  Duration: median {durations['median']:.1f}s · "
            f"p95 {durations['p95']:.1f}s"
        )
    for phase, statuses in report.by_phase.items():
        summary = ", ".join(f"{status} {count}" for status, count in statuses.items())
        click.echo(f"  {phase}: {summary}")
    click.echo(
        f"  Tasks with attempts: legacy {report.task_counts['legacy']} · "
        f"local {report.task_counts['local']}"
    )
    first = report.first_pass_execute
    click.echo(
        f"  First Execute without repair: {first['succeeded_without_repair']}/"
        f"{first['terminal_attempts']} terminal first attempts"
    )
    repairs = report.repairs
    click.echo(
        f"  Repair rounds: {repairs['attempted_rounds']} · "
        f"verified: {repairs['verified_rounds']}"
    )
    delivery = report.local_delivery
    click.echo(
        "  Local delivery snapshots (Tasks updated in window): "
        f"reviewed {delivery['reviewed_candidates']} · "
        f"integrated {delivery['integrated']} · published {delivery['published']}"
    )
    usage = report.usage_coverage
    click.echo(
        f"  Usage coverage: {usage['attempts_with_usage']}/{report.attempts} "
        "attempts; missing usage is unknown"
    )


@main.command("sync-workflows")
@click.option("--check", is_flag=True, help="Report drift without changing files.")
def sync_workflows_command(check: bool) -> None:
    """Project config into managed GitHub workflow files."""
    try:
        config = _load_setup_config(Path.cwd())
        report = project_workflows(
            Path.cwd(), config, installed_version=_installed_version(), check=check
        )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if check:
        click.echo("Managed workflows match machinist.yaml.")
        return
    for name in report.written:
        click.echo(f"wrote .github/workflows/{name}")
    for name in report.removed:
        click.echo(f"removed .github/workflows/{name}")
    if not report.written and not report.removed:
        click.echo("Managed workflows already match machinist.yaml.")


@main.command("sync-labels")
@click.option("--check", is_flag=True, help="Check label readiness without writing.")
@click.option("--apply", is_flag=True, help="Create or update required labels.")
@click.pass_context
def sync_labels_command(ctx: click.Context, check: bool, apply: bool) -> None:
    """Check or provision the GitHub labels required by the pipeline."""
    if check and apply:
        raise click.UsageError("--check and --apply are mutually exclusive")
    try:
        config = load_config()
        github = _bound_github_client(config)
        required = {
            config.github.labels.trigger: (
                TRIGGER_LABEL_COLOR,
                "Machinist: run the pipeline on this issue",
            ),
            config.github.labels.approved: (
                APPROVED_LABEL_COLOR,
                APPROVED_LABEL_DESCRIPTION,
            ),
        }
        if apply:
            for name, (color, description) in required.items():
                github.ensure_label(name, color=color, description=description)
            click.echo("Required GitHub labels are present and up to date.")
            return
        missing = sorted(set(required) - github.label_names())
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if missing:
        click.echo("Missing required GitHub labels: " + ", ".join(missing))
        click.echo("Run 'machinist sync-labels --apply' to create them.")
        ctx.exit(1)
    click.echo("Required GitHub labels are present.")


def _doctor_fix_hints(
    report: DoctorReport, *, local_only: bool = False, fresh_workshop: bool = False
) -> list[str]:
    """Return one remediation line per failing check, attributed to that check.

    Hints are keyed on the canonical check name rather than matched against
    rendered text, so a new check without a fix fails a test instead of
    silently degrading to generic advice.
    """

    def lookup(name: str) -> str | None:
        return (
            local_fix_hint_for_check_name(name, fresh_workshop=fresh_workshop)
            if local_only
            else fix_hint_for_check_name(name)
        )

    return [
        f"  → fix ({check.name}): {hint}"
        for check in report.checks
        if check.level is CheckLevel.FAIL
        and (hint := check.fix_hint or lookup(check.name))
    ]


@main.command()
@click.option(
    "--local",
    "local_only",
    is_flag=True,
    help="Check local Task readiness without requiring a forge.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit a machine-readable report.")
@click.option(
    "--fresh-workshop",
    is_flag=True,
    help="Run local checks in a disposable checkout of committed HEAD; no model call.",
)
@click.option(
    "--run-gates",
    is_flag=True,
    help="Execute configured verification gates in the controller checkout.",
)
@click.pass_context
def doctor(
    ctx: click.Context,
    as_json: bool,
    run_gates: bool,
    local_only: bool,
    fresh_workshop: bool = False,
) -> None:
    """Diagnose installation readiness; gate execution is opt-in."""
    local_readiness = local_only or fresh_workshop or not _root_config_present()
    try:
        if local_readiness:
            if not local_only and not fresh_workshop and not as_json:
                click.echo(
                    "No machinist.yaml in this checkout; checking local Task "
                    "readiness. Run 'machinist onboard' for GitHub automation.",
                    err=True,
                )
            report = run_local_doctor(
                Path.cwd(),
                run_gates=run_gates or fresh_workshop,
                **({"fresh_workshop": True} if fresh_workshop else {}),
            )
        else:
            config = load_config()
            report = run_doctor(
                Path.cwd(),
                config,
                installed_version=_installed_version(),
                run_gates=run_gates,
            )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report.to_dict(), indent=2, sort_keys=True))
    else:
        for check in report.checks:
            click.echo(f"{check.level.value:<4} {check.name:<28} {check.detail}")
        if not report.ok:
            for hint in _doctor_fix_hints(
                report, local_only=local_readiness, fresh_workshop=fresh_workshop
            ):
                click.echo(hint)
    if not report.ok:
        ctx.exit(1)


@main.command("update-check")
@click.option(
    "--timeout",
    "timeout_seconds",
    type=click.IntRange(1, 60),
    default=DEFAULT_TIMEOUT_SECONDS,
    show_default=True,
    help="Seconds to wait for the package index.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit a machine-readable result.")
def update_check_command(timeout_seconds: int, as_json: bool) -> None:
    """Check PyPI for a newer AgentMachinist release and print how to upgrade."""
    result = check_for_update(_installed_version(), timeout_seconds=timeout_seconds)
    if as_json:
        click.echo(json.dumps(result.as_dict(), sort_keys=True))
    else:
        for line in result.report_lines():
            click.echo(line)
        notice = _workflow_drift_notice()
        if notice is not None:
            click.echo("")
            click.echo(notice)
    if result.status is UpdateStatus.UNKNOWN:
        raise click.exceptions.Exit(1)


@main.command("harnesses")
@click.option("--json", "as_json", is_flag=True, help="Emit a machine-readable result.")
def harnesses_command(as_json: bool) -> None:
    """List built-in and plugin Harnesses without running any binary."""
    payload = list_harness_inventory()
    if as_json:
        click.echo(json.dumps(payload, indent=2, sort_keys=True))
        return
    for item in payload["harnesses"]:
        origin = "built-in" if item["builtin"] else "plugin"
        location = item["executable_path"] or "not on PATH"
        phases = ", ".join(item["phases"])
        details = [origin, phases, f"spec custody: {item['spec_custody']}"]
        if not item["auto_select"]:
            details.append("manual selection")
        if not item["supports_ci_spec"]:
            details.append("no CI spec")
        click.echo(f"{item['name']}: {location} ({'; '.join(details)})")
    if payload["plugin_failures"]:
        click.echo("")
        click.echo("Plugin load failures:")
        for failure in payload["plugin_failures"]:
            click.echo(
                f"  {failure['entry_point']} ({failure['value']}): {failure['message']}"
            )


@main.group("config")
def config_command() -> None:
    """Validate, inspect, and update saved workflow settings."""


_CONFIG_PATH_HELP = (
    "Config file; defaults to machinist.yaml, else the saved local settings."
)


@config_command.command("validate")
@click.option("--path", type=click.Path(path_type=Path), help=_CONFIG_PATH_HELP)
@click.option(
    "--local",
    "local_only",
    is_flag=True,
    help="Validate the saved settings used by local Tasks.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit a machine-readable result.")
def config_validate(path: Path | None, as_json: bool, local_only: bool = False) -> None:
    """Validate a config file without running a pipeline command."""
    if local_only and path is not None:
        raise click.UsageError("choose --local or --path, not both")
    if local_only:
        cwd = Path.cwd()
        try:
            root = find_repository_root(cwd)
        except (ConfigError, OSError, ValueError) as exc:
            result = ConfigValidationResult(
                path=str(cwd),
                error=ConfigValidationError(
                    kind=ConfigValidationErrorKind.IO,
                    path=str(cwd),
                    message=str(exc),
                ),
            )
        else:
            result = validate_local_config(root)
        display_path = _display_path(Path(result.path))
    else:
        path = path or _default_config_path()
        result = validate_config(path)
        display_path = _display_path(path)
    if as_json:
        click.echo(json.dumps(result.as_dict(), sort_keys=True))
    elif result.ok:
        click.echo(f"{display_path} is valid.")
    else:
        assert result.error is not None
        click.echo(result.error.message, err=True)
    if not result.ok:
        raise click.exceptions.Exit(1)


@config_command.command("show")
@click.option("--path", type=click.Path(path_type=Path), help=_CONFIG_PATH_HELP)
@click.option(
    "--local",
    "local_only",
    is_flag=True,
    help="Show the saved settings used by local Tasks.",
)
@click.option("--json", "as_json", is_flag=True, help="Emit JSON instead of YAML.")
def config_show(path: Path | None, as_json: bool, local_only: bool = False) -> None:
    """Show the effective phase-resolved configuration."""
    if local_only and path is not None:
        raise click.UsageError("choose --local or --path, not both")
    try:
        if local_only:
            effective = show_local_effective(find_repository_root(Path.cwd()))
        else:
            selected = _existing_config_path(path)
            local_root = _saved_local_config_root(selected)
            effective = {
                "configuration": {
                    "workflow": "local"
                    if local_root is not None
                    else "root or explicit file",
                    "path": str(selected.absolute()),
                    "changes_apply": LOCAL_CONFIG_CHANGE_NOTICE
                    if local_root is not None
                    else "Saved local Tasks use their own settings. Use machinist config show --local to inspect them.",
                },
                **show_effective(selected),
            }
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        json.dumps(effective, indent=2, sort_keys=True)
        if as_json
        else yaml.safe_dump(effective, sort_keys=False).rstrip()
    )


@config_command.command("schema")
@click.option(
    "--output", type=click.Path(path_type=Path), help="Atomically write JSON Schema."
)
def config_schema_command(output: Path | None) -> None:
    """Print or write the generated config JSON Schema."""
    if output is None:
        click.echo(json.dumps(config_schema(), indent=2, sort_keys=True))
        return
    try:
        written = write_config_schema(output)
    except OSError as exc:
        raise click.ClickException(f"could not write {output}: {exc}") from exc
    click.echo(f"wrote {written}")


@config_command.command("set")
@click.argument("key")
@click.argument("value")
@click.option("--path", type=click.Path(path_type=Path), help=_CONFIG_PATH_HELP)
@click.option(
    "--local",
    "local_only",
    is_flag=True,
    help="Update saved local Task settings after local workflow validation.",
)
def config_set(
    key: str, value: str, path: Path | None, local_only: bool = False
) -> None:
    """Set a dotted value after full validation; rewrites canonical YAML."""
    if local_only and path is not None:
        raise click.UsageError("choose --local or --path, not both")
    try:
        if local_only:
            root = find_repository_root(Path.cwd())
            path = local_config_path(root)
            set_local_value(key, value, root)
            click.echo(
                f"set {key} in local settings: {path} (comments were normalized)"
            )
            click.echo(LOCAL_CONFIG_CHANGE_NOTICE)
            return
        path = _existing_config_path(path)
        local_root = _saved_local_config_root(path)
        # Keep generic/default and explicit-file editing compatible. --local
        # additionally validates foreground workflow invariants under setup's lock.
        set_config_value(key, value, path)
    except (ConfigError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"set {key} in {_display_path(path)} (comments were normalized)")
    click.echo(
        LOCAL_CONFIG_CHANGE_NOTICE
        if local_root is not None
        else "Saved local Tasks use their own settings; use machinist config set --local to change them."
    )


@main.command()
@click.argument("target", required=False)
@click.option(
    "--issue", "issue_target", type=int, help="Approve by source issue number."
)
@click.option("--pr", "pr_target", type=int, help="Approve by pull request number.")
@click.option("--task", "task_target", help="Approve a local Task such as T1.")
@click.option("--spec-sha", help="Exact local Spec SHA displayed by start or status.")
@click.option(
    "--capture-evidence",
    is_flag=True,
    help="Capture before/after visual evidence with evidence.screenshot_cmd before Review.",
)
def approve(
    target: str | None,
    issue_target: int | None,
    pr_target: int | None,
    task_target: str | None = None,
    spec_sha: str | None = None,
    capture_evidence: bool = False,
) -> None:
    """Approve a local Spec with T1/--spec-sha, or a GitHub --issue/--pr."""
    _, resolved_task = resolve_cli_target(target, task_target, allow_issue_number=False)
    if resolved_task is not None:
        if issue_target is not None or pr_target is not None:
            raise click.UsageError("--task cannot be combined with --issue or --pr")
        if spec_sha is None:
            raise click.UsageError(approve_local_missing_sha_hint(resolved_task))
        approve_local(resolved_task, spec_sha, capture_evidence=capture_evidence)
        return
    if capture_evidence:
        raise click.UsageError("--capture-evidence applies only to local Tasks")
    if spec_sha is not None:
        raise click.UsageError("--spec-sha requires --task")
    if (issue_target is None) == (pr_target is None):
        raise click.UsageError("provide exactly one of --issue NUMBER or --pr NUMBER")
    try:
        config = load_config()
        github = _bound_github_client(config)
        open_prs = github.open_machinist_prs(config.workspace.branch_prefix)
        if pr_target is not None:
            requested = pr_target
            pr = next((c for c in open_prs if c.number == pr_target), None)
        else:
            requested = issue_target
            branch = f"{config.workspace.branch_prefix}issue-{issue_target}"
            pr = next((c for c in open_prs if c.branch == branch), None)
        if pr is None:
            raise click.ClickException(
                f"open machinist draft PR for #{requested} was not found"
            )
        github.approve_pr(pr.number, head_sha=pr.head_sha)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        f"Requested approval for PR #{pr.number} at {pr.head_sha[:12]}. "
        "The approval workflow will verify the current head and record Evidence."
    )
    issue = _issue_number_from_branch(pr.branch, config.workspace.branch_prefix)
    command = (
        f"machinist explain {issue}"
        if issue is not None
        else shlex.join(["gh", "pr", "view", pr.url, "--web"])
    )
    click.echo(
        "\nNext: Wait for the approval workflow before Execute. "
        f"Check for the approved state:\n  {command}"
    )


@main.command()
@click.argument("target", required=False)
@click.option(
    "--task", "task_target", help="Retry a local Task such as T1 in the foreground."
)
@click.option(
    "--phase",
    type=click.Choice([phase.value for phase in Phase]),
    help="Failed Phase to retry (inferred automatically for local Tasks).",
)
@click.option(
    "--run",
    "run_now",
    is_flag=True,
    help="Immediately execute the phase after marking retryable.",
)
@click.option(
    "--resume",
    is_flag=True,
    help=(
        "Resume the retained Execute Workshop from its checkpoint: a completed "
        "Harness is skipped and Verification reruns on the same bytes. Refused "
        "if the retained bytes changed; use --fresh then."
    ),
)
@click.option(
    "--fresh",
    is_flag=True,
    help=(
        "Start Execute fresh instead of reusing retained edits. GitHub issues "
        "default to fresh; local Tasks resume unless this is set."
    ),
)
@click.option(
    "--harness",
    "harness_name",
    type=HarnessChoice(),
    help=(
        f"Use this installed Harness for this local retry only; not saved: "
        f"{BUILT_IN_HARNESSES}, or an installed plugin."
    ),
)
@click.option("--model", help="Use this model for this local retry only; not saved.")
@click.option(
    "--onto-head",
    is_flag=True,
    help="Replay the approved local Spec onto current base HEAD and re-run Execute fresh.",
)
def retry(
    target: str | None,
    phase: str | None,
    run_now: bool,
    resume: bool,
    fresh: bool,
    task_target: str | None = None,
    harness_name: str | None = None,
    model: str | None = None,
    onto_head: bool = False,
) -> None:
    """Make a failed Task Run eligible for one explicit retry."""
    if resume and fresh:
        raise click.UsageError("--resume and --fresh are mutually exclusive")
    if resume and onto_head:
        raise click.UsageError("--resume and --onto-head are mutually exclusive")
    issue_number, resolved_task = resolve_cli_target(
        target, task_target, allow_issue_number=True, min_issue_number=1
    )
    if onto_head and resolved_task is None:
        raise click.UsageError("--onto-head applies only to local Tasks")
    choosing_harness = harness_name is not None or model is not None
    if choosing_harness and resolved_task is None:
        raise click.UsageError("--harness and --model apply only to local Tasks")
    # A resumed Execute would mix one Harness's retained edits with another's.
    if (
        choosing_harness
        and phase == Phase.EXECUTE.value
        and not fresh
        and not onto_head
    ):
        raise click.UsageError(
            "--harness and --model with --phase execute require --fresh"
        )
    if resolved_task is not None:
        if issue_number is not None:
            raise click.UsageError("--task cannot be combined with an issue number")
        retry_local(
            resolved_task,
            phase,
            resume=not fresh and not onto_head,
            harness_name=harness_name,
            model=model,
            onto_head=onto_head,
        )
        return
    if issue_number is None:
        raise click.UsageError("provide an issue number or --task T<number>")
    if (resume or fresh) and not run_now:
        raise click.UsageError("--resume/--fresh require --run")
    try:
        repo_root = Path.cwd()
        runs_dir = repo_root / ".machinist/runs"
        lifecycle = TaskLifecycle(runs_dir)
        cancellation = CancellationStore(runs_dir)
        observed_cancellation = cancellation.get(issue_number)
        selected = (
            lifecycle.record(issue_number, Phase(phase))
            if phase is not None
            else lifecycle.latest(issue_number)
        )
        if resume and selected is not None and selected.phase is not Phase.EXECUTE:
            raise LifecycleError("--resume is available only for the Execute phase")
        record = lifecycle.retry(issue_number, Phase(phase) if phase else None)
        cancellation.clear_if_matches(issue_number, observed_cancellation)
        if run_now:
            click.echo(
                f"Retrying issue #{issue_number} {record.phase.value} "
                f"after attempt {record.attempt}."
            )
            config = load_config()
            dispatcher = _task_dispatcher(
                config,
                repo_root=repo_root,
                lifecycle=lifecycle,
                cancellation=cancellation,
            )
            pr = dispatcher.run_phase(
                issue_number,
                record.phase,
                resume=resume,
            )
            _report_phase_outcome(config, record.phase, issue_number, pr)
        else:
            click.echo(
                f"Issue #{issue_number} {record.phase.value} is retryable "
                f"(previous attempt {record.attempt})."
            )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc


@main.command()
@click.argument("issue_number", type=int)
@click.option(
    "--revise",
    is_flag=True,
    help="Regenerate the successful Spec on its existing branch and draft PR.",
)
@click.option(
    "--abandon",
    is_flag=True,
    help="Abandon the Spec Task, remove trigger/approval labels, and close its PR.",
)
@click.option(
    "--reason",
    help="Reason recorded with --abandon.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Print a read-only Spec preview without commits, pushes, or a PR.",
)
def spec(
    issue_number: int,
    revise: bool = False,
    abandon: bool = False,
    reason: str | None = None,
    dry_run: bool = False,
) -> None:
    """Generate, revise, or abandon the Spec for ISSUE_NUMBER (Phase 1)."""
    if sum((revise, abandon, dry_run)) > 1:
        raise click.UsageError(
            "--revise, --abandon, and --dry-run are mutually exclusive"
        )
    if reason is not None and not abandon:
        raise click.UsageError("--reason can only be used with --abandon")
    try:
        config = load_config()
        runs_dir = Path(".machinist/runs")
        lifecycle = TaskLifecycle(runs_dir)
        cancellations = CancellationStore(runs_dir)
        github = _bound_github_client(config)
        branch = f"{config.workspace.branch_prefix}issue-{issue_number}"
        if dry_run:
            preview = _task_dispatcher(
                config,
                repo_root=Path.cwd(),
                lifecycle=lifecycle,
                cancellation=cancellations,
                github=github,
            ).preview_spec(issue_number)
            click.echo(preview)
            return
        if abandon:
            pr = github.pr_for_branch(branch)
            if pr is not None and pr.state == "MERGED":
                raise LifecycleError(
                    f"PR #{pr.number} is merged; issue #{issue_number} cannot be abandoned"
                )
            lifecycle.abandon(
                issue_number,
                Phase.SPEC,
                reason or "Spec rejected by the operator",
            )
            issue = github.get_issue(issue_number)
            if config.github.labels.trigger in issue.labels:
                github.remove_issue_label(issue_number, config.github.labels.trigger)
            if pr is not None:
                if config.github.labels.approved in pr.labels:
                    github.remove_pr_label(pr.number, config.github.labels.approved)
                if pr.state == "OPEN":
                    github.close_pr(pr.number)
            click.echo(f"Abandoned Spec for issue #{issue_number}.")
            return
        action = "Revising" if revise else "Starting"
        click.echo(f"{action} Spec Task Run for issue #{issue_number}...")
        pr = _task_dispatcher(
            config,
            repo_root=Path.cwd(),
            lifecycle=lifecycle,
            cancellation=cancellations,
            github=github,
        ).run_spec(
            issue_number,
            revise=revise,
        )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    _report_phase_outcome(
        config,
        Phase.SPEC,
        issue_number,
        pr,
        verb="Revised draft" if revise else "Draft",
    )


@main.command()
@click.option("--once", is_flag=True, help="Run a single poll pass and exit.")
@click.option(
    "-v", "--verbose", is_flag=True, help="Log polling passes and heartbeats."
)
@click.option(
    "--interval",
    type=click.IntRange(min=10),
    help="Override polling interval in seconds (minimum: 10).",
)
@click.option(
    "--max-tasks",
    type=click.IntRange(min=0),
    help="Maximum Tasks to dispatch in each poll pass.",
)
@click.option(
    "--dry-run", is_flag=True, help="Show eligible work without dispatching it."
)
def watch(
    once: bool,
    verbose: bool = False,
    interval: int | None = None,
    max_tasks: int | None = None,
    dry_run: bool = False,
) -> None:
    """Poll GitHub for labeled issues and approved PRs; dispatch the phases."""
    try:
        config = load_config()
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc

    drift_notice = _workflow_drift_notice()
    if drift_notice is not None:
        click.echo(drift_notice)

    poll_interval = (
        interval if interval is not None else config.github.poll_interval_seconds
    )
    repo_root = Path.cwd()
    try:
        github = _bound_github_client(config, repo_root=repo_root)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    try:
        lifecycle = TaskLifecycle(repo_root / ".machinist/runs", repo_root=repo_root)
        cancellation_store = CancellationStore(
            repo_root / ".machinist/runs", repo_root=repo_root
        )
        queue_control = QueueControl(repo_root / ".machinist/runs", repo_root=repo_root)
        dispatcher = _task_dispatcher(
            config,
            repo_root=repo_root,
            lifecycle=lifecycle,
            cancellation=cancellation_store,
            github=github,
        )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    configured_max = getattr(getattr(config, "queue", None), "max_tasks_per_pass", None)
    admission_limit = max_tasks if max_tasks is not None else configured_max

    if dry_run:
        try:
            tasks = plan_watch_tasks(config, github, lifecycle=lifecycle)
            if not tasks:
                click.echo("Nothing to do.")
                return
            admitted = 0
            for task in tasks:
                reason = None
                cancellation = cancellation_store.get(task.issue_number)
                if cancellation is not None:
                    reason = f"cancelled: {cancellation.reason}"
                queue_decision = queue_control.admission(task)
                if reason is None and not queue_decision:
                    reason = queue_decision.reason
                budget_decision = queue_admission(
                    config,
                    lifecycle,
                    additionally_admitted=admitted,
                )
                if reason is None and not budget_decision.allowed:
                    reason = budget_decision.reason
                if reason is None and admitted >= admission_limit:
                    reason = f"per-pass limit {admission_limit} reached"
                if reason is None:
                    admitted += 1
                    click.echo(
                        f"eligible: {task.phase} issue #{task.issue_number} "
                        f"({task.row.state})"
                    )
                else:
                    click.echo(
                        f"deferred: {task.phase} issue #{task.issue_number}: {reason}"
                    )
        except _MACHINIST_ERRORS as exc:
            raise click.ClickException(str(exc)) from exc
        return

    def dispatch_spec(issue_number: int):
        click.echo(f"Dispatching Spec Task Run for issue #{issue_number}...")
        pr = dispatcher.run_spec(issue_number)
        _report_phase_outcome(
            config, Phase.SPEC, issue_number, pr, notify_only=not once
        )
        return pr

    def dispatch_execute(issue_number: int):
        click.echo(f"Dispatching Execute Task Run for issue #{issue_number}...")
        pr = dispatcher.run_execute(issue_number)
        _report_phase_outcome(
            config, Phase.EXECUTE, issue_number, pr, notify_only=not once
        )
        return pr

    def dispatch_review(issue_number: int):
        click.echo(f"Dispatching Review Task Run for issue #{issue_number}...")
        pr = dispatcher.run_review(issue_number)
        _report_phase_outcome(
            config, Phase.REVIEW, issue_number, pr, notify_only=not once
        )
        return pr

    state = WatchState()
    try:
        while True:
            if verbose:
                click.echo(
                    f"[{time.strftime('%X')}] polling GitHub (interval {poll_interval}s)..."
                )
            poll_failure: str | None = None
            try:
                deferred_reasons: dict[tuple[str, int], str] = {}

                def admit(
                    task,
                    *,
                    deferred_reasons: dict[tuple[str, int], str] = deferred_reasons,
                ) -> bool:
                    cancellation = cancellation_store.get(task.issue_number)
                    if cancellation is not None:
                        deferred_reasons[(task.phase, task.issue_number)] = (
                            f"cancelled: {cancellation.reason}"
                        )
                        return False
                    control_decision = queue_control.admission(task)
                    if not control_decision:
                        deferred_reasons[(task.phase, task.issue_number)] = (
                            control_decision.reason
                            or "queue control deferred this Task"
                        )
                        return False
                    decision = queue_admission(
                        config,
                        lifecycle,
                    )
                    if decision.allowed:
                        return True
                    deferred_reasons[(task.phase, task.issue_number)] = (
                        decision.reason or "queue policy deferred this Task"
                    )
                    return False

                result = watch_once(
                    config,
                    github,
                    run_spec=dispatch_spec,
                    run_execute=dispatch_execute,
                    run_review=dispatch_review,
                    state=state,
                    notify=lambda message: _deliver_notification(
                        config,
                        NotificationEvent.FAILURE,
                        "Machinist task failed",
                        message,
                    ),
                    notify_stale=lambda issue, message: _deliver_notification(
                        config,
                        NotificationEvent.APPROVAL_STALE,
                        "Machinist approval stale",
                        message,
                        issue=issue,
                    ),
                    max_tasks=admission_limit,
                    admit=admit,
                    lifecycle=lifecycle,
                )
            except _MACHINIST_ERRORS as exc:
                if once:
                    raise click.ClickException(str(exc)) from exc
                click.echo(f"poll error: {exc}", err=True)
                poll_failure = str(exc)
                result = WatchResult()
            for event in result.events:
                click.echo(event)
            deferred_tasks = result.deferred
            for task in deferred_tasks:
                reason = deferred_reasons.get(
                    (task.phase, task.issue_number),
                    f"per-pass limit {admission_limit} reached",
                )
                click.echo(
                    f"deferred: {task.phase} for issue #{task.issue_number}: {reason}"
                )
            if deferred_tasks:
                attempted = len(result.attempted)
                click.echo(
                    f"Pass summary: {attempted} dispatched, "
                    f"{len(deferred_tasks)} deferred."
                )
            failures = result.failures
            failure_count = len(failures) + int(poll_failure is not None)
            try:
                write_watcher_heartbeat(
                    repo_root,
                    attempted=len(result.attempted),
                    deferred=len(deferred_tasks),
                    failures=failure_count,
                    interval_seconds=poll_interval,
                )
            except ServiceError as exc:
                if once:
                    raise click.ClickException(str(exc)) from exc
                click.echo(f"watcher health error: {exc}", err=True)
            if once:
                if not result.events and not deferred_tasks:
                    click.echo("Nothing to do.")
                if failures:
                    raise click.ClickException(
                        f"{len(failures)} Task dispatch(es) failed"
                    )
                return
            time.sleep(poll_interval)
    except KeyboardInterrupt:
        click.echo("watch stopped.")


@main.command()
@click.argument("issue_number", type=int)
@click.option(
    "--force",
    is_flag=True,
    help="Re-implement a ready PR; its current head must have fresh approval.",
)
def run(issue_number: int, force: bool) -> None:
    """Implement the approved spec for ISSUE_NUMBER (Phase 3)."""
    _execute_command(
        issue_number, force=force, verb="implemented", start="Starting Execute"
    )


def _execute_command(
    issue_number: int,
    *,
    force: bool,
    verb: str,
    start: str,
    feedback: str | None = None,
) -> None:
    """One Execute entry for `run` and `amend`; recovery lives in `retry --run`."""
    try:
        config = load_config()
        dispatcher = _task_dispatcher(config, repo_root=Path.cwd())
        if dispatcher.cancellation.requested(issue_number):
            raise LifecycleError(
                f"issue #{issue_number} has a cancellation request; "
                f"run 'machinist cancel {issue_number} --clear' before starting"
            )
        click.echo(f"{start} Task Run for issue #{issue_number}...")
        pr = dispatcher.run_execute(issue_number, force=force, feedback=feedback)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    _report_phase_outcome(config, Phase.EXECUTE, issue_number, pr, verb=verb)


@main.command()
@click.argument("issue_number", type=click.IntRange(min=1))
def review(issue_number: int) -> None:
    """Independently review ISSUE_NUMBER's implemented draft pull request."""
    try:
        config = load_config()
        pr = _task_dispatcher(config, repo_root=Path.cwd()).run_review(issue_number)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    _report_phase_outcome(config, Phase.REVIEW, issue_number, pr)


def _read_feedback_file(path: Path) -> str:
    """Read a small regular UTF-8 feedback file without following its leaf."""
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_NONBLOCK", 0)
    descriptor = -1
    try:
        descriptor = os.open(path, flags)
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode):
            raise click.ClickException(f"feedback file {path} is not a regular file")
        if metadata.st_size > MAX_FEEDBACK_FILE_BYTES:
            raise click.UsageError(
                f"feedback file is too large (maximum {MAX_FEEDBACK_FILE_BYTES} UTF-8 bytes)"
            )
        with os.fdopen(descriptor, "rb") as stream:
            descriptor = -1
            payload = stream.read(MAX_FEEDBACK_FILE_BYTES + 1)
        if len(payload) > MAX_FEEDBACK_FILE_BYTES:
            raise click.UsageError(
                f"feedback file is too large (maximum {MAX_FEEDBACK_FILE_BYTES} UTF-8 bytes)"
            )
        return payload.decode("utf-8")
    except click.ClickException:
        raise
    except UnicodeError as exc:
        raise click.ClickException(f"feedback file {path} is not valid UTF-8") from exc
    except OSError as exc:
        raise click.ClickException(
            f"could not safely read feedback file {path}: {exc}"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)


def _read_feedback_stdin() -> str:
    """Read bounded UTF-8 feedback text from standard input."""
    try:
        payload = sys.stdin.buffer.read(MAX_FEEDBACK_FILE_BYTES + 1)
    except OSError as exc:
        raise click.ClickException(
            f"could not read feedback from stdin: {exc}"
        ) from exc
    if len(payload) > MAX_FEEDBACK_FILE_BYTES:
        raise click.UsageError(
            f"feedback from stdin is too large (maximum {MAX_FEEDBACK_FILE_BYTES} UTF-8 bytes)"
        )
    try:
        text = payload.decode("utf-8")
    except UnicodeError as exc:
        raise click.ClickException("feedback from stdin is not valid UTF-8") from exc
    if "\x00" in text:
        raise click.UsageError("feedback from stdin must not contain NUL bytes")
    if not text.strip():
        raise click.UsageError("operator feedback must contain non-whitespace text")
    return text


@main.command()
@click.argument("target", required=False)
@click.option(
    "--task",
    "task_target",
    help="Turn feedback on a reviewed local candidate into a new Spec.",
)
@click.option("--feedback", help="Bounded operator feedback for the amendment.")
@click.option(
    "--feedback-file",
    type=str,
    help="Read operator feedback from a UTF-8 file, or '-' for stdin.",
)
@click.option(
    "--withdraw",
    is_flag=True,
    help="Withdraw an unapproved local amendment and restore the prior reviewed candidate.",
)
@click.option(
    "--json",
    "as_json",
    is_flag=True,
    help="Print machine-readable JSON (with --withdraw).",
)
def amend(
    target: str | None,
    feedback: str | None,
    feedback_file: str | None,
    task_target: str | None = None,
    withdraw: bool = False,
    as_json: bool = False,
) -> None:
    """Rework a reviewed local candidate or a GitHub PR from explicit feedback."""
    issue_number, resolved_task = resolve_cli_target(
        target, task_target, allow_issue_number=True
    )
    if (resolved_task is None) == (issue_number is None):
        raise click.UsageError("provide a Task ID like T1 or an issue number")
    if withdraw:
        if issue_number is not None:
            raise click.UsageError(
                "--withdraw applies only to local Tasks (such as T1)"
            )
        if feedback is not None or feedback_file is not None:
            raise click.UsageError(
                "--withdraw cannot be combined with --feedback or --feedback-file"
            )
        assert resolved_task is not None
        withdraw_amend_local(resolved_task, as_json=as_json)
        return
    if as_json:
        raise click.UsageError("--json is supported only with --withdraw")
    if (feedback is None) == (feedback_file is None):
        raise click.UsageError("provide exactly one of --feedback or --feedback-file")
    if feedback_file is not None:
        feedback = (
            _read_feedback_stdin()
            if feedback_file == "-"
            else _read_feedback_file(Path(feedback_file))
        )
    assert feedback is not None
    if resolved_task is not None:
        amend_local(resolved_task, feedback)
        return
    assert issue_number is not None
    try:
        feedback = normalize_operator_feedback(feedback)
    except ExecutePhaseError as exc:
        raise click.UsageError(str(exc)) from exc
    assert feedback is not None
    # force stays explicit: it gates the draft override and the lifecycle
    # repeat over a succeeded run; feedback alone does not.
    _execute_command(
        issue_number,
        force=True,
        feedback=feedback,
        verb="amended",
        start="Starting amendment",
    )


def _report_phase_outcome(
    config: MachinistConfig,
    phase: Phase,
    issue: int,
    pr: PullRequest,
    *,
    verb: str = "implemented",
    notify_only: bool = False,
) -> None:
    """Render and notify one Phase outcome the same way from every command.

    Continuous `watch` prints its own event lines and asks for notifications only.
    A foreground `watch --once` also shows completion guidance.
    An Execute outcome is "ready" only when Review is disabled; with Review
    enabled the PR stays draft and the next action is the Review command.
    """
    if phase is Phase.SPEC:
        if not notify_only:
            prefix = "Revised draft" if verb == "Revised draft" else "Draft"
            click.echo(f"{prefix} PR #{pr.number}: {pr.url}")
            click.echo(
                "\nNext: Read the Spec in the draft PR. If it matches your intent:\n"
                f"  machinist approve --issue {issue}"
            )
        _deliver_notification(
            config,
            NotificationEvent.SPEC_READY,
            "Machinist Spec ready",
            f"Issue #{issue} has draft PR #{pr.number}",
            issue=issue,
            pr=pr.number,
        )
        return
    if phase is Phase.EXECUTE and config.review.enabled:
        if not notify_only:
            click.echo(
                f"PR #{pr.number} {verb}; independent review is pending. "
                f"{pr.url}\nNext: machinist review {issue}"
            )
        return
    if not notify_only:
        if phase is Phase.EXECUTE:
            click.echo(f"PR #{pr.number} {verb} and ready for review: {pr.url}")
        else:
            findings = _review_finding_summary(issue, pr)
            click.echo(
                f"PR #{pr.number} advisory review complete{findings}; "
                f"ready for human review: {pr.url}"
            )
        command = shlex.join(["gh", "pr", "view", pr.url, "--web"])
        click.echo(
            "\nNext: inspect the diff, verification, and any Review findings "
            f"before deciding whether to merge:\n  {command}"
        )
    _deliver_notification(
        config,
        NotificationEvent.PR_READY,
        "Machinist PR ready",
        f"Issue #{issue} implementation is ready in PR #{pr.number}",
        issue=issue,
        pr=pr.number,
    )


def _review_finding_summary(issue: int, pr: PullRequest) -> str:
    """Read only completed, matching Review Evidence for the delivery receipt."""
    try:
        record = TaskLifecycle(Path(".machinist/runs"), repo_root=Path.cwd()).record(
            issue, Phase.REVIEW
        )
        if record is None or record.status is not RunStatus.SUCCEEDED:
            return ""
        evidence = TaskEvidence.load(record.evidence)
        if evidence.reviewed_sha is None or (
            pr.head_sha and evidence.reviewed_sha != pr.head_sha
        ):
            return ""
        counts = evidence.finding_counts
        if counts is None:
            return ""
    except (LifecycleError, OSError, ValueError):
        return ""
    total = sum(counts.values())
    noun = "finding" if total == 1 else "findings"
    return (
        f": {total} {noun} ({counts['high']} high, "
        f"{counts['medium']} medium, {counts['low']} low)"
    )


def _deliver_notification(
    config: MachinistConfig,
    event: NotificationEvent,
    title: str,
    message: str,
    **context,
) -> None:
    """Best-effort configured delivery; notification failures never fail a Task."""
    key = notification_dedupe_key(
        event,
        title,
        message,
        context=context,
    )
    outcome = NotificationLedger(
        Path(".machinist/runs"), repo_root=Path.cwd()
    ).deliver_once(
        key,
        lambda: notify_event(
            config.notifications,
            event,
            title,
            message,
            context=context,
            dedupe_key=key,
        ),
    )
    if outcome.warning is not None:
        click.echo(f"notification warning: {outcome.warning}", err=True)
    if (
        outcome.notification is not None
        and outcome.notification.status is NotificationStatus.FAILED
    ):
        # Preserve advisory semantics while making manual commands diagnosable.
        click.echo(f"notification warning: {outcome.notification.error}", err=True)


@main.command()
@click.argument("target", required=False)
@click.option(
    "--task", "task_target", help="Cancel or clear cancellation for a local Task."
)
@click.option(
    "--reason",
    default="operator requested cancellation",
    show_default=True,
    help="Reason persisted with the cooperative cancellation request.",
)
@click.option("--clear", is_flag=True, help="Clear a prior cancellation request.")
def cancel(
    target: str | None,
    reason: str,
    clear: bool,
    task_target: str | None = None,
) -> None:
    """Cancel an active supervised Task or prevent its next dispatch."""
    issue_number, resolved_task = resolve_cli_target(
        target, task_target, allow_issue_number=True
    )
    if (resolved_task is None) == (issue_number is None):
        raise click.UsageError("provide a Task ID like T1 or an issue number")
    if resolved_task is not None:
        cancel_local(resolved_task, reason, clear=clear)
        return
    assert issue_number is not None
    try:
        store = CancellationStore(Path(".machinist/runs"), repo_root=Path.cwd())
        if clear:
            removed = store.clear(issue_number)
            click.echo(
                f"Cleared cancellation for issue #{issue_number}."
                if removed
                else f"No cancellation exists for issue #{issue_number}."
            )
            return
        request = store.request(issue_number, reason)
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        state = (
            "active process will stop cooperatively"
            if lifecycle.claim_held(issue_number)
            else "future watcher dispatches are blocked"
        )
        click.echo(
            f"Cancellation requested for issue #{issue_number} at "
            f"{request.requested_at}; {state}."
        )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc


@main.group("queue")
def queue_command() -> None:
    """Pause, defer, resume, and inspect watcher admission."""


def _queue_control() -> QueueControl:
    return QueueControl(Path(".machinist/runs"), repo_root=Path.cwd())


@queue_command.command("pause")
@click.option("--reason", default="paused by operator", show_default=True)
def queue_pause(reason: str) -> None:
    """Pause all new watcher dispatches."""
    try:
        state = _queue_control().pause(reason)
    except (QueueControlError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Queue paused: {state['pause']['reason']}")


@queue_command.command("resume")
def queue_resume() -> None:
    """Resume globally paused dispatches; issue deferrals remain."""
    try:
        _queue_control().resume()
    except (QueueControlError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo("Queue resumed.")


@queue_command.command("defer")
@click.argument("issue_number", type=int)
@click.option("--reason", required=True, help="Why this Task should wait.")
def queue_defer(issue_number: int, reason: str) -> None:
    """Defer one issue until explicitly allowed."""
    try:
        _queue_control().defer(issue_number, reason)
    except (QueueControlError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Deferred issue #{issue_number}: {reason}")


@queue_command.command("allow")
@click.argument("issue_number", type=int)
def queue_allow(issue_number: int) -> None:
    """Remove one issue's deferral."""
    try:
        _queue_control().allow(issue_number)
    except (QueueControlError, OSError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Issue #{issue_number} is allowed.")


@queue_command.command("show")
@click.option("--json", "as_json", is_flag=True)
def queue_show(as_json: bool) -> None:
    """Show durable queue controls."""
    try:
        state = _queue_control().inspect()
    except (QueueControlError, OSError) as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(state, indent=2, sort_keys=True))
        return
    status_text = "paused" if state["paused"] else "running"
    click.echo(f"Queue: {status_text}")
    if state["error"]:
        click.echo(f"  Error: {state['error']}", err=True)
    if state["pause"]:
        click.echo(f"  Reason: {state['pause']['reason']}")
    for issue, entry in state["deferred"].items():
        click.echo(f"  Deferred #{issue}: {entry['reason']}")


def _clean_workspace_entry(
    kind: str,
    path: Path,
    *,
    repo_root: Path,
    lifecycle: TaskLifecycle,
    local_lifecycle: TaskLifecycle,
) -> dict[str, Any]:
    if kind == "issue":
        number = _issue_from_workspace_path(repo_root, path)
        label = f"#{number}" if number is not None else None
        claimed = number is not None and lifecycle.claim_held(number)
    else:
        number = _task_from_workspace_path(repo_root, path)
        label = f"T{number}" if number is not None else None
        claimed = number is not None and local_lifecycle.claim_held(number)
    return {
        "kind": kind,
        "id": label,
        "path": str(path),
        "claimed": claimed,
    }


_TERMINAL_LOCAL_TASK_STATES = frozenset({"integrated", "abandoned"})


def _local_task_state_for_clean(
    task: LocalTask, local_lifecycle: TaskLifecycle
) -> tuple[str, bool]:
    claimed = local_lifecycle.claim_held(task.number)
    records = {phase: local_lifecycle.record(task.number, phase) for phase in Phase}
    state = classify_local_task(task, records=records, claim_held=claimed).state
    return state, claimed


def _prunable_round_branches(
    repo_root: Path,
    local_ws: LocalWorkspace | None,
    local_lifecycle: TaskLifecycle,
) -> list[dict[str, Any]]:
    if local_ws is None:
        return []
    groups: list[dict[str, Any]] = []
    for task in LocalTaskStore(repo_root).list():
        state, claimed = _local_task_state_for_clean(task, local_lifecycle)
        if state not in _TERMINAL_LOCAL_TASK_STATES or claimed:
            continue
        branches = local_ws.list_task_rework_branches(task.id)
        if branches:
            groups.append(
                {
                    "task_id": task.id,
                    "state": state,
                    "branches": branches,
                }
            )
    return groups


def _render_prunable_round_branches(groups: list[dict[str, Any]]) -> None:
    if not groups:
        return
    click.echo("\nPrunable rework round branches (terminal unclaimed Tasks):")
    for group in groups:
        click.echo(
            f"  {group['task_id']} ({group['state']}): {', '.join(group['branches'])}"
        )
    click.echo(
        "Use 'machinist clean T1 --prune-rounds' or "
        "'machinist clean --all --prune-rounds' to prune them."
    )


def _emit_clean_json(
    *,
    action: str,
    configured: bool,
    workspaces: list[dict[str, Any]],
    removed: list[dict[str, Any]],
    prunable_round_branches: list[dict[str, Any]] | None = None,
    pruned_branches: list[str] | None = None,
) -> None:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "action": action,
        "configured": configured,
        "workspaces": workspaces,
        "removed": removed,
    }
    if action == "list":
        payload["prunable_round_branches"] = (
            [] if prunable_round_branches is None else prunable_round_branches
        )
    else:
        payload["pruned_branches"] = [] if pruned_branches is None else pruned_branches
    click.echo(json.dumps(payload, indent=2, sort_keys=True))


@main.command()
@click.argument("target", required=False)
@click.option(
    "--issue",
    "issue_number",
    type=int,
    help="Remove the workspace for this specific issue.",
)
@click.option(
    "--all",
    "all_workspaces",
    is_flag=True,
    help="Remove all workspaces for this repository.",
)
@click.option(
    "--task", "task_id", help="Remove the Workshops for one local Task such as T1."
)
@click.option(
    "--force", is_flag=True, help="Force removal of uncommitted or dirty workspaces."
)
@click.option(
    "--prune-rounds",
    is_flag=True,
    help=(
        "Delete preserved rework round branches (<prefix><task>-r<n>) for "
        "terminal (integrated or abandoned) unclaimed local Tasks. "
        "Requires a local Task target or --all."
    ),
)
@click.option("--json", "as_json", is_flag=True, help="Print machine-readable JSON.")
def clean(
    target: str | None,
    issue_number: int | None,
    task_id: str | None,
    all_workspaces: bool,
    force: bool,
    prune_rounds: bool = False,
    as_json: bool = False,
) -> None:
    """Remove retained or stale workspaces under workspace.root."""
    _, task_id = resolve_cli_target(target, task_id, allow_issue_number=False)
    if issue_number is not None and task_id is not None:
        raise click.UsageError("--issue and --task cannot be combined")
    if prune_rounds and (
        issue_number is not None or (task_id is None and not all_workspaces)
    ):
        raise click.UsageError("--prune-rounds requires a local Task target or --all.")
    try:
        legacy_ws = None
        if _root_config_present():
            repo_root = Path.cwd()
            legacy_ws = Workspace(repo_root=repo_root, config=load_config().workspace)
        else:
            repo_root = find_repository_root(Path.cwd())
        local_ws = None
        if (repo_root / ".machinist/runs/local/config.yaml").is_file():
            local_ws = LocalWorkspace(repo_root, load_local_config(repo_root).workspace)
        if legacy_ws is None and local_ws is None:
            if (
                as_json
                and target is None
                and task_id is None
                and issue_number is None
                and not all_workspaces
            ):
                _emit_clean_json(
                    action="list",
                    configured=False,
                    workspaces=[],
                    removed=[],
                    prunable_round_branches=[],
                )
                return
            raise ConfigError(_NO_CONFIGURATION)
        lifecycle = TaskLifecycle(repo_root / ".machinist/runs")
        local_lifecycle = TaskLifecycle(
            repo_root / ".machinist/runs/local", repo_root=repo_root
        )

        if task_id is not None:
            validate_task_id(task_id)
            number = int(task_id[1:])
            if local_ws is None:
                raise ConfigError(
                    "local Task Workshops need saved local configuration; "
                    "run 'machinist setup --local' or 'machinist start' first"
                )
            if local_lifecycle.claim_held(number):
                raise LifecycleError(
                    f"local Task {task_id} is actively claimed; refusing to remove "
                    "its Workshops"
                )
            round_branches_to_prune: list[str] = []
            if prune_rounds:
                task = LocalTaskStore(repo_root).get(task_id)
                state, claimed = _local_task_state_for_clean(task, local_lifecycle)
                if claimed:
                    raise LifecycleError(
                        f"local Task {task_id} is actively claimed; refusing to prune "
                        "its round branches"
                    )
                if state not in _TERMINAL_LOCAL_TASK_STATES:
                    raise LocalTaskError(
                        f"Round branches for {task_id} are kept while {task_id} is active "
                        f"({state}); integrate or abandon {task_id} first."
                    )
                round_branches_to_prune = local_ws.list_task_rework_branches(task_id)
            targets = local_ws.list_task_workspaces(number)
            entries = [
                {
                    "kind": "task",
                    "id": task_id,
                    "path": str(ws_path),
                    "claimed": False,
                }
                for ws_path in targets
            ]
            removed: list[dict[str, Any]] = []
            for ws_path, entry in zip(targets, entries, strict=True):
                local_ws.remove_workspace(ws_path, force=force)
                removed.append(entry)
                if not as_json:
                    click.echo(f"Removed workspace for {task_id} ({ws_path}).")
            pruned_branches: list[str] = []
            for branch in round_branches_to_prune:
                local_ws.delete_rework_branch(branch, task_id=task_id)
                pruned_branches.append(branch)
            if as_json:
                _emit_clean_json(
                    action="remove",
                    configured=True,
                    workspaces=entries,
                    removed=removed,
                    pruned_branches=pruned_branches,
                )
                return
            if pruned_branches:
                click.echo(
                    f"Pruned {len(pruned_branches)} round branch(es) for {task_id}: "
                    f"{', '.join(pruned_branches)}."
                )
            elif not targets:
                click.echo(f"No workspace found for local Task {task_id}.")
            return

        if issue_number is not None:
            if legacy_ws is None:
                raise ConfigError(
                    "issue Workshops need machinist.yaml; run 'machinist onboard' first"
                )
            if lifecycle.claim_held(issue_number):
                raise LifecycleError(
                    f"issue #{issue_number} is actively claimed; refusing to remove its Workshop"
                )
            targets = legacy_ws.list_task_workspaces(f"issue-{issue_number}")
            if not targets:
                if as_json:
                    _emit_clean_json(
                        action="remove",
                        configured=True,
                        workspaces=[],
                        removed=[],
                        pruned_branches=[],
                    )
                    return
                ws_path = legacy_ws.workspace_for_task(f"issue-{issue_number}")
                click.echo(f"No workspace found for issue #{issue_number} ({ws_path}).")
                return
            label = f"#{issue_number}"
            entries = [
                {
                    "kind": "issue",
                    "id": label,
                    "path": str(ws_path),
                    "claimed": False,
                }
                for ws_path in targets
            ]
            removed = []
            for ws_path, entry in zip(targets, entries, strict=True):
                legacy_ws.remove_workspace(ws_path, force=force)
                removed.append(entry)
                if not as_json:
                    click.echo(
                        f"Removed workspace for issue #{issue_number} ({ws_path})."
                    )
            if as_json:
                _emit_clean_json(
                    action="remove",
                    configured=True,
                    workspaces=entries,
                    removed=removed,
                    pruned_branches=[],
                )
            return

        # Each Workshop is removed by the Workspace kind that owns its marker.
        owned: list[tuple[str, Path]] = []
        if legacy_ws is not None:
            owned.extend(("issue", path) for path in legacy_ws.list_workspaces())
        if local_ws is not None:
            owned.extend(("task", path) for path in local_ws.list_workspaces())
        prunable_groups = (
            _prunable_round_branches(repo_root, local_ws, local_lifecycle)
            if not all_workspaces or prune_rounds
            else []
        )

        entries = [
            _clean_workspace_entry(
                kind,
                path,
                repo_root=repo_root,
                lifecycle=lifecycle,
                local_lifecycle=local_lifecycle,
            )
            for kind, path in owned
        ]

        if all_workspaces:
            claimed = {
                entry["id"] for entry in entries if entry["claimed"] and entry["id"]
            }
            if claimed:
                raise LifecycleError(
                    "active Task Claims prevent cleanup for "
                    + ", ".join(sorted(claimed))
                )
            removed = []
            for (kind, path), entry in zip(owned, entries, strict=True):
                owner = legacy_ws if kind == "issue" else local_ws
                assert owner is not None
                owner.remove_workspace(path, force=force)
                removed.append(entry)
                if not as_json:
                    click.echo(f"Removed {path}")
            pruned_branches = []
            if prune_rounds and local_ws is not None:
                for group in prunable_groups:
                    for branch in group["branches"]:
                        local_ws.delete_rework_branch(branch, task_id=group["task_id"])
                        pruned_branches.append(branch)
            if as_json:
                _emit_clean_json(
                    action="remove",
                    configured=True,
                    workspaces=entries,
                    removed=removed,
                    pruned_branches=pruned_branches,
                )
                return
            if owned:
                click.echo(f"Cleaned {len(owned)} workspace(s).")
            elif not pruned_branches:
                click.echo("No workspaces found for this repository.")
            if pruned_branches:
                click.echo(
                    f"Pruned {len(pruned_branches)} round branch(es): "
                    f"{', '.join(pruned_branches)}."
                )
            return

        if as_json:
            _emit_clean_json(
                action="list",
                configured=True,
                workspaces=entries,
                removed=[],
                prunable_round_branches=prunable_groups,
            )
            return

        if not owned:
            click.echo("No workspaces found for this repository.")
            _render_prunable_round_branches(prunable_groups)
            return

        click.echo(f"Found {len(owned)} workspace(s) for this repository:")
        for _kind, path in owned:
            click.echo(f"  {path}")
        _render_prunable_round_branches(prunable_groups)
        click.echo(
            "\nUse 'machinist clean --all' to remove all, "
            "'machinist clean --issue <n>' for one issue, or "
            "'machinist clean T1' for one local Task."
        )
    except (LocalTaskError, *_MACHINIST_ERRORS) as exc:
        raise click.ClickException(str(exc)) from exc


def _issue_from_workspace_path(repo_root: Path, path: Path) -> int | None:
    prefix = f"{repo_root.name}-issue-"
    if not path.name.startswith(prefix):
        return None
    tail = path.name.removeprefix(prefix).split("-attempt-", 1)[0]
    return int(tail) if tail.isdigit() else None


def _task_from_workspace_path(repo_root: Path, path: Path) -> int | None:
    prefix = f"{repo_root.name}-task-"
    if not path.name.startswith(prefix):
        return None
    tail = path.name.removeprefix(prefix).split("-", 1)[0]
    return int(tail) if tail.isdigit() else None


@main.command()
@click.argument("target")
@click.option("--offline", is_flag=True, help="Read only local runs and Workshops.")
@click.option(
    "--json", "as_json", is_flag=True, help="Emit the complete JSON read model."
)
def inspect(target: str, offline: bool = False, as_json: bool = False) -> None:
    """Inspect a local Task (T1) or GitHub issue number, including its history."""
    if target.startswith("T"):
        validate_task_id(target)
        try:
            click.echo(
                render_local_inspection(
                    find_repository_root(Path.cwd()), target, as_json=as_json
                )
            )
        except (LocalInspectionError, *_MACHINIST_ERRORS) as exc:
            raise click.ClickException(str(exc)) from exc
        return
    if not target.isdecimal() or int(target) < 1:
        raise click.UsageError(
            "provide a local Task such as T1 or a positive GitHub issue number"
        )
    issue_number = int(target)
    try:
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc

    config = None
    config_error = None
    try:
        config = load_config()
    except ConfigError as exc:
        if not offline:
            raise click.ClickException(str(exc)) from exc
        config_error = str(exc)

    remote_sources = {}
    if config is not None:
        ws = Workspace(repo_root=Path.cwd(), config=config.workspace)
        remote_sources["workspaces"] = lambda: _workspace_source(ws, issue_number)
    if not offline:
        assert config is not None
        github = _bound_github_client(config, repo_root=Path.cwd())
        branch = f"{config.workspace.branch_prefix}issue-{issue_number}"
        remote_sources.update(
            {
                "github_issue": lambda: _github_issue_source(github, issue_number),
                "github_pr": lambda: _github_pr_source(github, branch),
            }
        )
    try:
        report = build_run_report(
            lifecycle,
            issue=issue_number,
            remote_sources=remote_sources,
        )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        return

    click.echo(f"Task Inspection: Issue #{issue_number}")
    if config_error is not None:
        click.echo(f"  Configuration: unavailable ({config_error})")
    source_map = {source.source: source for source in report.sources}
    issue_source = source_map.get("github_issue")
    if issue_source is not None and issue_source.ok and issue_source.data is not None:
        issue = issue_source.data
        click.echo(f"  Title: {issue['title']}")
        click.echo(f"  URL:   {issue['url']}")
        click.echo(f"  Labels: {', '.join(issue['labels']) or '(none)'}")
    elif not offline:
        detail = (
            issue_source.error.message
            if issue_source and issue_source.error
            else "not found"
        )
        click.echo(f"  GitHub Issue: (unavailable: {detail})")

    pr_source = source_map.get("github_pr")
    if pr_source is not None and pr_source.ok and pr_source.data is not None:
        pr = pr_source.data
        click.echo(f"  PR:    #{pr['number']} ({pr['url']})")
        click.echo(
            f"  Draft: {pr['is_draft']} | State: {pr['state']} | HEAD: {pr['head_sha'][:12]}"
        )
        approval_sha = pr["approval_sha"]
        click.echo(f"  Approval SHA: {approval_sha[:12] if approval_sha else '(none)'}")
    elif not offline:
        detail = pr_source.error.message if pr_source and pr_source.error else "no PR"
        click.echo(f"  PR:    ({detail})")

    workspaces = source_map.get("workspaces")
    if workspaces is not None:
        if workspaces.ok:
            paths = workspaces.data
            if paths:
                for item in paths:
                    click.echo(f"  Workspace: {item['path']} ({item['state']})")
            else:
                click.echo("  Workspace: (absent)")
        else:
            click.echo(f"  Workspace: (unavailable: {workspaces.error.message})")

    records = {(record.phase, record.attempt): record for record in report.history}
    for phase in (Phase.SPEC, Phase.EXECUTE):
        phase_records = sorted(
            (
                record
                for (candidate, _), record in records.items()
                if candidate is phase
            ),
            key=lambda record: record.attempt,
        )
        if not phase_records:
            click.echo(f"  Phase [{phase.value}]: (no runs recorded)")
            continue
        for rec in phase_records:
            click.echo(
                f"  Phase [{phase.value}]: {rec.status.value} "
                f"(attempt {rec.attempt}, updated {rec.updated_at})"
            )
            if rec.error:
                click.echo(f"    Error: {rec.error}")
            if rec.evidence:
                click.echo(f"    Evidence: {json.dumps(rec.evidence, sort_keys=True)}")
    for artifact in report.corrupt:
        click.echo(f"  Corrupt runtime artifact: {artifact.path}", err=True)


def _has_legacy_runs(root: Path) -> bool:
    runs = root / ".machinist/runs"
    try:
        if runs.is_symlink():
            return True
        if not runs.exists():
            return False
        if not runs.is_dir():
            return True
        return any(entry.name != "local" for entry in runs.iterdir())
    except OSError:
        return True


@main.command()
@click.argument("task_id", required=False)
@click.option(
    "-v",
    "--verbose",
    is_flag=True,
    help="Show additional task run and workspace details.",
)
@click.option(
    "--local", "local_only", is_flag=True, help="Show local Task Runs without GitHub."
)
@click.option(
    "--json", "as_json", is_flag=True, help="Emit a machine-readable read model."
)
@click.option(
    "--all", "all_repositories", is_flag=True, help="Show every registered repository."
)
@click.option(
    "--include-abandoned",
    is_flag=True,
    help="Show abandoned local Tasks in human output.",
)
@click.option(
    "--registry",
    type=click.Path(path_type=Path),
    default=DEFAULT_REGISTRY_PATH,
    help="Portfolio registry path used with --all.",
)
@click.option(
    "--watch",
    "watch_status",
    is_flag=True,
    help="Keep watching and print only changed pipeline snapshots.",
)
@click.option(
    "--interval",
    "status_interval",
    type=click.FloatRange(min=0.1),
    default=2.0,
    show_default=True,
    help="Seconds between live status reads.",
)
def status(
    verbose: bool = False,
    local_only: bool = False,
    as_json: bool = False,
    all_repositories: bool = False,
    include_abandoned: bool = False,
    registry: Path = DEFAULT_REGISTRY_PATH,
    watch_status: bool = False,
    status_interval: float = 2.0,
    task_id: str | None = None,
) -> None:
    """Show local Task state and next steps, or the configured GitHub pipeline."""
    if task_id is not None and all_repositories:
        raise click.UsageError("a local Task ID cannot be combined with --all")
    if task_id is not None or (not all_repositories and has_local_configuration()):
        local_status(
            task_id,
            as_json=as_json,
            watch=watch_status,
            interval=status_interval,
            include_abandoned=include_abandoned,
        )
        return
    unconfigured = (
        not all_repositories
        and not _root_config_present()
        and (not local_only or not _has_legacy_runs(Path.cwd()))
    )
    if unconfigured and as_json:
        # A JSON client gets JSON, even before the first local Task exists.
        click.echo(json.dumps({"configured": False, "tasks": []}, sort_keys=True))
        return
    if unconfigured and not watch_status:
        click.echo(
            "No local Tasks. Start one with 'machinist start OBJECTIVE' in a Git "
            "repository. For GitHub automation, run 'machinist onboard'."
        )
        return
    if watch_status:
        if local_only or all_repositories:
            raise click.UsageError("--watch cannot be combined with --local or --all")
        _watch_status(status_interval, as_json=as_json)
        return
    if all_repositories:
        try:
            statuses = collect_local_status(PortfolioRegistry(registry))
        except PortfolioError as exc:
            raise click.ClickException(str(exc)) from exc
        if as_json:
            click.echo(
                json.dumps(
                    {"repositories": [item.to_dict() for item in statuses]},
                    indent=2,
                    sort_keys=True,
                )
            )
            return
        if not statuses:
            click.echo("No repositories registered; run 'machinist repo add PATH'.")
            return
        hidden_abandoned = 0
        for item in statuses:
            click.echo(str(item.path))
            if item.error is not None:
                click.echo(f"  unavailable: {item.error_type}: {item.error}")
            elif item.report is not None:
                for line in summarize_run_report(item.report):
                    click.echo(f"  {line}")
            if item.local_error is not None:
                click.echo(f"  local unavailable: {item.local_error}")
            elif item.local_configured:
                visible_tasks, hidden = partition_abandoned_tasks(
                    item.local_tasks, include_abandoned=include_abandoned
                )
                hidden_abandoned += hidden
                for task in visible_tasks:
                    tier = (
                        f" [risk: {task['risk_tier']}]" if task.get("risk_tier") else ""
                    )
                    next_action = (
                        f" — next: {task['next_action']}"
                        if task.get("next_action")
                        else ""
                    )
                    click.echo(
                        f"  {task['id']} {task['state']}{tier}: "
                        f"{task['title']}{next_action}"
                    )
        if hidden_abandoned:
            click.echo(
                f"{hidden_abandoned} abandoned Task(s) hidden. "
                "Run 'machinist status --all --include-abandoned' to include them."
            )
        return
    try:
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if local_only:
        try:
            report = build_run_report(lifecycle)
        except _MACHINIST_ERRORS as exc:
            raise click.ClickException(str(exc)) from exc
        if as_json:
            click.echo(json.dumps(report.to_dict(), indent=2, sort_keys=True))
            return
        for line in summarize_run_report(report, lifecycle=lifecycle):
            click.echo(line)
        return

    try:
        config = load_config()
        ws = (
            Workspace(repo_root=Path.cwd(), config=config.workspace)
            if verbose
            else None
        )
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    sources = {}
    if not local_only:
        try:
            github = _bound_github_client(config)
        except _MACHINIST_ERRORS as exc:
            raise click.ClickException(str(exc)) from exc
        sources["pipeline"] = lambda: [
            _status_row_dict(row)
            for row in pipeline_status(config, github, lifecycle=lifecycle)
        ]
    try:
        report = build_run_report(lifecycle, remote_sources=sources)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        return
    pipeline_source = next(
        (source for source in report.sources if source.source == "pipeline"), None
    )
    if pipeline_source is None or not pipeline_source.ok:
        detail = (
            pipeline_source.error.message
            if pipeline_source is not None and pipeline_source.error is not None
            else "unknown GitHub error"
        )
        click.echo(f"GitHub pipeline unavailable: {detail}", err=True)
        for line in summarize_run_report(report, lifecycle=lifecycle):
            click.echo(line)
        return
    rows = pipeline_source.data
    if not rows:
        if report.current or report.history or report.corrupt:
            click.echo("No open GitHub pipeline items. Local Task Run activity:")
            for line in summarize_run_report(report, lifecycle=lifecycle):
                click.echo(line)
        else:
            click.echo(
                f"No machinist activity: no open '{config.github.labels.trigger}' issues "
                f"and no open '{config.workspace.branch_prefix}*' PRs."
            )
        return
    for row in rows:
        kind = "issue" if row["kind"] == "issue" else "PR"
        identity = f"#{row['number']}"
        if kind == "PR" and row["issue_number"] is not None:
            identity += f" · issue #{row['issue_number']}"
        click.echo(f"{kind:<5} {identity:<20} {row['state']:<20} {row['title']}")
        click.echo(f"      {row['url']}")
        next_action = next_action_for_status(
            StatusRow(
                kind=row["kind"],
                number=row["number"],
                title=row["title"],
                state=row["state"],
                url=row["url"],
                issue_number=row["issue_number"],
            ),
            spec_source=config.github.spec_source.value,
        )
        if next_action is not None:
            click.echo(f"      Next: {next_action}")
        if verbose and row["issue_number"] is not None:
            rec = lifecycle.latest(row["issue_number"])
            if rec and rec.error:
                click.echo(f"      Error: {rec.error}")
            if ws is not None:
                targets = ws.list_task_workspaces(f"issue-{row['issue_number']}")
                for target_ws in targets:
                    click.echo(f"      Workspace: {target_ws}")

    visible_issues = {
        row["issue_number"] for row in rows if row["issue_number"] is not None
    }
    hidden_recovery = tuple(
        record
        for record in report.current
        if record.issue not in visible_issues
        and record.status is not RunStatus.SUCCEEDED
    )
    if hidden_recovery:
        click.echo("Local recovery not represented by an open GitHub item:")
        recovery_report = RunReport(
            issue=None,
            current=hidden_recovery,
            history=tuple(
                record
                for record in report.history
                if record.issue in {item.issue for item in hidden_recovery}
            ),
        )
        for line in summarize_run_report(recovery_report, lifecycle=lifecycle):
            click.echo(line)


def _watch_status(interval: float, *, as_json: bool) -> None:
    repo_root = Path.cwd()
    try:
        config = load_config()
        lifecycle = TaskLifecycle(repo_root / ".machinist/runs", repo_root=repo_root)
        github = _bound_github_client(config, repo_root=repo_root)

        def load_rows() -> list[dict]:
            return [
                _status_row_dict(row)
                for row in pipeline_status(config, github, lifecycle=lifecycle)
            ]

        first = True
        for snapshot in iter_status_snapshots(
            load_rows,
            interval_seconds=interval,
        ):
            if as_json:
                click.echo(json.dumps(snapshot.to_dict(), sort_keys=True))
            else:
                if not first and sys.stdout.isatty():
                    click.clear()
                _render_status_snapshot(
                    snapshot, spec_source=config.github.spec_source.value
                )
            first = False
    except KeyboardInterrupt:
        click.echo("status watch stopped.")
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc


def _render_status_snapshot(
    snapshot: StatusSnapshot, *, spec_source: str = "local"
) -> None:
    click.echo(f"Pipeline at {snapshot.observed_at}")
    if not snapshot.rows:
        click.echo("  No open pipeline items.")
        return
    for row in snapshot.rows:
        kind = "issue" if row["kind"] == "issue" else "PR"
        click.echo(f"  {kind} #{row['number']}: {row['state']} · {row['title']}")
        status_row = StatusRow(**row)
        action = next_action_for_status(status_row, spec_source=spec_source)
        if action:
            click.echo(f"    Next: {action}")


@main.command("runs")
@click.option(
    "--issue",
    "issue_number",
    type=click.IntRange(min=1),
    help="Limit output to one issue.",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Emit the complete JSON read model."
)
def runs_command(issue_number: int | None, as_json: bool) -> None:
    """List local current, historical, orphaned, and corrupt Task Runs."""
    try:
        lifecycle = TaskLifecycle(Path(".machinist/runs"), repo_root=Path.cwd())
        report = build_run_report(lifecycle, issue=issue_number)
    except _MACHINIST_ERRORS as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps(report.to_dict(), indent=2, sort_keys=True))
        return
    for line in summarize_run_report(report, lifecycle=lifecycle):
        click.echo(line)
    if has_local_configuration():
        click.echo(
            "This lists GitHub issue Task Runs. For local Tasks, use 'machinist status'."
        )


def _github_issue_source(github, issue_number: int) -> dict:
    issue = github.get_issue(issue_number)
    return {
        "number": issue.number,
        "title": issue.title,
        "url": issue.url,
        "labels": list(issue.labels),
    }


def _github_pr_source(github, branch: str) -> dict | None:
    pr = github.pr_for_branch(branch)
    if pr is None:
        return None
    return {
        "number": pr.number,
        "title": pr.title,
        "url": pr.url,
        "branch": pr.branch,
        "is_draft": pr.is_draft,
        "state": pr.state,
        "head_sha": pr.head_sha,
        "approval_sha": github.approval_sha(pr.number),
    }


def _workspace_source(workspace, issue_number: int) -> list[dict[str, str]]:
    return [
        {"path": str(path), "state": "exists" if path.exists() else "absent"}
        for path in workspace.list_task_workspaces(f"issue-{issue_number}")
    ]


def _status_row_dict(row) -> dict:
    return {
        "kind": row.kind,
        "number": row.number,
        "title": row.title,
        "state": row.state,
        "url": row.url,
        "issue_number": row.issue_number,
    }


@main.group("repo")
def repository_command() -> None:
    """Manage the optional multi-repository portfolio."""


def _registry(path: Path) -> PortfolioRegistry:
    return PortfolioRegistry(path)


@repository_command.command("add")
@click.argument("path", type=click.Path(path_type=Path), default=Path("."))
@click.option(
    "--registry", type=click.Path(path_type=Path), default=DEFAULT_REGISTRY_PATH
)
def repository_add(path: Path, registry: Path) -> None:
    """Register a repository by its canonical Git root."""
    try:
        root = _registry(registry).add(path)
    except PortfolioError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Registered {root}")


@repository_command.command("remove")
@click.argument("path", type=click.Path(path_type=Path), default=Path("."))
@click.option(
    "--registry", type=click.Path(path_type=Path), default=DEFAULT_REGISTRY_PATH
)
def repository_remove(path: Path, registry: Path) -> None:
    """Remove a repository from the portfolio."""
    try:
        removed = _registry(registry).remove(path)
    except PortfolioError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Removed {path}" if removed else f"Repository not registered: {path}")


@repository_command.command("list")
@click.option("--json", "as_json", is_flag=True)
@click.option(
    "--registry", type=click.Path(path_type=Path), default=DEFAULT_REGISTRY_PATH
)
def repository_list(as_json: bool, registry: Path) -> None:
    """List registered repository roots."""
    try:
        repositories = _registry(registry).list()
    except PortfolioError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(json.dumps({"repositories": [str(path) for path in repositories]}))
        return
    if not repositories:
        click.echo("No repositories registered.")
        return
    for path in repositories:
        click.echo(str(path))


@main.group("service")
def service_command() -> None:
    """Manage the macOS launchd watcher for this repository."""


def _launchd_service(*, for_install: bool = False) -> LaunchdService:
    if sys.platform != "darwin":
        raise click.ClickException(
            "the managed watcher service currently supports macOS launchd only"
        )
    root = _repository_root(Path.cwd())
    if not for_install:
        try:
            return LaunchdService.for_management(root)
        except ServiceError as exc:
            raise click.ClickException(str(exc)) from exc

    try:
        config = load_config(root / "machinist.yaml")
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc
    executable = shutil.which("machinist")
    if executable is None:
        raise click.ClickException(
            "cannot locate the machinist executable on PATH; activate the install environment"
        )
    try:
        return LaunchdService(
            root,
            Path(executable),
            start_interval=config.github.poll_interval_seconds,
            path_environment=os.environ.get("PATH"),
        )
    except ServiceError as exc:
        raise click.ClickException(str(exc)) from exc


def _active_task_runs() -> list[dict[str, object]]:
    try:
        lifecycle = TaskLifecycle(Path(".machinist/runs"), repo_root=Path.cwd())
        records = lifecycle.inventory().records
        return [
            {
                "issue": record.issue,
                "phase": record.phase.value,
                "attempt": record.attempt,
                "stage": TaskEvidence.load(record.evidence).current_stage,
            }
            for record in records
            if record.status is RunStatus.RUNNING and lifecycle.claim_held(record.issue)
        ]
    except LifecycleError as exc:
        raise click.ClickException(
            f"cannot determine whether Task Runs are active: {exc}"
        ) from exc


def _require_idle_service(action: str, *, force: bool) -> None:
    active = _active_task_runs()
    if force or not active:
        return
    tasks = ", ".join(
        f"issue #{item['issue']} {item['phase']} attempt {item['attempt']}"
        for item in active
    )
    raise click.ClickException(
        f"refusing to {action} the watcher while Task Runs are active: {tasks}. "
        f"Wait for them to finish or rerun with --force."
    )


@service_command.command("install")
@click.option(
    "--force",
    is_flag=True,
    help="Replace the service even if a Task Run currently holds a Claim.",
)
def service_install(force: bool) -> None:
    """Install, register, and immediately start the repository watcher."""
    _require_idle_service("replace", force=force)
    service = _launchd_service(for_install=True)
    try:
        service.stop()
        path = service.install()
        service.bootstrap()
        service.start()
    except ServiceError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Installed and started {service.label}")
    click.echo(f"  plist: {path}")
    click.echo(f"  logs: {service.logs_dir}")


@service_command.command("start")
def service_start() -> None:
    """Start an installed watcher immediately."""
    service = _launchd_service()
    try:
        status = service.status()
        if not status.installed:
            raise ServiceError(
                f"service plist is not installed at {service.plist_path}; "
                "run 'machinist service install' first"
            )
        if not status.loaded:
            service.bootstrap()
        service.start()
    except ServiceError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Started {service.label}")


@service_command.command("restart")
@click.option(
    "--force",
    is_flag=True,
    help="Restart even if a Task Run currently holds a Claim.",
)
def service_restart(force: bool) -> None:
    """Restart the watcher process immediately."""
    _require_idle_service("restart", force=force)
    service = _launchd_service()
    try:
        status = service.status()
        if not status.installed:
            raise ServiceError(
                f"service plist is not installed at {service.plist_path}; "
                "run 'machinist service install' first"
            )
        if status.loaded:
            service.restart()
        else:
            service.bootstrap()
            service.start()
    except ServiceError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Restarted {service.label}")


@service_command.command("stop")
@click.option(
    "--force",
    is_flag=True,
    help="Stop even if a Task Run currently holds a Claim.",
)
def service_stop(force: bool) -> None:
    """Stop the watcher while preserving its plist and logs."""
    _require_idle_service("stop", force=force)
    service = _launchd_service()
    try:
        service.stop()
    except ServiceError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"Stopped {service.label}")


@service_command.command("status")
@click.option("--json", "as_json", is_flag=True)
def service_status(as_json: bool) -> None:
    """Show launchd registration, watcher health, and active Task Runs."""
    service = _launchd_service()
    try:
        status = service.status()
        heartbeat = read_watcher_heartbeat(Path.cwd())
    except ServiceError as exc:
        raise click.ClickException(str(exc)) from exc
    active = _active_task_runs()
    heartbeat_payload = heartbeat.as_dict() if heartbeat is not None else None
    age_seconds = round(heartbeat.age_seconds, 1) if heartbeat is not None else None
    if not status.loaded:
        health = "stopped"
    elif heartbeat is None:
        health = "waiting_for_first_poll"
    elif heartbeat.age_seconds > max(30, heartbeat.interval_seconds * 3):
        health = "stale"
    elif heartbeat.failures:
        health = "degraded"
    else:
        health = "healthy"
    payload = {
        "label": status.label,
        "installed": status.installed,
        "loaded": status.loaded,
        "returncode": status.returncode,
        "output": status.output,
        "error": status.error,
        "plist": str(service.plist_path),
        "logs": [str(path) for path in service.log_paths],
        "health": health,
        "heartbeat": heartbeat_payload,
        "heartbeat_age_seconds": age_seconds,
        "active_task_runs": active,
    }
    if as_json:
        click.echo(json.dumps(payload))
        return
    state = "loaded/scheduled" if status.loaded else "not loaded"
    installed = "installed" if status.installed else "not installed"
    click.echo(f"{status.label}: {state}, {installed}")
    click.echo(f"  health: {health}")
    if heartbeat is not None:
        click.echo(
            f"  last poll: {heartbeat.polled_at} ({age_seconds:.1f}s ago; "
            f"{heartbeat.attempted} dispatched, {heartbeat.deferred} deferred, "
            f"{heartbeat.failures} failed)"
        )
    if active:
        click.echo("  active Task Runs:")
        for item in active:
            stage = f" · {item['stage']}" if item["stage"] else ""
            click.echo(
                f"    issue #{item['issue']} {item['phase']} "
                f"attempt {item['attempt']}{stage}"
            )
    if status.error:
        click.echo(f"  launchd: {status.error}")
    click.echo(f"  plist: {service.plist_path}")
    click.echo(f"  logs: {service.logs_dir}")


@service_command.command("logs")
@click.option(
    "--lines",
    type=click.IntRange(min=1, max=1_000),
    default=100,
    show_default=True,
    help="Maximum lines to show from each log.",
)
def service_logs(lines: int) -> None:
    """Show bounded recent output without starting a long-running tail."""
    service = _launchd_service()
    for path in service.log_paths:
        click.echo(f"==> {path} <==")
        try:
            tail = read_log_tail(path, lines=lines)
        except FileNotFoundError:
            click.echo("(no log yet)")
            continue
        except OSError as exc:
            raise click.ClickException(f"cannot read {path}: {exc}") from exc
        except ServiceError as exc:
            raise click.ClickException(str(exc)) from exc
        if tail.text:
            click.echo(tail.text)


@service_command.command("uninstall")
@click.option(
    "--force",
    is_flag=True,
    help="Uninstall even if a Task Run currently holds a Claim.",
)
def service_uninstall(force: bool) -> None:
    """Stop and remove the watcher plist while preserving logs."""
    _require_idle_service("uninstall", force=force)
    service = _launchd_service()
    try:
        removed = service.uninstall()
    except ServiceError as exc:
        raise click.ClickException(str(exc)) from exc
    if removed:
        click.echo(f"Uninstalled {service.label}; logs retained at {service.logs_dir}")
    else:
        click.echo(f"Service is not installed; logs retained at {service.logs_dir}")


register_local_commands(main)
