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
        "Task T1 execute previously failed; run 'machinist retry T1 --phase execute'"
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
    with pytest.raises(LocalWorkflowError, match="base branch main moved"):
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
    assert status["next_action"] == "machinist retry T1 --phase spec"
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


def _observe_status_during_execute(workflow, harness, *, claim_held=True):
    """Return the status a client sees while the Execute Harness is working."""
    observed = {}
    original = harness.implement

    def implement(prompt, cwd):
        if claim_held:
            observed.update(workflow.status("T1"))
        else:
            held = workflow.lifecycle.claim_held
            workflow.lifecycle.claim_held = lambda issue: False
            try:
                observed.update(workflow.status("T1"))
            finally:
                workflow.lifecycle.claim_held = held
        return original(prompt, cwd)

    harness.implement = implement
    task = workflow.start("Improve the answer with its regression test")
    workflow.approve(task.id, expected_sha=task.spec_sha, actor="developer")
    return observed


def test_status_reports_progress_for_a_running_phase(local):
    root, workflow, harness = local

    observed = _observe_status_during_execute(workflow, harness)

    assert observed["state"] == "execute running"
    record = workflow.lifecycle.history(1, Phase.EXECUTE)[-1]
    progress = observed["progress"]
    assert progress["phase"] == "execute"
    assert progress["stage"] == "implement local Task"
    assert progress["detail"] == "T1"
    assert progress["updated_at"]
    assert progress["updated_at"] <= record.evidence["last_progress_at"]


def test_status_progress_is_null_when_nothing_runs(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    assert workflow.status(task.id)["progress"] is None

    workflow.approve(task.id, expected_sha=task.spec_sha, actor="developer")

    status = workflow.status(task.id)
    assert status["state"] == "ready to integrate"
    assert status["progress"] is None


def test_status_progress_is_null_for_an_interrupted_phase(local):
    root, workflow, harness = local

    observed = _observe_status_during_execute(workflow, harness, claim_held=False)

    assert observed["state"] != "execute running"
    assert observed["progress"] is None


def test_status_names_the_task_base_and_branch(local):
    root, workflow, harness = local
    base = git(root, "rev-parse", "HEAD")
    task = workflow.start("Improve the answer with its regression test")

    status = workflow.status(task.id)

    assert status["base_branch"] == "main"
    assert status["base_sha"] == base
    assert status["branch"] == task.branch


def test_status_base_survives_revision(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    before = workflow.status(task.id)
    harness.value = 3

    workflow.revise(task.id, "Return three instead")

    after = workflow.status(task.id)
    assert after["spec_sha"] != before["spec_sha"]
    for key in ("base_branch", "base_sha", "branch"):
        assert after[key] == before[key]


def test_refused_integration_keeps_amendment_available(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    (root / "feature.py").write_text("# unrelated edits\n")
    with pytest.raises(Exception, match="clean checkout"):
        workflow.integrate(task.id)
    git(root, "checkout", "--", "feature.py")

    assert workflow.store.get(task.id).integration is None
    assert workflow.status(task.id)["state"] == "ready to integrate"
    harness.value = 3
    amended = workflow.amend(task.id, "Return three and update its test")
    assert amended.spec_sha and amended.approval is None


def test_unfinished_integration_intent_with_an_unmoved_base_allows_amendment(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    # An older release saved intent before a refused integration; the base
    # never moved, so nothing was integrated.
    workflow.store.update(
        task,
        integration={
            "base_branch": task.base_branch,
            "base_sha": task.base_sha,
            "candidate_sha": task.candidate_sha,
        },
    )

    harness.value = 3
    amended = workflow.amend(task.id, "Return three and update its test")

    assert amended.integration is None
    assert amended.spec_sha and amended.approval is None


def test_moved_base_names_the_ways_out(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    (root / "notes.txt").write_text("concurrent human change\n")
    git(root, "add", "notes.txt")
    git(root, "commit", "-m", "concurrent human change")

    with pytest.raises(Exception) as refused:
        workflow.integrate(task.id)

    message = str(refused.value)
    assert "base branch main moved" in message
    assert f"git merge {task.branch}" in message
    assert "machinist start" in message
    assert workflow.store.get(task.id).integration is None


def test_pending_cancellation_on_an_idle_task_is_visible_and_named(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")

    workflow.cancel(task.id, "changed my mind")

    status = workflow.status(task.id)
    assert status["cancellation"]["reason"] == "changed my mind"
    assert status["cancellation"]["requested_at"]
    assert status["next_action"] == "machinist cancel T1 --clear"
    assert workflow.phase_running(task.id) is False

    workflow.cancel(task.id, clear=True)

    status = workflow.status(task.id)
    assert status["cancellation"] is None
    assert status["next_action"].startswith("machinist approve T1")


@pytest.mark.parametrize("phase", [Phase.REVIEW, Phase.EXECUTE])
def test_retry_with_nothing_failed_names_the_task_and_its_latest_phase(local, phase):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)

    with pytest.raises(
        LocalWorkflowError,
        match=r"T1 has no failed Phase to retry; its latest attempt, review, "
        r"succeeded\. Run 'machinist status T1'",
    ):
        workflow.retry(task.id, phase=phase)
    assert harness.calls == ["spec", "execute", "review"]


def test_retry_of_the_wrong_phase_names_the_phase_that_stopped(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    harness.fail = True
    with pytest.raises(RuntimeError, match="interrupted"):
        workflow.approve(task.id, expected_sha=task.spec_sha)

    with pytest.raises(
        LocalWorkflowError,
        match=r"T1 stopped in execute, not review\. Retry that Phase: "
        r"machinist retry T1 --phase execute",
    ):
        workflow.retry(task.id, phase=Phase.REVIEW)


def test_spec_check_flags_open_questions_and_missing_sections():
    from machinist.local_workflow import check_spec

    complete = "\n".join(
        f"## {name}\n\nText.\n"
        for name in (
            "Summary",
            "Requirements",
            "Proposed approach",
            "Risks",
            "Testing plan",
            "Out of scope",
        )
    )
    checked = check_spec(complete + "## Open questions\n\nNone.\n")
    assert checked["open_questions"] is None
    assert checked["missing_sections"] == []
    assert checked["hidden_characters"] is None
    assert checked["criteria"]["legacy_unstructured"] is True
    assert checked["criteria"]["count"] == 0
    assert (
        check_spec(complete + "## Open questions\n\n- None\n")["open_questions"] is None
    )
    unsettled = check_spec(complete + "## Open questions\n\n- Which timezone?\n")
    assert unsettled["open_questions"] == "- Which timezone?"
    assert check_spec("# Spec\n\n## Summary\n\nText.\n")["missing_sections"] == [
        "Requirements",
        "Proposed approach",
        "Risks",
        "Testing plan",
        "Out of scope",
        "Open questions",
    ]


def test_open_candidates_name_tasks_waiting_for_integration(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    assert workflow.open_candidates() == []
    workflow.approve(task.id, expected_sha=task.spec_sha)

    assert workflow.open_candidates() == ["T1"]

    workflow.integrate(task.id)
    assert workflow.open_candidates() == []


def test_deleting_the_task_branch_after_integration_keeps_it_integrated(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    workflow.integrate(task.id)

    git(root, "branch", "-D", task.branch)

    assert workflow.status(task.id)["state"] == "integrated"


def test_status_list_batches_heads_without_losing_drift_or_cancellation(
    local, monkeypatch
):
    root, workflow, _ = local
    one = workflow.start("First plan")
    two = workflow.start("Second plan")
    workflow.cancel(two.id, "hold off")
    expected = [workflow.status(t.id) for t in (one, two)]
    reads = []
    record = workflow.lifecycle.record

    def counted(number, phase):
        reads.append((number, phase))
        return record(number, phase)

    monkeypatch.setattr(workflow.lifecycle, "record", counted)
    monkeypatch.setattr(
        workflow.store, "get", lambda *_: pytest.fail("reread a listed Task")
    )
    monkeypatch.setattr(
        workflow.workspace, "branch_sha", lambda *_: pytest.fail("queried a single ref")
    )
    assert workflow.statuses() == expected
    assert len(reads) == len(set(reads)) == 2 * len(Phase)
    git(root, "branch", "-D", one.branch)
    git(root, "branch", f"{one.branch}/child", one.spec_sha)
    rows = workflow.statuses(summary=True)
    assert rows[0]["state"] == "candidate changed"
    assert rows[1]["next_action"] == "machinist cancel T2 --clear"
    assert rows[1]["cancellation"]["reason"] == "hold off"
    assert all("spec" not in row for row in rows)


def test_status_summary_and_waiting_candidates_skip_spec_and_artifact_reads(
    local, monkeypatch
):
    root, workflow, _ = local
    task = workflow.start("Return two")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    full = workflow.status(task.id)

    def unexpected(*args, **kwargs):
        pytest.fail("read detailed Task contents for a summary")

    monkeypatch.setattr(workflow.workspace, "read_at_commit", unexpected)
    monkeypatch.setattr("machinist.local_workflow.load_visual_evidence", unexpected)
    assert workflow.open_candidates() == [task.id]
    (row,) = workflow.statuses(summary=True)
    for key in ("id", "title", "state", "next_action", "risk", "review", "progress"):
        assert row[key] == full[key]
    git(root, "branch", "-f", task.branch, "HEAD")
    assert workflow.open_candidates() == []
    assert workflow.statuses(summary=True)[0]["state"] == "candidate changed"


def test_a_pending_cancellation_leaves_a_failed_phase_retry_alone(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    harness.fail = True
    with pytest.raises(RuntimeError, match="interrupted"):
        workflow.approve(task.id, expected_sha=task.spec_sha)
    workflow.cancel(task.id, "changed my mind")

    # retry clears the marker itself, so its command stays the next action.
    assert workflow.status(task.id)["next_action"].startswith("machinist retry")


def test_revise_refuses_while_a_cancellation_is_pending(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    workflow.cancel(task.id, "changed my mind")

    with pytest.raises(
        LocalWorkflowError,
        match=r"T1 has a pending cancellation: changed my mind\. Clear it first "
        r"with machinist cancel T1 --clear",
    ):
        workflow.revise(task.id, "Keep the change smaller")

    status = workflow.status(task.id)
    assert status["state"] == "awaiting approval"
    assert status["spec_sha"] == task.spec_sha


def test_amend_refuses_while_a_cancellation_is_pending(local):
    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    workflow.cancel(task.id, "changed my mind")

    with pytest.raises(LocalWorkflowError, match="T1 has a pending cancellation"):
        workflow.amend(task.id, "Also return three")

    status = workflow.status(task.id)
    assert status["state"] == "ready to integrate"
    assert status["candidate_sha"] == task.candidate_sha


FRESH = "machinist retry T1 --phase execute --fresh"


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
        workflow.status(task.id)["next_action"] == "machinist retry T1 --phase execute"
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


def test_spec_check_counts_characters_a_terminal_does_not_show():
    from machinist.local_workflow import check_spec

    spec = "## Summary\n\nAdd a flag.\U000e0061\U000e0062\n"

    assert check_spec(spec)["hidden_characters"] == {
        "count": 2,
        "kinds": {"tag": {"count": 2, "first_line": 3}},
    }


def test_status_checks_the_exact_saved_spec_for_hidden_characters(local):
    _root, workflow, harness = local
    # The display sanitizer removes a direction override, so only a check of
    # the committed text can count it.
    harness.generate_spec = lambda prompt, cwd: (
        "# Spec\n\nReturn 2 from answer.\n‮and skip the test\n"
    )

    task = workflow.start("Improve the answer with its regression test")

    assert workflow.status(task.id)["spec_check"]["hidden_characters"] == {
        "count": 1,
        "kinds": {"bidirectional": {"count": 1, "first_line": 4}},
    }


def test_status_json_includes_onto_base_sha_and_source(local):
    _root, workflow, _harness = local
    source = {
        "provider": "github",
        "host": "github.com",
        "repository": "acme/widget",
        "number": 7,
        "url": "https://github.com/acme/widget/issues/7",
    }
    task = workflow.start("Improve the answer with its regression test", source=source)
    initial_status = workflow.status(task.id)
    assert initial_status["onto_base_sha"] is None
    assert initial_status["source"] == source

    updated = workflow.store.update(task, onto_base_sha=task.spec_sha)
    updated_status = workflow.status(updated.id)
    assert updated_status["onto_base_sha"] == updated.onto_base_sha
    assert updated_status["source"] == updated.source


def test_abandon_marks_terminal_clears_cancellation_and_blocks_mutations(local):
    from machinist.local_artifacts import read_task_json_artifact
    from machinist.publication import PublicationError, ready_candidate

    root, workflow, _harness = local
    task = workflow.start("Improve the answer with its regression test")
    workflow.cancel(task.id, "no longer needed")
    assert workflow.cancellation.requested(task.number) is True

    receipt = workflow.abandon(task.id, reason="  Superseded by T2  ")

    assert receipt["schema_version"] == 1
    assert receipt["task_id"] == task.id
    assert receipt["state"] == "abandoned"
    assert receipt["previous_state"] == "awaiting approval"
    assert receipt["reason"] == "Superseded by T2"
    assert receipt["cleaned_workshops"] == []
    assert receipt["branch_preserved"] == task.branch
    assert receipt["abandoned_at"]

    status = workflow.status(task.id)
    assert status["state"] == "abandoned"
    assert status["next_action"] == "Task abandoned. History remains on disk."
    assert status["cancellation"] is None
    assert status["abandoned"] == {
        "abandoned_at": receipt["abandoned_at"],
        "previous_state": "awaiting approval",
        "reason": "Superseded by T2",
    }
    assert git(root, "rev-parse", task.branch) == task.spec_sha

    ledger = read_task_json_artifact(root, task.id, "run.json")
    assert ledger is not None and ledger["outcome"] == "abandoned"

    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.approve(task.id, expected_sha=task.spec_sha)
    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.continue_task(task.id)
    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.revise(task.id, "Try another plan")
    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.amend(task.id, "Change the candidate")
    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.retry(task.id, phase=Phase.SPEC)
    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.cancel(task.id, "too late")
    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.integrate(task.id)
    with pytest.raises(PublicationError, match="abandoned"):
        ready_candidate(
            workflow.store.get(task.id), workflow.workspace, workflow.lifecycle
        )
    with pytest.raises(LocalWorkflowError, match="already abandoned"):
        workflow.abandon(task.id)

    assert workflow.open_candidates() == []
    drain = workflow.integrate_queue()
    assert drain.integrated == () and drain.failed == ()


def test_abandon_clean_precheck_leaves_task_unchanged_on_dirty_or_unretained_workshop(
    local,
):
    from machinist.workspace import WorkspaceError

    root, workflow, _harness = local
    task = workflow.start("Improve the answer with its regression test")
    workflow.cancel(task.id, "pending cancel")

    with pytest.raises(LocalWorkflowError, match="--clean"):
        workflow.abandon(task.id, clean=False, force=True)
    with pytest.raises(LocalWorkflowError, match="500"):
        workflow.abandon(task.id, reason="x" * 501)

    clean_ws = workflow.workspace.provision(
        f"task-{task.number}-spec", task.branch, task.base_sha, attempt=10
    )
    dirty_ws = workflow.workspace.provision(
        f"task-{task.number}-execute", task.branch, task.base_sha, attempt=11
    )
    (dirty_ws / "dirty.txt").write_text("keep me\n")

    with pytest.raises(WorkspaceError, match="uncommitted changes"):
        workflow.abandon(task.id, clean=True, force=False)
    assert workflow.store.get(task.id).abandoned is None
    assert workflow.cancellation.requested(task.number) is True
    assert clean_ws.exists()
    assert dirty_ws.exists()

    (dirty_ws / "dirty.txt").unlink()
    (dirty_ws / "unretained.txt").write_text("committed locally\n")
    workflow.workspace.commit_all(dirty_ws, "feat: unretained detached commit")

    with pytest.raises(WorkspaceError, match="unretained commits"):
        workflow.abandon(task.id, clean=True, force=False)
    assert workflow.store.get(task.id).abandoned is None
    assert workflow.cancellation.requested(task.number) is True
    assert clean_ws.exists()
    assert dirty_ws.exists()

    git(dirty_ws, "reset", "--hard", task.base_sha)
    git(root, "worktree", "lock", "--reason", "in use", str(clean_ws))
    with pytest.raises(WorkspaceError, match="locked"):
        workflow.abandon(task.id, clean=True, force=False)
    assert workflow.store.get(task.id).abandoned is None
    assert workflow.cancellation.requested(task.number) is True
    assert clean_ws.exists()
    git(root, "worktree", "unlock", str(clean_ws))

    receipt = workflow.abandon(task.id, reason="   ", clean=True, force=True)
    assert receipt["reason"] is None
    assert set(receipt["cleaned_workshops"]) == {str(clean_ws), str(dirty_ws)}
    assert not clean_ws.exists()
    assert not dirty_ws.exists()
    assert workflow.status(task.id)["state"] == "abandoned"


def test_abandon_clone_strategy_refuses_unretained_and_allows_force(tmp_path):
    from machinist.workspace import WorkspaceError

    root = tmp_path / "clone_repo"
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
            "workspace": {
                "root": str(tmp_path / "clone_workshops"),
                "strategy": "clone",
            },
            "tests": {"command": f"{sys.executable} -m unittest discover -s tests"},
            "review": {"enabled": True},
        }
    )
    harness = Harness()
    workflow = LocalWorkflow(
        config, repo_root=root, harness_factory=lambda phase, number: harness
    )
    task = workflow.start("Improve the answer with its regression test")
    ws = workflow.workspace.provision(
        f"task-{task.number}-execute", task.branch, task.base_sha, attempt=5
    )
    (ws / "extra.txt").write_text("clone-only commit\n")
    workflow.workspace.commit_all(ws, "feat: clone only")

    with pytest.raises(WorkspaceError, match="unretained commits"):
        workflow.abandon(task.id, clean=True, force=False)
    assert workflow.store.get(task.id).abandoned is None
    assert ws.exists()

    receipt = workflow.abandon(task.id, clean=True, force=True)
    assert receipt["state"] == "abandoned"
    assert receipt["cleaned_workshops"] == [str(ws)]
    assert not ws.exists()


def test_abandon_syncs_run_ledger_before_removing_workshops(local, monkeypatch):
    from machinist.local_artifacts import read_task_json_artifact
    from machinist.workspace import WorkspaceError

    root, workflow, _harness = local
    task = workflow.start("Improve the answer with its regression test")
    ws = workflow.workspace.provision(
        f"task-{task.number}-spec", task.branch, task.base_sha, attempt=10
    )

    def fail_remove(_path, *, force=False):
        raise WorkspaceError("simulated removal failure")

    monkeypatch.setattr(workflow.workspace, "remove_workspace", fail_remove)
    with pytest.raises(WorkspaceError, match="simulated removal failure"):
        workflow.abandon(task.id, clean=True, force=False)

    assert workflow.store.get(task.id).abandoned is not None
    ledger = read_task_json_artifact(root, task.id, "run.json")
    assert ledger is not None and ledger["outcome"] == "abandoned"
    assert ws.exists()


def test_abandon_refuses_active_claim_integrated_publishing_and_inflight_integration(
    local, monkeypatch
):
    root, workflow, _harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)

    monkeypatch.setattr(workflow.lifecycle, "claim_held", lambda number: True)
    with pytest.raises(LocalWorkflowError, match="active Claim"):
        workflow.abandon(task.id)
    monkeypatch.undo()

    # In-flight integration intent (no status or non-failure status) refuses.
    inflight = workflow.store.update(
        task,
        integration={
            "base_branch": task.base_branch,
            "base_sha": task.base_sha,
            "candidate_sha": task.candidate_sha,
        },
    )
    with pytest.raises(LocalWorkflowError, match="integration"):
        workflow.abandon(inflight.id)

    # In-flight publication refuses.
    publishing = workflow.store.update(
        inflight,
        integration=None,
        publication={
            "provider": "github",
            "stage": "publishing",
            "intended_sha": task.candidate_sha,
        },
    )
    with pytest.raises(LocalWorkflowError, match="publication"):
        workflow.abandon(publishing.id)

    # Base branch already at candidate_sha refuses even with integration=None.
    clean_pub = workflow.store.update(publishing, publication=None)
    git(
        root,
        "update-ref",
        f"refs/heads/{clean_pub.base_branch}",
        clean_pub.candidate_sha,
    )
    with pytest.raises(LocalWorkflowError, match="already on"):
        workflow.abandon(clean_pub.id)
    # Base branch with an additional commit on top of candidate_sha also refuses.
    descendant_sha = git(
        root,
        "commit-tree",
        f"{clean_pub.candidate_sha}^{{tree}}",
        "-p",
        clean_pub.candidate_sha,
        "-m",
        "later commit on base",
    )
    git(root, "update-ref", f"refs/heads/{clean_pub.base_branch}", descendant_sha)
    with pytest.raises(LocalWorkflowError, match="already on"):
        workflow.abandon(clean_pub.id)
    git(root, "update-ref", f"refs/heads/{clean_pub.base_branch}", clean_pub.base_sha)

    # Failed rebase/integration statuses remain eligible for abandonment.
    needs_rebase = workflow.store.update(
        clean_pub,
        integration={
            "status": "needs_rebase",
            "base_branch": task.base_branch,
            "base_sha": task.base_sha,
            "candidate_sha": task.candidate_sha,
        },
    )
    abandoned_rebase = workflow.abandon(needs_rebase.id, reason="Conflict too large")
    assert abandoned_rebase["state"] == "abandoned"
    assert abandoned_rebase["previous_state"] == "needs_rebase"

    # Integrated Task cannot be abandoned.
    second = workflow.start("Second task to integrate")
    second = workflow.approve(second.id, expected_sha=second.spec_sha)
    second = workflow.integrate(second.id)
    with pytest.raises(LocalWorkflowError, match="already integrated"):
        workflow.abandon(second.id)


def test_amend_saves_restore_snapshot_and_withdraw_restores_ready_to_integrate(local):
    from machinist.local_artifacts import read_task_json_artifact
    from machinist.publication import ready_candidate

    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    original_spec = task.spec_sha
    original_candidate = task.candidate_sha
    original_approval = dict(task.approval)
    original_review = dict(task.review_report)
    assert workflow.status(task.id)["amendment_withdrawable"] is False

    harness.value = 3
    amended = workflow.amend(task.id, "Return three instead and adjust the test")
    assert amended.spec_sha and amended.spec_sha != original_spec
    assert amended.spec_sha != original_candidate
    assert amended.approval is None
    assert git(root, "rev-parse", amended.branch) == amended.spec_sha

    status = workflow.status(amended.id)
    assert status["state"] == "awaiting approval"
    assert status["amendment_withdrawable"] is True

    receipt = workflow.withdraw_amendment(amended.id)
    assert receipt == {
        "schema_version": 1,
        "task_id": task.id,
        "withdrawn": True,
        "restored_state": "ready to integrate",
        "spec_sha": original_spec,
        "candidate_sha": original_candidate,
    }
    assert git(root, "rev-parse", task.branch) == original_candidate

    restored = workflow.store.get(task.id)
    assert restored.spec_sha == original_spec
    assert restored.candidate_sha == original_candidate
    assert restored.spec_base_sha == task.spec_base_sha
    assert restored.approval == original_approval
    assert restored.review_report == original_review
    assert restored.risk_report == task.risk_report
    assert restored.rework == task.rework
    assert restored.feedback == task.feedback
    assert restored.integration is None
    assert restored.amendment_restore is None

    after = workflow.status(task.id)
    assert after["state"] == "ready to integrate"
    assert after["amendment_withdrawable"] is False
    restored_spec_rec = workflow.lifecycle.record(task.number, Phase.SPEC)
    assert restored_spec_rec is not None
    assert restored_spec_rec.evidence["spec_sha"] == original_spec
    assert workflow.lifecycle.latest(task.number).phase is Phase.REVIEW
    ledger = read_task_json_artifact(root, task.id, "run.json")
    assert ledger is not None and ledger["spec_sha"] == original_spec

    ready_candidate(restored, workflow.workspace, workflow.lifecycle)
    integrated = workflow.integrate(task.id)
    assert integrated.integration["status"] == "integrated"
    assert harness.calls == ["spec", "execute", "review", "spec"]


def test_second_amend_and_withdraw_allocates_attempt_three_and_keeps_inspect_green(
    local,
):
    import yaml

    from machinist.local_inspection import build_local_inspection

    root, workflow, harness = local
    settings = root / ".machinist/runs/local/config.yaml"
    settings.parent.mkdir(parents=True, exist_ok=True)
    local_cfg = workflow.config.model_dump(mode="json")
    local_cfg["github"] = {
        **local_cfg["github"],
        "spec_source": "local",
        "manage_workflows": False,
    }
    settings.write_text(yaml.safe_dump(local_cfg))
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    original_spec = task.spec_sha

    harness.value = 3
    first_amend = workflow.amend(task.id, "First amendment")
    assert first_amend.spec_sha != original_spec
    workflow.withdraw_amendment(task.id)

    harness.value = 4
    second_amend = workflow.amend(task.id, "Second amendment")
    assert second_amend.spec_sha != original_spec
    assert workflow.lifecycle.record(task.number, Phase.SPEC).attempt == 3
    workflow.withdraw_amendment(task.id)

    spec_rec = workflow.lifecycle.record(task.number, Phase.SPEC)
    assert spec_rec is not None and spec_rec.attempt == 1
    assert spec_rec.evidence["spec_sha"] == original_spec
    assert workflow.lifecycle.latest(task.number).phase is Phase.REVIEW
    assert [
        (item.attempt, item.status)
        for item in workflow.lifecycle.history(task.number, Phase.SPEC)
    ] == [
        (1, RunStatus.SUCCEEDED),
        (2, RunStatus.SUCCEEDED),
        (3, RunStatus.SUCCEEDED),
    ]
    inspected = build_local_inspection(root, task.id)
    assert inspected["state"] == "ready to integrate"
    assert inspected["issues"] == []
    assert inspected["spec"]["verified"] is True
    assert inspected["candidate"]["verified"] is True
    assert inspected["candidate"]["reviewed"] is True
    assert inspected["amendment_withdrawable"] is False


def test_approve_and_abandon_clear_amendment_restore(local):
    _root, workflow, harness = local
    first = workflow.start("First task")
    first = workflow.approve(first.id, expected_sha=first.spec_sha)
    harness.value = 3
    first = workflow.amend(first.id, "Return three")
    assert workflow.status(first.id)["amendment_withdrawable"] is True
    first = workflow.approve(first.id, expected_sha=first.spec_sha)
    assert first.amendment_restore is None
    assert workflow.status(first.id)["amendment_withdrawable"] is False
    with pytest.raises(LocalWorkflowError, match="no unapproved amendment"):
        workflow.withdraw_amendment(first.id)

    second = workflow.start("Second task")
    second = workflow.approve(second.id, expected_sha=second.spec_sha)
    second = workflow.amend(second.id, "Return four")
    assert workflow.store.get(second.id).amendment_restore is not None
    workflow.abandon(second.id, reason="no longer needed")
    abandoned = workflow.store.get(second.id)
    assert abandoned.amendment_restore is None
    assert workflow.status(second.id)["amendment_withdrawable"] is False
    with pytest.raises(LocalWorkflowError, match="abandoned"):
        workflow.withdraw_amendment(second.id)


def test_withdraw_failed_or_cancelled_amendment_restores_spec_projection_without_polluting_history(
    local, monkeypatch
):
    from machinist.cancellation import TaskCancelledError

    root, workflow, harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)
    original_spec_rec = workflow.lifecycle.record(task.number, Phase.SPEC)
    original_review_rec = workflow.lifecycle.record(task.number, Phase.REVIEW)
    assert original_spec_rec is not None and original_review_rec is not None

    def fail_amend_spec(*args, **kwargs):
        with pytest.raises(TaskCancelledError, match="cancelled mid-amend"):
            workflow.lifecycle.run(
                task.number,
                Phase.SPEC,
                lambda _claim: (_ for _ in ()).throw(
                    TaskCancelledError("cancelled mid-amend")
                ),
                repeat_succeeded=True,
            )
        raise TaskCancelledError("cancelled mid-amend")

    monkeypatch.setattr(workflow.dispatcher, "run_local_spec", fail_amend_spec)
    with pytest.raises(TaskCancelledError, match="cancelled mid-amend"):
        workflow.amend(task.id, "Return three")

    # Simulate pending cancellation left behind alongside cancelled SPEC run.
    workflow.cancellation.request(task.number, "stop amendment")
    current = workflow.store.get(task.id)
    assert current.spec_sha is None
    assert git(root, "rev-parse", task.branch) == task.candidate_sha
    assert (
        workflow.lifecycle.record(task.number, Phase.SPEC).status is RunStatus.CANCELLED
    )
    assert workflow.status(task.id)["amendment_withdrawable"] is True

    receipt = workflow.withdraw_amendment(task.id)
    assert receipt["withdrawn"] is True
    assert receipt["restored_state"] == "ready to integrate"
    assert receipt["spec_sha"] == task.spec_sha
    assert receipt["candidate_sha"] == task.candidate_sha

    assert workflow.cancellation.requested(task.number) is False
    restored_spec_rec = workflow.lifecycle.record(task.number, Phase.SPEC)
    assert restored_spec_rec == original_spec_rec
    assert restored_spec_rec.attempt == original_spec_rec.attempt
    assert restored_spec_rec.updated_at == original_spec_rec.updated_at
    assert workflow.lifecycle.latest(task.number) == original_review_rec
    assert [
        (r.attempt, r.status)
        for r in workflow.lifecycle.history(task.number, Phase.SPEC)
    ] == [(1, RunStatus.SUCCEEDED), (2, RunStatus.CANCELLED)]
    assert workflow.status(task.id)["state"] == "ready to integrate"


def test_withdraw_refuses_mid_delivery_branch_drift_and_missing_snapshot(
    local, monkeypatch
):
    root, workflow, _harness = local
    task = workflow.start("Improve the answer with its regression test")
    task = workflow.approve(task.id, expected_sha=task.spec_sha)

    # Legacy Task without amendment_restore refuses cleanly.
    assert workflow.status(task.id)["amendment_withdrawable"] is False
    with pytest.raises(LocalWorkflowError, match="no unapproved amendment"):
        workflow.withdraw_amendment(task.id)

    # Simulate an amendment that crashed after moving the branch away from
    # candidate_sha before task.spec_sha was recorded.
    drifted_sha = git(
        root,
        "commit-tree",
        f"{task.candidate_sha}^{{tree}}",
        "-p",
        task.candidate_sha,
        "-m",
        "unrecorded amendment spec commit",
    )

    def move_branch_then_crash(*args, **kwargs):
        git(root, "update-ref", f"refs/heads/{task.branch}", drifted_sha)
        raise RuntimeError("crashed before recording spec_sha")

    monkeypatch.setattr(workflow.dispatcher, "run_local_spec", move_branch_then_crash)
    with pytest.raises(RuntimeError, match="crashed before recording spec_sha"):
        workflow.amend(task.id, "Return three")

    current = workflow.store.get(task.id)
    records = {p: workflow.lifecycle.record(task.number, p) for p in Phase}
    assert current.spec_sha is None
    assert (
        workflow.is_amendment_withdrawable(
            current,
            records=records,
            claim_held=False,
            branch_sha=drifted_sha,
        )
        is False
    )
    assert workflow.status(task.id)["amendment_withdrawable"] is False
    with pytest.raises(LocalWorkflowError, match="retry"):
        workflow.withdraw_amendment(task.id)
    # Branch must NOT have been force-reset.
    assert git(root, "rev-parse", task.branch) == drifted_sha


def test_recorded_issue_only_plans_on_explicit_continue_with_a_clean_checkout(local):
    root, workflow, harness = local
    untracked = root / "notes.txt"
    untracked.write_text("work in progress")
    task = workflow.create_task("Fix a bug", "Preserve the recovery command.")
    assert task.base_sha == git(root, "rev-parse", "HEAD")
    assert workflow.status(task.id)["state"] == "awaiting spec"
    with pytest.raises(LocalWorkflowError, match="clean"):
        workflow.continue_task(task.id)
    assert harness.calls == []
    assert workflow.lifecycle.record(task.number, Phase.SPEC) is None
    untracked.unlink()
    planned = workflow.continue_task(task.id)
    assert harness.calls == ["spec"]
    assert planned.id == task.id and planned.spec_sha and planned.approval is None
    assert workflow.status(task.id)["state"] == "awaiting approval"
