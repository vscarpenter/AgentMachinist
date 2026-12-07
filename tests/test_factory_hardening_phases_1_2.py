"""End-to-end local workflow contracts for Phases 1 and 2 hardening."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from machinist.config import MachinistConfig
from machinist.lifecycle import Phase, RunStatus
from machinist.local_tasks import LocalTaskStore
from machinist.local_workflow import LocalWorkflow, LocalWorkflowError
from machinist.phases.review import ReviewPhaseError


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


STRUCTURED_SPEC = """\
# Spec: Improve answer (T1)

## Summary
Return two from answer() and verify via unit tests.

## Requirements
1. Return integer 2 from answer().

## Acceptance Criteria
- [AC-1] answer() returns 2. (verify: unit)
- [AC-2] Regression test asserts answer() == 2. (verify: command)

## Proposed approach
Update feature.py and tests/test_feature.py.

## Risks
None identified.

## Testing plan
Run unittest suite.

## Out of scope
Additional functions.

## Open questions
None.
"""


class ScriptedHarness:
    name = "fake"
    config = MachinistConfig().harness

    def __init__(self, *, spec_text: str = STRUCTURED_SPEC, review_output=None):
        self.spec_text = spec_text
        self.review_output = review_output
        self.edit_extra = None
        self.review_prompts: list[str] = []

    def generate_spec(self, prompt: str, cwd: Path) -> str:
        return self.spec_text

    def implement(self, prompt: str, cwd: Path) -> str:
        (cwd / "feature.py").write_text("def answer():\n    return 2\n")
        (cwd / "tests/test_feature.py").write_text(
            "import unittest\nfrom feature import answer\n"
            "class TestFeature(unittest.TestCase):\n"
            "    def test_answer(self): self.assertEqual(answer(), 2)\n"
        )
        if self.edit_extra is not None:
            self.edit_extra(cwd)
        return "Implemented."

    def review(self, prompt: str, cwd: Path) -> str:
        self.review_prompts.append(prompt)
        if callable(self.review_output):
            return self.review_output(prompt, cwd)
        if self.review_output is not None:
            return self.review_output
        return json.dumps(
            {
                "schema_version": 1,
                "verdict": "PASS",
                "criteria": [
                    {
                        "id": "AC-1",
                        "verify": "unit",
                        "met": True,
                        "evidence": "feature.py returns 2",
                        "gap": None,
                    },
                    {
                        "id": "AC-2",
                        "verify": "command",
                        "met": True,
                        "evidence": "unittest gate passed",
                        "gap": None,
                    },
                ],
                "findings": [],
                "summary": "All criteria satisfied.",
            }
        )


def make_repo(
    tmp_path: Path, *, risk_policy: dict | None = None
) -> tuple[Path, MachinistConfig]:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    for key, value in (
        ("user.name", "Test"),
        ("user.email", "test@example.invalid"),
        ("maintenance.auto", "false"),
    ):
        git(root, "config", key, value)
    (root / ".gitignore").write_text("__pycache__/\n/.machinist/runs/\n")
    (root / "feature.py").write_text("def answer():\n    return 1\n")
    (root / "tests").mkdir()
    (root / "tests/test_feature.py").write_text(
        "import unittest\nfrom feature import answer\n"
        "class TestFeature(unittest.TestCase):\n"
        "    def test_answer(self): self.assertEqual(answer(), 1)\n"
    )
    git(root, "add", ".")
    git(root, "commit", "-qm", "baseline")
    raw_config: dict = {
        "workspace": {"root": str(tmp_path / "workshops")},
        "tests": {"command": f"{sys.executable} -B -m unittest discover -s tests"},
        "review": {"enabled": True},
    }
    if risk_policy is not None:
        raw_config["risk_policy"] = risk_policy
    return root, MachinistConfig.model_validate(raw_config)


def test_phases_1_and_2_write_run_review_and_risk_artifacts_and_surface_in_status(
    tmp_path: Path,
):
    root, config = make_repo(tmp_path)
    harness = ScriptedHarness()
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )

    task = workflow.start("Improve answer")
    artifact_dir = root / ".machinist/runs/local/T1"
    run_after_spec = json.loads((artifact_dir / "run.json").read_text())
    assert run_after_spec["schema_version"] == 1
    assert run_after_spec["task_id"] == "T1"
    assert run_after_spec["spec_sha"] == task.spec_sha
    assert "legacy_unstructured_spec" not in run_after_spec["advisory_notes"]

    task = workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    # Review prompt carries structured verdict instructions.
    assert "AC-1" in harness.review_prompts[0]
    assert "verdict" in harness.review_prompts[0]

    # review.json, review.md, risk.json, run.json all exist and match exact SHAs.
    review_json = json.loads((artifact_dir / "review.json").read_text())
    assert review_json["schema_version"] == 1
    assert review_json["task_id"] == "T1"
    assert review_json["round"] == 1
    assert review_json["spec_sha"] == task.spec_sha
    assert review_json["candidate_sha"] == task.candidate_sha
    assert review_json["verdict"] == "PASS"
    assert [c["id"] for c in review_json["criteria"]] == ["AC-1", "AC-2"]
    assert "[PASS] AC-1 (unit)" in (artifact_dir / "review.md").read_text()

    risk_json = json.loads((artifact_dir / "risk.json").read_text())
    assert risk_json["schema_version"] == 1
    assert risk_json["tier"] == "standard"
    assert risk_json["files_changed"] == 2
    assert risk_json["tripwires"] == []

    run_json = json.loads((artifact_dir / "run.json").read_text())
    assert run_json["risk_tier"] == "standard"
    assert run_json["review_verdict"] == "PASS"
    assert run_json["review_parse_status"] == "valid"
    assert len(run_json["rounds"]) == 1
    assert run_json["rounds"][0]["review_verdict"] == "PASS"

    status = workflow.status(task.id)
    assert status["review"] == review_json
    assert status["risk"] == risk_json

    integrated = workflow.integrate(task.id)
    run_final = json.loads((artifact_dir / "run.json").read_text())
    assert run_final["outcome"] == "integrated"
    assert run_final["integrated_sha"] == integrated.candidate_sha
    assert run_final["completed_at"] is not None


def test_review_override_forces_fail_when_criterion_unmet_despite_pass_claim(
    tmp_path: Path,
):
    root, config = make_repo(tmp_path)
    harness = ScriptedHarness(
        review_output=json.dumps(
            {
                "schema_version": 1,
                "verdict": "PASS",
                "criteria": [
                    {
                        "id": "AC-1",
                        "verify": "unit",
                        "met": True,
                        "evidence": "checked",
                        "gap": None,
                    },
                    {
                        "id": "AC-2",
                        "verify": "command",
                        "met": False,
                        "evidence": "missing assertion",
                        "gap": "asserts 1 instead of 2",
                    },
                ],
                "findings": [],
                "summary": "Looks fine.",
            }
        )
    )
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )

    task = workflow.start("Improve answer")
    task = workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    review_json = json.loads(
        (root / ".machinist/runs/local/T1/review.json").read_text()
    )
    assert review_json["verdict"] == "FAIL"
    assert "unmet_criterion" in review_json["override_reasons"]
    assert workflow.status(task.id)["review"]["verdict"] == "FAIL"


def test_malformed_review_output_persists_review_md_and_needs_human_in_run_json(
    tmp_path: Path,
):
    root, config = make_repo(tmp_path)
    raw_bad = "Here are my thoughts without any JSON block."
    harness = ScriptedHarness(review_output=raw_bad)
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )

    task = workflow.start("Improve answer")
    with pytest.raises(ReviewPhaseError, match="valid JSON"):
        workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    artifact_dir = root / ".machinist/runs/local/T1"
    assert (artifact_dir / "review.md").read_text() == raw_bad
    review_json = json.loads((artifact_dir / "review.json").read_text())
    assert review_json["verdict"] == "NEEDS_HUMAN"
    assert review_json["review_parse_status"] == "invalid"
    run_json = json.loads((artifact_dir / "run.json").read_text())
    assert run_json["review_parse_status"] == "invalid"
    assert run_json["review_verdict"] == "NEEDS_HUMAN"
    assert (
        workflow.lifecycle.record(task.number, Phase.REVIEW).status is RunStatus.FAILED
    )


def test_legacy_unstructured_spec_records_advisory_note_in_run_json(tmp_path: Path):
    root, config = make_repo(tmp_path)
    harness = ScriptedHarness(
        spec_text="# Spec\n\nReturn two from answer.\n",
        review_output=json.dumps(
            {"version": 1, "summary": "Matches spec.", "findings": []}
        ),
    )
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )

    task = workflow.start("Improve answer")
    run_json = json.loads((root / ".machinist/runs/local/T1/run.json").read_text())
    assert "legacy_unstructured_spec" in run_json["advisory_notes"]

    task = workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")
    review_json = json.loads(
        (root / ".machinist/runs/local/T1/review.json").read_text()
    )
    assert review_json["verdict"] == "PASS"
    assert review_json["review_parse_status"] == "legacy"


def test_elevated_risk_requires_ack_elevated_when_policy_enforces_it(tmp_path: Path):
    root, config = make_repo(
        tmp_path,
        risk_policy={
            "max_diff_lines": 400,
            "max_files_changed": 15,
            "require_elevated_ack": True,
            "protected_paths": ["**/migrations/**"],
        },
    )
    harness = ScriptedHarness()

    def touch_migration(cwd: Path) -> None:
        migrations = cwd / "db/migrations"
        migrations.mkdir(parents=True)
        (migrations / "0042_tz.sql").write_text("SELECT 1;\n")

    harness.edit_extra = touch_migration
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )

    task = workflow.start("Improve answer and add migration")
    task = workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    risk_json = json.loads((root / ".machinist/runs/local/T1/risk.json").read_text())
    assert risk_json["tier"] == "elevated"
    assert risk_json["tripwires"][0]["rule"] == "protected_path"
    assert risk_json["tripwires"][0]["matches"] == ["db/migrations/0042_tz.sql"]

    with pytest.raises(LocalWorkflowError, match="--ack-elevated"):
        workflow.integrate(task.id)
    assert workflow.store.get(task.id).integration is None

    integrated = workflow.integrate(task.id, ack_elevated=True)
    assert integrated.integration["observed_sha"] == integrated.candidate_sha


def test_existing_022_task_json_without_risk_report_remains_readable(tmp_path: Path):
    root, _config = make_repo(tmp_path)
    store = LocalTaskStore(root)
    task = store.create(
        "Legacy task", "Body", "main", git(root, "rev-parse", "HEAD"), "agent/"
    )
    task_file = store.tasks_dir / "T1.json"
    payload = json.loads(task_file.read_text())
    payload.pop("risk_report", None)
    task_file.write_text(json.dumps(payload))

    loaded = store.get(task.id)
    assert loaded.id == "T1"
    assert loaded.risk_report is None


def test_cli_status_renders_risk_banner_and_criteria_checklist_and_json_includes_review(
    tmp_path: Path, monkeypatch
):
    from click.testing import CliRunner

    from machinist.cli import main

    root, config = make_repo(tmp_path)
    harness = ScriptedHarness(
        review_output=json.dumps(
            {
                "schema_version": 1,
                "verdict": "PASS",
                "criteria": [
                    {
                        "id": "AC-1",
                        "verify": "unit",
                        "met": True,
                        "evidence": "checked",
                        "gap": None,
                    },
                    {
                        "id": "AC-2",
                        "verify": "command",
                        "met": False,
                        "evidence": "missing assertion",
                        "gap": "CLI returned 1",
                    },
                ],
                "findings": [],
                "summary": "AC-2 gap found.",
            }
        )
    )
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )
    task = workflow.start("Improve answer")
    workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    monkeypatch.setattr("machinist.local_cli.find_repository_root", lambda cwd: root)
    monkeypatch.setattr("machinist.local_cli.load_local_config", lambda r: config)
    monkeypatch.setattr("machinist.local_cli._workflow", lambda *a, **k: workflow)

    runner = CliRunner()
    text_result = runner.invoke(main, ["status", "T1"])
    assert text_result.exit_code == 0, text_result.output
    assert "Risk: STANDARD (0 tripwires," in text_result.output
    assert "Review verdict: FAIL (override: unmet_criterion)" in text_result.output
    assert "[PASS] AC-1 (unit)" in text_result.output
    assert "[FAIL] AC-2 (command)" in text_result.output

    json_result = runner.invoke(main, ["status", "T1", "--json"])
    assert json_result.exit_code == 0, json_result.output
    payload = json.loads(json_result.output)
    assert payload["review"]["verdict"] == "FAIL"
    assert [c["id"] for c in payload["review"]["criteria"]] == ["AC-1", "AC-2"]
    assert payload["risk"]["tier"] == "standard"


def test_cli_integrate_enforces_ack_elevated_and_accepts_tty_confirmation(
    tmp_path: Path, monkeypatch
):
    from click.testing import CliRunner

    from machinist.cli import main

    root, config = make_repo(
        tmp_path,
        risk_policy={
            "max_diff_lines": 400,
            "max_files_changed": 15,
            "require_elevated_ack": True,
            "protected_paths": ["**/auth/**"],
        },
    )
    harness = ScriptedHarness()

    def touch_auth(cwd: Path) -> None:
        auth = cwd / "src/auth"
        auth.mkdir(parents=True)
        (auth / "tokens.py").write_text("TOKEN = 'v2'\n")

    harness.edit_extra = touch_auth
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )
    task = workflow.start("Update auth tokens")
    workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    monkeypatch.setattr("machinist.local_cli.find_repository_root", lambda cwd: root)
    monkeypatch.setattr("machinist.local_cli.load_local_config", lambda r: config)
    monkeypatch.setattr("machinist.local_cli._workflow", lambda *a, **k: workflow)
    monkeypatch.setattr("machinist.local_cli.stdin_is_interactive", lambda: False)

    runner = CliRunner()
    refused = runner.invoke(main, ["integrate", "T1"])
    assert refused.exit_code != 0
    assert "--ack-elevated" in refused.output
    assert "Risk: ELEVATED" in refused.output

    # Interactive decline leaves base untouched.
    monkeypatch.setattr("machinist.local_cli.stdin_is_interactive", lambda: True)
    declined = runner.invoke(main, ["integrate", "T1"], input="n\n")
    assert declined.exit_code != 0
    assert "declined" in declined.output

    # Explicit --ack-elevated succeeds non-interactively.
    monkeypatch.setattr("machinist.local_cli.stdin_is_interactive", lambda: False)
    accepted = runner.invoke(main, ["integrate", "T1", "--ack-elevated"])
    assert accepted.exit_code == 0, accepted.output
    assert "State: integrated" in accepted.output


def test_inspect_shows_risk_banner_and_review_criteria_without_writing_files(
    tmp_path: Path,
):
    import yaml

    from machinist.local_inspection import (
        build_local_inspection,
        render_local_inspection,
    )

    root, config = make_repo(tmp_path)
    config_file = root / ".machinist/runs/local/config.yaml"
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(
        yaml.safe_dump(
            {
                **config.model_dump(mode="json", exclude_unset=True),
                "github": {"spec_source": "local", "manage_workflows": False},
            }
        )
    )
    harness = ScriptedHarness()
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )
    task = workflow.start("Improve answer")
    workflow.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    payload = build_local_inspection(root, task.id)
    text = render_local_inspection(root, task.id)

    assert payload["risk"]["tier"] == "standard"
    assert payload["review"]["verdict"] == "PASS"
    assert [c["id"] for c in payload["review"]["criteria"]] == ["AC-1", "AC-2"]
    assert payload["spec"]["criteria"]["count"] == 2
    assert "Risk: STANDARD" in text
    assert "[PASS] AC-1 (unit)" in text


def test_rehearse_verifies_contradictory_pass_override_to_fail(tmp_path: Path):
    from machinist.rehearsal import (
        _FakeHarness,
        run_local_rehearsal,
        verify_rehearsal_verdict_override,
    )

    result = run_local_rehearsal(temp_parent=tmp_path)
    assert result.integrated_sha == result.candidate_sha

    plan = _FakeHarness().generate_spec("prompt", tmp_path)
    verify_rehearsal_verdict_override(
        spec_text=plan, spec_sha="a" * 40, candidate_sha="b" * 40
    )


def test_onboard_writes_manifest_matched_starter_risk_policy(
    tmp_path: Path, monkeypatch
):
    from click.testing import CliRunner

    from machinist.cli import main
    from machinist.config import load_config

    repo = tmp_path / "py_repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    (repo / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
    (repo / "uv.lock").write_text("")
    monkeypatch.chdir(repo)

    runner = CliRunner()
    result = runner.invoke(main, ["onboard", "--no-input", "--no-workflows"])
    assert result.exit_code == 0, result.output

    loaded = load_config(repo / "machinist.yaml")
    assert loaded.risk_policy.require_elevated_ack is True
    assert "pyproject.toml" in loaded.risk_policy.protected_paths
    assert "uv.lock" in loaded.risk_policy.protected_paths
    assert "package.json" not in loaded.risk_policy.protected_paths
    assert "machinist.yaml" in loaded.risk_policy.protected_paths
    assert ".machinist/**" in loaded.risk_policy.protected_paths
