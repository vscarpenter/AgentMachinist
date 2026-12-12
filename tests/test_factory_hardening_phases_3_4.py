"""End-to-end real-Git integration tests for Factory Hardening Phases 3 and 4."""

from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from machinist.config import MachinistConfig
from machinist.lifecycle import Phase
from machinist.local_workflow import LocalWorkflow
from machinist.phases.local import LocalPhaseError
from machinist.publication import PublicationError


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
    _git(root, "config", "user.name", "Factory Tester")
    _git(root, "config", "user.email", "factory@example.com")
    (root / ".gitignore").write_text("__pycache__/\n*.pyc\n")
    (root / "feature.py").write_text("def value():\n    return 1\n")
    (root / "test_feature.py").write_text(
        "import unittest\n"
        "from feature import value\n\n"
        "class TestFeature(unittest.TestCase):\n"
        "    def test_value(self):\n"
        "        self.assertGreaterEqual(value(), 1)\n"
    )
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "initial baseline")
    return root


def _test_cmd() -> str:
    return shlex.join([sys.executable, "-m", "unittest", "test_feature.py"])


_SPEC_WITH_CRITERIA = """## Summary
Return 2 from `value()` and document it.

## Requirements
- Update `value()` to return 2.
- Add docstring to `value()`.

## Acceptance Criteria
- [AC-1] `value()` returns 2 and unit tests pass. (verify: unit)
- [AC-2] `value()` includes a clear docstring. (verify: inspection)

## Proposed approach
Edit `feature.py` and `test_feature.py`.

## Risks
Low.

## Testing plan
Run `python -m unittest test_feature.py`.

## Out of scope
Unrelated modules.

## Open questions
None.
"""


class _InstanceTrackingHarness:
    """Fresh fake Harness instance created per Phase invocation."""

    name = "codex"
    command = "codex"
    default_command = "codex"

    def __init__(self, handler: dict[str, Any], instance_id: int) -> None:
        self.handler = handler
        self.instance_id = instance_id
        self.cancel_check = None
        self.on_progress = None
        self.allowed_commands: tuple[str, ...] = ()

    def generate_spec(self, prompt: str, cwd: Path) -> str:
        return self.handler["spec"](self, prompt, cwd)

    def implement(self, prompt: str, cwd: Path) -> str:
        return self.handler["execute"](self, prompt, cwd)

    def review(self, prompt: str, cwd: Path) -> str:
        return self.handler["review"](self, prompt, cwd)


def _review_json(
    verdict: str,
    *,
    ac1_met: bool = True,
    ac2_met: bool = True,
    omit_ac2: bool = False,
    summary: str = "Reviewed.",
) -> str:
    criteria = [
        {
            "id": "AC-1",
            "verify": "unit",
            "met": ac1_met,
            "evidence": "unit tests checked",
            "gap": None if ac1_met else "value() is not 2",
        }
    ]
    if not omit_ac2:
        criteria.append(
            {
                "id": "AC-2",
                "verify": "inspection",
                "met": ac2_met,
                "evidence": "inspected docstring" if ac2_met else "docstring missing",
                "gap": None if ac2_met else "Add docstring to value()",
            }
        )
    payload = {
        "schema_version": 1,
        "version": 1,
        "verdict": verdict,
        "criteria": criteria,
        "findings": (
            []
            if ac1_met and ac2_met
            else [
                {
                    "severity": "medium",
                    "confidence": "high",
                    "file": "feature.py",
                    "line": 1,
                    "requirement": "AC-2",
                    "message": "Unmet acceptance criterion.",
                    "remediation": "Fix the unmet acceptance criterion.",
                }
            ]
        ),
        "summary": summary,
    }
    return f"Review prose.\n\n```json\n{json.dumps(payload, indent=2)}\n```\n"


def test_phase3_visual_evidence_captured_and_enforced_read_only_in_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    script = tmp_path / "shot.py"
    script.write_text(
        "import os, pathlib, sys\n"
        "out = pathlib.Path(sys.argv[1])\n"
        "body = pathlib.Path('feature.py').read_text()\n"
        "stage = os.environ['MACHINIST_EVIDENCE_STAGE']\n"
        "(out / 'screen.png').write_bytes(f'{stage}:{body}'.encode())\n"
    )
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "evidence": {
                "screenshot_cmd": f"{sys.executable} {script} {{output_dir}}",
                "timeout_seconds": 30,
            },
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    spec_with_screenshot = _SPEC_WITH_CRITERIA.replace(
        "(verify: inspection)", "(verify: screenshot)"
    )
    review_prompts: list[str] = []
    tamper_flag = {"tamper": False}
    counter = {"n": 0}

    def execute_fn(h, prompt: str, cwd: Path) -> str:
        (cwd / "feature.py").write_text(
            'def value():\n    """Return 2."""\n    return 2\n'
        )
        return "updated feature"

    def review_fn(h, prompt: str, cwd: Path) -> str:
        review_prompts.append(prompt)
        if tamper_flag["tamper"]:
            after_file = repo / ".machinist/runs/local/T1/evidence/after/screen.png"
            os.chmod(after_file, 0o600)
            after_file.write_bytes(b"TAMPERED")
        payload = {
            "schema_version": 1,
            "version": 1,
            "verdict": "PASS",
            "criteria": [
                {
                    "id": "AC-1",
                    "verify": "unit",
                    "met": True,
                    "evidence": "ok",
                    "gap": None,
                },
                {
                    "id": "AC-2",
                    "verify": "screenshot",
                    "met": True,
                    "evidence": "compared before/screen.png vs after/screen.png",
                    "gap": None,
                },
            ],
            "findings": [],
            "summary": "Looks good.",
        }
        return json.dumps(payload)

    def factory(phase: Phase, number: int):
        counter["n"] += 1
        return _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: spec_with_screenshot,
                "execute": execute_fn,
                "review": review_fn,
            },
            counter["n"],
        )

    workflow = LocalWorkflow(config, repo_root=repo, harness_factory=factory)
    task = workflow.start("Return 2 with visual check")
    assert task.spec_sha is not None
    done = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")

    assert done.candidate_sha is not None
    assert len(review_prompts) == 1
    assert "## Visual Evidence (Read-Only)" in review_prompts[0]
    assert "`screen.png`" in review_prompts[0]
    before_bytes = (
        repo / ".machinist/runs/local/T1/evidence/before/screen.png"
    ).read_bytes()
    after_bytes = (
        repo / ".machinist/runs/local/T1/evidence/after/screen.png"
    ).read_bytes()
    assert b"return 1" in before_bytes
    assert b"return 2" in after_bytes

    status = workflow.status("T1")
    assert status["visual_evidence"] is not None
    assert status["visual_evidence"]["paired_files"] == ["screen.png"]

    # Now verify Review Harness tampering with visual evidence is caught!
    tamper_flag["tamper"] = True
    t2 = workflow.start("Tamper check")
    assert t2.spec_sha is not None
    with pytest.raises(LocalPhaseError, match="modified read-only visual evidence"):
        # Make tamper target T2
        tamper_flag["tamper"] = False

        # Reuse a direct tampering harness for T2
        def tamper_review(h, prompt: str, cwd: Path) -> str:
            target = repo / ".machinist/runs/local/T2/evidence/after/screen.png"
            os.chmod(target, 0o600)
            target.write_bytes(b"TAMPERED")
            return review_fn(h, prompt, cwd)

        wf2 = LocalWorkflow(
            config,
            repo_root=repo,
            harness_factory=lambda phase, number: _InstanceTrackingHarness(
                {
                    "spec": lambda h, p, c: spec_with_screenshot,
                    "execute": execute_fn,
                    "review": tamper_review,
                },
                99,
            ),
        )
        wf2.approve(t2.id, expected_sha=t2.spec_sha, actor="tester")


def test_phase4_review_fail_rework_progression_and_fresh_session_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {
                "max_rounds": 2,
                "on_cap": "needs_human",
                "stop_on_repeat_failure": True,
                "trigger_on_gate_fail": True,
                "trigger_on_review_fail": True,
            },
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    execute_calls: list[tuple[int, str]] = []
    review_calls: list[int] = []
    progress_log: list[str] = []
    counter = {"n": 0}

    def execute_fn(h: _InstanceTrackingHarness, prompt: str, cwd: Path) -> str:
        execute_calls.append((h.instance_id, prompt))
        if len(execute_calls) == 1:
            # Round 1: returns 2, omits docstring (fails AC-2 in Review)
            (cwd / "feature.py").write_text("def value():\n    return 2\n")
            return "PRIVATE_ROUND_1_TRANSCRIPT_MARKER"
        # Round 2: adds docstring per review.json feedback
        (cwd / "feature.py").write_text(
            'def value():\n    """Return the integer two."""\n    return 2\n'
        )
        return "added docstring in round 2"

    def review_fn(h: _InstanceTrackingHarness, prompt: str, cwd: Path) -> str:
        review_calls.append(h.instance_id)
        if len(review_calls) == 1:
            return _review_json(
                "FAIL", ac1_met=True, ac2_met=False, summary="Missing docstring."
            )
        return _review_json(
            "PASS", ac1_met=True, ac2_met=True, summary="All criteria met."
        )

    def factory(phase: Phase, number: int):
        counter["n"] += 1
        return _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                "review": review_fn,
            },
            counter["n"],
        )

    workflow = LocalWorkflow(
        config, repo_root=repo, harness_factory=factory, progress=progress_log.append
    )
    task = workflow.start("Return 2 with docstring")
    assert task.spec_sha is not None
    done = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")

    # Fresh-session isolation: distinct Harness instance per round and zero carryover
    assert len(execute_calls) == 2
    assert len(review_calls) == 2
    assert execute_calls[0][0] != execute_calls[1][0]
    assert review_calls[0] != review_calls[1]
    round2_prompt = execute_calls[1][1]
    assert "PRIVATE_ROUND_1_TRANSCRIPT_MARKER" not in round2_prompt
    assert "fresh-session Rework Round 2" in round2_prompt
    assert "Add docstring to value()" in round2_prompt
    assert "machinist/T1-r1" in round2_prompt

    # Round 1 preserved in Git on auditable branch
    r1_sha = workflow.workspace.branch_sha("machinist/T1-r1")
    assert r1_sha is not None
    assert done.candidate_sha != r1_sha
    assert done.rework is not None
    assert done.rework["status"] == "recovered"
    assert done.rework["rounds_used"] == 1
    assert done.rework["round_branches"] == ["machinist/T1-r1"]

    # run.json records both rounds accurately
    ledger = json.loads((repo / ".machinist/runs/local/T1/run.json").read_text())
    assert ledger["outcome"] == "ready_to_integrate"
    assert len(ledger["rounds"]) == 2
    assert ledger["rounds"][0]["round"] == 1
    assert ledger["rounds"][0]["review_verdict"] == "FAIL"
    assert ledger["rounds"][0]["failed_criteria"] == ["AC-2"]
    assert ledger["rounds"][1]["round"] == 2
    assert ledger["rounds"][1]["review_verdict"] == "PASS"
    assert ledger["rounds"][1]["failed_criteria"] == []

    # Fast-forward local integration still succeeds cleanly!
    integrated = workflow.integrate("T1")
    assert integrated.integration is not None
    assert integrated.integration["observed_sha"] == done.candidate_sha


def test_phase4_gate_fail_rework_preserves_round_branch_and_aligns_run_ledger(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {"max_rounds": 2},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    execute_prompts: list[str] = []
    counter = {"n": 0}

    def execute_fn(h: _InstanceTrackingHarness, prompt: str, cwd: Path) -> str:
        execute_prompts.append(prompt)
        if len(execute_prompts) == 1:
            # Round 1 breaks the unit test (returns 0, failing assertGreaterEqual >= 1)
            (cwd / "feature.py").write_text("def value():\n    return 0\n")
            return "round 1 broken"
        # Round 2 fixes value() to return 2 with docstring
        (cwd / "feature.py").write_text(
            'def value():\n    """Return 2."""\n    return 2\n'
        )
        return "round 2 fixed"

    def factory(phase: Phase, number: int):
        counter["n"] += 1
        return _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                "review": lambda h, p, c: _review_json("PASS"),
            },
            counter["n"],
        )

    workflow = LocalWorkflow(config, repo_root=repo, harness_factory=factory)
    task = workflow.start("Fix gate failure via rework")
    assert task.spec_sha is not None
    done = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")

    assert len(execute_prompts) == 2
    assert "## Failing Verification Gate Output" in execute_prompts[1]
    assert "AssertionError" in execute_prompts[1]
    assert "machinist/T1-r1" in execute_prompts[1]
    assert workflow.workspace.branch_sha("machinist/T1-r1") is not None
    assert done.rework is not None
    assert done.rework["status"] == "recovered"

    ledger = json.loads((repo / ".machinist/runs/local/T1/run.json").read_text())
    assert len(ledger["rounds"]) == 2
    assert ledger["rounds"][0]["round"] == 1
    assert ledger["rounds"][0]["gate_status"] == "fail"
    assert ledger["rounds"][0]["review_verdict"] is None
    assert ledger["rounds"][1]["round"] == 2
    assert ledger["rounds"][1]["gate_status"] == "pass"
    assert ledger["rounds"][1]["review_verdict"] == "PASS"


def test_phase4_hard_cap_escalates_to_needs_human_and_explicit_retry_recovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {"max_rounds": 1, "stop_on_repeat_failure": True},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    exec_count = {"n": 0}
    rev_count = {"n": 0}
    progress: list[str] = []

    def execute_fn(h, prompt: str, cwd: Path) -> str:
        exec_count["n"] += 1
        (cwd / "feature.py").write_text(
            f'def value():\n    """Attempt {exec_count["n"]}."""\n    return 2\n'
        )
        return f"attempt {exec_count['n']}"

    def review_fn(h, prompt: str, cwd: Path) -> str:
        rev_count["n"] += 1
        if rev_count["n"] == 1:
            return _review_json("FAIL", ac1_met=False, ac2_met=True)
        if rev_count["n"] == 2:
            # Distinct failure on round 2 so hard cap (not repeat-failure) triggers
            return _review_json("FAIL", ac1_met=True, ac2_met=False)
        # Round 3 (after explicit human retry) passes!
        return _review_json("PASS", ac1_met=True, ac2_met=True)

    workflow = LocalWorkflow(
        config,
        repo_root=repo,
        harness_factory=lambda phase, n: _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                "review": review_fn,
            },
            exec_count["n"] + rev_count["n"] + 1,
        ),
        progress=progress.append,
    )
    task = workflow.start("Cap test")
    assert task.spec_sha is not None
    stopped = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")

    assert exec_count["n"] == 2  # initial + 1 rework round
    assert stopped.rework is not None
    assert stopped.rework["status"] == "needs_human"
    assert stopped.rework["reason"] == "rework_round_cap_reached"
    assert any("needs_human" in line for line in progress)
    assert any(
        "machinist retry --task T1 --phase execute --fresh" in line for line in progress
    )

    status = workflow.status("T1")
    assert status["state"] == "needs_human"
    assert status["next_action"] == "machinist retry --task T1 --phase execute --fresh"

    # Integration is blocked while in needs_human
    with pytest.raises(PublicationError, match="needs_human"):
        workflow.integrate("T1")

    # Explicit operator retry recovers cleanly
    recovered = workflow.retry("T1", phase=Phase.EXECUTE, resume=False)
    assert exec_count["n"] == 3
    assert workflow.status(recovered.id)["state"] == "ready to integrate"


def test_phase4_repeat_failure_loop_breaker_halts_before_burning_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {"max_rounds": 3, "stop_on_repeat_failure": True},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    exec_count = {"n": 0}

    def execute_fn(h, prompt: str, cwd: Path) -> str:
        exec_count["n"] += 1
        (cwd / "feature.py").write_text(
            f"def value():\n    # try {exec_count['n']}\n    return 2\n"
        )
        return "edit"

    workflow = LocalWorkflow(
        config,
        repo_root=repo,
        harness_factory=lambda phase, n: _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                # Always fails AC-2 identically
                "review": lambda h, p, c: _review_json(
                    "FAIL", ac1_met=True, ac2_met=False
                ),
            },
            exec_count["n"] + 1,
        ),
    )
    task = workflow.start("Repeat failure loop breaker")
    assert task.spec_sha is not None
    stopped = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")

    # Halted immediately on Round 2 without burning Rounds 3 or 4!
    assert exec_count["n"] == 2
    assert stopped.rework is not None
    assert stopped.rework["status"] == "needs_human"
    assert stopped.rework["reason"] == "repeated_failure_signature"
    ledger = json.loads((repo / ".machinist/runs/local/T1/run.json").read_text())
    assert ledger["outcome"] == "needs_human"
    assert ledger["needs_human_reason"] == "repeated_failure_signature"


@pytest.mark.parametrize(
    ("review_output", "expected_reason"),
    [
        (_review_json("NEEDS_HUMAN", ac1_met=True, ac2_met=True), "review_needs_human"),
        (
            _review_json("PASS", ac1_met=True, omit_ac2=True),
            "incomplete_criterion_coverage",
        ),
        ("this is not json at all", "review_parse_invalid"),
    ],
)
def test_phase4_needs_human_short_circuits_with_zero_rework_rounds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    review_output: str,
    expected_reason: str,
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {"max_rounds": 3},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    exec_count = {"n": 0}

    def execute_fn(h, prompt: str, cwd: Path) -> str:
        exec_count["n"] += 1
        (cwd / "feature.py").write_text('def value():\n    """Two."""\n    return 2\n')
        return "done"

    workflow = LocalWorkflow(
        config,
        repo_root=repo,
        harness_factory=lambda phase, n: _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                "review": lambda h, p, c: review_output,
            },
            exec_count["n"] + 1,
        ),
    )
    task = workflow.start("NEEDS_HUMAN short-circuit")
    assert task.spec_sha is not None
    stopped = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")

    assert exec_count["n"] == 1
    assert stopped.rework is not None
    assert stopped.rework["status"] == "needs_human"
    assert stopped.rework["reason"] == expected_reason
    assert stopped.rework["rounds_used"] == 0
    assert workflow.status("T1")["state"] == "needs_human"


def test_phase4_gate_repeat_failure_loop_breaker_halts_after_round_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {"max_rounds": 3, "stop_on_repeat_failure": True},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    exec_count = {"n": 0}

    def execute_fn(h, prompt: str, cwd: Path) -> str:
        exec_count["n"] += 1
        # Both rounds fail the same test gate with exit code 1
        (cwd / "feature.py").write_text(
            f"def value():\n    # broken attempt {exec_count['n']}\n    return 0\n"
        )
        return f"broken {exec_count['n']}"

    workflow = LocalWorkflow(
        config,
        repo_root=repo,
        harness_factory=lambda phase, n: _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                "review": lambda h, p, c: _review_json("PASS"),
            },
            exec_count["n"] + 1,
        ),
    )
    task = workflow.start("Gate repeat failure")
    assert task.spec_sha is not None
    stopped = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")

    assert exec_count["n"] == 2
    assert stopped.rework is not None
    assert stopped.rework["status"] == "needs_human"
    assert stopped.rework["reason"] == "repeated_failure_signature"
    assert stopped.rework["round_branches"] == ["machinist/T1-r1", "machinist/T1-r2"]


def test_phase3_cli_capture_evidence_flag_threads_through_approve_and_continue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from click.testing import CliRunner

    from machinist import local_cli
    from machinist.cli import main

    calls: list[tuple[str, dict[str, Any]]] = []

    class _StubWorkflow:
        config = MachinistConfig()

        def approve(self, task_id, *, expected_sha, actor, capture_evidence=False):
            calls.append(
                (
                    "approve",
                    {
                        "task_id": task_id,
                        "expected_sha": expected_sha,
                        "capture_evidence": capture_evidence,
                    },
                )
            )
            return type("T", (), {"id": task_id})()

        def continue_task(self, task_id, *, capture_evidence=False):
            calls.append(
                (
                    "continue",
                    {"task_id": task_id, "capture_evidence": capture_evidence},
                )
            )
            return type("T", (), {"id": task_id})()

        def status(self, task_id):
            return {
                "id": task_id,
                "title": "Demo",
                "state": "ready to integrate",
                "next_action": f"machinist integrate {task_id}",
            }

    monkeypatch.setattr(local_cli, "_existing_workflow", lambda: _StubWorkflow())
    runner = CliRunner()

    sha = "a" * 40
    res1 = runner.invoke(
        main, ["approve", "T1", "--spec-sha", sha, "--capture-evidence"]
    )
    assert res1.exit_code == 0, res1.output
    res2 = runner.invoke(main, ["continue", "T1", "--capture-evidence"])
    assert res2.exit_code == 0, res2.output
    res_legacy = runner.invoke(main, ["approve", "--issue", "5", "--capture-evidence"])
    assert res_legacy.exit_code == 2

    assert calls == [
        ("approve", {"task_id": "T1", "expected_sha": sha, "capture_evidence": True}),
        ("continue", {"task_id": "T1", "capture_evidence": True}),
    ]


def test_phase4_needs_human_blocks_continue_and_repeated_approve_until_explicit_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from machinist.local_workflow import LocalWorkflowError

    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {"max_rounds": 1, "stop_on_repeat_failure": True},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    exec_count = {"n": 0}
    rev_count = {"n": 0}

    def execute_fn(h, prompt: str, cwd: Path) -> str:
        exec_count["n"] += 1
        (cwd / "feature.py").write_text(
            f'def value():\n    """Attempt {exec_count["n"]}."""\n    return 2\n'
        )
        return "edit"

    def review_fn(h, prompt: str, cwd: Path) -> str:
        rev_count["n"] += 1
        if rev_count["n"] == 1:
            return _review_json("FAIL", ac1_met=False, ac2_met=True)
        return _review_json("FAIL", ac1_met=True, ac2_met=False)

    workflow = LocalWorkflow(
        config,
        repo_root=repo,
        harness_factory=lambda phase, n: _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                "review": review_fn,
            },
            exec_count["n"] + rev_count["n"] + 1,
        ),
    )
    task = workflow.start("Block continue after needs_human")
    assert task.spec_sha is not None
    stopped = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")
    assert stopped.rework is not None
    assert stopped.rework["status"] == "needs_human"
    assert exec_count["n"] == 2
    saved_revision = stopped.revision

    # Ordinary continuation must fail closed without starting another rework batch.
    with pytest.raises(
        LocalWorkflowError,
        match=r"needs_human.*machinist retry --task T1 --phase execute --fresh",
    ):
        workflow.continue_task("T1")
    assert exec_count["n"] == 2

    # Repeated Approval must also fail closed without mutating the Task or spending quota.
    with pytest.raises(
        LocalWorkflowError,
        match=r"needs_human.*machinist retry --task T1 --phase execute --fresh",
    ):
        workflow.approve("T1", expected_sha=task.spec_sha, actor="tester")
    assert exec_count["n"] == 2
    assert workflow.store.get("T1").revision == saved_revision


def test_phase4_retry_after_review_parse_invalid_resets_failed_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    config = MachinistConfig.model_validate(
        {
            "workspace": {
                "root": str(tmp_path / "workshops"),
                "branch_prefix": "machinist/",
            },
            "tests": {"command": _test_cmd()},
            "rework": {"max_rounds": 2},
            "notifications": {"backend": "disabled"},
            "github": {"spec_source": "local", "manage_workflows": False},
        }
    )

    exec_count = {"n": 0}
    rev_count = {"n": 0}

    def execute_fn(h, prompt: str, cwd: Path) -> str:
        exec_count["n"] += 1
        (cwd / "feature.py").write_text(
            f'def value():\n    """Attempt {exec_count["n"]}."""\n    return 2\n'
        )
        return "edit"

    def review_fn(h, prompt: str, cwd: Path) -> str:
        rev_count["n"] += 1
        if rev_count["n"] == 1:
            return "malformed review payload without json"
        return _review_json("PASS", ac1_met=True, ac2_met=True)

    workflow = LocalWorkflow(
        config,
        repo_root=repo,
        harness_factory=lambda phase, n: _InstanceTrackingHarness(
            {
                "spec": lambda h, p, c: _SPEC_WITH_CRITERIA,
                "execute": execute_fn,
                "review": review_fn,
            },
            exec_count["n"] + rev_count["n"] + 1,
        ),
    )
    task = workflow.start("Recover from parse-invalid Review")
    assert task.spec_sha is not None
    escalated = workflow.approve(task.id, expected_sha=task.spec_sha, actor="tester")
    assert escalated.rework is not None
    assert escalated.rework["reason"] == "review_parse_invalid"
    assert exec_count["n"] == 1
    assert rev_count["n"] == 1

    # Ordinary continuation stays blocked until explicit retry.
    from machinist.local_workflow import LocalWorkflowError

    with pytest.raises(LocalWorkflowError, match=r"needs_human"):
        workflow.continue_task("T1")

    # Explicit retry must reset the FAILED Review record and run a fresh Execute candidate.
    recovered = workflow.retry("T1", phase=Phase.EXECUTE, resume=False)
    assert exec_count["n"] == 2
    assert rev_count["n"] == 2
    assert recovered.candidate_sha != escalated.candidate_sha
    assert workflow.status(recovered.id)["state"] == "ready to integrate"
