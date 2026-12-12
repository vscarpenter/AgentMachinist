"""Serialized local integration lock, ephemeral rebase-and-reverify, and FIFO queue.

Only one ``machinist integrate`` operation may verify and advance a repository's
local base branch at a time. Rebase-and-reverify replays candidate commits inside
a disposable clone Workshop, never invokes an LLM on merge conflicts, leaves the
user's checkout untouched on any conflict or post-rebase gate failure, and only
fast-forwards the base branch after full Verification gates pass on the combined tree.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import tempfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Any

from machinist.config import MachinistConfig, WorkspaceStrategy
from machinist.local_workspace import LocalWorkspace
from machinist.managed_paths import read_managed_text
from machinist.process import run_supervised
from machinist.runtime_paths import (
    RuntimeDirectory,
    RuntimePathError,
    open_regular_file,
)
from machinist.verification import (
    VerificationError,
    VerificationFailed,
    run_verification_gates,
)
from machinist.workspace import _BOT_EMAIL, _BOT_NAME, WorkspaceError

_LOCK_FILENAME = "integration.lock"
_THREAD_LOCKS_GUARD = Lock()
_THREAD_LOCKS: dict[Path, Lock] = {}
_UNMERGED_CODES = frozenset({"DD", "AU", "UD", "UA", "DU", "AA", "UU"})


class IntegrationLockError(Exception):
    """Another local integration currently owns ``integration.lock``."""


class IntegrationConflictError(Exception):
    """Git rebase hit merge conflicts; base checkout was left untouched."""

    def __init__(self, conflicting_paths: tuple[str, ...], message: str | None = None):
        self.conflicting_paths = conflicting_paths
        listed = (
            ", ".join(conflicting_paths) if conflicting_paths else "(unknown paths)"
        )
        super().__init__(
            message
            or f"rebase conflicted on: {listed}; rebase aborted and base left untouched"
        )


class IntegrationGateFailedError(Exception):
    """Rebase succeeded cleanly, but Verification gates failed on the combined tree."""

    def __init__(
        self,
        *,
        verification_report: dict[str, Any],
        rebased_sha: str,
        log_dir: str,
        detail: str,
    ):
        self.verification_report = verification_report
        self.rebased_sha = rebased_sha
        self.log_dir = log_dir
        super().__init__(detail)


@dataclass(frozen=True)
class RebaseReverifyResult:
    """Verified commit produced by ephemeral rebase-and-reverify."""

    rebased_sha: str
    reverified_base_sha: str
    verification_report: dict[str, Any]
    log_dir: str


@dataclass(frozen=True)
class QueueDrainResult:
    """Summary of one serialized ``machinist integrate --queue`` run."""

    integrated: tuple[str, ...]
    skipped_elevated: tuple[tuple[str, str], ...]
    failed: tuple[tuple[str, str], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "integrated": list(self.integrated),
            "skipped_elevated": [
                {"task_id": task_id, "reason": reason}
                for task_id, reason in self.skipped_elevated
            ],
            "failed": [
                {"task_id": task_id, "error": error} for task_id, error in self.failed
            ],
        }


class IntegrationLock:
    """OS-level non-blocking ``fcntl.flock`` serializing local integrations."""

    def __init__(self, repo_root: str | Path) -> None:
        raw_root = Path(repo_root).expanduser().absolute()
        try:
            self._runtime = RuntimeDirectory.bind(
                raw_root / ".machinist/runs/local", repo_root=raw_root
            )
        except (RuntimePathError, OSError, ValueError) as exc:
            raise IntegrationLockError(
                f"unsafe integration lock directory: {exc}"
            ) from exc
        self.lock_path = self._runtime.path / _LOCK_FILENAME

    @contextmanager
    def acquire(self, *, task_id: str) -> Iterator[None]:
        """Acquire ``.machinist/runs/local/integration.lock`` without blocking."""
        try:
            self._runtime.ensure(create=True)
        except RuntimePathError as exc:
            raise IntegrationLockError(
                f"cannot prepare integration lock directory: {exc}"
            ) from exc

        with _THREAD_LOCKS_GUARD:
            thread_lock = _THREAD_LOCKS.setdefault(self.lock_path, Lock())
        if not thread_lock.acquire(blocking=False):
            raise IntegrationLockError(_format_holder_error(self.lock_path))

        descriptor = -1
        acquired_flock = False
        try:
            try:
                descriptor = open_regular_file(
                    self.lock_path, truncate=False, mode=0o600
                )
            except RuntimePathError as exc:
                raise IntegrationLockError(
                    f"unsafe integration lock file: {exc}"
                ) from exc
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired_flock = True
            except BlockingIOError as exc:
                raise IntegrationLockError(
                    _format_holder_error(self.lock_path)
                ) from exc

            metadata = json.dumps(
                {
                    "pid": os.getpid(),
                    "task_id": task_id,
                    "acquired_at": datetime.now(UTC).isoformat(),
                },
                sort_keys=True,
            )
            os.ftruncate(descriptor, 0)
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.write(descriptor, (metadata + "\n").encode("utf-8"))
            os.fsync(descriptor)
            yield
        finally:
            if acquired_flock and descriptor >= 0:
                try:
                    os.ftruncate(descriptor, 0)
                    os.fsync(descriptor)
                except OSError:
                    pass
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_UN)
                except OSError:
                    pass
            if descriptor >= 0:
                try:
                    os.close(descriptor)
                except OSError:
                    pass
            thread_lock.release()


def rebase_and_reverify(
    *,
    repo_root: Path,
    workspace: LocalWorkspace,
    config: MachinistConfig,
    task_id: str,
    task_number: int,
    old_base_sha: str,
    new_base_sha: str,
    candidate_sha: str,
    expected_spec: str,
    test_runner: Callable[..., Any] = run_supervised,
    cancel_check: Callable[[], bool] | None = None,
) -> RebaseReverifyResult:
    """Replay ``old_base_sha..candidate_sha`` onto ``new_base_sha`` and re-run gates.

    Runs inside a disposable clone Workshop. On merge conflict, aborts the
    rebase cleanly and raises ``IntegrationConflictError`` without touching the
    user's checkout. On post-rebase gate failure, persists gate logs and raises
    ``IntegrationGateFailedError`` without touching the user's checkout.
    """
    try:
        log_runtime = RuntimeDirectory.bind(
            repo_root / ".machinist/runs/local" / task_id / "integration-rebase-logs",
            repo_root=repo_root,
        )
        log_runtime.ensure(create=True)
    except (RuntimePathError, OSError, ValueError) as exc:
        raise WorkspaceError(
            f"cannot prepare post-rebase gate log directory: {exc}"
        ) from exc
    log_dir = log_runtime.path

    with tempfile.TemporaryDirectory(prefix="machinist-integrate-rebase-") as folder:
        temporary = Path(folder).resolve()
        ephemeral_cfg = config.workspace.model_copy(
            update={
                "root": temporary / "workshops",
                "strategy": WorkspaceStrategy.CLONE,
            }
        )
        ephemeral = LocalWorkspace(repo_root, ephemeral_cfg)
        ephemeral.cancel_check = cancel_check
        clone_path = ephemeral.provision(
            f"integrate-{task_id.lower()}",
            f"{ephemeral_cfg.branch_prefix}integrate-{task_id.lower()}",
            candidate_sha,
        )

        # Ensure new_base_sha is resolvable in the clone (always present via cloned refs,
        # but fetch explicitly if it sits on a detached or unusual ref).
        if (
            ephemeral._workspace._run(
                clone_path, "cat-file", "-e", f"{new_base_sha}^{{commit}}"
            ).returncode
            != 0
        ):
            ephemeral._workspace._git(
                clone_path,
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                str(repo_root),
                new_base_sha,
            )

        rebase_args = ["rebase", "--onto", new_base_sha, old_base_sha, "HEAD"]
        if not ephemeral._workspace._has_identity(clone_path):
            rebase_args = [
                "-c",
                f"user.name={_BOT_NAME}",
                "-c",
                f"user.email={_BOT_EMAIL}",
                *rebase_args,
            ]
        rebase_result = ephemeral._workspace._run(clone_path, *rebase_args)
        if rebase_result.returncode != 0:
            conflicting = _conflicting_paths(ephemeral, clone_path)
            ephemeral._workspace._run(clone_path, "rebase", "--abort")
            raise IntegrationConflictError(conflicting)

        # Re-capture custody after controller-executed rebase moved HEAD in clone.
        ephemeral._workspace.capture_git_custody(clone_path, local_repository=True)
        rebased_sha = ephemeral.head_sha(clone_path)

        spec_rel = f".machinist/specs/task-{task_number}-spec.md"
        rebased_spec = read_managed_text(
            clone_path, spec_rel, max_bytes=config.limits.max_spec_chars * 4
        )
        if rebased_spec != expected_spec:
            raise WorkspaceError(
                "rebased candidate no longer matches the exact approved Spec"
            )

        before_gates = ephemeral.capture_harness_state(clone_path)
        selected_runner = (
            run_supervised if test_runner is subprocess.run else test_runner
        )
        try:
            report = run_verification_gates(
                clone_path,
                config.resolved_verification_gates(),
                log_dir=log_dir,
                snapshotter=ephemeral.change_snapshot,
                runner=selected_runner,
                cancel_check=cancel_check,
            )
        except VerificationFailed as exc:
            raise IntegrationGateFailedError(
                verification_report=exc.report.as_dict(),
                rebased_sha=rebased_sha,
                log_dir=str(log_dir),
                detail=(
                    f"post-rebase verification failed (logical collision caught): "
                    f"{exc}; logs saved at {log_dir}"
                ),
            ) from exc
        except VerificationError as exc:
            raise WorkspaceError(
                f"post-rebase verification could not run safely: {exc}"
            ) from exc

        ephemeral.assert_harness_state(clone_path, before_gates)
        if ephemeral.change_snapshot(clone_path) != before_gates.get("changes"):
            changed = ephemeral.changed_files(clone_path)
            listed = ", ".join(changed[:5]) if changed else "(working tree changed)"
            more = f" and {len(changed) - 5} more" if len(changed) > 5 else ""
            raise IntegrationGateFailedError(
                verification_report={
                    **report.as_dict(),
                    "success": False,
                    "mutation_detected": True,
                    "mutated_files": list(changed),
                },
                rebased_sha=rebased_sha,
                log_dir=str(log_dir),
                detail=(
                    "post-rebase verification modified the working tree "
                    f"({listed}{more}); refusing to integrate unverified rebased commit"
                ),
            )
        # Fetch the verified rebased commit object into repo_root without moving any ref.
        workspace.fetch_commit_from_workshop(clone_path, rebased_sha)
        return RebaseReverifyResult(
            rebased_sha=rebased_sha,
            reverified_base_sha=new_base_sha,
            verification_report=report.as_dict(),
            log_dir=str(log_dir),
        )


def _conflicting_paths(ephemeral: LocalWorkspace, clone_path: Path) -> tuple[str, ...]:
    paths: set[str] = set()
    unmerged = ephemeral._workspace._run(
        clone_path, "diff", "--name-only", "--diff-filter=U"
    )
    if unmerged.returncode == 0 and unmerged.stdout.strip():
        for line in unmerged.stdout.splitlines():
            cleaned = line.strip()
            if cleaned:
                paths.add(cleaned)
    if not paths:
        porcelain = ephemeral._workspace._run(clone_path, "status", "--porcelain=v1")
        if porcelain.returncode == 0:
            for line in porcelain.stdout.splitlines():
                if len(line) >= 4 and line[:2] in _UNMERGED_CODES:
                    paths.add(line[3:].strip())
    return tuple(sorted(paths))


def _format_holder_error(lock_path: Path) -> str:
    try:
        raw = lock_path.read_text(encoding="utf-8").strip()
        if raw:
            info = json.loads(raw)
            if isinstance(info, dict):
                pid = info.get("pid")
                task_id = info.get("task_id")
                acquired = info.get("acquired_at")
                details = []
                if pid is not None:
                    details.append(f"PID {pid}")
                if isinstance(task_id, str) and task_id:
                    details.append(f"Task {task_id}")
                if isinstance(acquired, str) and acquired:
                    details.append(f"since {acquired}")
                if details:
                    return (
                        "local integration lock is already held by "
                        + " ".join(details)
                        + "; wait for it to finish and retry"
                    )
    except (OSError, ValueError, UnicodeError):
        pass
    return (
        f"local integration lock ({lock_path}) is already held by another process; "
        "wait for it to finish and retry"
    )
