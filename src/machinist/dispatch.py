"""Construction and dispatch of claimed Phase Task Runs."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Protocol, TypeVar

from machinist.cancellation import CancellationStore
from machinist.config import MachinistConfig
from machinist.evidence import TaskEvidence
from machinist.github import GitHubClient, PullRequest
from machinist.harness import get_harness
from machinist.lifecycle import (
    LifecycleError,
    Phase,
    RetryRequiredError,
    RunRecord,
    RunStatus,
    TaskClaim,
    TaskLifecycle,
)
from machinist.local_workspace import LocalWorkspace
from machinist.phases.execute import run_execute_phase
from machinist.phases.review import run_review_phase
from machinist.phases.spec import preview_spec_phase, run_spec_phase
from machinist.process import run_supervised
from machinist.repository_custody import bind_repository
from machinist.transitions import local_retry_command
from machinist.workspace import Workspace

_Result = TypeVar("_Result")
SpecRunner = Callable[..., PullRequest]
PreviewRunner = Callable[..., str]
ExecuteRunner = Callable[..., PullRequest]
ReviewRunner = Callable[..., PullRequest]

# Collaborators are opaque here because each Phase module owns its concrete
# interface; dispatch only constructs and passes the selected adapters.


@contextmanager
def _local_retry_wording(task_id: str) -> Iterator[None]:
    """The shared lifecycle knows Task numbers; local Tasks retry by identifier."""
    try:
        yield
    except RetryRequiredError as exc:
        raise LifecycleError(
            f"Task {task_id} {exc.phase.value} previously {exc.status.value}; "
            f"run '{local_retry_command(task_id, exc.phase, exc.evidence)}'"
        ) from exc


class Lifecycle(Protocol):
    """Task Run persistence capability required by dispatch."""

    def run(
        self,
        issue: int,
        phase: Phase,
        action: Callable[[TaskClaim], _Result],
        *,
        repeat_succeeded: bool = False,
        repeat_succeeded_if: Callable[[RunRecord], bool] | None = None,
    ) -> _Result: ...

    def record(self, issue: int, phase: Phase) -> RunRecord | None: ...


class Cancellation(Protocol):
    """Durable cancellation capability required by dispatch."""

    def check(self, issue: int) -> Callable[[], bool]: ...


class TaskDispatcher:
    """Own dependency construction and lifecycle entry for every Phase run."""

    def __init__(
        self,
        config: MachinistConfig,
        *,
        repo_root: Path,
        lifecycle: Lifecycle | None = None,
        cancellation: Cancellation | None = None,
        github: object | None = None,
        github_factory: Callable[[], object] | None = None,
        harness_factory: Callable[[Phase, int], object] | None = None,
        workspace_factory: Callable[[], object] | None = None,
        progress: Callable[[str], None] | None = None,
        spec_runner: SpecRunner = run_spec_phase,
        preview_runner: PreviewRunner = preview_spec_phase,
        execute_runner: ExecuteRunner = run_execute_phase,
        review_runner: ReviewRunner = run_review_phase,
        test_runner: Callable[..., object] = run_supervised,
    ) -> None:
        self.config = config
        self.repo_root = repo_root.resolve()
        self.runs_dir = self.repo_root / ".machinist/runs"
        self.lifecycle = (
            lifecycle
            if lifecycle is not None
            else TaskLifecycle(self.runs_dir, repo_root=self.repo_root)
        )
        self.cancellation = (
            cancellation
            if cancellation is not None
            else CancellationStore(self.runs_dir, repo_root=self.repo_root)
        )
        self._github = github
        self._github_factory = github_factory
        self._harness_factory = harness_factory
        self._workspace_factory = workspace_factory
        self._progress = progress
        self._spec_runner = spec_runner
        self._preview_runner = preview_runner
        self._execute_runner = execute_runner
        self._review_runner = review_runner
        self._test_runner = test_runner

    def preview_spec(self, issue: int) -> str:
        """Generate a read-only Spec preview with the same wiring, outside any Task Run."""
        return self._preview_runner(
            issue,
            self.config,
            github=self._github_client(),
            harness=self._harness(Phase.SPEC, issue),
            workspace=self._workspace(issue),
            cancel_check=self.cancellation.check(issue),
        )

    def run_spec(self, issue: int, *, revise: bool = False) -> PullRequest:
        """Enter one claimed Spec Task Run."""

        def invoke(claim: TaskClaim) -> PullRequest:
            return self._spec_runner(
                issue,
                self.config,
                github=self._github_client(),
                harness=self._harness(Phase.SPEC, issue),
                workspace=self._workspace(issue),
                claim=claim,
                attempt=self._fresh_attempt(claim),
                cancel_check=self.cancellation.check(issue),
                revise=revise,
            )

        return self.lifecycle.run(
            issue,
            Phase.SPEC,
            invoke,
            repeat_succeeded=revise,
        )

    def run_execute(
        self,
        issue: int,
        *,
        force: bool = False,
        resume: bool = False,
        feedback: str | None = None,
    ) -> PullRequest:
        """Enter one claimed Execute Task Run, including amendment runs."""

        def invoke(claim: TaskClaim) -> PullRequest:
            return self._execute_runner(
                issue,
                self.config,
                github=self._github_client(),
                harness=self._harness(Phase.EXECUTE, issue),
                workspace=self._workspace(issue),
                test_runner=self._test_runner,
                claim=claim,
                force=force,
                resume=resume,
                feedback=feedback,
                cancel_check=self.cancellation.check(issue),
            )

        return self.lifecycle.run(
            issue,
            Phase.EXECUTE,
            invoke,
            repeat_succeeded=force,
        )

    def run_review(self, issue: int) -> PullRequest:
        """Enter Review only for the exact successful Execute Evidence."""

        def current_execute() -> RunRecord:
            execute = self.lifecycle.record(issue, Phase.EXECUTE)
            if execute is None or execute.status is not RunStatus.SUCCEEDED:
                raise LifecycleError(
                    f"issue #{issue} has no successful Execute Task Run to review"
                )
            return execute

        def new_delivery(prior: RunRecord) -> bool:
            delivered_sha = TaskEvidence.load(current_execute().evidence).pushed_sha
            reviewed_sha = TaskEvidence.load(prior.evidence).reviewed_sha
            return (
                delivered_sha is not None
                and reviewed_sha is not None
                and delivered_sha != reviewed_sha
            )

        # Preserve the preflight error without starting a failed Review record.
        # Both reads used for repeat admission and execution are refreshed while
        # holding the issue Claim, so a concurrent completion cannot admit a
        # second Review for the same delivered head.
        current_execute()
        return self.lifecycle.run(
            issue,
            Phase.REVIEW,
            lambda claim: self._review_runner(
                issue,
                self.config,
                github=self._github_client(),
                harness=self._harness(Phase.REVIEW, issue),
                workspace=self._workspace(issue),
                execute_evidence=dict(current_execute().evidence),
                claim=claim,
                cancel_check=self.cancellation.check(issue),
            ),
            repeat_succeeded_if=new_delivery,
        )

    def run_phase(
        self,
        issue: int,
        phase: Phase,
        *,
        resume: bool = False,
    ) -> PullRequest:
        """Dispatch the Phase selected by an explicit retry-now transition."""
        if phase is Phase.SPEC:
            return self.run_spec(issue)
        if phase is Phase.EXECUTE:
            return self.run_execute(issue, resume=resume)
        return self.run_review(issue)

    def run_local_spec(self, task, *, store, revise: bool = False):
        """Enter a claimed local Spec using the same durable lifecycle."""
        from machinist.phases.local import run_local_spec

        with (
            _local_retry_wording(task.id),
            self._local_workspace(task.number) as workspace,
        ):
            return self.lifecycle.run(
                task.number,
                Phase.SPEC,
                lambda claim: run_local_spec(
                    task,
                    self.config,
                    store=store,
                    workspace=workspace,
                    harness=self._harness(Phase.SPEC, task.number),
                    claim=claim,
                    cancel_check=self.cancellation.check(task.number),
                    test_runner=self._test_runner,
                ),
                repeat_succeeded=revise,
                repeat_succeeded_if=lambda prior: bool(
                    task.spec_sha is None and task.spec_base_sha and task.feedback
                ),
            )

    def run_local_execute(
        self,
        task,
        *,
        store,
        resume: bool = False,
        rework_context=None,
        rework_round: int = 1,
        preserve_failed_round: bool = False,
        repeat_succeeded: bool = False,
        expected_branch_override: str | None = None,
    ):
        """Execute the exact local Approval, allowing a newly approved amendment."""
        from machinist.phases.local import run_local_execute

        with (
            _local_retry_wording(task.id),
            self._local_workspace(task.number) as workspace,
        ):
            return self.lifecycle.run(
                task.number,
                Phase.EXECUTE,
                lambda claim: run_local_execute(
                    task,
                    self.config,
                    store=store,
                    workspace=workspace,
                    harness=self._harness(Phase.EXECUTE, task.number),
                    claim=claim,
                    cancel_check=self.cancellation.check(task.number),
                    test_runner=self._test_runner,
                    resume=resume,
                    rework_context=rework_context,
                    rework_round=rework_round,
                    preserve_failed_round=preserve_failed_round,
                    expected_branch_override=expected_branch_override,
                ),
                repeat_succeeded=repeat_succeeded,
                repeat_succeeded_if=lambda prior: (
                    prior.evidence.get("approved_sha") != task.spec_sha
                ),
            )

    def run_local_review(
        self,
        task,
        *,
        store,
        capture_evidence: bool = False,
        rework_round: int | None = None,
    ):
        """Review one immutable local candidate, repeating only for a new head."""
        from machinist.phases.local import run_local_review

        with (
            _local_retry_wording(task.id),
            self._local_workspace(task.number) as workspace,
        ):
            return self.lifecycle.run(
                task.number,
                Phase.REVIEW,
                lambda claim: run_local_review(
                    task,
                    self.config,
                    store=store,
                    workspace=workspace,
                    harness=self._harness(Phase.REVIEW, task.number),
                    claim=claim,
                    cancel_check=self.cancellation.check(task.number),
                    test_runner=self._test_runner,
                    capture_evidence=capture_evidence,
                    rework_round=rework_round,
                ),
                repeat_succeeded_if=lambda prior: (
                    prior.evidence.get("reviewed_sha") != task.candidate_sha
                ),
            )

    def _github_client(self) -> object:
        if self._github is not None:
            return self._github
        if self._github_factory is not None:
            return self._github_factory()
        workspace = Workspace(repo_root=self.repo_root, config=self.config.workspace)
        github = GitHubClient()
        bind_repository(self.config, github, workspace)
        return github

    @contextmanager
    def _local_workspace(self, number: int) -> Iterator[LocalWorkspace]:
        """Bind this Task's cancellation to the Workshop for one Phase only.

        A LocalWorkflow shares its Workshop with the Phases it runs, so a bound
        check left behind would make later status or integration reads in the
        same process fail once a cancellation is pending.
        """
        workspace = (
            self._workspace_factory()
            if self._workspace_factory is not None
            else LocalWorkspace(self.repo_root, self.config.workspace)
        )
        if not isinstance(workspace, LocalWorkspace):
            raise LifecycleError("local Phase requires a LocalWorkspace")
        previous = workspace.cancel_check
        workspace.cancel_check = self.cancellation.check(number)
        try:
            yield workspace
        finally:
            workspace.cancel_check = previous

    def _harness(self, phase: Phase, issue: int) -> object:
        if self._harness_factory is not None:
            return self._harness_factory(phase, issue)
        harness = get_harness(self.config.harness_for(phase.value))
        if self._progress is not None:
            harness.on_progress = self._progress
        harness.cancel_check = self.cancellation.check(issue)
        return harness

    def _workspace(self, issue: int) -> object:
        if self._workspace_factory is not None:
            return self._workspace_factory()
        workspace = Workspace(repo_root=self.repo_root, config=self.config.workspace)
        # Git subprocesses honour the same cancellation as the Harness.
        workspace.cancel_check = self.cancellation.check(issue)
        return workspace

    @staticmethod
    def _fresh_attempt(claim: TaskClaim) -> int | None:
        """Keep the first-run path stable and isolate every later attempt."""
        return claim.attempt if claim.attempt > 1 else None
