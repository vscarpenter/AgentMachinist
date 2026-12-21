"""Contract tests for Phase 3 visual evidence capture and doctor probing."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from machinist.config import MachinistConfig
from machinist.criteria import AcceptanceCriterion
from machinist.doctor import CheckLevel
from machinist.local_doctor import local_fix_hint_for_check_name, run_local_doctor
from machinist.visual_evidence import (
    VisualEvidenceError,
    capture_visual_evidence,
    format_review_visual_evidence_section,
    load_visual_evidence,
    probe_screenshot_command,
    should_capture_visual_evidence,
    snapshot_visual_evidence,
)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "maintenance.auto", "false")
    _git(root, "config", "user.name", "Visual Test")
    _git(root, "config", "user.email", "visual@example.com")
    (root / "ui.txt").write_text("before-layout\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "base")
    return root


def test_evidence_config_defaults_and_validation() -> None:
    default = MachinistConfig()
    assert default.evidence.screenshot_cmd is None
    assert default.evidence.timeout_seconds == 120

    valid = MachinistConfig.model_validate(
        {
            "evidence": {
                "screenshot_cmd": "npm run screenshot -- --out {output_dir}",
                "timeout_seconds": 90,
            }
        }
    )
    assert valid.evidence.screenshot_cmd == "npm run screenshot -- --out {output_dir}"
    assert valid.evidence.timeout_seconds == 90

    for bad in (
        {"evidence": {"screenshot_cmd": "   "}},
        {"evidence": {"screenshot_cmd": "echo a\necho b"}},
        {"evidence": {"screenshot_cmd": "echo \x00"}},
        {"evidence": {"timeout_seconds": 0}},
        {"evidence": {"timeout_seconds": True}},
        {"evidence": {"unknown_key": 1}},
    ):
        with pytest.raises(ValueError):
            MachinistConfig.model_validate(bad)


def test_should_capture_visual_evidence_rules() -> None:
    unit_only = (AcceptanceCriterion(id="AC-1", text="Unit passes.", verify="unit"),)
    with_screenshot = (
        AcceptanceCriterion(id="AC-1", text="Unit passes.", verify="unit"),
        AcceptanceCriterion(
            id="AC-2", text="Banner renders at 1280px.", verify="screenshot"
        ),
    )
    unconfigured = MachinistConfig()
    configured = MachinistConfig.model_validate(
        {"evidence": {"screenshot_cmd": "echo ok"}}
    )

    assert not should_capture_visual_evidence(unconfigured, with_screenshot)
    assert not should_capture_visual_evidence(configured, unit_only)
    assert should_capture_visual_evidence(configured, with_screenshot)
    assert should_capture_visual_evidence(configured, unit_only, force=True)

    with pytest.raises(VisualEvidenceError, match="evidence.screenshot_cmd"):
        should_capture_visual_evidence(unconfigured, unit_only, force=True)


def test_capture_visual_evidence_runs_against_base_and_candidate_shas(
    git_repo: Path, tmp_path: Path
) -> None:
    base_sha = _git(git_repo, "rev-parse", "HEAD")
    (git_repo / "ui.txt").write_text("after-layout\n")
    _git(git_repo, "add", "ui.txt")
    _git(git_repo, "commit", "-qm", "candidate")
    candidate_sha = _git(git_repo, "rev-parse", "HEAD")
    # Reset main back to base so candidate exists only as a distinct commit object
    _git(git_repo, "branch", "machinist/task-1", candidate_sha)
    _git(git_repo, "reset", "--hard", base_sha)

    script = tmp_path / "capture.py"
    script.write_text(
        "import os, pathlib, sys\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "content = pathlib.Path('ui.txt').read_text().strip()\n"
        "stage = os.environ['MACHINIST_EVIDENCE_STAGE']\n"
        "(out / 'home.png').write_bytes(f'PNG:{stage}:{content}'.encode())\n"
        "if stage == 'after':\n"
        "    (out / 'mobile.png').write_bytes(b'PNG:mobile')\n"
    )
    config = MachinistConfig.model_validate(
        {
            "workspace": {"root": str(tmp_path / "workshops")},
            "evidence": {
                "screenshot_cmd": f"{sys.executable} {script} {{output_dir}}",
                "timeout_seconds": 30,
            },
        }
    )

    summary = capture_visual_evidence(
        git_repo,
        config,
        task_id="T1",
        base_sha=base_sha,
        candidate_sha=candidate_sha,
    )

    assert summary.before_files == ("home.png",)
    assert summary.after_files == ("home.png", "mobile.png")
    assert summary.paired_files == ("home.png",)
    assert summary.before_only == ()
    assert summary.after_only == ("mobile.png",)

    before_png = git_repo / ".machinist/runs/local/T1/evidence/before/home.png"
    after_png = git_repo / ".machinist/runs/local/T1/evidence/after/home.png"
    assert before_png.read_bytes() == b"PNG:before:before-layout"
    assert after_png.read_bytes() == b"PNG:after:after-layout"

    loaded = load_visual_evidence(git_repo, "T1")
    assert loaded is not None
    assert loaded["paired_files"] == ["home.png"]
    assert loaded["after_only"] == ["mobile.png"]

    snap = snapshot_visual_evidence(git_repo, "T1")
    assert set(snap) == {"before/home.png", "after/home.png", "after/mobile.png"}

    section = format_review_visual_evidence_section(summary)
    assert "## Visual Evidence (Read-Only)" in section
    assert "`home.png`" in section
    assert "`after/mobile.png`" in section


def test_capture_visual_evidence_rejects_symlinks_in_output(
    git_repo: Path, tmp_path: Path
) -> None:
    sha = _git(git_repo, "rev-parse", "HEAD")
    secret = tmp_path / "outside.txt"
    secret.write_text("secret\n")
    script = tmp_path / "bad_capture.py"
    script.write_text(
        f"import pathlib, sys\n(pathlib.Path(sys.argv[1]) / 'leak.png').symlink_to({str(secret)!r})\n"
    )
    config = MachinistConfig.model_validate(
        {
            "workspace": {"root": str(tmp_path / "workshops")},
            "evidence": {
                "screenshot_cmd": f"{sys.executable} {script} {{output_dir}}",
                "timeout_seconds": 30,
            },
        }
    )

    with pytest.raises(VisualEvidenceError, match="regular files only"):
        capture_visual_evidence(
            git_repo,
            config,
            task_id="T1",
            base_sha=sha,
            candidate_sha=sha,
        )


def test_doctor_local_probes_screenshot_cmd_when_run_gates_passed(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_expanduser = Path.expanduser
    monkeypatch.setattr(
        Path,
        "expanduser",
        lambda path: (
            tmp_path / "workshops"
            if str(path) == "~/.machinist/workspaces"
            else original_expanduser(path)
        ),
    )
    (git_repo / "pyproject.toml").write_text(
        '[project]\nname="demo"\nversion="0"\ndependencies=["pytest"]\n'
    )
    (git_repo / "machinist.yaml").write_text(
        "evidence:\n  screenshot_cmd: 'missing-shot-tool --out {output_dir}'\n"
    )
    _git(git_repo, "add", ".")
    _git(git_repo, "commit", "-qm", "configure screenshot_cmd")

    def fake_which(name: str) -> str | None:
        return f"/bin/{name}" if name in {"git", "codex", "python", "pytest"} else None

    def probe_runner(args, **kwargs):
        if args[0] == "git":
            return subprocess.run(args, **kwargs)
        return subprocess.CompletedProcess(args, 0, "codex 1.0; logged in", "")

    # Without --run-gates: read-only screenshot_cmd probe still runs (gates stay skipped)
    quiet_report = run_local_doctor(
        git_repo, which=fake_which, runner=probe_runner, run_gates=False
    )
    quiet_checks = {c.name: c for c in quiet_report.checks}
    assert quiet_checks["visual evidence"].level is CheckLevel.FAIL
    assert "missing-shot-tool" in quiet_checks["visual evidence"].detail
    assert quiet_checks["visual evidence"].fix_hint == local_fix_hint_for_check_name(
        "visual evidence"
    )
    assert quiet_checks["verification execution"].level is CheckLevel.WARN

    # With --run-gates: probes screenshot_cmd and fails when missing
    gated_report = run_local_doctor(
        git_repo,
        which=fake_which,
        runner=probe_runner,
        run_gates=True,
        gate_runner=lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    checks = {c.name: c for c in gated_report.checks}
    assert checks["visual evidence"].level is CheckLevel.FAIL
    assert "missing-shot-tool" in checks["visual evidence"].detail
    assert local_fix_hint_for_check_name("visual evidence")

    # When executable is available, probe passes
    ok_check = probe_screenshot_command(
        MachinistConfig.model_validate(
            {"evidence": {"screenshot_cmd": "shot-cli --out {output_dir}"}}
        ),
        git_repo,
        lambda name: "/usr/bin/shot-cli" if name == "shot-cli" else None,
    )
    assert ok_check is not None
    assert ok_check.level is CheckLevel.PASS
