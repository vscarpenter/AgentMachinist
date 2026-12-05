from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from machinist.config import MachinistConfig
from machinist.lifecycle import LifecycleError, Phase, RunStatus
from machinist.local_workflow import LocalWorkflow, LocalWorkflowError


def git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


class Harness:
    name = "fake"
    config = MachinistConfig().harness

    def __init__(self):
        self.calls = []
        self.value = 2
        self.fail = False
        self.commit = False

    def generate_spec(self, prompt, cwd):
        self.calls.append("spec")
        return f"# Spec\n\nReturn {self.value} from answer and test it.\n"

    def implement(self, prompt, cwd):
        self.calls.append("execute")
        (cwd / "feature.py").write_text(f"def answer():\n    return {self.value}\n")
        (cwd / "tests/test_feature.py").write_text(
            "import unittest\nfrom feature import answer\n"
            "class TestFeature(unittest.TestCase):\n"
            f"    def test_answer(self): self.assertEqual(answer(), {self.value})\n"
        )
        if self.commit:
            git(cwd, "add", ".")
            git(cwd, "commit", "-m", "unowned commit")
        if self.fail:
            raise RuntimeError("Harness interrupted after edits")
        return "Updated answer and tests."

    def review(self, prompt, cwd):
        self.calls.append("review")
        return json.dumps({"version": 1, "summary": "Matches the Spec", "findings": []})


@pytest.fixture
def local(tmp_path):
    root = tmp_path / "repository"
    root.mkdir()
    git(root, "init", "-b", "main")
    git(root, "config", "user.name", "Test")
    git(root, "config", "user.email", "test@example.com")
    (root / ".gitignore").write_text("__pycache__/\n/.machinist/runs/\n")
    (root / "feature.py").write_text("def answer():\n    return 1\n")
    (root / "tests").mkdir()
    (root / "tests/test_feature.py").write_text(
        "import unittest\nfrom feature import answer\n"
        "class TestFeature(unittest.TestCase):\n"
        "    def test_answer(self): self.assertEqual(answer(), 1)\n"
    )
    git(root, "add", ".")
    git(root, "commit", "-m", "baseline")
    config = MachinistConfig.model_validate(
        {
            "workspace": {"root": str(tmp_path / "workshops")},
            "tests": {"command": f"{sys.executable} -m unittest discover -s tests"},
            "review": {"enabled": True},
        }
    )
    harness = Harness()
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )
    return root, workflow, harness


def test_no_origin_task_runs_to_review_and_explicit_integration(local):
    root, workflow, harness = local
    base = git(root, "rev-parse", "HEAD")
    task = workflow.start("Improve the answer with its regression test")
    assert task.id == "T1" and task.spec_sha
    assert workflow.status(task.id)["state"] == "awaiting approval"
    assert git(root, "rev-parse", "HEAD") == base
    task = workflow.approve(task.id, expected_sha=task.spec_sha, actor="developer")
    assert harness.calls == ["spec", "execute", "review"]
    assert task.candidate_sha != task.spec_sha
    assert task.review_report["reviewed_sha"] == task.candidate_sha
    assert workflow.status(task.id)["state"] == "ready to integrate"
    assert git(root, "rev-parse", "HEAD") == base
    result = workflow.integrate(task.id)
    assert result.integration["observed_sha"] == result.candidate_sha
    assert git(root, "rev-parse", "HEAD") == result.candidate_sha
    assert git(root, "status", "--porcelain") == ""
    assert git(root, "remote") == ""
    assert workflow.store.read_report(task.id)


def test_unapproved_and_stale_spec_never_execute(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    with pytest.raises(LocalWorkflowError, match="Approval"):
        workflow.continue_task(task.id)
    with pytest.raises(LocalWorkflowError, match="Spec.*changed|Spec.*match"):
        workflow.approve(task.id, expected_sha="f" * 40)
    assert harness.calls == ["spec"]


def test_amendment_requires_fresh_approval_and_second_review(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    old = task.candidate_sha
    harness.value = 3
    task = workflow.amend(task.id, "Return three instead and adjust the test")
    assert task.approval is None and task.spec_sha
    with pytest.raises(LocalWorkflowError, match="Approval"):
        workflow.continue_task(task.id)
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    assert task.candidate_sha != old
    assert harness.calls == ["spec", "execute", "review", "spec", "execute", "review"]
    assert len(workflow.lifecycle.history(task.number, Phase.REVIEW)) == 2


def test_failed_execute_needs_explicit_retry_and_resume_preserves_edits(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    harness.fail = True
    with pytest.raises(RuntimeError, match="interrupted"):
        workflow.approve(task.id, expected_sha=task.spec_sha)
    with pytest.raises(LifecycleError, match="retry"):
        workflow.continue_task(task.id)
    harness.fail = False
    task = workflow.retry(task.id, phase=Phase.EXECUTE, resume=True)
    assert task.review_report["completed"]
    assert (
        workflow.lifecycle.record(task.number, Phase.EXECUTE).status
        is RunStatus.SUCCEEDED
    )


def test_refused_continuation_names_the_local_retry_command(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    harness.fail = True
    with pytest.raises(RuntimeError, match="interrupted"):
        workflow.approve(task.id, expected_sha=task.spec_sha)
    with pytest.raises(LifecycleError) as refused:
        workflow.continue_task(task.id)
    assert str(refused.value) == (
        "Task T1 execute previously failed; "
        "run 'machinist retry --task T1 --phase execute'"
    )


def test_duplicate_continuation_does_not_repeat_paid_work(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    workflow.continue_task(task.id)
    assert harness.calls == ["spec", "execute", "review"]


def test_harness_commit_is_detected_and_no_candidate_delivered(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    harness.commit = True
    with pytest.raises(Exception, match="head|HEAD|custody"):
        workflow.approve(task.id, expected_sha=task.spec_sha)
    assert workflow.store.get(task.id).candidate_sha is None


def test_base_drift_and_dirty_checkout_block_integration(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    (root / "feature.py").write_text("# unrelated edits\n")
    with pytest.raises(Exception, match="clean"):
        workflow.integrate(task.id)
    git(root, "add", "feature.py")
    git(root, "commit", "-m", "concurrent human change")
    with pytest.raises(Exception, match="base branch changed|base.*changed"):
        workflow.integrate(task.id)


def test_pending_amendment_recovers_before_new_spec_claim(local, monkeypatch):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    original = workflow.dispatcher.run_local_spec

    def interrupted(*args, **kwargs):
        raise RuntimeError("crash after amendment intent")

    monkeypatch.setattr(workflow.dispatcher, "run_local_spec", interrupted)
    with pytest.raises(RuntimeError, match="amendment intent"):
        workflow.amend(task.id, "Return three and update its test")
    monkeypatch.setattr(workflow.dispatcher, "run_local_spec", original)
    harness.value = 3
    recovered = workflow.continue_task(task.id)
    assert recovered.spec_sha and recovered.spec_sha != task.spec_sha
    assert recovered.approval is None
    assert harness.calls == ["spec", "execute", "review", "spec"]


def test_completed_candidate_drift_is_not_reported_as_success(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    git(root, "update-ref", f"refs/heads/{task.branch}", task.base_sha)
    assert workflow.status(task.id)["state"] == "candidate changed"
    with pytest.raises(Exception, match="candidate branch changed"):
        workflow.continue_task(task.id)
    assert harness.calls == ["spec", "execute", "review"]


def test_no_verification_command_is_rejected_before_task_or_model(local):
    root, workflow, harness = local
    unverified = LocalWorkflow(
        workflow.config.model_copy(update={"tests": MachinistConfig().tests}),
        repo_root=root,
        harness_factory=lambda phase, number: harness,
    )
    with pytest.raises(LocalWorkflowError, match="verification command"):
        unverified.start("Improve the answer with its regression test")
    assert harness.calls == []
    assert unverified.store.list() == ()


def test_published_task_amendment_preserves_remote_lease_and_change_identity(local):
    from dataclasses import replace

    from machinist.forge import PublishedChange
    from machinist.publication import publish_task

    root, workflow, harness = local
    pushes = []

    class PublicationWorkspace:
        repo_root = root
        remote = None

        def origin_url(self):
            return "git@gitlab.com:team/project.git"

        def bind_publication_auth(self, provider, *, origin_url):
            assert provider == "gitlab" and origin_url == self.origin_url()

        def branch_sha(self, branch):
            return workflow.workspace.branch_sha(branch)

        def remote_sha(self, branch, *, origin_url):
            assert origin_url == self.origin_url()
            return self.remote

        def push_candidate(
            self, branch, *, expected_candidate_sha, expected_remote_sha, origin_url
        ):
            assert origin_url == self.origin_url()
            assert expected_remote_sha == self.remote
            assert self.branch_sha(branch) == expected_candidate_sha
            pushes.append((expected_remote_sha, expected_candidate_sha))
            self.remote = expected_candidate_sha
            return self.remote

    transport = PublicationWorkspace()

    class Forge:
        provider = "gitlab"
        host = "gitlab.com"
        repository = "team/project"
        change = None
        creates = 0

        def find_change(self, branch):
            if self.change is not None:
                self.change = replace(self.change, head_sha=transport.remote)
            return self.change

        def create_change(self, *, branch, base, title, body, draft):
            self.creates += 1
            self.change = PublishedChange(
                self.provider,
                self.host,
                self.repository,
                17,
                "https://gitlab.com/team/project/-/merge_requests/17",
                branch,
                base,
                transport.remote,
                "OPEN",
                draft,
            )
            return self.change

        def update_change(self, number, *, title, body, draft):
            assert number == self.change.number
            self.change = replace(self.change, is_draft=draft)
            return self.change

        def get_change(self, number):
            assert number == self.change.number
            return self.change

    forge = Forge()

    def publish(task):
        return publish_task(
            task.id,
            store=workflow.store,
            workspace=transport,
            forge=forge,
            lifecycle=workflow.lifecycle,
        )

    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    task = publish(task)
    original = task.candidate_sha
    publication = dict(task.publication)
    harness.value = 3
    task = workflow.amend(task.id, "Return three instead and adjust the test")
    assert task.publication == publication
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    assert task.publication == publication
    task = publish(task)

    assert task.candidate_sha != original
    assert pushes == [(None, original), (original, task.candidate_sha)]
    assert forge.creates == 1
    assert task.publication["change_number"] == 17
    assert task.publication["published_sha"] == task.candidate_sha
    assert harness.calls == ["spec", "execute", "review", "spec", "execute", "review"]


def test_status_reports_a_baseline_failure_with_its_error_and_logs(local):
    root, workflow, harness = local
    workflow.config.tests.command = f"{sys.executable} -c 'raise SystemExit(3)'"
    with pytest.raises(Exception, match="verification gates blocked"):
        workflow.start("Improve the answer with its regression test")

    status = workflow.status("T1")

    assert status["state"] == "baseline failed"
    assert "verification gates blocked" in status["error"]
    assert status["log_dir"] == str(
        root / ".machinist/runs/local/logs/issue-1/spec/attempt-1"
    )
    assert status["next_action"] == "machinist retry --task T1 --phase spec"
    assert harness.calls == []


def test_status_omits_error_and_logs_for_a_healthy_task(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")

    status = workflow.status(task.id)

    assert status["error"] is None
    assert status["log_dir"] is None


def test_start_refuses_a_dirty_checkout_and_names_the_pending_paths(local):
    root, workflow, harness = local
    (root / "scratch.txt").write_text("not committed\n")
    (root / "feature.py").write_text("def answer():\n    return 3\n")

    with pytest.raises(LocalWorkflowError, match="feature.py, scratch.txt"):
        workflow.start("Improve the answer with its regression test")

    assert harness.calls == []


def test_initial_plan_revision_keeps_task_and_history_and_requires_new_approval(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    first = task.spec_sha
    harness.value = 3

    revised = workflow.revise(task.id, "Return three and keep the regression test")

    assert revised.id == task.id and revised.spec_sha != first
    assert revised.approval is None and revised.candidate_sha is None
    assert revised.spec_base_sha == first
    assert git(root, "show", f"{first}:.machinist/specs/task-1-spec.md").startswith(
        "# Spec"
    )
    assert git(root, "rev-parse", f"{revised.spec_sha}^") == first
    records = workflow.lifecycle.history(task.number, Phase.SPEC)
    assert len(records) == 2
    assert records[-1].evidence["local_feedback"] == revised.feedback
    with pytest.raises(LocalWorkflowError, match="Spec.*changed|Spec.*match"):
        workflow.approve(task.id, expected_sha=first)
    with pytest.raises(LocalWorkflowError, match="Approval"):
        workflow.continue_task(task.id)
    assert harness.calls == ["spec", "spec"]
    delivered = workflow.approve(task.id, expected_sha=revised.spec_sha)
    assert delivered.review_report["reviewed_sha"] == delivered.candidate_sha
    assert harness.calls == ["spec", "spec", "execute", "review"]


def test_multiple_initial_revisions_are_bound_to_latest_spec(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer")
    for value in (3, 4):
        prior = task.spec_sha
        harness.value = value
        task = workflow.revise(task.id, f"Return {value} instead")
        assert git(root, "rev-parse", f"{task.spec_sha}^") == prior
    assert len(workflow.lifecycle.history(task.number, Phase.SPEC)) == 3
    assert workflow.status(task.id)["state"] == "awaiting approval"


def test_initial_revision_intent_can_continue_after_interruption(local, monkeypatch):
    root, workflow, harness = local
    task = workflow.start("Improve the answer")
    original = workflow.dispatcher.run_local_spec

    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted after revision intent")

    monkeypatch.setattr(workflow.dispatcher, "run_local_spec", interrupted)
    with pytest.raises(RuntimeError, match="revision intent"):
        workflow.revise(task.id, "Return three instead")
    pending = workflow.store.get(task.id)
    assert pending.spec_sha is None and pending.spec_base_sha == task.spec_sha
    assert pending.approval is None
    monkeypatch.setattr(workflow.dispatcher, "run_local_spec", original)
    harness.value = 3
    recovered = workflow.continue_task(task.id)
    assert recovered.spec_sha != task.spec_sha and recovered.approval is None
    assert harness.calls == ["spec", "spec"]


def test_failed_initial_revision_keeps_history_and_requires_explicit_retry(
    local, monkeypatch
):
    root, workflow, harness = local
    task = workflow.start("Improve the answer")
    original = harness.generate_spec

    def fail(*args, **kwargs):
        raise RuntimeError("revision model failed")

    monkeypatch.setattr(harness, "generate_spec", fail)
    with pytest.raises(RuntimeError, match="revision model"):
        workflow.revise(task.id, "Return three instead")
    pending = workflow.store.get(task.id)
    assert pending.spec_sha is None and pending.spec_base_sha == task.spec_sha
    assert workflow.workspace.branch_sha(task.branch) == task.spec_sha
    with pytest.raises(LifecycleError, match="retry"):
        workflow.continue_task(task.id)
    with pytest.raises(LocalWorkflowError, match="successful|saved"):
        workflow.revise(task.id, "Different feedback")
    monkeypatch.setattr(harness, "generate_spec", original)
    recovered = workflow.retry(task.id, phase=Phase.SPEC)
    assert recovered.spec_sha != task.spec_sha
    assert len(workflow.lifecycle.history(task.number, Phase.SPEC)) == 3


@pytest.mark.parametrize(
    "feedback",
    ["", "  ", "bad\x00feedback", "x" * 50_001],
    ids=["empty", "whitespace", "nul", "oversized"],
)
def test_initial_revision_rejects_invalid_feedback_without_mutation(local, feedback):
    root, workflow, harness = local
    task = workflow.start("Improve the answer")
    with pytest.raises(LocalWorkflowError, match="feedback"):
        workflow.revise(task.id, feedback)
    assert workflow.store.get(task.id) == task
    assert harness.calls == ["spec"]


def test_initial_revision_refuses_branch_drift_before_invalidating_plan(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer")
    git(root, "update-ref", f"refs/heads/{task.branch}", task.base_sha)
    with pytest.raises(LocalWorkflowError, match="branch changed"):
        workflow.revise(task.id, "Return three instead")
    assert workflow.store.get(task.id) == task
    assert harness.calls == ["spec"]


def test_initial_revision_refuses_completed_candidate_and_preserves_approval(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    with pytest.raises(LocalWorkflowError, match="amend|implementation"):
        workflow.revise(task.id, "Return three instead")
    assert workflow.store.get(task.id) == task
    assert harness.calls == ["spec", "execute", "review"]


def test_initial_revision_refuses_approval_before_execute(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer")
    task = workflow.store.update(task, approval={"actor": "human"})
    with pytest.raises(LocalWorkflowError, match="Approval|approved"):
        workflow.revise(task.id, "Return three instead")
    assert workflow.store.get(task.id) == task
    assert harness.calls == ["spec"]


FRESH = "machinist retry --task T1 --phase execute --fresh"


def _fail_gate(workflow):
    workflow.config.tests.command = (
        f"{sys.executable} -c 'from feature import answer; assert answer() == 1'"
    )


def test_gate_failure_after_harness_names_the_fresh_retry(local):
    root, workflow, harness = local
    _fail_gate(workflow)
    task = workflow.start("Improve the answer with its regression test")
    with pytest.raises(Exception, match="verification gates blocked"):
        workflow.approve(task.id, expected_sha=task.spec_sha)

    assert workflow.status(task.id)["next_action"] == FRESH
    with pytest.raises(LifecycleError) as refused:
        workflow.continue_task(task.id)
    assert str(refused.value) == f"Task T1 execute previously failed; run '{FRESH}'"


def test_harness_interruption_keeps_the_plain_resume_retry(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    harness.fail = True
    with pytest.raises(RuntimeError, match="interrupted"):
        workflow.approve(task.id, expected_sha=task.spec_sha)

    assert (
        workflow.status(task.id)["next_action"]
        == "machinist retry --task T1 --phase execute"
    )


def test_resume_refusals_end_with_the_fresh_command(local):
    root, workflow, harness = local
    _fail_gate(workflow)
    task = workflow.start("Improve the answer with its regression test")
    with pytest.raises(Exception, match="verification gates blocked"):
        workflow.approve(task.id, expected_sha=task.spec_sha)
    record = workflow.lifecycle.record(task.number, Phase.EXECUTE)
    workshop = Path(record.evidence["workspace_path"])

    (workshop / "feature.py").write_text("def answer():\n    return 1\n# edited\n")
    with pytest.raises(Exception, match=f"bytes changed.*; run '{FRESH}'"):
        workflow.retry(task.id, phase=Phase.EXECUTE, resume=True)
