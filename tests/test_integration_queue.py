"""Contract and real-Git integration tests for Phase 5 serialized integration queue."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from machinist.cli import main
from machinist.config import MachinistConfig
from machinist.integration_queue import IntegrationLock, IntegrationLockError
from machinist.lifecycle import Phase
from machinist.local_inspection import build_local_inspection
from machinist.local_setup import save_local_config
from machinist.local_workflow import LocalWorkflow, LocalWorkflowError
from machinist.publication import _publication_body
from machinist.visual_evidence import load_visual_evidence


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _make_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "maintenance.auto", "false")
    _git(root, "config", "user.name", "Queue Tester")
    _git(root, "config", "user.email", "queue@example.com")
    (root / ".gitignore").write_text("__pycache__/\n*.pyc\n")
    (root / "api.py").write_text("def helper():\n    return 10\n")
    (root / "shared.py").write_text("VALUE = 'base'\n")
    (root / "test_app.py").write_text(
        "import unittest\n"
        "import api\n\n"
        "class TestApp(unittest.TestCase):\n"
        "    def test_helper(self):\n"
        "        self.assertEqual(api.helper(), 10)\n"
    )
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "initial base")
    return root


def _test_cmd() -> str:
    return shlex.join([sys.executable, "-m", "unittest", "discover", "-s", "."])


class _FakeHarness:
    name = "codex"
    command = "codex"
    default_command = "codex"

    def __init__(self, spec_text: str, edit_fn: Any) -> None:
        self._spec_text = spec_text
        self._edit_fn = edit_fn
        self.cancel_check = None
        self.on_progress = None
        self.allowed_commands: tuple[str, ...] = ()

    def generate_spec(self, prompt: str, cwd: Path) -> str:
        return self._spec_text

    def implement(self, prompt: str, cwd: Path) -> str:
        self._edit_fn(cwd)
        return "implemented"

    def review(self, prompt: str, cwd: Path) -> str:
        return json.dumps(
            {
                "schema_version": 1,
                "version": 1,
                "verdict": "PASS",
                "criteria": [
                    {
                        "id": "AC-1",
                        "verify": "unit",
                        "met": True,
                        "evidence": "All unit tests pass.",
                        "gap": None,
                    }
                ],
                "findings": [],
                "summary": "Verified.",
            }
        )


def _spec(summary: str) -> str:
    return (
        f"## Summary\n{summary}\n\n"
        "## Requirements\n- Implement cleanly.\n\n"
        "## Acceptance Criteria\n"
        "- [AC-1] Tests pass. (verify: unit)\n\n"
        "## Proposed approach\nEdit targeted module.\n\n"
        "## Risks\nLow.\n\n"
        "## Testing plan\nRun unittest.\n\n"
        "## Out of scope\nNone.\n\n"
        "## Open questions\nNone.\n"
    )


def _config(tmp_path: Path, *, require_elevated_ack: bool = False) -> MachinistConfig:
    return MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "risk_policy": {
                "require_elevated_ack": require_elevated_ack,
                "protected_paths": ["machinist.yaml", ".machinist/**", "protected/**"],
            },
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )


def test_integration_lock_in_process_and_cross_process_contention(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    lock = IntegrationLock(repo)

    # In-process contention names current PID and holding Task
    with lock.acquire(task_id="T1"):
        with pytest.raises(IntegrationLockError) as exc_info:
            with lock.acquire(task_id="T2"):
                pass
        assert f"PID {os.getpid()}" in str(exc_info.value)
        assert "Task T1" in str(exc_info.value)

    # Cross-process contention via real subprocess holding fcntl.flock
    holder_script = (
        "import fcntl, json, os, pathlib, sys, time\n"
        "p = pathlib.Path(sys.argv[1])\n"
        "p.parent.mkdir(parents=True, exist_ok=True)\n"
        "fd = os.open(p, os.O_CREAT | os.O_RDWR, 0o600)\n"
        "fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "os.ftruncate(fd, 0)\n"
        "os.write(fd, (json.dumps({'pid': os.getpid(), 'task_id': 'T9', 'acquired_at': '2026-12-11T00:00:00+00:00'}) + '\\n').encode())\n"
        "os.fsync(fd)\n"
        "print('LOCKED', flush=True)\n"
        "time.sleep(15)\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", holder_script, str(lock.lock_path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        ready_line = proc.stdout.readline().strip()
        assert ready_line == "LOCKED"
        with pytest.raises(IntegrationLockError) as cross_exc:
            with lock.acquire(task_id="T2"):
                pass
        assert f"PID {proc.pid}" in str(cross_exc.value)
        assert "Task T9" in str(cross_exc.value)
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    # Once released, lock can be acquired cleanly again
    with lock.acquire(task_id="T2"):
        assert lock.lock_path.is_file()


def test_integrate_rebase_advances_base_after_reverification_and_updates_run_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    cfg = _config(tmp_path)
    edits = {
        1: lambda cwd: (cwd / "alpha.py").write_text("ALPHA = 1\n"),
        2: lambda cwd: (
            (cwd / "beta.py").write_text("BETA = 2\n"),
            (cwd / "test_beta.py").write_text(
                "import unittest\nfrom beta import BETA\n\n"
                "class TestBeta(unittest.TestCase):\n"
                "    def test_beta(self):\n"
                "        self.assertEqual(BETA, 2)\n"
            ),
        ),
    }

    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec(f"Task {number}"), edits[number]
        ),
    )

    # Start and approve BOTH Tasks from the same initial base (concurrent Workshops)
    t1 = wf.start("Add alpha")
    t2 = wf.start("Add beta")
    assert t1.spec_sha and t2.spec_sha
    t1 = wf.approve(t1.id, expected_sha=t1.spec_sha, actor="dev")
    t2 = wf.approve(t2.id, expected_sha=t2.spec_sha, actor="dev")

    # T1 fast-forwards cleanly
    t1_done = wf.integrate("T1")
    t1_head = _git(repo, "rev-parse", "HEAD")
    assert t1_head == t1_done.candidate_sha

    # Default strict fast-forward on T2 refuses with --rebase instructions
    with pytest.raises(LocalWorkflowError, match=r"machinist integrate T2 --rebase"):
        wf.integrate("T2")

    # Rebase-and-reverify on T2 succeeds and combines alpha.py + beta.py
    t2_done = wf.integrate("T2", rebase=True)
    final_head = _git(repo, "rev-parse", "HEAD")
    assert final_head != t2.candidate_sha
    assert _git(repo, "rev-parse", "HEAD~2") == t1_head
    assert (repo / "alpha.py").read_text() == "ALPHA = 1\n"
    assert (repo / "beta.py").read_text() == "BETA = 2\n"
    assert _git(repo, "status", "--porcelain") == ""
    assert t2_done.integration is not None
    assert t2_done.integration["status"] == "integrated"
    assert t2_done.integration["reverified_base_sha"] == t1_head
    assert t2_done.integration["integrated_sha"] == final_head
    assert wf.status("T2")["state"] == "integrated"

    ledger = json.loads((repo / ".machinist/runs/local/T2/run.json").read_text())
    assert ledger["outcome"] == "integrated"
    assert ledger["reverified_base_sha"] == t1_head
    assert ledger["integrated_sha"] == final_head
    assert "integrate" in ledger["phase_durations_seconds"]


def test_integrate_rebase_merge_conflict_aborts_cleanly_leaving_base_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    cfg = _config(tmp_path)
    edits = {
        1: lambda cwd: (cwd / "shared.py").write_text("VALUE = 'from-t1'\n"),
        2: lambda cwd: (cwd / "shared.py").write_text("VALUE = 'from-t2'\n"),
    }

    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec(f"Conflict {number}"), edits[number]
        ),
    )
    t1 = wf.start("Edit shared 1")
    t2 = wf.start("Edit shared 2")
    assert t1.spec_sha and t2.spec_sha
    wf.approve(t1.id, expected_sha=t1.spec_sha, actor="dev")
    wf.approve(t2.id, expected_sha=t2.spec_sha, actor="dev")

    wf.integrate("T1")
    base_before = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(LocalWorkflowError, match=r"shared\.py"):
        wf.integrate("T2", rebase=True)

    # Base checkout and HEAD are completely untouched!
    assert _git(repo, "rev-parse", "HEAD") == base_before
    assert (repo / "shared.py").read_text() == "VALUE = 'from-t1'\n"
    assert _git(repo, "status", "--porcelain") == ""

    status = wf.status("T2")
    assert status["state"] == "needs_rebase"
    assert (
        status["next_action"] == "machinist retry --task T2 --phase execute --onto-head"
    )
    ledger = json.loads((repo / ".machinist/runs/local/T2/run.json").read_text())
    assert ledger["outcome"] == "needs_rebase"


def test_integrate_rebase_logical_collision_aborts_and_onto_head_retry_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    cfg = _config(tmp_path)
    t2_attempts = {"n": 0}

    def edit_t1(cwd: Path) -> None:
        # T1 renames helper() -> helper_v2() and updates test_app.py
        (cwd / "api.py").write_text("def helper_v2():\n    return 10\n")
        (cwd / "test_app.py").write_text(
            "import unittest\nimport api\n\n"
            "class TestApp(unittest.TestCase):\n"
            "    def test_helper(self):\n"
            "        self.assertEqual(api.helper_v2(), 10)\n"
        )

    def edit_t2(cwd: Path) -> None:
        t2_attempts["n"] += 1
        if t2_attempts["n"] == 1:
            # T2 calls old api.helper() in a separate file (clean text rebase, logical break!)
            (cwd / "caller.py").write_text(
                "import api\ndef run():\n    return api.helper()\n"
            )
        else:
            # After --onto-head, T2 sees api.helper_v2() and adapts cleanly!
            (cwd / "caller.py").write_text(
                "import api\ndef run():\n    return api.helper_v2()\n"
            )
        (cwd / "test_caller.py").write_text(
            "import unittest\nimport caller\n\n"
            "class TestCaller(unittest.TestCase):\n"
            "    def test_run(self):\n"
            "        self.assertEqual(caller.run(), 10)\n"
        )

    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec(f"Logical {number}"), edit_t1 if number == 1 else edit_t2
        ),
    )
    t1 = wf.start("Rename helper")
    t2 = wf.start("Add caller")
    assert t1.spec_sha and t2.spec_sha
    wf.approve(t1.id, expected_sha=t1.spec_sha, actor="dev")
    wf.approve(t2.id, expected_sha=t2.spec_sha, actor="dev")

    wf.integrate("T1")
    base_before = _git(repo, "rev-parse", "HEAD")

    # Logical collision: clean Git rebase, post-rebase Verification gate fails!
    with pytest.raises(LocalWorkflowError, match="logical collision caught"):
        wf.integrate("T2", rebase=True)

    # Base left completely untouched
    assert _git(repo, "rev-parse", "HEAD") == base_before
    assert not (repo / "caller.py").exists()
    assert _git(repo, "status", "--porcelain") == ""

    status = wf.status("T2")
    assert status["state"] == "integration_gate_failed"
    assert (
        status["next_action"] == "machinist retry --task T2 --phase execute --onto-head"
    )
    ledger = json.loads((repo / ".machinist/runs/local/T2/run.json").read_text())
    assert ledger["outcome"] == "integration_gate_failed"
    assert ledger["integration_failed_gates"]

    # Post-rebase log directory was persisted
    assert (repo / ".machinist/runs/local/T2/integration-rebase-logs").is_dir()

    # Recover via retry --onto-head and integrate cleanly!
    retried = wf.retry("T2", phase=Phase.EXECUTE, resume=False, onto_head=True)
    assert retried.onto_base_sha == base_before
    final = wf.integrate("T2")
    assert wf.status(final.id)["state"] == "integrated"
    assert (repo / "caller.py").read_text().strip().endswith("api.helper_v2()")


def test_integrate_queue_fifo_skips_elevated_and_respects_keep_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    cfg = _config(tmp_path, require_elevated_ack=True)

    def edit_for(number: int):
        if number == 1:
            return lambda cwd: (cwd / "one.py").write_text("ONE = 1\n")
        if number == 2:
            # Touches protected path -> ELEVATED risk
            def touch_protected(cwd: Path) -> None:
                (cwd / "protected").mkdir(exist_ok=True)
                (cwd / "protected/billing.py").write_text("SECRET = 1\n")

            return touch_protected
        return lambda cwd: (cwd / "three.py").write_text("THREE = 3\n")

    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec(f"Queue task {number}"), edit_for(number)
        ),
    )
    t1 = wf.start("One")
    t2 = wf.start("Protected two")
    t3 = wf.start("Three")
    assert t1.spec_sha and t2.spec_sha and t3.spec_sha
    # Approve in FIFO order: T1, T2 (elevated), T3
    wf.approve(t1.id, expected_sha=t1.spec_sha, actor="dev")
    time.sleep(0.01)
    wf.approve(t2.id, expected_sha=t2.spec_sha, actor="dev")
    time.sleep(0.01)
    wf.approve(t3.id, expected_sha=t3.spec_sha, actor="dev")

    result = wf.integrate_queue(ack_elevated=False, keep_going=False)
    assert result.integrated == ("T1", "T3")
    assert [tid for tid, _ in result.skipped_elevated] == ["T2"]
    assert result.failed == ()
    assert (repo / "one.py").is_file()
    assert (repo / "three.py").is_file()
    assert not (repo / "protected/billing.py").exists()

    # Now drain with --ack-elevated to integrate T2 cleanly via rebase!
    result2 = wf.integrate_queue(ack_elevated=True)
    assert result2.integrated == ("T2",)
    assert (repo / "protected/billing.py").is_file()


def test_integrate_queue_stops_on_first_failure_or_continues_with_keep_going(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    cfg = _config(tmp_path)

    edits = {
        1: lambda cwd: (cwd / "shared.py").write_text("VALUE = 't1'\n"),
        2: lambda cwd: (cwd / "shared.py").write_text("VALUE = 't2-conflict'\n"),
        3: lambda cwd: (cwd / "independent.py").write_text("OK = True\n"),
    }
    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec(f"Task {number}"), edits[number]
        ),
    )
    t1 = wf.start("First")
    t2 = wf.start("Conflicting second")
    t3 = wf.start("Independent third")
    assert t1.spec_sha and t2.spec_sha and t3.spec_sha
    wf.approve(t1.id, expected_sha=t1.spec_sha, actor="dev")
    time.sleep(0.01)
    wf.approve(t2.id, expected_sha=t2.spec_sha, actor="dev")
    time.sleep(0.01)
    wf.approve(t3.id, expected_sha=t3.spec_sha, actor="dev")

    # Default stop-on-first-failure: T1 integrates, T2 conflicts and stops before T3
    stopped = wf.integrate_queue(keep_going=False)
    assert stopped.integrated == ("T1",)
    assert [tid for tid, _ in stopped.failed] == ["T2"]
    assert wf.status("T3")["state"] == "ready to integrate"

    # Now create a second conflicting task T4 and a clean T5, and drain with keep_going=True
    # (T3 is still ready to integrate and succeeds cleanly!)
    continued = wf.integrate_queue(keep_going=True)
    assert continued.integrated == ("T3",)
    assert (repo / "independent.py").is_file()


def test_integrate_rebase_rejects_gate_working_tree_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    # Legacy tests.command defaults to mutation_policy=ALLOW. Simulate a
    # formatter/codegen gate that mutates a tracked file only on the combined
    # post-rebase tree (when both moved_base.py and feature.py exist) and exits 0.
    gate_script = repo / "gate_check.py"
    gate_script.write_text(
        "from pathlib import Path\n"
        "if Path('moved_base.py').exists() and Path('feature.py').exists():\n"
        "    Path('feature.py').write_text('GENERATED = True\\n')\n"
    )
    _git(repo, "add", "gate_check.py")
    _git(repo, "commit", "-qm", "add mutating verification gate")

    cfg = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": shlex.join([sys.executable, "gate_check.py"])},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    def edit_feature(cwd: Path) -> None:
        (cwd / "feature.py").write_text("GENERATED = False\n")

    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec("Add feature"), edit_feature
        ),
    )
    task = wf.start("Add feature")
    assert task.spec_sha is not None
    wf.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    # Advance main with a non-conflicting file so --rebase runs post-rebase verification.
    (repo / "moved_base.py").write_text("BASE_MOVED = True\n")
    _git(repo, "add", "moved_base.py")
    _git(repo, "commit", "-qm", "advance main")
    new_base = _git(repo, "rev-parse", "HEAD")

    with pytest.raises(LocalWorkflowError, match="modified the working tree"):
        wf.integrate(task.id, rebase=True)

    # Base checkout must remain untouched and Task must be marked integration_gate_failed.
    assert _git(repo, "rev-parse", "HEAD") == new_base
    assert not (repo / "feature.py").exists()
    status = wf.status(task.id)
    assert status["state"] == "integration_gate_failed"
    assert wf.store.get(task.id).integration is not None
    assert (
        wf.store.get(task.id).integration["verification_report"]["mutation_detected"]
        is True
    )


def test_integrate_cli_flag_validation() -> None:
    runner = CliRunner()
    assert runner.invoke(main, ["integrate"]).exit_code == 2
    assert runner.invoke(main, ["integrate", "T1", "--queue"]).exit_code == 2
    assert runner.invoke(main, ["integrate", "T1", "--keep-going"]).exit_code == 2
    assert runner.invoke(main, ["retry", "5", "--onto-head"]).exit_code == 2
    assert (
        runner.invoke(main, ["retry", "T1", "--resume", "--onto-head"]).exit_code == 2
    )


def test_retry_onto_head_uses_onto_base_sha_for_risk_inspect_publication_and_visual_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    marker_path = tmp_path / "evidence_markers.json"
    script = tmp_path / "capture_evidence.py"
    script.write_text(
        "import json, os, pathlib, sys\n"
        "out = pathlib.Path(sys.argv[1])\n"
        f"marker = pathlib.Path({str(marker_path)!r})\n"
        "stage = os.environ['MACHINIST_EVIDENCE_STAGE']\n"
        "sha = os.environ['MACHINIST_EVIDENCE_SHA']\n"
        "data = json.loads(marker.read_text()) if marker.exists() else {}\n"
        "data[stage] = sha\n"
        "marker.write_text(json.dumps(data))\n"
        "(out / 'page.png').write_bytes(f'PNG:{stage}:{sha}'.encode())\n"
    )
    screenshot_cmd = (
        f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {{output_dir}}"
    )
    cfg = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "review": {"enabled": True},
            "evidence": {"screenshot_cmd": screenshot_cmd, "timeout_seconds": 30},
            "risk_policy": {
                "require_elevated_ack": True,
                "protected_paths": ["machinist.yaml", ".machinist/**", "protected/**"],
            },
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )
    save_local_config(repo, cfg)

    spec_text = (
        "## Summary\nAdd feature.\n\n"
        "## Requirements\n- Add feature.py only.\n\n"
        "## Acceptance Criteria\n"
        "- [AC-1] Tests pass. (verify: unit)\n"
        "- [AC-2] Screenshot captured. (verify: screenshot)\n\n"
        "## Proposed approach\nWrite feature.py.\n\n"
        "## Risks\nLow.\n\n"
        "## Testing plan\nRun unittest.\n\n"
        "## Out of scope\nNone.\n\n"
        "## Open questions\nNone.\n"
    )

    class _ScreenshotHarness(_FakeHarness):
        def review(self, prompt: str, cwd: Path) -> str:
            return json.dumps(
                {
                    "schema_version": 1,
                    "version": 1,
                    "verdict": "PASS",
                    "criteria": [
                        {
                            "id": "AC-1",
                            "verify": "unit",
                            "met": True,
                            "evidence": "All unit tests pass.",
                            "gap": None,
                        },
                        {
                            "id": "AC-2",
                            "verify": "screenshot",
                            "met": True,
                            "evidence": "Screenshot captured.",
                            "gap": None,
                        },
                    ],
                    "findings": [],
                    "summary": "Verified.",
                }
            )

    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _ScreenshotHarness(
            spec_text,
            lambda cwd: (cwd / "feature.py").write_text("FEATURE = 1\n"),
        ),
    )

    commit_a = _git(repo, "rev-parse", "HEAD")
    t1 = wf.start("Add feature")
    assert t1.spec_sha is not None
    t1 = wf.approve(t1.id, expected_sha=t1.spec_sha, actor="dev")

    (repo / "protected").mkdir(exist_ok=True)
    (repo / "protected/unrelated.py").write_text("SECRET = 1\n")
    (repo / "unrelated.txt").write_text("unrelated\n")
    _git(repo, "add", "protected/unrelated.py", "unrelated.txt")
    _git(repo, "commit", "-qm", "advance main with protected and unrelated files")
    commit_b = _git(repo, "rev-parse", "HEAD")
    assert commit_b != commit_a

    retried = wf.retry(t1.id, phase=Phase.EXECUTE, resume=False, onto_head=True)
    assert retried.onto_base_sha == commit_b
    assert retried.candidate_sha is not None

    insp = build_local_inspection(repo, t1.id)
    body = _publication_body(retried, workspace=wf.workspace, lifecycle=wf.lifecycle)
    visual = load_visual_evidence(repo, t1.id)
    markers = json.loads(marker_path.read_text())

    # Clear cached risk_report so _status_risk evaluates Git diff directly.
    wf.store.update(retried, risk_report=None)
    status = wf.status(t1.id)

    failures: list[str] = []
    if status["base_sha"] != commit_a:
        failures.append(f"status['base_sha']={status['base_sha']} != {commit_a}")
    if status["risk"]["tier"] != "standard":
        failures.append(f"status['risk']['tier']={status['risk']['tier']} != standard")
    if insp["base_sha"] != commit_a:
        failures.append(f"insp['base_sha']={insp['base_sha']} != {commit_a}")
    if insp["risk"]["tier"] != "standard":
        failures.append(f"insp['risk']['tier']={insp['risk']['tier']} != standard")
    if insp["task_changes"]["base_sha"] != commit_b:
        failures.append(
            f"insp['task_changes']['base_sha']={insp['task_changes']['base_sha']} != {commit_b}"
        )
    if "unrelated.txt" in insp["task_changes"]["changed_files"]:
        failures.append(
            "unrelated.txt present in insp['task_changes']['changed_files']"
        )
    product_section = body.split("## Product Files Changed", 1)[1].split("## ", 1)[0]
    if "unrelated.txt" in product_section:
        failures.append("unrelated.txt present in ## Product Files Changed")
    if "feature.py" not in product_section:
        failures.append("feature.py missing from ## Product Files Changed")
    if visual is None or visual["base_sha"] != commit_b:
        failures.append(
            f"visual['base_sha']={visual and visual['base_sha']} != {commit_b}"
        )
    if markers.get("before") != commit_b:
        failures.append(f"markers['before']={markers.get('before')} != {commit_b}")
    if markers.get("after") != retried.candidate_sha:
        failures.append(
            f"markers['after']={markers.get('after')} != {retried.candidate_sha}"
        )
    assert not failures, "\n".join(failures)


def test_integrate_rebase_post_escalation_invokes_confirm_callback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from machinist import local_workflow
    from machinist.integration_queue import RebaseReverifyResult

    repo = _make_repo(tmp_path, monkeypatch)
    cfg = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "risk_policy": {
                "max_diff_lines": 5,
                "require_elevated_ack": True,
                "protected_paths": ["machinist.yaml", ".machinist/**"],
            },
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )
    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec("Small change"),
            lambda cwd: (cwd / "note.py").write_text("NOTE = 1\n"),
        ),
    )
    task = wf.start("Small change")
    assert task.spec_sha is not None
    task = wf.approve(task.id, expected_sha=task.spec_sha, actor="dev")
    assert task.risk_report is not None
    assert task.risk_report["tier"] == "standard"

    # Advance main past task.base_sha.
    (repo / "moved.py").write_text("MOVED = True\n")
    _git(repo, "add", "moved.py")
    _git(repo, "commit", "-qm", "advance main")
    new_base_sha = _git(repo, "rev-parse", "HEAD")

    # Build a real rebased commit whose diff against new_base_sha exceeds max_diff_lines=5.
    spec_text = _git(repo, "show", f"{task.spec_sha}:.machinist/specs/task-1-spec.md")
    temp_branch = "temp-rebased-escalated"
    _git(repo, "checkout", "-qb", temp_branch, new_base_sha)
    spec_file = repo / ".machinist/specs/task-1-spec.md"
    spec_file.parent.mkdir(parents=True, exist_ok=True)
    spec_file.write_text(spec_text + "\n")
    (repo / "note.py").write_text(
        "\n".join(f"LINE_{idx} = {idx}" for idx in range(1, 8)) + "\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "rebased commit exceeding max_diff_lines")
    rebased_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "-D", temp_branch)

    monkeypatch.setattr(
        local_workflow,
        "rebase_and_reverify",
        lambda **kwargs: RebaseReverifyResult(
            rebased_sha=rebased_sha,
            reverified_base_sha=new_base_sha,
            verification_report={"success": True, "gates": []},
            log_dir=str(tmp_path),
        ),
    )

    # 1. confirm_elevated=None and ack_elevated=False refuses with --ack-elevated hint.
    with pytest.raises(LocalWorkflowError, match="--ack-elevated"):
        wf.integrate(task.id, rebase=True)
    assert _git(repo, "rev-parse", "HEAD") == new_base_sha

    # 2. confirm_elevated returning False raises exact decline message and leaves base untouched.
    seen_declined: list[dict[str, Any]] = []

    def decline(risk: dict[str, Any]) -> bool:
        seen_declined.append(risk)
        return False

    with pytest.raises(
        LocalWorkflowError,
        match=rf"^Elevated-risk integration of {task.id} declined\.$",
    ):
        wf.integrate(task.id, rebase=True, confirm_elevated=decline)
    assert len(seen_declined) == 1
    assert seen_declined[0]["tier"] == "elevated"
    assert _git(repo, "rev-parse", "HEAD") == new_base_sha

    # 3. confirm_elevated returning True fast-forwards base and records elevated risk_report.
    seen_accepted: list[dict[str, Any]] = []

    def accept(risk: dict[str, Any]) -> bool:
        seen_accepted.append(risk)
        return True

    integrated = wf.integrate(task.id, rebase=True, confirm_elevated=accept)
    assert len(seen_accepted) == 1
    assert seen_accepted[0]["tier"] == "elevated"
    assert _git(repo, "rev-parse", "HEAD") == rebased_sha
    assert integrated.integration is not None
    assert integrated.integration["status"] == "integrated"
    assert integrated.risk_report is not None
    assert integrated.risk_report["tier"] == "elevated"


def test_integrate_confirm_elevated_handles_pre_rebase_live_risk_escalation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from machinist import local_workflow
    from machinist.integration_queue import RebaseReverifyResult

    repo = _make_repo(tmp_path, monkeypatch)
    base_cfg = {
        "workspace": {
            "root": str(tmp_path / "workshops"),
            "branch_prefix": "machinist/",
        },
        "tests": {"command": _test_cmd()},
        "risk_policy": {
            "max_diff_lines": 50,
            "require_elevated_ack": True,
            "protected_paths": ["machinist.yaml", ".machinist/**"],
        },
        "notifications": {"backend": "disabled"},
        "github": {"spec_source": "local", "manage_workflows": False},
    }
    wf = LocalWorkflow(
        MachinistConfig.model_validate(base_cfg),
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec("Medium change"),
            lambda cwd: (cwd / "note.py").write_text(
                "\n".join(f"LINE_{idx} = {idx}" for idx in range(1, 8)) + "\n"
            ),
        ),
    )
    task = wf.start("Medium change")
    assert task.spec_sha is not None
    task = wf.approve(task.id, expected_sha=task.spec_sha, actor="dev")
    assert task.risk_report is not None
    assert task.risk_report["tier"] == "standard"

    # Tighten policy after Execute so live pre-rebase risk is elevated.
    strict_cfg = MachinistConfig.model_validate(
        {
            **base_cfg,
            "risk_policy": {
                **base_cfg["risk_policy"],
                "max_diff_lines": 5,
            },
        }
    )
    strict_wf = LocalWorkflow(
        strict_cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: _FakeHarness(
            _spec("Medium change"),
            lambda cwd: None,
        ),
    )

    with pytest.raises(LocalWorkflowError, match="--ack-elevated"):
        strict_wf.integrate(task.id)
    assert _git(repo, "rev-parse", "HEAD") == task.base_sha

    seen_declined: list[dict[str, Any]] = []
    with pytest.raises(
        LocalWorkflowError,
        match=rf"^Elevated-risk integration of {task.id} declined\.$",
    ):
        strict_wf.integrate(
            task.id,
            confirm_elevated=lambda risk: seen_declined.append(risk) or False,
        )
    assert len(seen_declined) == 1
    assert seen_declined[0]["tier"] == "elevated"
    assert _git(repo, "rev-parse", "HEAD") == task.base_sha

    # Advance main so rebase also runs; confirm_elevated must be prompted only once.
    (repo / "moved.py").write_text("MOVED = True\n")
    _git(repo, "add", "moved.py")
    _git(repo, "commit", "-qm", "advance main")
    new_base_sha = _git(repo, "rev-parse", "HEAD")

    spec_text = _git(repo, "show", f"{task.spec_sha}:.machinist/specs/task-1-spec.md")
    temp_branch = "temp-rebased-pre-elevated"
    _git(repo, "checkout", "-qb", temp_branch, new_base_sha)
    spec_file = repo / ".machinist/specs/task-1-spec.md"
    spec_file.parent.mkdir(parents=True, exist_ok=True)
    spec_file.write_text(spec_text + "\n")
    (repo / "note.py").write_text(
        "\n".join(f"LINE_{idx} = {idx}" for idx in range(1, 8)) + "\n"
    )
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "rebased commit")
    rebased_sha = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-q", "main")
    _git(repo, "branch", "-D", temp_branch)

    monkeypatch.setattr(
        local_workflow,
        "rebase_and_reverify",
        lambda **kwargs: RebaseReverifyResult(
            rebased_sha=rebased_sha,
            reverified_base_sha=new_base_sha,
            verification_report={"success": True, "gates": []},
            log_dir=str(tmp_path),
        ),
    )

    seen_accepted: list[dict[str, Any]] = []

    def accept(risk: dict[str, Any]) -> bool:
        seen_accepted.append(risk)
        return True

    integrated = strict_wf.integrate(task.id, rebase=True, confirm_elevated=accept)
    assert len(seen_accepted) == 1
    assert seen_accepted[0]["tier"] == "elevated"
    assert _git(repo, "rev-parse", "HEAD") == rebased_sha
    assert integrated.integration is not None
    assert integrated.integration["status"] == "integrated"
    assert integrated.risk_report is not None
    assert integrated.risk_report["tier"] == "elevated"


def test_amend_and_rework_diffstat_use_effective_base_sha_after_onto_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    cfg = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "review": {"enabled": True},
            "rework": {"max_rounds": 2},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    class _ReworkHarness(_FakeHarness):
        def __init__(self, spec_text: str):
            super().__init__(spec_text, lambda cwd: None)
            self.rework_mode = False
            self.exec_calls = 0
            self.review_calls = 0

        def implement(self, prompt: str, cwd: Path) -> str:
            if not self.rework_mode:
                (cwd / "feature.py").write_text("FEATURE = 0\n")
                return "Initial implementation."
            self.exec_calls += 1
            if self.exec_calls == 1:
                # Gate failure on round 1 -> triggers rework diffstat #1
                (cwd / "feature.py").write_text("FEATURE = 1\n")
                (cwd / "test_fail.py").write_text(
                    "import unittest\nclass T(unittest.TestCase):\n"
                    "    def test_fail(self): self.fail('boom')\n"
                )
                return "Round 1 fails gate."
            # Passing implementation on round 2 and round 3 (avoid deleting
            # test_fail.py so limits.allow_test_deletions=False is respected).
            (cwd / "feature.py").write_text(f"FEATURE = {self.exec_calls}\n")
            (cwd / "test_fail.py").write_text(
                "import unittest\nclass T(unittest.TestCase):\n"
                "    def test_pass(self): self.assertTrue(True)\n"
            )
            return f"Round {self.exec_calls} passes."

        def review(self, prompt: str, cwd: Path) -> str:
            if not self.rework_mode:
                verdict = "PASS"
            else:
                self.review_calls += 1
                verdict = "FAIL" if self.review_calls == 1 else "PASS"
            return json.dumps(
                {
                    "schema_version": 1,
                    "version": 1,
                    "verdict": verdict,
                    "criteria": [
                        {
                            "id": "AC-1",
                            "verify": "unit",
                            "met": verdict == "PASS",
                            "evidence": "Checked.",
                            "gap": None if verdict == "PASS" else "Fix it.",
                        }
                    ],
                    "findings": [],
                    "summary": "Review done.",
                }
            )

    from machinist.lifecycle import Phase

    spec_text = (
        "## Summary\nAdd feature.\n\n"
        "## Acceptance Criteria\n"
        "- [AC-1] feature.py exists. (verify: unit)\n"
    )
    harness = _ReworkHarness(spec_text)
    wf = LocalWorkflow(
        cfg,
        repo_root=repo,
        harness_factory=lambda phase, number: harness,
    )
    task = wf.start("Add feature")
    assert task.spec_sha is not None
    task = wf.approve(task.id, expected_sha=task.spec_sha, actor="dev")

    # Advance main so onto_base_sha != task.base_sha.
    (repo / "unrelated.py").write_text("UNRELATED = True\n")
    _git(repo, "add", "unrelated.py")
    _git(repo, "commit", "-qm", "advance main")
    onto_sha = _git(repo, "rev-parse", "HEAD")

    harness.rework_mode = True
    seen_diffstat_bases: list[str] = []
    real_diff_stat = wf.workspace.product_diff_stat

    def spy_diff_stat(base_sha: str, candidate_sha: str) -> str:
        seen_diffstat_bases.append(base_sha)
        return real_diff_stat(base_sha, candidate_sha)

    monkeypatch.setattr(wf.workspace, "product_diff_stat", spy_diff_stat)
    delivered = wf.retry(task.id, phase=Phase.EXECUTE, onto_head=True)
    assert delivered.onto_base_sha == onto_sha
    assert delivered.candidate_sha is not None
    assert len(seen_diffstat_bases) == 2
    assert seen_diffstat_bases == [onto_sha, onto_sha]

    # Attach a non-integrated integration record while base is still at onto_sha;
    # amend must treat base as unmoved (_base_unmoved uses effective_base_sha).
    wf.store.update(
        delivered,
        integration={
            "status": "needs_rebase",
            "base_branch": delivered.base_branch,
            "base_sha": onto_sha,
            "candidate_sha": delivered.candidate_sha,
        },
    )
    assert wf._base_unmoved(wf.store.get(delivered.id)) is True
    amended = wf.amend(delivered.id, "Refine docstring")
    assert amended.integration is None
    assert amended.spec_sha is not None
