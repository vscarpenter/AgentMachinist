"""Golden-file snapshot and real-Git tests for Phase 3 PR/MR evidence packaging."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from machinist.config import WorkspaceConfig
from machinist.forge import PublishedChange
from machinist.lifecycle import Phase, TaskLifecycle
from machinist.local_tasks import LocalTaskStore
from machinist.local_workspace import LocalWorkspace
from machinist.publication import publish_task, render_publication_body

BASE_SHA = "1" * 40
SPEC_SHA = "a" * 40
R1_SHA = "2" * 40
CANDIDATE_SHA = "b" * 40

_EXPECTED_GOLDEN_BODY = f"""Handle invalid timezone strings cleanly without crashing.

## Risk & Traceability

- **Task:** `T1`
- **Approved Spec SHA:** `{SPEC_SHA}`
- **Candidate SHA:** `{CANDIDATE_SHA}`
- **Risk Tier:** ELEVATED (2 tripwires: protected_path [db/migrations/0042_tz.sql], max_diff_lines [462 > 400])
- **Harnesses:** spec=`claude-code`, implement=`claude-code`, review=`codex`

## Gate & Round Summary

| Phase / Round | Harness | Gate Result | Review Verdict | Duration |
| :--- | :--- | :--- | :--- | :--- |
| Round 1 | `claude-code` / `codex` | PASS (`pytest`) | FAIL (AC-2) | 2m 14s |
| Round 2 | `claude-code` / `codex` | PASS (`pytest`) | PASS (2/2) | 1m 48s |

## Acceptance Criteria Evidence

| Criterion | Verify | Result | Evidence |
| :--- | :--- | :--- | :--- |
| AC-1 | `unit` | PASS | tests/test_tz.py::test_invalid_tz passed in controller gate output. |
| AC-2 | `command` | PASS | CLI exited with code 2 and guidance without traceback. |

**Review Summary:** All acceptance criteria satisfied within Spec scope.

## Product Files Changed

```text
 src/tz.py        | 18 +++++++++++++-----
 tests/test_tz.py | 24 ++++++++++++++++++++++++
 2 files changed, 37 insertions(+), 5 deletions(-)
```

## Visual Evidence

Captured deterministically outside Git under `.machinist/runs/local/T1/evidence/` (binary artifacts are not committed to the repository):

| Artifact | Before (`base_sha`) | After (`candidate_sha`) |
| :--- | :--- | :--- |
| `banner-1280.png` | `.machinist/runs/local/T1/evidence/before/banner-1280.png` | `.machinist/runs/local/T1/evidence/after/banner-1280.png` |
| `banner-390.png` | `.machinist/runs/local/T1/evidence/before/banner-390.png` | `.machinist/runs/local/T1/evidence/after/banner-390.png` |
"""


@dataclass(frozen=True)
class _FakeTask:
    repository: str
    number: int = 1
    id: str = "T1"
    title: str = "Handle invalid timezone strings"
    body: str = "Handle invalid timezone strings cleanly without crashing."
    branch: str = "machinist/task-1"
    base_branch: str = "main"
    base_sha: str = BASE_SHA
    spec_sha: str = SPEC_SHA
    candidate_sha: str = CANDIDATE_SHA
    risk_report: dict | None = None
    review_report: dict | None = None


def _seed_two_round_lifecycle(tmp_path: Path) -> TaskLifecycle:
    lifecycle = TaskLifecycle(tmp_path / ".machinist/runs/local")
    lifecycle.run(
        1,
        Phase.SPEC,
        lambda claim: claim.checkpoint(
            spec_sha=SPEC_SHA, harness={"name": "claude-code"}
        ),
    )
    # Round 1: Execute passes, Review returns FAIL (AC-2)
    lifecycle.run(
        1,
        Phase.EXECUTE,
        lambda claim: claim.checkpoint(
            approved_sha=SPEC_SHA,
            implementation_sha=R1_SHA,
            rework_round=1,
            harness={"name": "claude-code"},
            verification_report={
                "success": True,
                "gates": [{"name": "pytest", "required": True, "status": "passed"}],
            },
        ),
    )
    lifecycle.run(
        1,
        Phase.REVIEW,
        lambda claim: claim.checkpoint(
            reviewed_sha=R1_SHA,
            rework_round=1,
            harness={"name": "codex"},
            review_verdict="FAIL",
            review_report={
                "verdict": "FAIL",
                "criteria": [
                    {"id": "AC-1", "verify": "unit", "met": True, "evidence": "ok"},
                    {
                        "id": "AC-2",
                        "verify": "command",
                        "met": False,
                        "evidence": "err",
                    },
                ],
            },
        ),
    )
    # Round 2: Execute passes, Review returns PASS (2/2)
    lifecycle.run(
        1,
        Phase.EXECUTE,
        lambda claim: claim.checkpoint(
            approved_sha=SPEC_SHA,
            implementation_sha=CANDIDATE_SHA,
            rework_round=2,
            harness={"name": "claude-code"},
            verification_report={
                "success": True,
                "gates": [{"name": "pytest", "required": True, "status": "passed"}],
            },
        ),
        repeat_succeeded=True,
    )
    lifecycle.run(
        1,
        Phase.REVIEW,
        lambda claim: claim.checkpoint(
            reviewed_sha=CANDIDATE_SHA,
            rework_round=2,
            harness={"name": "codex"},
            review_verdict="PASS",
            review_report={
                "verdict": "PASS",
                "criteria": [
                    {"id": "AC-1", "verify": "unit", "met": True, "evidence": "ok"},
                    {"id": "AC-2", "verify": "command", "met": True, "evidence": "ok"},
                ],
            },
        ),
        repeat_succeeded=True,
    )
    # Patch deterministic durations in the journal/projections via monkeypatch on history
    return lifecycle


@pytest.mark.parametrize("provider", ["github", "gitlab"])
def test_render_publication_body_golden_snapshot_github_and_gitlab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str
) -> None:
    lifecycle = _seed_two_round_lifecycle(tmp_path)
    orig_history = lifecycle.history

    def deterministic_history(issue: int, phase: Phase | None = None):
        records = orig_history(issue, phase)
        updated = []
        for rec in records:
            if rec.phase is Phase.EXECUTE and rec.attempt == 1:
                dur = 100.0
            elif rec.phase is Phase.REVIEW and rec.attempt == 1:
                dur = 34.0
            elif rec.phase is Phase.EXECUTE and rec.attempt == 2:
                dur = 78.0
            elif rec.phase is Phase.REVIEW and rec.attempt == 2:
                dur = 30.0
            else:
                dur = 12.0
            updated.append(type(rec)(**{**rec.__dict__, "duration_seconds": dur}))
        return tuple(updated)

    monkeypatch.setattr(lifecycle, "history", deterministic_history)

    task = _FakeTask(
        repository=str(tmp_path),
        risk_report={
            "schema_version": 1,
            "tier": "elevated",
            "diff_lines": 462,
            "files_changed": 9,
            "tripwires": [
                {
                    "rule": "protected_path",
                    "pattern": "**/migrations/**",
                    "matches": ["db/migrations/0042_tz.sql"],
                },
                {"rule": "max_diff_lines", "limit": 400, "actual": 462},
            ],
        },
        review_report={
            "schema_version": 1,
            "verdict": "PASS",
            "criteria": [
                {
                    "id": "AC-1",
                    "verify": "unit",
                    "met": True,
                    "evidence": "tests/test_tz.py::test_invalid_tz passed in controller gate output.",
                    "gap": None,
                },
                {
                    "id": "AC-2",
                    "verify": "command",
                    "met": True,
                    "evidence": "CLI exited with code 2 and guidance without traceback.",
                    "gap": None,
                },
            ],
            "findings": [],
            "summary": "All acceptance criteria satisfied within Spec scope.",
        },
    )

    body = render_publication_body(
        task,
        provider=provider,
        lifecycle=lifecycle,
        product_diff_stat=(
            " src/tz.py        | 18 +++++++++++++-----\n"
            " tests/test_tz.py | 24 ++++++++++++++++++++++++\n"
            " 2 files changed, 37 insertions(+), 5 deletions(-)"
        ),
        visual_evidence={
            "paired_files": ["banner-1280.png", "banner-390.png"],
            "before_only": [],
            "after_only": [],
        },
    )

    assert body == _EXPECTED_GOLDEN_BODY


def test_publish_task_excludes_machinist_metadata_from_real_git_diffstat(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "maintenance.auto", "false"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Dev"], cwd=repo, check=True)
    subprocess.run(
        ["git", "config", "user.email", "dev@example.com"], cwd=repo, check=True
    )
    (repo / "app.py").write_text("VALUE = 1\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "base"], cwd=repo, check=True)
    base_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    # Create spec commit (.machinist/specs/task-1-spec.md) + product change commit
    subprocess.run(["git", "checkout", "-qb", "machinist/task-1"], cwd=repo, check=True)
    (repo / ".machinist/specs").mkdir(parents=True)
    (repo / ".machinist/specs/task-1-spec.md").write_text(
        "## Acceptance Criteria\n- [AC-1] VALUE is 2. (verify: unit)\n"
    )
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "spec"], cwd=repo, check=True)
    spec_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    (repo / "app.py").write_text("VALUE = 2\n")
    subprocess.run(["git", "add", "app.py"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "impl"], cwd=repo, check=True)
    candidate_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    subprocess.run(["git", "checkout", "-q", "main"], cwd=repo, check=True)

    # Set up bare remote origin so push works locally
    remote_bare = tmp_path / "remote.git"
    subprocess.run(["git", "init", "-q", "--bare", str(remote_bare)], check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", "https://github.com/acme/demo.git"],
        cwd=repo,
        check=True,
    )

    workspace = LocalWorkspace(repo, WorkspaceConfig(root=tmp_path / "workshops"))
    stat_text = workspace.product_diff_stat(base_sha, candidate_sha)
    assert "app.py" in stat_text
    assert ".machinist" not in stat_text
    assert "task-1-spec.md" not in stat_text

    # Now exercise publish_task end-to-end with a capturing fake forge
    store = LocalTaskStore(repo)
    task = store.create(
        "Update VALUE", "Change VALUE from 1 to 2.", "main", base_sha, "machinist/"
    )
    task = store.update(
        task,
        spec_sha=spec_sha,
        candidate_sha=candidate_sha,
        approval={"repository": str(repo), "task_id": "T1", "spec_sha": spec_sha},
        risk_report={
            "schema_version": 1,
            "tier": "standard",
            "diff_lines": 2,
            "files_changed": 1,
            "tripwires": [],
        },
        review_report={
            "completed": True,
            "reviewed_sha": candidate_sha,
            "schema_version": 1,
            "verdict": "PASS",
            "criteria": [
                {
                    "id": "AC-1",
                    "verify": "unit",
                    "met": True,
                    "evidence": "VALUE == 2 verified.",
                    "gap": None,
                }
            ],
            "findings": [],
            "summary": "Clean.",
        },
    )
    lifecycle = TaskLifecycle(repo / ".machinist/runs/local", repo_root=repo)
    lifecycle.run(
        1,
        Phase.EXECUTE,
        lambda c: c.checkpoint(
            approved_sha=spec_sha,
            implementation_sha=candidate_sha,
            harness={"name": "codex"},
            verification_report={
                "success": True,
                "gates": [{"name": "tests", "required": True, "status": "passed"}],
            },
        ),
    )
    lifecycle.run(
        1,
        Phase.REVIEW,
        lambda c: c.checkpoint(
            reviewed_sha=candidate_sha,
            harness={"name": "claude-code"},
            review_verdict="PASS",
            review_report=task.review_report,
        ),
    )

    captured_bodies: list[str] = []

    class _FakeForge:
        provider = "github"
        host = "github.com"
        repository = "acme/demo"

        def __init__(self) -> None:
            self.change: PublishedChange | None = None

        def find_change(self, branch):
            return self.change

        def create_change(self, *, branch, base, title, body, draft=True):
            captured_bodies.append(body)
            self.change = PublishedChange(
                "github",
                "github.com",
                "acme/demo",
                42,
                "https://github.com/acme/demo/pull/42",
                branch,
                base,
                candidate_sha,
                "OPEN",
                draft,
            )
            return self.change

        def update_change(self, number, *, title, body, draft):
            captured_bodies.append(body)
            self.change = PublishedChange(
                "github",
                "github.com",
                "acme/demo",
                number,
                f"https://github.com/acme/demo/pull/{number}",
                task.branch,
                task.base_branch,
                candidate_sha,
                "OPEN",
                draft,
            )
            return self.change

        def get_change(self, number):
            return self.change

    remote_state = {"sha": None}
    monkeypatch.setattr(
        workspace, "remote_sha", lambda b, *, origin_url: remote_state["sha"]
    )

    def fake_push(b, *, expected_candidate_sha, expected_remote_sha, origin_url):
        remote_state["sha"] = expected_candidate_sha
        return expected_candidate_sha

    monkeypatch.setattr(workspace, "push_candidate", fake_push)

    published = publish_task(
        "T1",
        store=store,
        workspace=workspace,
        forge=_FakeForge(),
        lifecycle=lifecycle,
    )
    assert published.publication is not None
    assert published.publication["stage"] == "published"
    assert captured_bodies
    body = captured_bodies[-1]
    assert "## Risk & Traceability" in body
    assert "STANDARD (0 tripwires, 2 lines across 1 file)" in body
    assert "## Gate & Round Summary" in body
    assert "## Acceptance Criteria Evidence" in body
    assert "| AC-1 | `unit` | PASS | VALUE == 2 verified. |" in body
    assert "## Product Files Changed" in body
    assert "app.py" in body
    assert ".machinist" not in body
    assert "## Visual Evidence" not in body
