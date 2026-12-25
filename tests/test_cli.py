"""Tests for the machinist CLI."""

import json
import shlex
import subprocess
import sys
import tomllib
from contextlib import contextmanager
from importlib.resources import files
from pathlib import Path

import click
import pytest
import yaml
from click.testing import CliRunner

from machinist.cli import (
    _COMMAND_GROUPS,
    _render_init_config,
    _workflow_drift_notice,
    main,
)
from machinist.config import HarnessName, MachinistConfig, load_config
from machinist.github import PullRequest
from machinist.phases.watch import WatchFailure, WatchResult
from machinist.workflows import WorkflowDriftError

_BaseCliRunner = CliRunner


class _GitCliRunner(CliRunner):
    @contextmanager
    def isolated_filesystem(self, *args, **kwargs):
        with super().isolated_filesystem(*args, **kwargs) as directory:
            subprocess.run(
                ["git", "init", "-q", "-b", "main"],
                check=True,
                capture_output=True,
                text=True,
            )
            subprocess.run(
                [
                    "git",
                    "remote",
                    "add",
                    "origin",
                    "https://github.com/x/y.git",
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            yield directory


CliRunner = _GitCliRunner


def test_help_lists_all_commands():
    result = CliRunner().invoke(main, ["--help"])
    assert result.exit_code == 0
    for command in (
        "init",
        "spec",
        "approve",
        "watch",
        "run",
        "amend",
        "retry",
        "cancel",
        "queue",
        "repo",
        "service",
        "report",
        "status",
        "runs",
        "doctor",
        "update-check",
        "sync-workflows",
        "sync-labels",
        "task",
        "clean",
        "inspect",
        "config",
    ):
        assert command in result.output


@pytest.mark.parametrize("args", [["--help"], ["--version"]])
def test_entry_point_answers_without_loading_controller(args):
    project = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    entry = project["project"]["scripts"]["machinist"]
    module, name = entry.split(":")
    script = f"""
import sys
from {module} import {name}
{name}(args={args!r}, prog_name="machinist", standalone_mode=False, terminal_width=80)
assert "machinist.dispatch" not in sys.modules
assert "machinist.config" not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", script], text=True, capture_output=True
    )
    assert result.returncode == 0, result.stderr
    assert (
        result.stdout
        == _BaseCliRunner()
        .invoke(main, args, prog_name="machinist", terminal_width=80)
        .output
    )


def test_help_gives_complete_commands_and_supports_short_flag():
    runner = _BaseCliRunner()
    full = runner.invoke(main, ["--help"], terminal_width=80)
    assert "..." not in full.output.split("Local Tasks —", 1)[1]
    assert "machinist status T1" in full.output
    assert "machinist start --guided" in full.output
    for path in ([], ["start"], ["config", "show"]):
        short = runner.invoke(main, [*path, "-h"])
        assert short.exit_code == 0, short.output
        assert short.output == runner.invoke(main, [*path, "--help"]).output


def test_task_template_write_then_check() -> None:
    runner = CliRunner()
    with runner.isolated_filesystem():
        written = runner.invoke(main, ["task", "template", "--write"])
        checked = runner.invoke(main, ["task", "template", "--check"])

        assert written.exit_code == 0, written.output
        assert "wrote .github/ISSUE_TEMPLATE/agentmachinist-task.yml" in written.output
        assert checked.exit_code == 0, checked.output
        assert "matches" in checked.output


def test_task_lint_json_reports_live_issue_readiness(monkeypatch) -> None:
    class FakeGitHub:
        def get_issue(self, number):
            from machinist.github import Issue

            return Issue(
                number=number,
                title="Vague task",
                body="## Objective\nTBD",
                url=f"https://example.test/issues/{number}",
            )

    runner = CliRunner()
    with runner.isolated_filesystem():
        initialized = runner.invoke(main, ["init", "--no-workflows"])
        assert initialized.exit_code == 0, initialized.output
        monkeypatch.setattr(
            "machinist.cli._bound_github_client",
            lambda *args, **kwargs: FakeGitHub(),
        )
        result = runner.invoke(main, ["task", "lint", "42", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["ready"] is False
    assert {item["field"] for item in payload["errors"]} >= {
        "objective",
        "acceptance criteria",
        "verification",
    }


def test_task_new_dispatches_only_after_local_lint(monkeypatch) -> None:
    created = []
    labels = []

    class FakeGitHub:
        def create_issue(self, *, title, body):
            from machinist.github import Issue

            issue = Issue(
                number=42,
                title=title,
                body=body,
                url="https://example.test/issues/42",
            )
            created.append(issue)
            return issue

        def add_issue_label(self, number, label):
            labels.append((number, label))

    runner = CliRunner()
    input_text = (
        "\n".join(
            (
                "Make authentication failures explain the exact recovery command.",
                "- [ ] Error names the missing credential",
                "Preserve the local-first trust model.",
                "Run uv run pytest tests/test_auth.py.",
                "Found during setup testing.",
            )
        )
        + "\n"
    )
    with runner.isolated_filesystem():
        initialized = runner.invoke(main, ["init", "--no-workflows"])
        assert initialized.exit_code == 0, initialized.output
        monkeypatch.setattr(
            "machinist.cli._bound_github_client",
            lambda *args, **kwargs: FakeGitHub(),
        )
        result = runner.invoke(
            main,
            ["task", "new", "--title", "Improve recovery", "--dispatch"],
            input=input_text,
        )

    assert result.exit_code == 0, result.output
    assert len(created) == 1
    assert labels == [(42, "agent-task")]
    assert "Dispatched" in result.output


def test_report_json_reads_local_attempt_history() -> None:
    from machinist.lifecycle import Phase, TaskLifecycle

    runner = CliRunner()
    with runner.isolated_filesystem():
        initialized = runner.invoke(main, ["init", "--no-workflows"])
        assert initialized.exit_code == 0, initialized.output
        TaskLifecycle(Path(".machinist/runs")).run(42, Phase.SPEC, lambda claim: None)

        result = runner.invoke(main, ["report", "--since", "30d", "--json"])

    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["attempts"] == 1
    assert payload["by_phase"] == {"spec": {"succeeded": 1}}
    assert payload["success_rate"] == 1.0


def test_report_prints_local_result_before_export_failure(monkeypatch) -> None:
    from machinist.reporting import ReportingError

    monkeypatch.setattr(
        "machinist.cli.export_otlp",
        lambda *args, **kwargs: (_ for _ in ()).throw(ReportingError("timeout")),
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        initialized = runner.invoke(main, ["init", "--no-workflows"])
        assert initialized.exit_code == 0, initialized.output
        result = runner.invoke(
            main,
            [
                "report",
                "--since",
                "30d",
                "--otlp-endpoint",
                "https://telemetry.example.test/v1/metrics",
            ],
        )

    assert result.exit_code == 1
    assert "No Task Run attempts" in result.output
    assert "OTLP export failed: timeout" in result.output


def test_report_rejects_invalid_window_before_reading_history() -> None:
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["report", "--since", "1month"])
        history_created = Path(".machinist").exists()

    assert result.exit_code == 1
    assert "positive integer" in result.output
    assert history_created is False


def test_config_commands_validate_show_schema_and_set():
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])

        validated = runner.invoke(main, ["config", "validate", "--json"])
        shown = runner.invoke(main, ["config", "show", "--json"])
        schema = runner.invoke(main, ["config", "schema"])
        updated = runner.invoke(
            main,
            ["config", "set", "github.poll_interval_seconds", "120"],
        )

        assert validated.exit_code == 0, validated.output
        assert json.loads(validated.output)["ok"] is True
        assert json.loads(shown.output)["harness"]["spec"]["name"] == "claude-code"
        assert json.loads(schema.output)["properties"]["version"]["const"] == 1
        assert updated.exit_code == 0, updated.output
        assert load_config().github.poll_interval_seconds == 120


def test_doctor_json_is_machine_readable_even_when_readiness_fails(monkeypatch):
    from machinist.doctor import CheckLevel, DoctorCheck, DoctorReport

    monkeypatch.setattr(
        "machinist.cli.run_doctor",
        lambda *args, **kwargs: DoctorReport(
            (
                DoctorCheck(
                    CheckLevel.FAIL,
                    "Actions Spec credential",
                    "ANTHROPIC_API_KEY is missing",
                ),
            )
        ),
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["doctor", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert payload["checks"][0]["name"] == "Actions Spec credential"


def test_config_set_renders_atomic_write_failure_without_traceback(monkeypatch):
    runner = CliRunner()
    with runner.isolated_filesystem():
        initialized = runner.invoke(main, ["init", "--no-workflows"])
        assert initialized.exit_code == 0, initialized.output
        original = Path("machinist.yaml").read_text()

        def deny_replace(*args, **kwargs):
            raise PermissionError("injected replace denial")

        monkeypatch.setattr("machinist.config_cli.os.replace", deny_replace)
        result = runner.invoke(
            main,
            ["config", "set", "github.poll_interval_seconds", "120"],
        )

        assert result.exit_code != 0
        assert "Error:" in result.output
        assert "injected replace denial" in result.output
        assert "Traceback" not in result.output
        assert Path("machinist.yaml").read_text() == original


def test_config_validate_reports_machine_readable_failure():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("machinist.yaml").write_text("version: 99\n")

        result = runner.invoke(main, ["config", "validate", "--json"])

        assert result.exit_code == 1
        payload = json.loads(result.output)
        assert payload["ok"] is False
        assert payload["error"]["kind"] == "validation"


def test_config_validate_invalid_utf8_is_machine_readable():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("machinist.yaml").write_bytes(b"version: 1\n# \xff\n")

        result = runner.invoke(main, ["config", "validate", "--json"])

        assert result.exit_code == 1
        payload = json.loads(result.output)
        assert payload["ok"] is False
        assert payload["error"]["kind"] == "validation"
        assert "not valid UTF-8" in payload["error"]["message"]


def test_config_validate_duplicate_keys_is_machine_readable():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("machinist.yaml").write_text(
            "github:\n  manage_workflows: true\n  manage_workflows: false\n"
        )

        result = runner.invoke(main, ["config", "validate", "--json"])

        assert result.exit_code == 1
        payload = json.loads(result.output)
        assert payload["error"]["kind"] == "yaml"
        assert "duplicate key" in payload["error"]["message"]


@pytest.mark.parametrize(
    "repository",
    ["/repo", "owner/", "../repo", "owner/..", "owner /repo", "owner/repo.git"],
)
def test_config_validate_rejects_repository_identity_runtime_would_refuse(
    repository,
):
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("machinist.yaml").write_text(
            f"github:\n  repo: {json.dumps(repository)}\n"
        )

        result = runner.invoke(main, ["config", "validate", "--json"])

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["ok"] is False
    assert "owner/repo" in payload["error"]["message"]


def test_init_creates_config_dirs_and_workflows():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init"])

        assert result.exit_code == 0, result.output
        assert Path("machinist.yaml").is_file()
        assert Path(".machinist/specs/.gitkeep").is_file()
        assert Path(".github/workflows/machinist-approve.yml").is_file()
        assert "Spec dispatch: local" in result.output
        assert "Execute dispatch: local watcher" in result.output
        assert "Start dispatch: machinist watch" in result.output


def test_init_no_workflows_prunes_prior_managed_workflows():
    runner = CliRunner()
    with runner.isolated_filesystem():
        first = runner.invoke(main, ["init"])
        assert first.exit_code == 0, first.output
        config_path = Path("machinist.yaml")
        config_path.write_text(
            config_path.read_text().replace(
                "spec_source: local", "spec_source: github-actions"
            )
        )
        projected = runner.invoke(main, ["sync-workflows"])
        assert projected.exit_code == 0, projected.output
        managed = [
            Path(".github/workflows/machinist-spec.yml"),
            Path(".github/workflows/machinist-approve.yml"),
        ]
        assert all(path.is_file() for path in managed)

        disabled = runner.invoke(main, ["init", "--force", "--no-workflows"])

        assert disabled.exit_code == 0, disabled.output
        assert load_config().github.manage_workflows is False
        assert all(not path.exists() for path in managed)
        assert "removed .github/workflows/machinist-approve.yml" in disabled.output


@pytest.mark.parametrize("no_workflows", [False, True])
def test_init_refuses_custom_workflow_collision_before_any_mutation(no_workflows):
    runner = CliRunner()
    with runner.isolated_filesystem():
        custom = Path(".github/workflows/machinist-approve.yml")
        custom.parent.mkdir(parents=True)
        custom.write_text("name: Custom owner workflow\n")
        args = ["init"]
        if no_workflows:
            args.append("--no-workflows")

        result = runner.invoke(main, args)

        assert result.exit_code != 0
        assert "refusing to replace or remove" in result.output
        assert custom.read_text() == "name: Custom owner workflow\n"
        assert not Path("machinist.yaml").exists()
        assert not Path(".machinist").exists()
        assert not Path(".gitignore").exists()


def test_init_refuses_non_git_directory_before_writing_anything():
    runner = _BaseCliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init"])

        assert result.exit_code != 0
        assert "Git repository" in result.output
        assert not Path("machinist.yaml").exists()
        assert not Path(".machinist").exists()


def test_init_safely_serializes_yaml_significant_test_command():
    runner = CliRunner()
    with runner.isolated_filesystem():
        command = "python -c 'print(\"a: b # c\")'"
        result = runner.invoke(
            main,
            ["init", "--no-workflows", "--test-cmd", command],
        )

        assert result.exit_code == 0, result.output
        assert load_config().tests.command == command


def test_init_idempotently_ignores_runtime_state_only():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path(".gitignore").write_text("dist/\n")

        first = runner.invoke(main, ["init", "--no-workflows"])
        second = runner.invoke(main, ["init", "--no-workflows", "--force"])

        assert first.exit_code == 0, first.output
        assert second.exit_code == 0, second.output
        lines = Path(".gitignore").read_text().splitlines()
        assert lines.count("/.machinist/runs/") == 1
        assert "/.machinist/" not in lines


def test_sync_workflows_projects_configured_ci_dispatcher():
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        path = Path("machinist.yaml")
        path.write_text(
            path.read_text()
            .replace("spec_source: local", "spec_source: github-actions")
            .replace("manage_workflows: false", "manage_workflows: true")
        )

        result = runner.invoke(main, ["sync-workflows"])

        assert result.exit_code == 0, result.output
        assert Path(".github/workflows/machinist-spec.yml").is_file()


def test_sync_workflows_check_fails_on_drift():
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init"])
        approval = Path(".github/workflows/machinist-approve.yml")
        approval.write_text("drift\n")

        result = runner.invoke(main, ["sync-workflows", "--check"])

        assert result.exit_code != 0
        assert "drift" in result.output.lower()


def test_sync_labels_checks_then_applies_missing_labels(monkeypatch):
    calls = []

    class FakeGitHub:
        def __init__(self, repo=None):
            self.repo = repo

        def bind_repository(self, identity, *, hostname):
            self.repo = identity

        def label_names(self):
            return {"agent-task"}

        def ensure_label(self, name, *, color, description):
            calls.append((name, color, description))

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        monkeypatch.setattr("machinist.cli.GitHubClient", FakeGitHub)

        checked = runner.invoke(main, ["sync-labels", "--check"])
        applied = runner.invoke(main, ["sync-labels", "--apply"])

    assert checked.exit_code == 1
    assert "machinist:approved" in checked.output
    assert "--apply" in checked.output
    assert applied.exit_code == 0, applied.output
    assert [call[0] for call in calls] == ["agent-task", "machinist:approved"]


def test_init_template_round_trips_through_schema():
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init"])
        config = load_config("machinist.yaml")  # raises ConfigError if template drifts
        assert config.harness.name.value == "claude-code"


def test_init_refuses_to_overwrite_without_force():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("machinist.yaml").write_text("version: 1\n")
        result = runner.invoke(main, ["init"])

        assert result.exit_code != 0
        assert "--force" in result.output
        assert Path("machinist.yaml").read_text() == "version: 1\n"


def test_init_force_overwrites():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("machinist.yaml").write_text("version: 1\n")
        result = runner.invoke(main, ["init", "--force"])

        assert result.exit_code == 0
        assert "harness" in Path("machinist.yaml").read_text()


def test_init_force_rejects_config_symlink_without_clobbering_target(tmp_path):
    runner = CliRunner()
    with runner.isolated_filesystem():
        outside = tmp_path / "outside-machinist.yaml"
        outside.write_text("external: keep\n")
        Path("machinist.yaml").symlink_to(outside)

        result = runner.invoke(main, ["init", "--force", "--no-workflows"])

        assert result.exit_code != 0
        assert "symbolic link" in result.output
        assert outside.read_text() == "external: keep\n"
        assert not Path(".machinist").exists()


def test_init_rejects_gitignore_symlink_before_any_setup_write(tmp_path):
    runner = CliRunner()
    with runner.isolated_filesystem():
        outside = tmp_path / "outside-gitignore"
        outside.write_text("keep-me\n")
        Path(".gitignore").symlink_to(outside)

        result = runner.invoke(main, ["init", "--no-workflows"])

        assert result.exit_code != 0
        assert "symbolic link" in result.output
        assert outside.read_text() == "keep-me\n"
        assert not Path("machinist.yaml").exists()


def test_init_rejects_oversized_gitignore_before_any_setup_write():
    runner = CliRunner()
    with runner.isolated_filesystem():
        with Path(".gitignore").open("wb") as stream:
            stream.truncate(1024 * 1024 + 1)

        result = runner.invoke(main, ["init", "--no-workflows"])

        assert result.exit_code != 0
        assert "exceeds" in result.output
        assert not Path("machinist.yaml").exists()
        assert not Path(".machinist").exists()


@pytest.mark.parametrize("symlink_parent", [True, False])
def test_init_rejects_symlinked_spec_parent_or_gitkeep(tmp_path, symlink_parent):
    runner = CliRunner()
    with runner.isolated_filesystem():
        outside = tmp_path / "outside-specs"
        outside.mkdir()
        if symlink_parent:
            Path(".machinist").symlink_to(outside, target_is_directory=True)
        else:
            Path(".machinist/specs").mkdir(parents=True)
            external_file = outside / "gitkeep"
            external_file.write_text("keep\n")
            Path(".machinist/specs/.gitkeep").symlink_to(external_file)

        result = runner.invoke(main, ["init", "--no-workflows"])

        assert result.exit_code != 0
        assert "link" in result.output.lower()
        assert not Path("machinist.yaml").exists()
        if not symlink_parent:
            assert (outside / "gitkeep").read_text() == "keep\n"


def test_init_rejects_symlinked_workflow_parent_before_any_setup_write(tmp_path):
    runner = CliRunner()
    with runner.isolated_filesystem():
        outside = tmp_path / "outside-github"
        outside.mkdir()
        Path(".github").symlink_to(outside, target_is_directory=True)

        result = runner.invoke(main, ["init"])

        assert result.exit_code != 0
        assert "symlink" in result.output.lower()
        assert list(outside.iterdir()) == []
        assert not Path("machinist.yaml").exists()


def test_init_rejects_non_regular_config_target():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("machinist.yaml").mkdir()

        result = runner.invoke(main, ["init", "--force", "--no-workflows"])

        assert result.exit_code != 0
        assert "not a regular file" in result.output


def test_init_ensures_pipeline_labels(monkeypatch):
    ensured = []

    class FakeGitHub:
        def __init__(self, repo=None):
            pass

        def ensure_label(self, name, *, color, description):
            ensured.append(name)

    monkeypatch.setattr("machinist.cli.GitHubClient", FakeGitHub)

    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init", "--no-workflows"])

        assert result.exit_code == 0, result.output
        assert ensured == ["agent-task", "machinist:approved"]


def test_init_survives_label_creation_failure(monkeypatch):
    from machinist.github import GitHubError

    class FailingGitHub:
        def __init__(self, repo=None):
            pass

        def ensure_label(self, name, *, color, description):
            raise GitHubError("no git remotes found")

    monkeypatch.setattr("machinist.cli.GitHubClient", FailingGitHub)

    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init", "--no-workflows"])

        assert result.exit_code == 0, result.output
        assert "could not create" in result.output


def test_init_no_workflows_still_installs_task_template() -> None:
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init", "--no-workflows"])

        assert result.exit_code == 0
        assert Path(".github/ISSUE_TEMPLATE/agentmachinist-task.yml").is_file()
        assert not Path(".github/workflows").exists()


def test_watch_without_config_points_at_init():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["watch", "--once"])

        assert result.exit_code != 0
        assert "machinist init" in result.output


def test_watch_once_prints_dispatch_events(monkeypatch):
    events = WatchResult(
        events=(
            "spec: issue #7 → draft PR #97 (https://github.com/x/y/pull/97)",
            "error: execute for issue #8 failed: boom",
        ),
        failures=(WatchFailure("execute", 8, "execute for issue #8 failed: boom"),),
    )
    monkeypatch.setattr("machinist.cli.watch_once", lambda *args, **kwargs: events)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["watch", "--once"])

        assert result.exit_code != 0
        assert "issue #7" in result.output
        assert "failed: boom" in result.output
        assert "dispatch" in result.output.lower()


@pytest.mark.parametrize("once", [True, False])
def test_foreground_watcher_shows_the_next_approval_command(monkeypatch, once):
    from types import SimpleNamespace

    pr = PullRequest(
        97, "Spec", "https://github.com/x/y/pull/97", "agent/issue-7", True
    )
    monkeypatch.setattr(
        "machinist.cli._task_dispatcher",
        lambda *a, **kw: SimpleNamespace(run_spec=lambda number: pr),
    )
    monkeypatch.setattr("machinist.cli._deliver_notification", lambda *a, **kw: None)
    monkeypatch.setattr("machinist.cli.time.sleep", lambda seconds: None)
    calls = []

    def poll(*args, run_spec, **kwargs):
        if calls:
            raise KeyboardInterrupt
        calls.append(run_spec(7))
        return WatchResult(events=("spec: issue #7 ready",))

    monkeypatch.setattr("machinist.cli.watch_once", poll)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["watch"] + (["--once"] if once else []))

    assert result.exit_code == 0, result.output
    assert calls == [pr]
    assert ("machinist approve --issue 7" in result.output) is once


def test_explain_accounts_for_an_approval_request_before_its_label_arrives(monkeypatch):
    from types import SimpleNamespace

    pr = PullRequest(
        18, "Spec", "https://github.com/x/y/pull/18", "agent/issue-42", True
    )
    github = SimpleNamespace(
        issues_with_label=lambda label: [],
        open_machinist_prs=lambda prefix: [pr],
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        monkeypatch.setattr(
            "machinist.cli._bound_github_client", lambda *a, **kw: github
        )
        result = runner.invoke(main, ["explain", "42"])
        structured = runner.invoke(main, ["explain", "42", "--json"])

    assert result.exit_code == 0, result.output
    assert "awaiting approval" in result.output
    assert "already requested Approval" in result.output
    assert "wait for the workflow" in result.output
    assert "machinist explain 42" in result.output
    assert json.loads(structured.output)["state"] == "awaiting approval"


def test_watch_once_wires_notifier_with_watch_title(monkeypatch):
    from machinist.notify import NotificationResult, NotificationStatus

    notified = []

    def fake_notify(config, event, title, message, **kwargs):
        notified.append((event.value, title, message))
        return NotificationResult(
            NotificationStatus.DELIVERED,
            "desktop",
            event.value,
            "test-key",
        )

    monkeypatch.setattr("machinist.cli.notify_event", fake_notify)

    def fake_watch_once(
        config,
        github,
        *,
        run_spec,
        run_execute,
        run_review,
        state,
        notify,
        notify_stale,
        max_tasks,
        admit,
        lifecycle,
    ):
        assert lifecycle.runs_dir == Path.cwd() / ".machinist/runs"
        notify("spec for issue #7 failed: boom")
        return WatchResult()

    monkeypatch.setattr("machinist.cli.watch_once", fake_watch_once)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["watch", "--once"])

        assert result.exit_code == 0, result.output
        assert notified == [
            (
                "failure",
                "Machinist task failed",
                "spec for issue #7 failed: boom",
            )
        ]


def test_two_fresh_watch_invocations_dedupe_the_same_stale_approval(monkeypatch):
    from machinist.notify import NotificationResult, NotificationStatus

    notified = []

    def fake_notify(config, event, title, message, **kwargs):
        notified.append((event.value, title, message, kwargs["dedupe_key"]))
        return NotificationResult(
            NotificationStatus.DELIVERED,
            "desktop",
            event.value,
            kwargs["dedupe_key"],
        )

    def fake_watch_once(
        config,
        github,
        *,
        run_spec,
        run_execute,
        run_review,
        state,
        notify,
        notify_stale,
        max_tasks,
        admit,
        lifecycle,
    ):
        notify_stale(42, "PR #57 approval is stale")
        return WatchResult()

    monkeypatch.setattr("machinist.cli.notify_event", fake_notify)
    monkeypatch.setattr("machinist.cli.watch_once", fake_watch_once)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        first = runner.invoke(main, ["watch", "--once"])
        second = runner.invoke(main, ["watch", "--once"])

        assert first.exit_code == 0, first.output
        assert second.exit_code == 0, second.output
        assert len(notified) == 1
        assert notified[0][:3] == (
            "approval_stale",
            "Machinist approval stale",
            "PR #57 approval is stale",
        )


def test_watch_once_with_empty_pipeline_says_so(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.watch_once", lambda *args, **kwargs: WatchResult()
    )

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["watch", "--once"])

        assert result.exit_code == 0
        assert "nothing to do" in result.output.lower()


def test_watch_once_always_explains_fully_deferred_work(monkeypatch):
    from machinist.phases.status import StatusRow
    from machinist.phases.watch import WatchResult, WatchTask

    task = WatchTask(
        "execute",
        42,
        StatusRow(
            kind="pr",
            number=57,
            title="Spec",
            state="approved",
            url="https://github.com/x/y/pull/57",
            issue_number=42,
        ),
    )

    def fake_watch_once(*args, **kwargs):
        # Populate the same reason map the real admission callback owns.
        assert kwargs["admit"](task) is False
        return WatchResult(deferred=(task,))

    monkeypatch.setattr("machinist.cli.watch_once", fake_watch_once)
    monkeypatch.setattr(
        "machinist.cli.QueueControl.admission",
        lambda self, task: type(
            "Decision",
            (),
            {"__bool__": lambda self: False, "reason": "queue paused for maintenance"},
        )(),
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["watch", "--once"])

    assert result.exit_code == 0, result.output
    assert (
        "deferred: execute for issue #42: queue paused for maintenance" in result.output
    )
    assert "Pass summary: 0 dispatched, 1 deferred" in result.output
    assert "Nothing to do" not in result.output


def test_watch_spec_dispatch_wires_durable_cancellation_check(monkeypatch):
    from machinist.github import DraftPR

    seen = []

    def fake_run_spec_phase(*args, cancel_check, **kwargs):
        seen.append(callable(cancel_check))
        return DraftPR(number=57, url="https://github.com/x/y/pull/57")

    def fake_watch_once(*args, run_spec, **kwargs):
        run_spec(42)
        return WatchResult(events=("spec dispatched",))

    monkeypatch.setattr("machinist.cli.run_spec_phase", fake_run_spec_phase)
    monkeypatch.setattr("machinist.cli.watch_once", fake_watch_once)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["watch", "--once"])

    assert result.exit_code == 0, result.output
    assert seen == [True]


def test_watch_rejects_interval_below_rate_safe_minimum():
    result = CliRunner().invoke(main, ["watch", "--once", "--interval", "9"])

    assert result.exit_code != 0
    assert "range" in result.output.lower()


def test_watch_dry_run_lists_tasks_without_dispatching(monkeypatch):
    from machinist.phases.status import StatusRow
    from machinist.phases.watch import WatchTask

    seen = {}

    def fake_plan_watch_tasks(config, github, *, lifecycle):
        seen["runs_dir"] = lifecycle.runs_dir
        return (
            WatchTask(
                "execute",
                42,
                StatusRow(
                    kind="pr",
                    number=57,
                    title="Spec",
                    state="approved",
                    url="https://github.com/x/y/pull/57",
                    issue_number=42,
                ),
            ),
        )

    monkeypatch.setattr("machinist.cli.plan_watch_tasks", fake_plan_watch_tasks)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["watch", "--dry-run"])

        assert result.exit_code == 0, result.output
        assert "eligible: execute issue #42" in result.output
        assert seen["runs_dir"] == Path.cwd() / ".machinist/runs"
        assert not Path(".machinist/runs").exists()


def test_watch_dry_run_renders_corrupt_cancellation_without_traceback(monkeypatch):
    from machinist.phases.status import StatusRow
    from machinist.phases.watch import WatchTask

    task = WatchTask(
        "spec",
        42,
        StatusRow(
            kind="issue",
            number=42,
            title="Unsafe cancellation marker",
            state="awaiting spec",
            url="https://github.com/x/y/issues/42",
            issue_number=42,
        ),
    )
    monkeypatch.setattr(
        "machinist.cli.plan_watch_tasks",
        lambda config, github, *, lifecycle: (task,),
    )

    runner = CliRunner()
    with runner.isolated_filesystem():
        initialized = runner.invoke(main, ["init", "--no-workflows"])
        assert initialized.exit_code == 0, initialized.output
        marker = Path(".machinist/runs/cancellations/issue-42.json")
        marker.parent.mkdir(parents=True)
        marker.write_text("{not valid json")

        result = runner.invoke(main, ["watch", "--dry-run"])

        assert result.exit_code != 0
        assert "Error:" in result.output
        assert "cancellation marker" in result.output
        assert "corrupt" in result.output
        assert "Traceback" not in result.output


def test_queue_commands_pause_defer_show_resume_and_allow():
    runner = CliRunner()
    with runner.isolated_filesystem():
        paused = runner.invoke(main, ["queue", "pause", "--reason", "on battery"])
        deferred = runner.invoke(
            main,
            ["queue", "defer", "42", "--reason", "waiting for review"],
        )
        shown = runner.invoke(main, ["queue", "show", "--json"])

        assert paused.exit_code == 0, paused.output
        assert deferred.exit_code == 0, deferred.output
        state = json.loads(shown.output)
        assert state["paused"] is True
        assert state["deferred"]["42"]["reason"] == "waiting for review"

        resumed = runner.invoke(main, ["queue", "resume"])
        allowed = runner.invoke(main, ["queue", "allow", "42"])
        final = json.loads(runner.invoke(main, ["queue", "show", "--json"]).output)

        assert resumed.exit_code == 0
        assert allowed.exit_code == 0
        assert final["paused"] is False
        assert final["deferred"] == {}


def test_queue_write_error_is_rendered_without_traceback(monkeypatch):
    def deny_replace(*args, **kwargs):
        raise PermissionError("injected replace denial")

    monkeypatch.setattr("machinist.queue_control.os.replace", deny_replace)

    result = CliRunner().invoke(main, ["queue", "pause"])

    assert result.exit_code != 0
    assert "Error:" in result.output
    assert "injected replace denial" in result.output
    assert "Traceback" not in result.output


@pytest.mark.parametrize(
    "arguments",
    [
        ["queue", "pause", "--reason", "safety check"],
        ["queue", "show"],
        ["cancel", "42"],
        ["runs"],
        ["watch", "--dry-run"],
    ],
)
def test_runtime_commands_render_symlink_rejections_without_tracebacks(
    tmp_path, monkeypatch, arguments
):
    repo = tmp_path / "repo"
    outside = tmp_path / "outside"
    repo.mkdir()
    outside.mkdir()
    monkeypatch.chdir(repo)
    subprocess.run(
        ["git", "init", "-q", "-b", "main"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/x/y.git"],
        check=True,
        capture_output=True,
        text=True,
    )
    runner = CliRunner()
    initialized = runner.invoke(main, ["init", "--no-workflows"])
    assert initialized.exit_code == 0, initialized.output
    runs = repo / ".machinist" / "runs"
    runs.parent.mkdir(parents=True, exist_ok=True)
    runs.symlink_to(outside, target_is_directory=True)

    result = runner.invoke(main, arguments)

    assert result.exit_code != 0
    assert "Error:" in result.output
    assert "symlink component" in result.output
    assert "Traceback" not in result.output
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "arguments",
    [
        ["status", "--local"],
        ["inspect", "42", "--offline"],
    ],
)
def test_runtime_reports_render_nested_history_symlink_rejections(
    tmp_path, monkeypatch, arguments
):
    repo = tmp_path / "repo"
    outside = tmp_path / "outside-history"
    repo.mkdir()
    outside.mkdir()
    monkeypatch.chdir(repo)
    subprocess.run(
        ["git", "init", "-q", "-b", "main"],
        check=True,
        capture_output=True,
        text=True,
    )
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/x/y.git"],
        check=True,
        capture_output=True,
        text=True,
    )
    runner = CliRunner()
    initialized = runner.invoke(main, ["init", "--no-workflows"])
    assert initialized.exit_code == 0, initialized.output
    runs = repo / ".machinist" / "runs"
    runs.mkdir(parents=True)
    (runs / "history").symlink_to(outside, target_is_directory=True)

    result = runner.invoke(main, arguments)

    assert result.exit_code != 0
    assert "Error:" in result.output
    assert "symlink component" in result.output
    assert "Traceback" not in result.output
    assert list(outside.iterdir()) == []


def test_run_without_config_points_at_init():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["run", "42"])

        assert result.exit_code != 0
        assert "machinist init" in result.output


def test_run_wires_config_and_reports_ready_pr(monkeypatch):
    from machinist.github import PullRequest

    seen = {}

    def fake_run_execute_phase(
        issue_number,
        config,
        *,
        github,
        harness,
        workspace,
        test_runner,
        force,
        claim,
        resume,
        feedback,
        cancel_check,
    ):
        seen["issue"] = issue_number
        seen["harness"] = harness.name
        seen["force"] = force
        seen["resume"] = resume
        assert callable(cancel_check)
        return PullRequest(
            number=57,
            title="Spec: Add dark mode (#42)",
            url="https://github.com/x/y/pull/57",
            branch="agent/issue-42",
            is_draft=False,
            labels=["machinist:approved"],
        )

    monkeypatch.setattr("machinist.cli.run_execute_phase", fake_run_execute_phase)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["run", "42"])

        assert result.exit_code == 0, result.output
        assert seen == {
            "issue": 42,
            "harness": "claude-code",
            "force": False,
            "resume": False,
        }
        assert "pull/57" in result.output
        assert "independent review is pending" in result.output.lower()
        assert "machinist review 42" in result.output


def test_run_renders_machinist_errors_without_traceback(monkeypatch):
    from machinist.phases.execute import ExecutePhaseError

    def failing(*args, **kwargs):
        raise ExecutePhaseError("PR #57 is not approved")

    monkeypatch.setattr("machinist.cli.run_execute_phase", failing)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["run", "42"])

        assert result.exit_code != 0
        assert "not approved" in result.output
        assert "Traceback" not in result.output


def test_amend_repeats_successful_execute_with_explicit_feedback(monkeypatch):
    from machinist.github import PullRequest
    from machinist.lifecycle import Phase, TaskLifecycle

    seen = {}

    def fake_execute(issue_number, config, **kwargs):
        seen.update(
            issue=issue_number,
            force=kwargs["force"],
            resume=kwargs["resume"],
            feedback=kwargs["feedback"],
            attempt=kwargs["claim"].attempt,
        )
        return PullRequest(
            number=57,
            title="Task",
            url="https://github.com/x/y/pull/57",
            branch="agent/issue-42",
            is_draft=False,
        )

    monkeypatch.setattr("machinist.cli.run_execute_phase", fake_execute)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        TaskLifecycle(Path(".machinist/runs")).run(
            42,
            Phase.EXECUTE,
            lambda claim: PullRequest(
                number=57,
                title="Task",
                url="https://github.com/x/y/pull/57",
                branch="agent/issue-42",
                is_draft=False,
            ),
        )

        result = runner.invoke(
            main,
            ["amend", "42", "--feedback", "Keep the public API stable."],
        )

        assert result.exit_code == 0, result.output
        assert seen == {
            "issue": 42,
            "force": True,
            "resume": False,
            "feedback": "Keep the public API stable.",
            "attempt": 2,
        }


@pytest.mark.parametrize("from_file", [False, True])
def test_amend_rejects_whitespace_feedback_before_claim(from_file):
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        arguments = ["amend", "42"]
        if from_file:
            path = Path("feedback.txt")
            path.write_text("  \n\t  ")
            arguments += ["--feedback-file", str(path)]
        else:
            arguments += ["--feedback", "   "]

        result = runner.invoke(main, arguments)

        assert result.exit_code == 2
        assert "non-whitespace" in result.output
        assert not Path(".machinist/runs").exists()


def test_amend_rejects_oversized_feedback_file_before_reading_or_claim():
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        path = Path("feedback.txt")
        with path.open("wb") as stream:
            stream.truncate(200_001)

        result = runner.invoke(main, ["amend", "42", "--feedback-file", str(path)])

        assert result.exit_code == 2
        assert "feedback file is too large" in result.output
        assert not Path(".machinist/runs").exists()


def test_amend_rejects_feedback_file_symlink_without_disclosure(tmp_path):
    outside = tmp_path / "outside-feedback.txt"
    outside.write_text("secret review context")
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        path = Path("feedback.txt")
        path.symlink_to(outside)

        result = runner.invoke(main, ["amend", "42", "--feedback-file", str(path)])

        assert result.exit_code != 0
        assert "could not safely read" in result.output
        assert "secret review context" not in result.output
        assert not Path(".machinist/runs").exists()


def test_status_without_any_configuration_points_at_start():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["status"])

        assert result.exit_code == 0, result.output
        assert "No local Tasks" in result.output
        assert "machinist start" in result.output
        assert "machinist onboard" in result.output


@pytest.mark.parametrize(
    "arguments", [["status", "--json"], ["status", "--json", "--watch"]]
)
def test_status_json_without_any_configuration_is_json(arguments):
    runner = CliRunner()
    with runner.isolated_filesystem():
        subprocess.run(["git", "init", "-q"], check=True)
        result = runner.invoke(main, arguments)

        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == {"configured": False, "tasks": []}


def test_status_renders_rows(monkeypatch):
    from machinist.phases.status import StatusRow

    rows = [
        StatusRow(
            kind="issue",
            number=3,
            title="Fix frobnicator",
            state="awaiting spec",
            url="https://github.com/x/y/issues/3",
        ),
        StatusRow(
            kind="pr",
            number=57,
            title="Spec: Add dark mode (#42)",
            state="awaiting approval",
            url="https://github.com/x/y/pull/57",
            issue_number=42,
        ),
    ]
    monkeypatch.setattr(
        "machinist.cli.pipeline_status", lambda config, github, **kwargs: rows
    )

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["status"])

        assert result.exit_code == 0, result.output
        assert "#3" in result.output and "awaiting spec" in result.output
        assert "#57" in result.output and "awaiting approval" in result.output
        assert "issue #42" in result.output
        assert "machinist approve --issue 42" in result.output
        assert "Spec: Add dark mode (#42)" in result.output


def test_status_with_no_activity_says_so(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.pipeline_status", lambda config, github, **kwargs: []
    )

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["status"])

        assert result.exit_code == 0
        assert "no machinist activity" in result.output.lower()


def test_status_with_no_remote_rows_still_surfaces_local_failure(monkeypatch):
    from machinist.lifecycle import Phase, TaskLifecycle

    monkeypatch.setattr(
        "machinist.cli.pipeline_status", lambda config, github, **kwargs: []
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        with pytest.raises(RuntimeError):
            lifecycle.run(
                42,
                Phase.EXECUTE,
                lambda claim: (_ for _ in ()).throw(RuntimeError("gate failed")),
            )

        result = runner.invoke(main, ["status"])

    assert result.exit_code == 0, result.output
    assert "No open GitHub pipeline items" in result.output
    assert "#42 execute failed" in result.output
    assert "machinist retry 42 --phase execute" in result.output


def test_status_local_recovers_without_a_config_file():
    from machinist.lifecycle import Phase, TaskLifecycle

    runner = CliRunner()
    with runner.isolated_filesystem():
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        with pytest.raises(RuntimeError):
            lifecycle.run(
                7,
                Phase.SPEC,
                lambda claim: (_ for _ in ()).throw(RuntimeError("spec failed")),
            )

        result = runner.invoke(main, ["status", "--local"])

    assert result.exit_code == 0, result.output
    assert "#7 spec failed" in result.output
    assert "machinist retry 7 --phase spec" in result.output


def test_portfolio_repo_commands_and_status_all_json():
    from machinist.lifecycle import Phase, TaskLifecycle

    runner = CliRunner()
    with runner.isolated_filesystem():
        registry = Path("portfolio.json").resolve()
        TaskLifecycle(Path(".machinist/runs")).run(7, Phase.SPEC, lambda claim: None)

        added = runner.invoke(
            main,
            ["repo", "add", ".", "--registry", str(registry)],
        )
        listed = runner.invoke(
            main,
            ["repo", "list", "--json", "--registry", str(registry)],
        )
        all_status = runner.invoke(
            main,
            ["status", "--all", "--json", "--registry", str(registry)],
        )

        assert added.exit_code == 0, added.output
        assert json.loads(listed.output)["repositories"] == [str(Path.cwd())]
        payload = json.loads(all_status.output)
        assert payload["repositories"][0]["report"]["current"][0]["issue"] == 7


def _init_git_repo_with_commit(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    for key, value in (
        ("user.name", "Test Operator"),
        ("user.email", "test@example.invalid"),
        ("user.useConfigOnly", "true"),
        ("maintenance.auto", "false"),
    ):
        subprocess.run(["git", "-C", str(path), "config", key, value], check=True)
    (path / "README.md").write_text("hello\n")
    subprocess.run(["git", "-C", str(path), "add", "README.md"], check=True)
    subprocess.run(["git", "-C", str(path), "commit", "-q", "-m", "init"], check=True)
    return subprocess.run(
        ["git", "-C", str(path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _write_local_config(repo: Path, workshops: Path) -> Path:
    config_path = repo / ".machinist" / "runs" / "local" / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        "version: 1\n"
        "harness:\n"
        "  name: codex\n"
        "tests:\n"
        "  command: pytest\n"
        "workspace:\n"
        f"  root: {workshops}\n"
        "review:\n"
        "  enabled: true\n"
        "github:\n"
        "  spec_source: local\n"
        "  manage_workflows: false\n"
    )
    return config_path


def test_status_local_json_unconfigured_repo_without_legacy_runs():
    runner = CliRunner()
    with runner.isolated_filesystem():
        subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
        result = runner.invoke(main, ["status", "--local", "--json"])

        assert result.exit_code == 0, result.output
        assert json.loads(result.output) == {"configured": False, "tasks": []}


def test_status_local_fails_closed_for_file_or_unreadable_legacy_runs(monkeypatch):
    import os

    from machinist.cli import _has_legacy_runs

    runner = CliRunner()
    with runner.isolated_filesystem():
        subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
        runs = Path(".machinist/runs")
        runs.parent.mkdir(parents=True, exist_ok=True)
        runs.write_text("not a directory")

        assert _has_legacy_runs(Path.cwd()) is True
        file_result = runner.invoke(main, ["status", "--local", "--json"])
        assert file_result.exit_code != 0
        assert '"configured": false' not in file_result.output.lower()
        assert "Traceback" not in file_result.output

    with runner.isolated_filesystem():
        subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
        runs = Path(".machinist/runs")
        runs.mkdir(parents=True, exist_ok=True)
        real_iterdir = Path.iterdir

        def deny_runs(self: Path):
            if self.resolve() == runs.resolve():
                raise PermissionError("permission denied")
            return real_iterdir(self)

        monkeypatch.setattr(Path, "iterdir", deny_runs)
        assert _has_legacy_runs(Path.cwd()) is True
        unreadable_result = runner.invoke(main, ["status", "--local", "--json"])
        assert '"configured": false' not in unreadable_result.output.lower()
        assert "Traceback" not in unreadable_result.output

        if os.geteuid() != 0:
            monkeypatch.undo()
            runs.chmod(0o000)
            try:
                chmod_result = runner.invoke(main, ["status", "--local", "--json"])
                assert chmod_result.exit_code != 0
                assert '"configured": false' not in chmod_result.output.lower()
                assert "Traceback" not in chmod_result.output
            finally:
                runs.chmod(0o700)


def test_status_all_json_and_text_includes_local_tasks_and_isolates_local_error(
    tmp_path,
):
    from machinist.lifecycle import Phase, TaskLifecycle
    from machinist.local_tasks import LocalTaskStore

    healthy_repo = tmp_path / "alpha-local"
    broken_repo = tmp_path / "beta-corrupt-local"
    workshops = tmp_path / "workshops"
    head_sha = _init_git_repo_with_commit(healthy_repo)
    _init_git_repo_with_commit(broken_repo)
    _write_local_config(healthy_repo, workshops)
    LocalTaskStore(healthy_repo).create(
        "Ship parity",
        "Add portfolio local status.",
        base_branch="main",
        base_sha=head_sha,
        branch_prefix="machinist/",
    )

    TaskLifecycle(broken_repo / ".machinist" / "runs").run(
        9, Phase.SPEC, lambda claim: None
    )
    corrupt_config = broken_repo / ".machinist" / "runs" / "local" / "config.yaml"
    corrupt_config.parent.mkdir(parents=True, exist_ok=True)
    corrupt_config.write_text(":\n  - [not valid yaml\n")

    registry = tmp_path / "portfolio.json"
    runner = CliRunner()
    for repo in (healthy_repo, broken_repo):
        added = runner.invoke(
            main, ["repo", "add", str(repo), "--registry", str(registry)]
        )
        assert added.exit_code == 0, added.output

    json_result = runner.invoke(
        main, ["status", "--all", "--json", "--registry", str(registry)]
    )
    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.output)
    by_path = {entry["path"]: entry for entry in payload["repositories"]}

    alpha = by_path[str(healthy_repo.resolve())]
    assert alpha["ok"] is True
    assert alpha["error"] is None
    assert alpha["local_configured"] is True
    assert alpha["local_error"] is None
    assert len(alpha["local_tasks"]) == 1
    task_row = alpha["local_tasks"][0]
    assert set(task_row) == {"id", "title", "state", "next_action", "risk_tier"}
    assert task_row["id"] == "T1"
    assert task_row["title"] == "Ship parity"
    assert isinstance(task_row["state"], str) and task_row["state"]
    assert isinstance(task_row["next_action"], str) and task_row["next_action"]
    assert task_row["risk_tier"] is None

    beta = by_path[str(broken_repo.resolve())]
    assert beta["ok"] is False
    assert beta["error"] is None
    assert beta["report"]["current"][0]["issue"] == 9
    assert beta["local_configured"] is True
    assert beta["local_tasks"] == []
    assert isinstance(beta["local_error"], str) and beta["local_error"]

    text_result = runner.invoke(main, ["status", "--all", "--registry", str(registry)])
    assert text_result.exit_code == 0, text_result.output
    assert str(healthy_repo.resolve()) in text_result.output
    assert "T1" in text_result.output
    assert "Ship parity" in text_result.output
    assert str(broken_repo.resolve()) in text_result.output
    assert "#9 spec succeeded" in text_result.output
    assert "local unavailable:" in text_result.output


@pytest.mark.parametrize("invalid_utf8", [False, True])
def test_service_install_renders_config_errors_without_traceback(
    monkeypatch, invalid_utf8
):
    monkeypatch.setattr("machinist.cli.sys.platform", "darwin")
    runner = CliRunner()
    with runner.isolated_filesystem():
        if invalid_utf8:
            Path("machinist.yaml").write_bytes(b"version: 1\n# \xff\n")

        result = runner.invoke(main, ["service", "install"])

        assert result.exit_code != 0
        assert "machinist.yaml" in result.output
        assert "Traceback" not in result.output


def test_service_commands_manage_launchd_and_show_bounded_logs(monkeypatch):
    from machinist.service import ServiceStatus

    calls = []

    class FakeService:
        label = "io.github.test.machinist"
        plist_path = Path("service.plist")
        logs_dir = Path(".machinist/service")
        log_paths = (
            logs_dir / "watch.stdout.log",
            logs_dir / "watch.stderr.log",
        )

        def stop(self):
            calls.append("stop")

        def install(self):
            calls.append("install")
            return self.plist_path

        def bootstrap(self):
            calls.append("bootstrap")

        def start(self):
            calls.append("start")

        def restart(self):
            calls.append("restart")

        def status(self):
            calls.append("status")
            return ServiceStatus(self.label, True, True, 0, "loaded")

        def uninstall(self):
            calls.append("uninstall")
            return True

    service = FakeService()
    monkeypatch.setattr("machinist.cli._launchd_service", lambda **_: service)

    runner = CliRunner()
    with runner.isolated_filesystem():
        service.logs_dir.mkdir(parents=True)
        service.log_paths[0].write_text("old\nnew\n")

        installed = runner.invoke(main, ["service", "install"])
        started = runner.invoke(main, ["service", "start"])
        restarted = runner.invoke(main, ["service", "restart"])
        stopped = runner.invoke(main, ["service", "stop"])
        status = runner.invoke(main, ["service", "status", "--json"])
        logs = runner.invoke(main, ["service", "logs", "--lines", "1"])
        uninstalled = runner.invoke(main, ["service", "uninstall"])

        assert installed.exit_code == 0, installed.output
        assert started.exit_code == 0, started.output
        assert restarted.exit_code == 0, restarted.output
        assert stopped.exit_code == 0, stopped.output
        assert json.loads(status.output)["loaded"] is True
        assert "new" in logs.output and "old" not in logs.output
        assert "(no log yet)" in logs.output
        assert uninstalled.exit_code == 0, uninstalled.output
        assert calls == [
            "stop",
            "install",
            "bootstrap",
            "start",
            "status",
            "start",
            "status",
            "restart",
            "stop",
            "status",
            "uninstall",
        ]


def test_service_logs_bounds_a_large_single_line(monkeypatch):
    from machinist.service import (
        LOG_TAIL_OUTPUT_LIMIT_BYTES,
        LOG_TAIL_TRUNCATION_MARKER,
    )

    class FakeService:
        logs_dir = Path(".machinist/runs/service")
        log_paths = (
            logs_dir / "watch.stdout.log",
            logs_dir / "watch.stderr.log",
        )

    monkeypatch.setattr(
        "machinist.cli._launchd_service",
        lambda: FakeService(),
    )

    runner = CliRunner()
    with runner.isolated_filesystem():
        FakeService.logs_dir.mkdir(parents=True)
        FakeService.log_paths[0].write_bytes(b"x" * (1024 * 1024) + b"tail")

        result = runner.invoke(main, ["service", "logs", "--lines", "1"])

        assert result.exit_code == 0, result.output
        assert LOG_TAIL_TRUNCATION_MARKER in result.output
        assert result.output.rstrip().endswith("(no log yet)")
        assert "tail" in result.output
        assert len(result.output.encode("utf-8")) < LOG_TAIL_OUTPUT_LIMIT_BYTES + 512


def test_service_start_reloads_an_installed_but_stopped_agent(monkeypatch):
    from machinist.service import ServiceStatus

    calls = []

    class StoppedService:
        label = "io.github.test.machinist"
        plist_path = Path("service.plist")

        def status(self):
            calls.append("status")
            return ServiceStatus(self.label, True, False, 113, error="not loaded")

        def bootstrap(self):
            calls.append("bootstrap")

        def start(self):
            calls.append("start")

    monkeypatch.setattr(
        "machinist.cli._launchd_service",
        lambda: StoppedService(),
    )

    result = CliRunner().invoke(main, ["service", "start"])

    assert result.exit_code == 0, result.output
    assert calls == ["status", "bootstrap", "start"]


def test_service_stop_refuses_active_claim_without_explicit_force(monkeypatch):
    calls = []

    class ActiveService:
        label = "io.github.test.machinist"

        def stop(self):
            calls.append("stop")

    monkeypatch.setattr("machinist.cli._launchd_service", lambda: ActiveService())
    monkeypatch.setattr(
        "machinist.cli._active_task_runs",
        lambda: [
            {
                "issue": 42,
                "phase": "execute",
                "attempt": 2,
                "stage": "verification 1/3",
            }
        ],
    )
    runner = CliRunner()

    refused = runner.invoke(main, ["service", "stop"])
    forced = runner.invoke(main, ["service", "stop", "--force"])

    assert refused.exit_code != 0
    assert "issue #42 execute attempt 2" in refused.output
    assert "--force" in refused.output
    assert forced.exit_code == 0, forced.output
    assert calls == ["stop"]


def test_service_recovery_commands_need_neither_config_nor_current_path(monkeypatch):
    from machinist.service import ServiceStatus

    managed = []

    class RecoveryService:
        def __init__(self, root):
            self.root = root
            self.label = "io.github.test.recovery"
            self.plist_path = root / "service.plist"
            self.logs_dir = root / ".machinist" / "runs" / "service"
            self.log_paths = (
                self.logs_dir / "watch.stdout.log",
                self.logs_dir / "watch.stderr.log",
            )
            self.calls = []

        @classmethod
        def for_management(cls, root):
            service = cls(root)
            managed.append(service)
            return service

        def status(self):
            self.calls.append("status")
            return ServiceStatus(self.label, True, True, 0, "loaded")

        def start(self):
            self.calls.append("start")

        def restart(self):
            self.calls.append("restart")

        def stop(self):
            self.calls.append("stop")

        def uninstall(self):
            self.calls.append("uninstall")
            return True

    def config_must_not_be_loaded(*args, **kwargs):
        raise AssertionError("management commands must not load machinist.yaml")

    monkeypatch.setattr("machinist.cli.sys.platform", "darwin")
    monkeypatch.setattr("machinist.cli._repository_root", lambda cwd: cwd.resolve())
    monkeypatch.setattr("machinist.cli.LaunchdService", RecoveryService)
    monkeypatch.setattr("machinist.cli.load_config", config_must_not_be_loaded)
    monkeypatch.setenv("PATH", "")

    runner = _BaseCliRunner()
    for config_text in (None, "github: [\n"):
        with runner.isolated_filesystem():
            if config_text is not None:
                Path("machinist.yaml").write_text(config_text)

            status = runner.invoke(main, ["service", "status"])
            started = runner.invoke(main, ["service", "start"])
            restarted = runner.invoke(main, ["service", "restart"])
            stopped = runner.invoke(main, ["service", "stop"])
            logs = runner.invoke(main, ["service", "logs"])
            uninstalled = runner.invoke(main, ["service", "uninstall"])

            for result in (status, started, restarted, stopped, logs, uninstalled):
                assert result.exit_code == 0, result.output
            assert "loaded/scheduled" in status.output
            assert "running" not in status.output
            assert "(no log yet)" in logs.output
            assert "Uninstalled" in uninstalled.output

    assert len(managed) == 12


def test_spec_without_config_points_at_init():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["spec", "42"])

        assert result.exit_code != 0
        assert "machinist init" in result.output


def test_spec_wires_config_and_reports_pr_url(monkeypatch):

    seen = {}

    def fake_run_spec_phase(
        issue_number,
        config,
        *,
        github,
        harness,
        workspace,
        claim,
        revise,
        attempt,
        cancel_check,
    ):
        seen["issue"] = issue_number
        seen["harness"] = harness.name
        seen["repo"] = github.repo
        seen["repo_host"] = github.repo_host
        seen["strategy"] = workspace.config.strategy.value
        seen["revise"] = revise
        seen["attempt"] = attempt
        seen["cancel_check"] = callable(cancel_check)
        return PullRequest(
            number=57,
            title="Spec: Add dark mode (#42)",
            url="https://github.com/vscarpenter/demo/pull/57",
            branch="agent/issue-42",
            is_draft=True,
            head_sha="a" * 40,
        )

    monkeypatch.setattr("machinist.cli.run_spec_phase", fake_run_spec_phase)
    monkeypatch.setenv("GH_REPO", "attacker/other")
    monkeypatch.setenv("GH_HOST", "ghe.attacker.test")

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["spec", "42"])

        assert result.exit_code == 0, result.output
        assert seen == {
            "issue": 42,
            "harness": "claude-code",
            "repo": "x/y",
            "repo_host": "github.com",
            "strategy": "worktree",
            "revise": False,
            "attempt": None,
            "cancel_check": True,
        }
        assert "pull/57" in result.output
        assert "Read the Spec" in result.output
        assert "machinist approve --issue 42" in result.output


def test_spec_refuses_configured_repo_that_mismatches_controller_origin(monkeypatch):
    invoked = False

    def fake_run_spec_phase(*args, **kwargs):
        nonlocal invoked
        invoked = True
        raise AssertionError("phase must not run for mismatched repository custody")

    monkeypatch.setattr("machinist.cli.run_spec_phase", fake_run_spec_phase)
    runner = CliRunner()
    with runner.isolated_filesystem():
        initialized = runner.invoke(main, ["init", "--no-workflows"])
        assert initialized.exit_code == 0, initialized.output
        config_path = Path("machinist.yaml")
        config_path.write_text(
            config_path.read_text().replace("repo: null", "repo: attacker/other", 1)
        )

        result = runner.invoke(main, ["spec", "42"])

    assert result.exit_code != 0
    assert "origin does not match configured GitHub repository" in result.output
    assert invoked is False


def test_spec_revise_repeats_successful_attempt_on_existing_pr(monkeypatch):
    from machinist.github import DraftPR
    from machinist.lifecycle import Phase, TaskLifecycle

    seen = []

    def fake_run_spec_phase(
        issue_number,
        config,
        *,
        github,
        harness,
        workspace,
        claim,
        revise,
        attempt,
        cancel_check,
    ):
        seen.append(
            (issue_number, revise, claim.attempt, attempt, callable(cancel_check))
        )
        return PullRequest(
            number=57,
            title="Spec: Add dark mode (#42)",
            url="https://github.com/x/y/pull/57",
            branch="agent/issue-42",
            is_draft=True,
            head_sha="a" * 40,
        )

    monkeypatch.setattr("machinist.cli.run_spec_phase", fake_run_spec_phase)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        TaskLifecycle(Path(".machinist/runs")).run(
            42,
            Phase.SPEC,
            lambda claim: DraftPR(number=57, url="https://github.com/x/y/pull/57"),
        )

        result = runner.invoke(main, ["spec", "42", "--revise"])

        assert result.exit_code == 0, result.output
        assert seen == [(42, True, 2, 2, True)]
        assert "Revised draft PR #57" in result.output


def test_spec_abandon_closes_pr_removes_labels_and_records_state(monkeypatch):
    from machinist.github import DraftPR, Issue, PullRequest
    from machinist.lifecycle import Phase, RunStatus, TaskLifecycle

    calls = []

    class FakeGitHub:
        def __init__(self, repo=None):
            pass

        def pr_for_branch(self, branch):
            return PullRequest(
                number=57,
                title="Spec",
                url="https://github.com/x/y/pull/57",
                branch=branch,
                is_draft=True,
                head_sha="a" * 40,
                labels=["machinist:approved"],
            )

        def get_issue(self, number):
            return Issue(
                number=number,
                title="Task",
                body="",
                url=f"https://github.com/x/y/issues/{number}",
                labels=["agent-task"],
            )

        def remove_issue_label(self, number, label):
            calls.append(("remove_issue_label", number, label))

        def remove_pr_label(self, number, label):
            calls.append(("remove_pr_label", number, label))

        def close_pr(self, number):
            calls.append(("close_pr", number))

    monkeypatch.setattr("machinist.cli.GitHubClient", FakeGitHub)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        lifecycle.run(
            42,
            Phase.SPEC,
            lambda claim: DraftPR(number=57, url="https://github.com/x/y/pull/57"),
        )

        result = runner.invoke(
            main,
            ["spec", "42", "--abandon", "--reason", "requirements changed"],
        )

        assert result.exit_code == 0, result.output
        assert lifecycle.record(42, Phase.SPEC).status is RunStatus.ABANDONED
        assert calls == [
            ("remove_issue_label", 42, "agent-task"),
            ("remove_pr_label", 57, "machinist:approved"),
            ("close_pr", 57),
        ]


def test_spec_renders_machinist_errors_without_traceback(monkeypatch):
    from machinist.harness.base import HarnessError

    def failing_run_spec_phase(*args, **kwargs):
        raise HarnessError("claude-code timed out after 10 minutes")

    monkeypatch.setattr("machinist.cli.run_spec_phase", failing_run_spec_phase)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        result = runner.invoke(main, ["spec", "42"])

        assert result.exit_code != 0
        assert "timed out" in result.output
        assert "Traceback" not in result.output


def test_spec_dry_run_prints_preview_without_lifecycle_record(monkeypatch):
    from machinist.lifecycle import Phase, TaskLifecycle

    seen = []

    def fake_preview(*args, cancel_check, **kwargs):
        seen.append(callable(cancel_check))
        return "## Preview\n\nNo delivery.\n"

    monkeypatch.setattr("machinist.cli.preview_spec_phase", fake_preview)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])

        result = runner.invoke(main, ["spec", "42", "--dry-run"])

        assert result.exit_code == 0, result.output
        assert "## Preview" in result.output
        assert seen == [True]
        assert TaskLifecycle(Path(".machinist/runs")).record(42, Phase.SPEC) is None


def test_init_with_harness_and_test_cmd_flags():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(
            main,
            [
                "init",
                "--no-workflows",
                "--harness",
                "opencode",
                "--test-cmd",
                "pytest -k fast",
            ],
        )
        assert result.exit_code == 0
        config = load_config("machinist.yaml")
        assert config.harness.name.value == "opencode"
        assert config.tests.command == "pytest -k fast"


def test_init_does_not_infer_pytest_from_a_python_manifest_alone():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("pyproject.toml").write_text("[project]\nname='demo'\n")
        result = runner.invoke(main, ["init", "--no-workflows"])
        assert result.exit_code == 0
        config = load_config("machinist.yaml")
        assert config.tests.command is None
        assert "Verification: NOT CONFIGURED" in result.output


def test_noninteractive_init_reports_detected_test_runner_as_unconfirmed():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("pyproject.toml").write_text(
            "[project]\nname='demo'\ndependencies=['pytest>=8']\n"
        )
        Path("uv.lock").write_text("version = 1\n")

        result = runner.invoke(main, ["init", "--no-workflows"])

        assert result.exit_code == 0, result.output
        assert "suggested test runner (not enabled): 'uv run pytest'" in result.output
        assert load_config("machinist.yaml").tests.command is None
        assert "--test-cmd" in result.output


def _force_interactive(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli._stdin_is_interactive", lambda: True, raising=False
    )


def test_init_interactive_wizard_applies_answers(monkeypatch):
    _force_interactive(monkeypatch)
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(
            main,
            ["init"],
            input="local\nn\ncodex\ngo\n\nnone\n",
        )

        assert result.exit_code == 0, result.output
        config = load_config("machinist.yaml")
        assert config.github.spec_source.value == "local"
        assert config.github.manage_workflows is False
        assert config.harness.name.value == "codex"
        assert config.tests.command == "go test ./..."
        assert config.notifications.backend.value == "disabled"
        assert Path(".github/ISSUE_TEMPLATE/agentmachinist-task.yml").is_file()
        assert not Path(".github/workflows").exists()


def test_init_interactive_github_actions_supports_selected_harness(monkeypatch):
    _force_interactive(monkeypatch)
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(
            main,
            ["init"],
            input="github-actions\ny\ncodex\nskip\n\n",
        )

        assert result.exit_code == 0, result.output
        config = load_config("machinist.yaml")
        assert config.github.spec_source.value == "github-actions"
        assert config.harness.name.value == "codex"
        assert config.tests.command is None
        assert Path(".github/workflows/machinist-spec.yml").is_file()
        assert "gh secret set OPENAI_API_KEY" in result.output
        assert "Execute dispatch: local watcher" in result.output


def test_init_interactive_confirms_detected_test_command(monkeypatch):
    _force_interactive(monkeypatch)
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("pyproject.toml").write_text(
            "[project]\nname='demo'\ndependencies=['pytest>=8']\n"
        )
        Path("uv.lock").write_text("version = 1\n")
        result = runner.invoke(
            main,
            ["init"],
            input="\nn\n\ny\nall\n",
        )

        assert result.exit_code == 0, result.output
        config = load_config("machinist.yaml")
        assert config.tests.command == "uv run pytest"
        assert [event.value for event in config.notifications.events] == [
            "failure",
            "spec_ready",
            "approval_stale",
            "pr_ready",
        ]


def test_init_interactive_rejects_detected_then_suggests_by_language(monkeypatch):
    _force_interactive(monkeypatch)
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("pyproject.toml").write_text(
            "[project]\nname='demo'\ndependencies=['pytest>=8']\n"
        )
        Path("uv.lock").write_text("version = 1\n")
        result = runner.invoke(
            main,
            ["init"],
            input="\nn\n\nn\npython\n\n\n",
        )

        assert result.exit_code == 0, result.output
        config = load_config("machinist.yaml")
        assert config.tests.command == "pytest"


def test_init_interactive_flags_pre_answer_and_skip_questions(monkeypatch):
    _force_interactive(monkeypatch)
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(
            main,
            [
                "init",
                "--no-workflows",
                "--spec-source",
                "local",
                "--harness",
                "opencode",
                "--test-cmd",
                "make test",
                "--notifications",
                "desktop",
            ],
        )

        assert result.exit_code == 0, result.output
        assert "Spec dispatch [local]" not in result.output
        assert "Notify on" not in result.output
        config = load_config("machinist.yaml")
        assert config.harness.name.value == "opencode"
        assert config.tests.command == "make test"
        assert config.notifications.backend.value == "desktop"


def test_init_no_input_skips_wizard(monkeypatch):
    _force_interactive(monkeypatch)
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init", "--no-workflows", "--no-input"])

        assert result.exit_code == 0, result.output
        assert "Configuring machinist.yaml" not in result.output
        config = load_config("machinist.yaml")
        assert config.github.spec_source.value == "local"
        assert config.notifications.backend.value == "desktop"


def test_init_spec_source_flag_writes_ci_dispatch_workflow():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["init", "--spec-source", "github-actions"])

        assert result.exit_code == 0, result.output
        config = load_config("machinist.yaml")
        assert config.github.spec_source.value == "github-actions"
        assert Path(".github/workflows/machinist-spec.yml").is_file()


def test_init_notifications_flag_disables_backend():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(
            main, ["init", "--no-workflows", "--notifications", "disabled"]
        )

        assert result.exit_code == 0, result.output
        config = load_config("machinist.yaml")
        assert config.notifications.backend.value == "disabled"


def test_init_provider_neutral_ci_flags_write_selected_harness():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(
            main, ["init", "--spec-source", "github-actions", "--harness", "codex"]
        )

        assert result.exit_code == 0, result.output
        assert load_config("machinist.yaml").harness.name is HarnessName.CODEX
        assert "gh secret set OPENAI_API_KEY" in result.output


def test_init_test_cmd_replaces_template_comment_tail():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(
            main, ["init", "--no-workflows", "--test-cmd", "pytest -q"]
        )

        assert result.exit_code == 0, result.output
        text = Path("machinist.yaml").read_text()
        line = next(entry for entry in text.splitlines() if "pytest -q" in entry)
        assert line == '  command: "pytest -q"'


def test_onboard_without_setup_pr_runs_guided_initializer():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["onboard", "--no-input", "--no-workflows"])

        assert result.exit_code == 0, result.output
        assert Path("machinist.yaml").is_file()
        assert load_config("machinist.yaml").review.enabled is True


def test_rehearse_defaults_to_no_cost_controller_simulation():
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-input", "--no-workflows"])
        result = runner.invoke(main, ["rehearse"])

        assert result.exit_code == 0, result.output
        assert "no model or API usage" in result.output
        assert "review complete" in result.output
        assert "local integration complete" in result.output
        assert result.output.index("Rehearsing") < result.output.index("✓")


def test_approve_resolves_issue_number(monkeypatch):
    from machinist.github import PullRequest

    approved_prs = []

    class FakeGitHub:
        def __init__(self, repo=None):
            pass

        def open_machinist_prs(self, branch_prefix):
            return [
                PullRequest(
                    number=18,
                    title="Spec: Add export (#42)",
                    url="https://github.com/x/y/pull/18",
                    branch="agent/issue-42",
                    is_draft=True,
                    head_sha="0123456789abcdef0123456789abcdef01234567",
                )
            ]

        def pr_for_branch(self, branch):
            return self.open_machinist_prs("agent/")[0]

        def approve_pr(self, number, *, head_sha):
            approved_prs.append((number, head_sha))

    monkeypatch.setattr("machinist.cli.GitHubClient", FakeGitHub)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        # Approve by the issue number 42 rather than PR number 18
        result = runner.invoke(main, ["approve", "--issue", "42"])
        assert result.exit_code == 0, result.output
        assert "Requested approval for PR #18" in result.output
        assert "workflow will verify the current head" in result.output
        assert "machinist explain 42" in result.output
        assert "Wait" in result.output
        assert "machinist run" not in result.output
        assert approved_prs == [(18, "0123456789abcdef0123456789abcdef01234567")]


def test_approve_takes_exactly_one_of_issue_or_pr(monkeypatch):
    from machinist.github import PullRequest

    approved_prs = []

    class FakeGitHub:
        def __init__(self, repo=None):
            pass

        def open_machinist_prs(self, branch_prefix):
            return [
                PullRequest(
                    number=42,
                    title="Spec: Different task (#9)",
                    url="https://github.com/x/y/pull/42",
                    branch="agent/issue-9",
                    is_draft=True,
                    head_sha="1" * 40,
                ),
                PullRequest(
                    number=57,
                    title="Spec: Target task (#42)",
                    url="https://github.com/x/y/pull/57",
                    branch="agent/issue-42",
                    is_draft=True,
                    head_sha="2" * 40,
                ),
            ]

        def approve_pr(self, number, *, head_sha):
            approved_prs.append((number, head_sha))

    monkeypatch.setattr("machinist.cli.GitHubClient", FakeGitHub)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])

        positional = runner.invoke(main, ["approve", "42"])
        assert positional.exit_code == 2, positional.output
        assert approved_prs == []

        neither = runner.invoke(main, ["approve"])
        assert neither.exit_code == 2, neither.output
        both = runner.invoke(main, ["approve", "--issue", "42", "--pr", "42"])
        assert both.exit_code == 2, both.output
        assert approved_prs == []

        by_pr = runner.invoke(main, ["approve", "--pr", "42"])
        assert by_pr.exit_code == 0, by_pr.output
        assert "machinist explain 9" in by_pr.output
        assert "machinist explain 42" not in by_pr.output
        by_issue = runner.invoke(main, ["approve", "--issue", "42"])
        assert by_issue.exit_code == 0, by_issue.output
        assert approved_prs == [(42, "1" * 40), (57, "2" * 40)]


def test_retry_with_run_flag(monkeypatch):
    from machinist.github import PullRequest
    from machinist.lifecycle import Phase, TaskLifecycle

    executed = []

    def fake_run_execute_phase(
        issue_number,
        config,
        *,
        github,
        harness,
        workspace,
        test_runner,
        force,
        claim,
        resume,
        feedback,
        cancel_check,
    ):
        executed.append((issue_number, resume))
        return PullRequest(
            number=18,
            title="Spec: Task (#42)",
            url="https://github.com/x/y/pull/18",
            branch="agent/issue-42",
            is_draft=False,
            labels=["machinist:approved"],
        )

    monkeypatch.setattr("machinist.cli.run_execute_phase", fake_run_execute_phase)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        # Simulate a failed execute phase
        try:
            lifecycle.run(
                42,
                Phase.EXECUTE,
                lambda claim: (_ for _ in ()).throw(RuntimeError("fail")),
            )
        except RuntimeError:
            pass

        result = runner.invoke(main, ["retry", "42", "--phase", "execute", "--run"])
        assert result.exit_code == 0, result.output
        assert "Retrying issue #42 execute after attempt 1" in result.output
        assert "is retryable" not in result.output
        assert "PR #18 implemented" in result.output
        assert executed == [(42, False)]


def test_retry_run_does_not_claim_retryable_after_dispatch_failure(monkeypatch):
    from machinist.lifecycle import Phase, RunStatus, TaskLifecycle
    from machinist.phases.execute import ExecutePhaseError

    def fail_execute(*args, **kwargs):
        raise ExecutePhaseError("dispatch failed")

    monkeypatch.setattr("machinist.cli.run_execute_phase", fail_execute)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        with pytest.raises(RuntimeError):
            lifecycle.run(
                42,
                Phase.EXECUTE,
                lambda claim: (_ for _ in ()).throw(RuntimeError("first failure")),
            )

        result = runner.invoke(main, ["retry", "42", "--phase", "execute", "--run"])

        assert result.exit_code != 0
        assert "Retrying issue #42 execute after attempt 1" in result.output
        assert "is retryable" not in result.output
        assert lifecycle.record(42, Phase.EXECUTE).status is RunStatus.FAILED


def test_retry_spec_run_wires_cancellation_and_prior_delivery_evidence(monkeypatch):
    from machinist.lifecycle import Phase, TaskLifecycle

    seen = []

    def fake_run_spec_phase(*args, claim, cancel_check, **kwargs):
        seen.append((callable(cancel_check), dict(claim.previous_evidence)))
        return PullRequest(
            number=57,
            title="Spec: Add dark mode (#42)",
            url="https://github.com/x/y/pull/57",
            branch="agent/issue-42",
            is_draft=True,
            head_sha="a" * 40,
        )

    monkeypatch.setattr("machinist.cli.run_spec_phase", fake_run_spec_phase)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))

        def fail_after_delivery(claim):
            claim.checkpoint(
                spec_sha="a" * 40,
                push_intended_sha="a" * 40,
                push_observed_sha="a" * 40,
                pr_number=57,
            )
            raise RuntimeError("crashed after PR create")

        with pytest.raises(RuntimeError):
            lifecycle.run(42, Phase.SPEC, fail_after_delivery)

        result = runner.invoke(main, ["retry", "42", "--phase", "spec", "--run"])

    assert result.exit_code == 0, result.output
    assert seen[0][0] is True
    assert seen[0][1]["pr_number"] == 57
    assert "Draft PR #57" in result.output


def test_retry_expected_lifecycle_error_is_rendered_without_traceback():
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["retry", "42", "--phase", "execute"])

        assert result.exit_code != 0
        assert "no Task Run" in result.output
        assert "Traceback" not in result.output
        assert not isinstance(result.exception, TypeError)


def test_run_with_retry_flag(monkeypatch):
    from machinist.github import PullRequest
    from machinist.lifecycle import Phase, TaskLifecycle

    executed = []

    def fake_run_execute_phase(
        issue_number,
        config,
        *,
        github,
        harness,
        workspace,
        test_runner,
        force,
        claim,
        resume,
        feedback,
        cancel_check,
    ):
        executed.append((issue_number, resume))
        return PullRequest(
            number=18,
            title="Spec: Task (#42)",
            url="https://github.com/x/y/pull/18",
            branch="agent/issue-42",
            is_draft=False,
            labels=["machinist:approved"],
        )

    monkeypatch.setattr("machinist.cli.run_execute_phase", fake_run_execute_phase)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        # Simulate a failed execute phase
        try:
            lifecycle.run(
                42,
                Phase.EXECUTE,
                lambda claim: (_ for _ in ()).throw(RuntimeError("fail")),
            )
        except RuntimeError:
            pass

        result = runner.invoke(main, ["retry", "42", "--phase", "execute", "--run"])
        assert result.exit_code == 0, result.output
        assert "PR #18 implemented" in result.output
        assert executed == [(42, False)]


def test_run_no_longer_offers_its_own_retry_flags():
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        for flag in ("--retry", "--resume", "--fresh"):
            result = runner.invoke(main, ["run", "42", flag])
            assert result.exit_code == 2, result.output
            assert "No such option" in result.output


def test_retry_run_execute_reports_review_pending_without_a_ready_notification(
    monkeypatch,
):
    from machinist.github import PullRequest
    from machinist.lifecycle import Phase, TaskLifecycle
    from machinist.notify import NotificationResult, NotificationStatus

    notifications = []

    def fake_notify(config, event, title, message, **kwargs):
        notifications.append(event.value)
        return NotificationResult(
            NotificationStatus.DELIVERED, "desktop", event.value, "test-key"
        )

    def fake_run_execute_phase(*args, **kwargs):
        # Review is enabled by the starter config, so Execute leaves the PR draft.
        return PullRequest(
            number=18,
            title="Spec: Task (#42)",
            url="https://github.com/x/y/pull/18",
            branch="agent/issue-42",
            is_draft=True,
        )

    monkeypatch.setattr("machinist.cli.notify_event", fake_notify)
    monkeypatch.setattr("machinist.cli.run_execute_phase", fake_run_execute_phase)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        try:
            lifecycle.run(
                42,
                Phase.EXECUTE,
                lambda claim: (_ for _ in ()).throw(RuntimeError("fail")),
            )
        except RuntimeError:
            pass

        result = runner.invoke(main, ["retry", "42", "--phase", "execute", "--run"])

        assert result.exit_code == 0, result.output
        assert "PR #18 implemented" in result.output
        assert "independent review is pending" in result.output.lower()
        assert "machinist review 42" in result.output
        assert "marked ready" not in result.output
        assert notifications == []


def test_retry_resume_wires_retained_workspace_mode(monkeypatch):
    from machinist.github import PullRequest
    from machinist.lifecycle import Phase, TaskLifecycle

    recoveries = []

    def fake_run_execute_phase(*args, resume, **kwargs):
        recoveries.append(resume)
        return PullRequest(
            number=18,
            title="Spec: Task (#42)",
            url="https://github.com/x/y/pull/18",
            branch="agent/issue-42",
            is_draft=False,
        )

    monkeypatch.setattr("machinist.cli.run_execute_phase", fake_run_execute_phase)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        try:
            lifecycle.run(
                42,
                Phase.EXECUTE,
                lambda claim: (_ for _ in ()).throw(RuntimeError("fail")),
            )
        except RuntimeError:
            pass

        result = runner.invoke(
            main,
            ["retry", "42", "--phase", "execute", "--run", "--resume"],
        )

        assert result.exit_code == 0, result.output
        assert recoveries == [True]


def test_retry_recovery_flags_are_safe_and_explicit():
    runner = CliRunner()

    both = runner.invoke(
        main,
        ["retry", "42", "--run", "--resume", "--fresh"],
    )
    without_run = runner.invoke(main, ["retry", "42", "--resume"])

    assert both.exit_code != 0
    assert "mutually exclusive" in both.output
    assert without_run.exit_code != 0
    assert "require --run" in without_run.output


def test_cancel_request_and_clear_are_durable():
    from machinist.cancellation import CancellationStore

    runner = CliRunner()
    with runner.isolated_filesystem():
        requested = runner.invoke(
            main,
            ["cancel", "42", "--reason", "runaway harness"],
        )

        assert requested.exit_code == 0, requested.output
        assert CancellationStore(Path(".machinist/runs")).requested(42)

        cleared = runner.invoke(main, ["cancel", "42", "--clear"])

        assert cleared.exit_code == 0, cleared.output
        assert not CancellationStore(Path(".machinist/runs")).requested(42)


def test_clean_command():
    from machinist.workspace import Workspace

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        config_path = Path("machinist.yaml")
        config_path.write_text(
            config_path.read_text().replace(
                "root: ~/.machinist/workspaces",
                "root: .test-workspaces",
            )
        )
        origin = Path(".test-origin.git").resolve()
        subprocess.run(
            ["git", "init", "--bare", "-b", "main", str(origin)],
            check=True,
            capture_output=True,
        )
        subprocess.run(["git", "config", "user.email", "test@example.com"], check=True)
        subprocess.run(["git", "config", "user.name", "Test User"], check=True)
        Path("README.md").write_text("test repository\n")
        subprocess.run(["git", "add", "README.md"], check=True)
        subprocess.run(["git", "commit", "-m", "initial"], check=True)
        subprocess.run(["git", "remote", "set-url", "origin", str(origin)], check=True)
        subprocess.run(["git", "push", "-u", "origin", "main"], check=True)
        config = load_config()
        workspace = Workspace(Path.cwd(), config.workspace)
        ws1 = workspace.provision("issue-42", "agent/issue-42", "origin/main")
        ws2 = workspace.provision("issue-43", "agent/issue-43", "origin/main")
        victim = config.workspace.resolved_root() / f"{Path.cwd().name}-personal"
        victim.mkdir()
        (victim / "keep.txt").write_text("unrelated\n")

        result_list = runner.invoke(main, ["clean"])
        assert result_list.exit_code == 0
        assert "Found 2 workspace(s)" in result_list.output

        result_issue = runner.invoke(main, ["clean", "--issue", "42", "--force"])
        assert result_issue.exit_code == 0
        assert not ws1.exists()
        assert ws2.exists()

        result_all = runner.invoke(main, ["clean", "--all", "--force"])
        assert result_all.exit_code == 0
        assert not ws2.exists()
        assert (victim / "keep.txt").read_text() == "unrelated\n"


def test_clean_refuses_active_task_even_with_force(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.TaskLifecycle.claim_held",
        lambda self, issue: issue == 42,
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        config_path = Path("machinist.yaml")
        config_path.write_text(
            config_path.read_text().replace(
                "root: ~/.machinist/workspaces",
                "root: .test-workspaces",
            )
        )
        target = Path(".test-workspaces").resolve() / f"{Path.cwd().name}-issue-42"
        target.mkdir(parents=True)
        (target / "evidence.txt").write_text("keep\n")

        result = runner.invoke(main, ["clean", "--issue", "42", "--force"])

        assert result.exit_code != 0
        assert "actively claimed" in result.output
        assert (target / "evidence.txt").read_text() == "keep\n"


def test_inspect_command(monkeypatch):
    from machinist.github import Issue, PullRequest
    from machinist.lifecycle import Phase, TaskLifecycle

    class FakeGitHub:
        def __init__(self, repo=None):
            pass

        def get_issue(self, number):
            return Issue(
                number=42,
                title="CSV Export",
                body="export criteria",
                url="https://github.com/x/y/issues/42",
                labels=["agent-task"],
            )

        def open_machinist_prs(self, branch_prefix):
            return [
                PullRequest(
                    number=18,
                    title="Spec: CSV Export (#42)",
                    url="https://github.com/x/y/pull/18",
                    branch="agent/issue-42",
                    is_draft=True,
                    head_sha="0123456789abcdef0123456789abcdef01234567",
                )
            ]

        def pr_for_branch(self, branch):
            return self.open_machinist_prs("agent/")[0]

        def approval_sha(self, number):
            return "0123456789abcdef0123456789abcdef01234567"

    monkeypatch.setattr("machinist.cli.GitHubClient", FakeGitHub)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        lifecycle.run(42, Phase.SPEC, lambda claim: None)

        result = runner.invoke(main, ["inspect", "42"])
        assert result.exit_code == 0, result.output
        assert "Task Inspection: Issue #42" in result.output
        assert "CSV Export" in result.output
        assert "PR:    #18" in result.output
        assert "Phase [spec]: succeeded" in result.output


def test_inspect_json_offline_preserves_local_history_without_github(monkeypatch):
    from machinist.lifecycle import Phase, TaskLifecycle

    class ExplodingGitHub:
        def __init__(self, repo=None):
            raise AssertionError("offline inspect must not construct or call GitHub")

    monkeypatch.setattr("machinist.cli.GitHubClient", ExplodingGitHub)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        TaskLifecycle(Path(".machinist/runs")).run(42, Phase.SPEC, lambda claim: None)

        result = runner.invoke(main, ["inspect", "42", "--offline", "--json"])

        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["history"][0]["issue"] == 42
        assert "github_issue" not in payload["sources"]


def test_inspect_offline_recovers_without_config_or_workspace_settings():
    from machinist.lifecycle import Phase, TaskLifecycle

    runner = CliRunner()
    with runner.isolated_filesystem():
        TaskLifecycle(Path(".machinist/runs")).run(42, Phase.SPEC, lambda claim: None)

        result = runner.invoke(main, ["inspect", "42", "--offline"])

    assert result.exit_code == 0, result.output
    assert "Configuration: unavailable" in result.output
    assert "Phase [spec]: succeeded" in result.output


def test_inspect_rejects_non_positive_issue_without_traceback():
    result = CliRunner().invoke(main, ["inspect", "0", "--offline"])

    assert result.exit_code == 2
    assert "positive GitHub issue number" in result.output
    assert "Traceback" not in result.output


def test_inspect_keeps_local_output_when_pr_lookup_fails(monkeypatch):
    from machinist.github import GitHubError, Issue
    from machinist.lifecycle import Phase, TaskLifecycle

    class PartialGitHub:
        def __init__(self, repo=None):
            pass

        def get_issue(self, number):
            return Issue(number, "Local-safe", "", "https://example/issues/42")

        def pr_for_branch(self, branch):
            raise GitHubError("network unavailable")

    monkeypatch.setattr("machinist.cli.GitHubClient", PartialGitHub)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        TaskLifecycle(Path(".machinist/runs")).run(42, Phase.SPEC, lambda claim: None)

        result = runner.invoke(main, ["inspect", "42"])

        assert result.exit_code == 0, result.output
        assert "Local-safe" in result.output
        assert "network unavailable" in result.output
        assert "Phase [spec]: succeeded" in result.output


def test_runs_json_lists_orphan_safe_local_inventory():
    from machinist.lifecycle import Phase, TaskLifecycle

    runner = CliRunner()
    with runner.isolated_filesystem():
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        lifecycle.run(7, Phase.SPEC, lambda claim: None)

        result = runner.invoke(main, ["runs", "--json"])

        assert result.exit_code == 0, result.output
        assert json.loads(result.output)["current"][0]["issue"] == 7


def test_runs_rejects_non_positive_issue_without_traceback():
    result = CliRunner().invoke(main, ["runs", "--issue", "0"])

    assert result.exit_code == 2
    assert "Invalid value for '--issue'" in result.output
    assert "Traceback" not in result.output


def test_status_verbose(monkeypatch):
    from machinist.lifecycle import Phase, TaskLifecycle
    from machinist.phases.status import StatusRow

    rows = [
        StatusRow(
            kind="pr",
            number=18,
            title="Spec: Export (#42)",
            state="execute failed",
            url="https://github.com/x/y/pull/18",
            issue_number=42,
        ),
    ]
    monkeypatch.setattr(
        "machinist.cli.pipeline_status", lambda config, github, **kwargs: rows
    )

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        try:
            lifecycle.run(
                42,
                Phase.EXECUTE,
                lambda claim: (_ for _ in ()).throw(RuntimeError("test gate failed")),
            )
        except RuntimeError:
            pass

        result = runner.invoke(main, ["status", "-v"])
        assert result.exit_code == 0, result.output
        assert "Error: test gate failed" in result.output


def _update_result(status, **overrides):
    from machinist.updates import UpdateCheck, UpdateStatus

    fields = {
        "status": UpdateStatus(status),
        "installed": "0.6.0",
        "latest": "0.7.1",
        "upgrade_command": "uv tool upgrade agentmachinist",
    }
    fields.update(overrides)
    return UpdateCheck(**fields)


def test_update_check_reports_an_available_release_with_instructions(monkeypatch):
    seen = {}

    def fake_check(installed, **kwargs):
        seen["installed"] = installed
        seen["timeout"] = kwargs.get("timeout_seconds")
        return _update_result("available")

    monkeypatch.setattr("machinist.cli.check_for_update", fake_check)

    result = CliRunner().invoke(main, ["update-check", "--timeout", "9"])

    assert result.exit_code == 0, result.output
    assert seen["timeout"] == 9
    assert "0.7.1" in result.output
    assert "uv tool upgrade agentmachinist" in result.output
    assert "CHANGELOG.md" in result.output


def test_update_check_is_quiet_when_the_installation_is_current(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.check_for_update",
        lambda installed, **kwargs: _update_result("current", latest="0.6.0"),
    )

    result = CliRunner().invoke(main, ["update-check"])

    assert result.exit_code == 0, result.output
    assert "latest release on PyPI" in result.output
    assert "upgrade" not in result.output.lower()


def test_update_check_json_is_scriptable(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.check_for_update",
        lambda installed, **kwargs: _update_result("available"),
    )

    result = CliRunner().invoke(main, ["update-check", "--json"])

    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {
        "package": "agentmachinist",
        "installed": "0.6.0",
        "latest": "0.7.1",
        "status": "available",
        "update_available": True,
        "upgrade_command": "uv tool upgrade agentmachinist",
        "error": None,
    }


def test_update_check_exits_nonzero_when_the_index_is_unreachable(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.check_for_update",
        lambda installed, **kwargs: _update_result(
            "unknown", latest=None, error="URLError: offline"
        ),
    )

    result = CliRunner().invoke(main, ["update-check"])

    assert result.exit_code == 1
    assert "offline" in result.output
    assert "uv tool upgrade agentmachinist" in result.output
    assert "Traceback" not in result.output


def test_update_check_honors_the_opt_out_environment_variable():
    # conftest sets MACHINIST_NO_UPDATE_CHECK, so this exercises the real
    # check end to end without contacting any index.
    result = CliRunner().invoke(main, ["update-check"])

    assert result.exit_code == 0, result.output
    assert "MACHINIST_NO_UPDATE_CHECK" in result.output


def test_update_check_needs_no_repository_or_config():
    runner = _BaseCliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["update-check"])

    assert result.exit_code == 0, result.output


# --- Issue #22: a managed-workflow fix only lands after sync-workflows ---


def _raise_drift(*args, **kwargs):
    raise WorkflowDriftError("machinist-approve.yml differs from the projection")


def test_update_check_reports_workflow_drift_alongside_the_release(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.check_for_update",
        lambda installed, **kwargs: _update_result("current", latest="0.6.0"),
    )
    monkeypatch.setattr("machinist.cli.project_workflows", _raise_drift)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init"])
        result = runner.invoke(main, ["update-check"])

    assert result.exit_code == 0, result.output
    assert "sync-workflows" in result.output


def test_update_check_json_stays_scriptable_when_workflows_drift(monkeypatch):
    """The advisory is operator prose; it must never contaminate --json."""
    monkeypatch.setattr(
        "machinist.cli.check_for_update",
        lambda installed, **kwargs: _update_result("available"),
    )
    monkeypatch.setattr("machinist.cli.project_workflows", _raise_drift)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init"])
        result = runner.invoke(main, ["update-check", "--json"])

    assert result.exit_code == 0, result.output
    json.loads(result.output)


def test_update_check_is_silent_when_workflows_match(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.check_for_update",
        lambda installed, **kwargs: _update_result("current", latest="0.6.0"),
    )
    monkeypatch.setattr("machinist.cli.project_workflows", lambda *a, **k: None)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init"])
        result = runner.invoke(main, ["update-check"])

    assert "sync-workflows" not in result.output


def test_workflow_drift_notice_is_advisory_and_never_raises(monkeypatch):
    """A broken drift probe must not take down the command that called it."""

    def explode(*args, **kwargs):
        raise RuntimeError("projection blew up")

    monkeypatch.setattr("machinist.cli.project_workflows", explode)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init"])
        assert _workflow_drift_notice() is None


def test_watch_warns_when_managed_workflows_drift(monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.watch_once", lambda *args, **kwargs: WatchResult()
    )
    monkeypatch.setattr("machinist.cli.project_workflows", _raise_drift)

    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init"])
        result = runner.invoke(main, ["watch", "--once"])

    assert "sync-workflows" in result.output


def test_rendered_init_config_is_semantically_identical_to_the_reference_template():
    """The minimal file must differ from the packaged reference only by inputs."""
    reference = MachinistConfig.model_validate(
        yaml.safe_load((files("machinist") / "templates/machinist.yaml").read_text())
    )
    rendered = MachinistConfig.model_validate(
        yaml.safe_load(
            _render_init_config(
                harness_name=None,
                test_command=None,
                manage_workflows=True,
                spec_source=None,
            )
        )
    )

    assert rendered.model_dump(mode="json") == reference.model_dump(mode="json")


def test_rendered_init_config_omits_manage_workflows_only_when_default():
    enabled = _render_init_config(
        harness_name=None, test_command=None, manage_workflows=True, spec_source=None
    )
    disabled = _render_init_config(
        harness_name=None, test_command=None, manage_workflows=False, spec_source=None
    )

    assert "manage_workflows" not in enabled
    assert "manage_workflows: false" in disabled
    assert (
        MachinistConfig.model_validate(yaml.safe_load(disabled)).github.manage_workflows
        is False
    )


def test_init_yes_enables_the_detected_test_command(monkeypatch):
    # Detection prefers an installed runner; stub PATH so the result is stable.
    monkeypatch.setattr(
        "machinist.local_setup.shutil.which",
        lambda command: "/usr/bin/python3" if command == "python3" else None,
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("pyproject.toml").write_text(
            '[project]\nname = "x"\nversion = "0.1"\n'
            '[dependency-groups]\ndev = ["pytest"]\n'
        )

        result = runner.invoke(main, ["init", "--no-workflows", "--yes"])

        assert result.exit_code == 0, result.output
        assert load_config(Path("machinist.yaml")).tests.command == "python3 -m pytest"


def test_init_no_input_still_refuses_to_enable_a_merely_detected_command():
    runner = CliRunner()
    with runner.isolated_filesystem():
        Path("pyproject.toml").write_text(
            '[project]\nname = "x"\nversion = "0.1"\n'
            '[dependency-groups]\ndev = ["pytest"]\n'
        )

        result = runner.invoke(main, ["init", "--no-workflows", "--no-input"])

        assert result.exit_code == 0, result.output
        assert load_config(Path("machinist.yaml")).tests.command is None
        assert "not enabled" in result.output


def _setup_receipt_git(*args: str, input_text: str | None = None) -> str:
    return subprocess.run(
        ["git", *args],
        input=input_text,
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    ).stdout


@pytest.fixture
def setup_receipt_repo(monkeypatch):
    class FakeGitHub:
        def ensure_label(self, *args, **kwargs):
            return None

    monkeypatch.setattr(
        "machinist.cli._bound_github_client", lambda *args, **kwargs: FakeGitHub()
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        _setup_receipt_git("config", "user.name", "Setup Test")
        _setup_receipt_git("config", "user.email", "setup@example.test")
        Path(".github/workflows").mkdir(parents=True)
        Path(".github/workflows/project-ci.yml").write_text("name: Project CI\n")
        _setup_receipt_git("add", "--", ".github/workflows/project-ci.yml")
        _setup_receipt_git("commit", "-m", "Initial project workflow")
        Path(".github/workflows/project-ci.yml").write_text("name: Updated CI\n")
        Path(".github/workflows/unrelated.yml").write_text("name: Unrelated\n")
        Path("unrelated.txt").write_text("Unrelated work\n")
        yield runner


def _stage_setup_receipt(output: str) -> set[tuple[str, str]]:
    commands = [
        shlex.split(line.strip(), comments=True)
        for line in output.splitlines()
        if line.strip().startswith("git add ")
    ]
    assert commands, output
    for command in commands:
        _setup_receipt_git(*command[1:], input_text="y\n" * 100)
    assert output.index("git diff --cached") < output.index(
        'git commit -m "chore: configure AgentMachinist"'
    )
    return {
        tuple(line.split("\t"))
        for line in _setup_receipt_git("diff", "--cached", "--name-status").splitlines()
    }


_SETUP_CORE_PATHS = {
    "machinist.yaml",
    ".gitignore",
    ".machinist/specs/.gitkeep",
    ".github/ISSUE_TEMPLATE/agentmachinist-task.yml",
}
_SETUP_APPROVAL_PATH = ".github/workflows/machinist-approve.yml"
_SETUP_SPEC_PATH = ".github/workflows/machinist-spec.yml"


@pytest.mark.parametrize("command", ["init", "onboard"])
@pytest.mark.parametrize("source", ["local", "github-actions", "external"])
def test_setup_receipt_stages_fresh_generated_files_only(
    setup_receipt_repo, command, source
):
    args = [command, "--yes", "--test-cmd", "true"]
    args += ["--no-workflows"] if source == "external" else ["--spec-source", source]
    result = setup_receipt_repo.invoke(main, args)

    assert result.exit_code == 0, result.output
    paths = set(_SETUP_CORE_PATHS)
    if source != "external":
        paths.add(_SETUP_APPROVAL_PATH)
    if source == "github-actions":
        paths.add(_SETUP_SPEC_PATH)
    assert _stage_setup_receipt(result.output) == {("A", path) for path in paths}
    if source == "external":
        assert ".github/workflows" not in result.output


@pytest.mark.parametrize("command", ["init", "onboard"])
@pytest.mark.parametrize("source", ["local", "github-actions"])
def test_setup_receipt_stages_unchanged_untracked_workflows_on_rerun(
    setup_receipt_repo, command, source
):
    args = [command, "--yes", "--test-cmd", "true", "--spec-source", source]
    first = setup_receipt_repo.invoke(main, args)
    assert first.exit_code == 0, first.output
    if command == "init":
        args.append("--force")

    result = setup_receipt_repo.invoke(main, args)

    assert result.exit_code == 0, result.output
    paths = _SETUP_CORE_PATHS | {_SETUP_APPROVAL_PATH}
    if source == "github-actions":
        paths.add(_SETUP_SPEC_PATH)
    assert _stage_setup_receipt(result.output) == {("A", path) for path in paths}


@pytest.mark.parametrize("committed", [False, True])
@pytest.mark.parametrize("target", ["local", "external"])
@pytest.mark.parametrize("repeat", [False, True])
def test_init_receipt_stages_workflow_removals_only_when_tracked(
    setup_receipt_repo, committed, target, repeat
):
    first = setup_receipt_repo.invoke(
        main, ["init", "--yes", "--test-cmd", "true", "--spec-source", "github-actions"]
    )
    assert first.exit_code == 0, first.output
    if committed:
        _setup_receipt_git(
            "add",
            "--",
            *sorted(_SETUP_CORE_PATHS | {_SETUP_APPROVAL_PATH, _SETUP_SPEC_PATH}),
        )
        _setup_receipt_git("commit", "-m", "Initial AgentMachinist setup")
    args = ["init", "--force", "--yes", "--test-cmd", "true"]
    args += ["--no-workflows"] if target == "external" else ["--spec-source", target]

    result = setup_receipt_repo.invoke(main, args)

    assert result.exit_code == 0, result.output
    if repeat:
        result = setup_receipt_repo.invoke(main, args)
        assert result.exit_code == 0, result.output
    if committed:
        expected = {("M", "machinist.yaml"), ("D", _SETUP_SPEC_PATH)}
        if target == "external":
            expected.add(("D", _SETUP_APPROVAL_PATH))
    else:
        expected = {("A", path) for path in _SETUP_CORE_PATHS}
        if target == "local":
            expected.add(("A", _SETUP_APPROVAL_PATH))
    assert _stage_setup_receipt(result.output) == expected


def test_help_groups_every_registered_command_by_workflow_stage():
    grouped = {name for _, members in _COMMAND_GROUPS for name in members}
    registered = set(main.commands)

    assert registered - grouped == set(), "ungrouped command(s) fall into 'Other'"
    assert grouped - registered == set(), "grouped name(s) match no command"


def test_help_hides_hidden_commands_like_click_does():
    hidden = click.Command("secret-command", hidden=True, help="hidden")
    main.add_command(hidden)
    try:
        output = CliRunner().invoke(main, ["--help"]).output
    finally:
        main.commands.pop("secret-command")

    assert "secret-command" not in output


def test_doctor_prints_the_exact_fix_for_each_failing_check():
    runner = _GitCliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows", "--yes"])
        Path(".github/ISSUE_TEMPLATE/agentmachinist-task.yml").unlink()

        result = runner.invoke(main, ["doctor"])

        assert result.exit_code == 1
        assert "→ fix (task template): machinist task template --write" in result.output
        assert "see 'machinist doctor" not in result.output


def test_retry_run_review_reports_ready_and_notifies_like_review(monkeypatch):
    from machinist.lifecycle import Phase, TaskLifecycle
    from machinist.notify import NotificationResult, NotificationStatus

    notifications = []

    def fake_notify(config, event, title, message, **kwargs):
        notifications.append(event.value)
        return NotificationResult(
            NotificationStatus.DELIVERED, "desktop", event.value, "test-key"
        )

    def fake_run_review_phase(*args, **kwargs):
        return PullRequest(
            number=18,
            title="Spec: Task (#42)",
            url="https://github.com/x/y/pull/18",
            branch="agent/issue-42",
            is_draft=False,
        )

    monkeypatch.setattr("machinist.cli.notify_event", fake_notify)
    monkeypatch.setattr("machinist.cli.run_review_phase", fake_run_review_phase)
    runner = CliRunner()
    with runner.isolated_filesystem():
        runner.invoke(main, ["init", "--no-workflows"])
        lifecycle = TaskLifecycle(Path(".machinist/runs"))
        lifecycle.run(42, Phase.EXECUTE, lambda claim: object())
        try:
            lifecycle.run(
                42,
                Phase.REVIEW,
                lambda claim: (_ for _ in ()).throw(RuntimeError("fail")),
            )
        except RuntimeError:
            pass

        result = runner.invoke(main, ["retry", "42", "--phase", "review", "--run"])

        assert result.exit_code == 0, (result.output, result.exception)
        assert "advisory review complete" in result.output
        assert "ready for human review" in result.output
        assert len(notifications) == 1


def test_review_outcome_reports_observed_finding_counts(tmp_path, monkeypatch, capsys):
    from machinist.cli import _report_phase_outcome
    from machinist.lifecycle import Phase, TaskLifecycle

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "machinist.cli._deliver_notification", lambda *args, **kwargs: None
    )
    lifecycle = TaskLifecycle(tmp_path / ".machinist/runs")
    lifecycle.run(
        42,
        Phase.REVIEW,
        lambda claim: claim.checkpoint(
            reviewed_sha="a" * 40, finding_counts={"high": 2, "medium": 1, "low": 0}
        ),
    )

    _report_phase_outcome(
        MachinistConfig(),
        Phase.REVIEW,
        42,
        PullRequest(
            number=57, title="Task", url="pr", branch="agent/issue-42", is_draft=False
        ),
    )

    output = capsys.readouterr().out
    assert "advisory review complete" in output
    assert "3 findings (2 high, 1 medium, 0 low)" in output
    assert "ready for human review" in output
    assert "passed" not in output
    assert "gh pr view pr --web" in output


@pytest.mark.parametrize("notify_only", [False, True])
def test_shared_spec_receipt_guides_human_approval(monkeypatch, capsys, notify_only):
    from machinist.cli import _report_phase_outcome
    from machinist.lifecycle import Phase

    monkeypatch.setattr("machinist.cli._deliver_notification", lambda *a, **kw: None)
    _report_phase_outcome(
        MachinistConfig(),
        Phase.SPEC,
        42,
        PullRequest(
            18, "Task", "https://github.com/x/y/pull/18", "agent/issue-42", True
        ),
        notify_only=notify_only,
    )

    output = capsys.readouterr().out
    if notify_only:
        assert output == ""
    else:
        assert "Read the Spec" in output
        assert "machinist approve --issue 42" in output
        assert "machinist run" not in output


def test_config_commands_default_to_the_local_file_without_root_config():
    runner = CliRunner()
    with runner.isolated_filesystem():
        local = Path(".machinist/runs/local")
        local.mkdir(parents=True)
        (local / "config.yaml").write_text("version: 1\ntests:\n  command: pytest\n")

        shown = runner.invoke(main, ["config", "show"])
        assert shown.exit_code == 0, shown.output
        assert "command: pytest" in shown.output

        updated = runner.invoke(
            main, ["config", "set", "tests.command", "uv run pytest"]
        )
        assert updated.exit_code == 0, updated.output
        assert ".machinist/runs/local/config.yaml" in updated.output
        assert "uv run pytest" in (local / "config.yaml").read_text()

        valid = runner.invoke(main, ["config", "validate"])
        assert valid.exit_code == 0, valid.output
        assert ".machinist/runs/local/config.yaml" in valid.output

        Path("machinist.yaml").write_text(
            "version: 1\ntests:\n  command: root-pytest\n"
        )
        root_shown = runner.invoke(main, ["config", "show"])
        assert "command: root-pytest" in root_shown.output


def test_config_commands_route_newcomers_to_start_before_any_configuration():
    # Before the first start there is no root or local file; the local path,
    # not GitHub onboarding, is the next step.
    runner = CliRunner()
    with runner.isolated_filesystem():
        subprocess.run(["git", "init", "-q", "-b", "main"], check=True)
        for args in (
            ["config", "show"],
            ["config", "set", "tests.command", "pytest"],
        ):
            result = runner.invoke(main, args)

            assert result.exit_code != 0, args
            assert "machinist start" in result.output, args
            assert "(recommended)" not in result.output, args
        assert not Path("machinist.yaml").exists()
        assert not Path(".machinist").exists()


def _help_text(*command: str) -> str:
    result = CliRunner().invoke(main, [*command, "--help"])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_help_text_matches_the_local_first_workflow():
    onboard = _help_text("onboard")
    assert "recommended first command" not in onboard
    assert "optional GitHub automation" in onboard

    # Amendment starts from a reviewed candidate, never the initial Spec.
    amend = _help_text("amend")
    assert "Revise a local Task Spec" not in amend
    assert "reviewed local candidate" in amend

    # Local retries resume retained edits; only GitHub issues default to fresh.
    retry = _help_text("retry")
    assert "(the safe default)" not in retry
    assert "local Tasks resume" in retry
    assert "Failed Phase to retry" in retry


def test_runs_points_local_tasks_at_status(monkeypatch):
    monkeypatch.setattr("machinist.cli.has_local_configuration", lambda: True)
    runner = CliRunner()
    with runner.isolated_filesystem():
        result = runner.invoke(main, ["runs"])

        assert result.exit_code == 0, result.output
        assert "machinist status" in result.output


def _local_repository_with_workshops(tmp_path):
    from machinist.local_workspace import LocalWorkspace

    subprocess.run(["git", "config", "user.email", "test@example.com"], check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], check=True)
    Path("README.md").write_text("test repository\n")
    subprocess.run(["git", "add", "README.md"], check=True)
    subprocess.run(["git", "commit", "-qm", "initial"], check=True, capture_output=True)
    local = Path(".machinist/runs/local")
    local.mkdir(parents=True)
    (local / "config.yaml").write_text(
        "version: 1\n"
        f"workspace:\n  root: {tmp_path / 'workshops'}\n"
        "tests:\n  command: pytest\n"
        "review:\n  enabled: true\n"
        "github:\n  spec_source: local\n  manage_workflows: false\n"
    )
    config = load_config(local / "config.yaml")
    workspace = LocalWorkspace(Path.cwd(), config.workspace)
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
    ).stdout.strip()
    return (
        workspace.provision("task-1-spec", "agent/task-1", head, attempt=1),
        workspace.provision("task-2-execute", "agent/task-2", head, attempt=1),
    )


def test_clean_manages_local_task_workshops_without_root_config(tmp_path):
    runner = CliRunner()
    with runner.isolated_filesystem():
        first, second = _local_repository_with_workshops(tmp_path)

        listed = runner.invoke(main, ["clean"])
        assert listed.exit_code == 0, listed.output
        assert "Found 2 workspace(s)" in listed.output
        assert "clean T1" in listed.output

        one = runner.invoke(main, ["clean", "T1", "--force"])
        assert one.exit_code == 0, one.output
        assert "T1" in one.output
        assert not first.exists()
        assert second.exists()

        everything = runner.invoke(main, ["clean", "--all", "--force"])
        assert everything.exit_code == 0, everything.output
        assert not second.exists()


def test_clean_refuses_an_actively_claimed_local_task(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "machinist.cli.TaskLifecycle.claim_held", lambda self, issue: issue == 2
    )
    runner = CliRunner()
    with runner.isolated_filesystem():
        first, second = _local_repository_with_workshops(tmp_path)

        refused = runner.invoke(main, ["clean", "--task", "T2", "--force"])
        assert refused.exit_code != 0
        assert "T2" in refused.output and "claimed" in refused.output
        assert second.exists()

        everything = runner.invoke(main, ["clean", "--all", "--force"])
        assert everything.exit_code != 0
        assert "T2" in everything.output
        assert second.exists()


def test_harnesses_command_json_and_text_and_help_group(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    runner = _BaseCliRunner()

    # Unpatched call must work cleanly outside any Git repository.
    live_json = runner.invoke(main, ["harnesses", "--json"])
    assert live_json.exit_code == 0, live_json.output
    live_payload = json.loads(live_json.output)
    assert live_payload["schema_version"] == 1
    assert [item["name"] for item in live_payload["harnesses"][:5]] == [
        "claude-code",
        "codex",
        "opencode",
        "pi",
        "goose",
    ]
    assert isinstance(live_payload["plugin_failures"], list)

    fake_payload = {
        "schema_version": 1,
        "harnesses": [
            {
                "name": "claude-code",
                "display_name": "Claude Code",
                "builtin": True,
                "default_command": "claude",
                "executable_path": "/usr/local/bin/claude",
                "installed": True,
                "auto_select": True,
                "phases": ["spec", "execute", "review"],
                "spec_custody": "cli-enforced",
                "supports_ci_spec": True,
                "documentation_url": "https://docs.anthropic.com/en/docs/claude-code",
            },
            {
                "name": "goose",
                "display_name": "Goose",
                "builtin": True,
                "default_command": "goose",
                "executable_path": None,
                "installed": False,
                "auto_select": False,
                "phases": ["spec", "execute", "review"],
                "spec_custody": "advisory",
                "supports_ci_spec": False,
                "documentation_url": "https://goose-docs.ai/docs/",
            },
            {
                "name": "acme-reviewer",
                "display_name": "Acme Reviewer",
                "builtin": False,
                "default_command": "acme",
                "executable_path": "/opt/bin/acme",
                "installed": True,
                "auto_select": True,
                "phases": ["spec", "review"],
                "spec_custody": "advisory",
                "supports_ci_spec": False,
                "documentation_url": "https://example.com/acme",
            },
        ],
        "plugin_failures": [
            {
                "entry_point": "broken",
                "value": "acme:broken",
                "message": "boom",
            }
        ],
    }
    monkeypatch.setattr(
        "machinist.cli.list_harness_inventory",
        lambda: fake_payload,
    )

    json_result = runner.invoke(main, ["harnesses", "--json"])
    assert json_result.exit_code == 0, json_result.output
    assert json.loads(json_result.output) == fake_payload

    text_result = runner.invoke(main, ["harnesses"])
    assert text_result.exit_code == 0, text_result.output
    assert "claude-code" in text_result.output
    assert "/usr/local/bin/claude" in text_result.output
    assert "built-in" in text_result.output
    assert "not on PATH" in text_result.output
    assert "acme-reviewer" in text_result.output
    assert "plugin" in text_result.output
    assert "spec, review" in text_result.output
    assert "broken" in text_result.output
    assert "acme:broken" in text_result.output
    assert "boom" in text_result.output

    help_result = runner.invoke(main, ["--help"])
    assert help_result.exit_code == 0, help_result.output
    readiness_section = help_result.output.split("Readiness and settings:", 1)[1].split(
        "\n\n", 1
    )[0]
    assert "harnesses" in readiness_section


def test_clean_prune_rounds_safety_and_json_contract(tmp_path, monkeypatch):
    from machinist.lifecycle import Phase, TaskLifecycle
    from machinist.local_tasks import LocalTaskStore
    from machinist.local_workspace import LocalWorkspace

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"], check=True
    )
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", "initial"],
        check=True,
        capture_output=True,
    )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    local_dir = repo / ".machinist/runs/local"
    local_dir.mkdir(parents=True)
    (local_dir / "config.yaml").write_text(
        "version: 1\n"
        f"workspace:\n  root: {tmp_path / 'workshops'}\n"
        "tests:\n  command: pytest\n"
        "review:\n  enabled: true\n"
        "github:\n  spec_source: local\n  manage_workflows: false\n",
        encoding="utf-8",
    )

    store = LocalTaskStore(repo)
    lifecycle = TaskLifecycle(local_dir, repo_root=repo)
    repo_key = str(repo.resolve())
    spec_sha = "a" * 40
    cand_sha = "b" * 40

    def _seed_task(title: str, *, state: str):
        task = store.create(
            title,
            "Task details.",
            base_branch="main",
            base_sha=head,
            branch_prefix="agent/",
        )
        num = task.number
        if state == "abandoned":
            store.update(
                task,
                abandoned={
                    "abandoned_at": "2026-12-22T00:00:00+00:00",
                    "previous_state": "needs_human",
                    "reason": "superseded",
                },
            )
            return task
        approval = {
            "repository": repo_key,
            "task_id": task.id,
            "spec_sha": spec_sha,
            "actor": "tester",
            "approved_at": "2026-12-22T00:00:00+00:00",
        }
        lifecycle.run(
            num, Phase.SPEC, lambda claim: claim.checkpoint(spec_sha=spec_sha)
        )
        if state == "needs_human":
            store.update(
                task,
                spec_sha=spec_sha,
                approval=approval,
                rework={"status": "needs_human", "rounds_used": 1, "max_rounds": 1},
            )
            return task
        lifecycle.run(
            num,
            Phase.EXECUTE,
            lambda claim: claim.checkpoint(
                approved_sha=spec_sha, implementation_sha=cand_sha
            ),
        )
        lifecycle.run(
            num, Phase.REVIEW, lambda claim: claim.checkpoint(reviewed_sha=cand_sha)
        )
        integration = (
            {"status": "integrated", "integrated_sha": cand_sha}
            if state == "integrated"
            else None
        )
        store.update(
            task,
            spec_sha=spec_sha,
            approval=approval,
            candidate_sha=cand_sha,
            review_report={"completed": True, "reviewed_sha": cand_sha},
            integration=integration,
        )
        return task

    t1 = _seed_task("Integrated task", state="integrated")
    t2 = _seed_task("Abandoned task", state="abandoned")
    t3 = _seed_task("Escalated task", state="needs_human")
    t4 = _seed_task("Ready task", state="ready to integrate")
    t5 = _seed_task("Claimed integrated task", state="integrated")

    for branch in (
        f"agent/task-{t1.number}",
        "agent/T1-r1",
        "agent/T1-r2",
        f"agent/task-{t2.number}",
        "agent/T2-r1",
        f"agent/task-{t3.number}",
        "agent/T3-r1",
        f"agent/task-{t4.number}",
        "agent/T4-r1",
        f"agent/task-{t5.number}",
        "agent/T5-r1",
    ):
        subprocess.run(
            ["git", "-C", str(repo), "branch", branch, head],
            check=True,
        )

    # Give active T3 a retained Workshop to verify refusal happens before removal.
    local_cfg = load_config(local_dir / "config.yaml")
    ws = LocalWorkspace(repo, local_cfg.workspace)
    t3_ws = ws.provision("task-3-execute", "agent/task-3", head, attempt=1)

    monkeypatch.setattr(
        "machinist.cli.TaskLifecycle.claim_held",
        lambda self, issue: issue == t5.number,
    )
    monkeypatch.chdir(repo)
    runner = CliRunner()

    # Review Focus #5: bare --prune-rounds and --issue --prune-rounds exit 2.
    for bad_args in (
        ["clean", "--prune-rounds"],
        ["clean", "--prune-rounds", "--json"],
        ["clean", "--issue", "1", "--prune-rounds"],
        ["clean", "--issue", "1", "--prune-rounds", "--json"],
        ["clean", "--issue", "1", "--all", "--prune-rounds"],
        ["clean", "--issue", "1", "--all", "--prune-rounds", "--json"],
    ):
        bad = runner.invoke(main, bad_args)
        assert bad.exit_code == 2, (bad_args, bad.output)
        assert "--prune-rounds requires a local Task target or --all." in bad.output

    # List mode reports ONLY terminal unclaimed Tasks (even with zero retained Workshops).
    listed_json = runner.invoke(main, ["clean", "--json"])
    assert listed_json.exit_code == 0, listed_json.output
    listed_payload = json.loads(listed_json.stdout)
    assert listed_payload["prunable_round_branches"] == [
        {
            "task_id": "T1",
            "state": "integrated",
            "branches": ["agent/T1-r1", "agent/T1-r2"],
        },
        {"task_id": "T2", "state": "abandoned", "branches": ["agent/T2-r1"]},
    ]
    listed_human = runner.invoke(main, ["clean"])
    assert listed_human.exit_code == 0, listed_human.output
    assert "agent/T1-r1" in listed_human.output
    assert "clean T1 --prune-rounds" in listed_human.output

    # Active and claimed targeted --prune-rounds refuse without deleting refs or Workshops.
    for active_id, kept_ref in (("T3", "agent/T3-r1"), ("T4", "agent/T4-r1")):
        refused = runner.invoke(main, ["clean", active_id, "--prune-rounds"])
        assert refused.exit_code == 1, refused.output
        assert "kept while" in refused.output
        assert ws.branch_sha(kept_ref) == head
    assert t3_ws.exists()

    refused_claimed = runner.invoke(main, ["clean", "T5", "--prune-rounds"])
    assert refused_claimed.exit_code == 1, refused_claimed.output
    assert "claimed" in refused_claimed.output
    assert ws.branch_sha("agent/T5-r1") == head

    # Targeted --prune-rounds on integrated T1 with ZERO retained Workshops prunes round refs only.
    pruned_t1 = runner.invoke(main, ["clean", "T1", "--prune-rounds", "--json"])
    assert pruned_t1.exit_code == 0, pruned_t1.output
    assert json.loads(pruned_t1.stdout) == {
        "schema_version": 1,
        "action": "remove",
        "configured": True,
        "workspaces": [],
        "removed": [],
        "pruned_branches": ["agent/T1-r1", "agent/T1-r2"],
    }
    assert ws.branch_sha("agent/T1-r1") is None
    assert ws.branch_sha("agent/T1-r2") is None
    assert ws.branch_sha("agent/task-1") == head

    # Omitting --prune-rounds emits pruned_branches: [].
    plain_t2 = runner.invoke(main, ["clean", "T2", "--json"])
    assert plain_t2.exit_code == 0, plain_t2.output
    assert json.loads(plain_t2.stdout)["pruned_branches"] == []
    assert ws.branch_sha("agent/T2-r1") == head

    # Batch --all --prune-rounds removes Workshop and prunes terminal unclaimed T2, skipping T3/T4/T5.
    batch = runner.invoke(
        main, ["clean", "--all", "--prune-rounds", "--force", "--json"]
    )
    assert batch.exit_code == 0, batch.output
    batch_payload = json.loads(batch.stdout)
    assert batch_payload["pruned_branches"] == ["agent/T2-r1"]
    assert not t3_ws.exists()
    assert ws.branch_sha("agent/T2-r1") is None
    assert ws.branch_sha("agent/task-2") == head
    assert ws.branch_sha("agent/T3-r1") == head
    assert ws.branch_sha("agent/T4-r1") == head
    assert ws.branch_sha("agent/T5-r1") == head


def test_clean_all_without_prune_rounds_ignores_corrupt_task_record(
    tmp_path, monkeypatch
):
    from machinist.local_workspace import LocalWorkspace

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(repo)], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.email", "test@example.com"], check=True
    )
    subprocess.run(
        ["git", "-C", str(repo), "config", "user.name", "Test User"], check=True
    )
    (repo / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "commit", "-qm", "initial"],
        check=True,
        capture_output=True,
    )
    head = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    local_dir = repo / ".machinist/runs/local"
    tasks_dir = local_dir / "tasks"
    tasks_dir.mkdir(parents=True)
    (local_dir / "config.yaml").write_text(
        "version: 1\n"
        f"workspace:\n  root: {tmp_path / 'workshops'}\n"
        "tests:\n  command: pytest\n"
        "review:\n  enabled: true\n"
        "github:\n  spec_source: local\n  manage_workflows: false\n",
        encoding="utf-8",
    )
    (tasks_dir / "T1.json").write_text("{corrupt json", encoding="utf-8")

    local_cfg = load_config(local_dir / "config.yaml")
    ws = LocalWorkspace(repo, local_cfg.workspace)
    t1_ws = ws.provision("task-1-execute", "agent/task-1", head, attempt=1)
    assert t1_ws.exists()

    monkeypatch.chdir(repo)
    runner = CliRunner()
    result = runner.invoke(main, ["clean", "--all", "--force", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    assert payload["action"] == "remove"
    assert payload["pruned_branches"] == []
    assert not t1_ws.exists()
