"""Exact local Git candidates, isolated Workshops, and human integration.

The Git mechanics and metadata guard remain owned by Workspace. This adapter
supplies local repository identity and durable refs without inventing an origin.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
from bisect import bisect_left
from collections.abc import Callable, Iterable, Mapping
from functools import partial
from itertools import batched
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

from machinist.config import CleanupPolicy, WorkspaceConfig, WorkspaceStrategy
from machinist.diagnostics import sanitize_diagnostic
from machinist.gitlab import gitlab_command_environment
from machinist.managed_paths import (
    ManagedPathError,
    read_managed_text,
    write_managed_text,
)
from machinist.process import (
    DEFAULT_MAX_OUTPUT_BYTES,
    credential_reduced_environment,
    run_supervised,
)
from machinist.rework import rework_branch_pattern
from machinist.workspace import (
    Workspace,
    WorkspaceError,
    _MetadataFingerprintBudget,
)


def _checked_blob(header: str, max_bytes: int) -> tuple[str, int]:
    """Check the regular-file mode and size before reading any contents."""
    match = re.fullmatch(
        r"(?:100644|100755) blob ([0-9a-f]{40}|[0-9a-f]{64}) +([0-9]+)", header
    )
    if match is None:
        raise WorkspaceError("Spec must name a regular file at the approved commit")
    size = int(match[2])
    if size > max_bytes:
        raise WorkspaceError(f"Spec exceeds its {max_bytes}-byte limit")
    return match[1], size


class LocalWorkspace:
    def __init__(self, repo_root: Path, config: WorkspaceConfig):
        self.repo_root = Path(repo_root).resolve()
        self.config = config
        if config.resolved_root().is_relative_to(self.repo_root):
            raise WorkspaceError("Workshop root must be outside the repository")
        self._workspace = Workspace(self.repo_root, config)
        self._publication_auth: tuple[str, str] | None = None
        self._workspace.capture_git_custody(
            self.repo_root, standalone=True, local_repository=True
        )

    @property
    def cancel_check(self) -> Callable[[], bool] | None:
        return self._workspace.cancel_check

    @cancel_check.setter
    def cancel_check(self, value: Callable[[], bool] | None) -> None:
        self._workspace.cancel_check = value

    def resolve_commit(self, ref: str = "HEAD") -> str:
        self._controller_custody()
        if not ref or ref.startswith("-") or any(c in ref for c in "\0\n\r"):
            raise WorkspaceError("invalid local commit reference")
        return self._workspace._resolve_commit(self.repo_root, ref)

    def runtime_exclusion_needs_update(self) -> bool:
        """Read-only setup preflight; pending ignore precedence is verified on write."""
        self._controller_custody()
        if self._workspace._git(self.repo_root, "ls-files", ".machinist/runs/"):
            raise WorkspaceError("controller runtime files must not be tracked by Git")
        if (
            self._workspace._run(
                self.repo_root, "check-ignore", "-q", ".machinist/runs/local/probe"
            ).returncode
            == 0
        ):
            return False
        if any(path != self.repo_root for path in self._workspace._custody):
            raise WorkspaceError(
                "configure runtime exclusion before provisioning Workshops"
            )
        common = self._workspace._resolve_git_layout_raw(self.repo_root)[1]
        try:
            read_managed_text(common, "info/exclude", max_bytes=1024 * 1024)
        except ManagedPathError as exc:
            raise WorkspaceError(f"cannot safely exclude local runtime: {exc}") from exc
        parent = common / "info"
        if not parent.exists():
            parent = common
        if not os.access(parent, os.W_OK | os.X_OK):
            raise WorkspaceError(
                f"cannot safely exclude local runtime: directory is not writable: {parent}"
            )
        return True

    def ensure_runtime_ignored(self) -> None:
        """Exclude runtime records locally before any Workshop is provisioned."""
        if not self.runtime_exclusion_needs_update():
            return
        common = self._workspace._resolve_git_layout_raw(self.repo_root)[1]
        try:
            content = (
                read_managed_text(common, "info/exclude", max_bytes=1024 * 1024) or ""
            )
            content = content.rstrip("\n") + "\n/.machinist/runs/\n"
            write_managed_text(common, "info/exclude", content)
        except ManagedPathError as exc:
            raise WorkspaceError(f"cannot safely exclude local runtime: {exc}") from exc
        self._workspace.capture_git_custody(
            self.repo_root, standalone=True, local_repository=True
        )
        if (
            self._workspace._run(
                self.repo_root, "check-ignore", "-q", ".machinist/runs/local/probe"
            ).returncode
            != 0
        ):
            raise WorkspaceError(
                "repository ignore rules override the local runtime exclusion; "
                "add '/.machinist/runs/' to .gitignore"
            )

    def read_at_commit(self, sha: str, relative: str, *, max_bytes: int) -> str:
        """Read a bounded regular blob without translating its line endings."""
        self._controller_custody()
        self._workspace._validate_sha(sha, label="Spec commit")
        path = PurePosixPath(relative)
        if (
            not relative
            or path.is_absolute()
            or ".." in path.parts
            or str(path) != relative
            or any(c in relative for c in "\0\n\r")
        ):
            raise WorkspaceError("Spec path must be a safe repository-relative file")
        if max_bytes < 1:
            raise WorkspaceError("Spec byte limit must be positive")
        listing = self._workspace._git(
            self.repo_root, "ls-tree", "-lz", sha, "--", relative
        )
        rows = [entry for entry in listing.split("\0") if entry]
        header, _, filename = (
            rows[0].partition("\t") if len(rows) == 1 else ("", "", "")
        )
        if filename != relative:
            raise WorkspaceError("Spec must name a regular file at the approved commit")
        oid, _ = _checked_blob(header, max_bytes)
        # subprocess text mode translates CR/CRLF to LF. The supervised runner
        # decodes the bounded raw stream directly, preserving the committed text
        # while Workspace retains safe Git options, environment, and errors.
        reader = Workspace(
            self.repo_root,
            self.config,
            runner=partial(
                run_supervised,
                max_output_bytes=max_bytes,
                cancel_check=self.cancel_check,
            ),
        )
        return reader._git(self.repo_root, "cat-file", "blob", oid)

    def _cat_file_batch(
        self, option: str, queries: Iterable[str], limit: int
    ) -> subprocess.CompletedProcess[bytes]:
        self._controller_custody()
        reader = Workspace(
            self.repo_root,
            self.config,
            runner=partial(
                run_supervised,
                input_bytes="".join(f"{query}\n" for query in queries).encode("ascii"),
                max_output_bytes=limit,
                cancel_check=self.cancel_check,
            ),
        )
        return reader._run(self.repo_root, "cat-file", option, text=False)

    def read_task_specs(
        self, commits: Mapping[int, str], *, max_bytes: int
    ) -> dict[int, str]:
        """Read immutable Task plans in bounded batches, preserving exact UTF-8 bytes."""
        if max_bytes < 1:
            raise WorkspaceError("Spec byte limit must be positive")
        plans: dict[int, str] = {}
        # Bound even a batch in which every Spec reaches its configured limit.
        count = max(1, min(128, DEFAULT_MAX_OUTPUT_BYTES // (max_bytes + 128)))
        for numbers in batched(commits, count):
            queries = []
            for number in numbers:
                self._workspace._validate_sha(commits[number], label="Spec commit")
                if type(number) is not int or number < 1:
                    raise WorkspaceError("invalid Task number for Spec")
                queries.append(
                    f"{commits[number]}:.machinist/specs/task-{number}-spec.md"
                )
            listing = self._cat_file_batch(
                "--batch-check=%(objectmode) %(objecttype) %(objectname) %(objectsize)",
                queries,
                64 * 1024,
            )
            if listing.returncode:
                # Older Git lacks %(objectmode). Keep the same file-mode check.
                for number in numbers:
                    plans[number] = self.read_at_commit(
                        commits[number],
                        f".machinist/specs/task-{number}-spec.md",
                        max_bytes=max_bytes,
                    )
                continue
            rows = listing.stdout.decode("ascii").splitlines()
            if len(rows) != len(numbers):
                raise WorkspaceError("incomplete Git Spec listing")
            blobs = [_checked_blob(row, max_bytes) for row in rows]
            result = self._cat_file_batch(
                "--batch",
                (oid for oid, _ in blobs),
                sum(size + 128 for _, size in blobs),
            )
            if result.returncode:
                raise WorkspaceError("could not read saved Spec blobs")
            # Git frames each blob with an identity/size header and one LF.
            # Slice by byte count before decoding, never by lines or characters.
            offset = 0
            for number, (oid, size) in zip(numbers, blobs, strict=True):
                header = f"{oid} blob {size}\n".encode("ascii")
                start = offset + len(header)
                end = start + size
                if (
                    result.stdout[offset:start] != header
                    or result.stdout[end : end + 1] != b"\n"
                ):
                    raise WorkspaceError("unexpected Git Spec blob identity or size")
                plans[number] = result.stdout[start:end].decode("utf-8")
                offset = end + 1
            if offset != len(result.stdout):
                raise WorkspaceError("unexpected trailing Git Spec data")
        return plans

    def branch_shas(self, branches: Iterable[str]) -> dict[str, str]:
        """Snapshot validated Task branches for display only. Writes recheck each ref."""
        heads: dict[str, str] = {}
        for group in batched(branches, 128):
            self._controller_custody()
            requested = {f"refs/heads/{branch}": branch for branch in group}
            listing = self._workspace._git(
                self.repo_root,
                "for-each-ref",
                "--format=%(refname) %(objectname) %(objecttype)",
                "--",
                *requested,
            )
            for row in listing.splitlines():
                ref, sha, kind = row.split(" ")
                # Git's patterns also match descendants of a deleted branch.
                if ref in requested and kind == "commit":
                    heads[requested[ref]] = sha
        return heads

    def branch_sha(self, branch: str) -> str | None:
        self._controller_custody()
        self._workspace._validate_branch(branch)
        ref = f"refs/heads/{branch}"
        if not self._workspace._branch_exists(self.repo_root, ref):
            return None
        return self.resolve_commit(ref)

    def is_ancestor(self, ancestor_sha: str, descendant_ref: str) -> bool:
        """Return True when ``ancestor_sha`` is reachable from ``descendant_ref``."""
        self._controller_custody()
        self._workspace._validate_sha(ancestor_sha, label="ancestor commit")
        if (
            not descendant_ref
            or descendant_ref.startswith("-")
            or any(c in descendant_ref for c in "\0\n\r")
        ):
            raise WorkspaceError("invalid descendant Git reference")
        return (
            self._workspace._run(
                self.repo_root,
                "merge-base",
                "--is-ancestor",
                ancestor_sha,
                descendant_ref,
            ).returncode
            == 0
        )

    def provision(
        self,
        task: str,
        branch: str,
        base_sha: str,
        *,
        attempt: int | None = None,
    ) -> Path:
        self._controller_custody()
        self._workspace._validate_sha(base_sha, label="local base")
        self._workspace._validate_branch(branch)
        start = self.resolve_commit(base_sha)
        path = self._workspace.workspace_for_task(task, attempt=attempt)
        if path.exists() or path.is_symlink():
            raise WorkspaceError(f"Workshop {path} already exists; use a fresh attempt")
        path.parent.mkdir(parents=True, exist_ok=True)
        if self.config.strategy is WorkspaceStrategy.WORKTREE:
            self._workspace._git(
                self.repo_root, "worktree", "add", "--detach", str(path), start
            )
        else:
            self._workspace._git(
                path.parent,
                "clone",
                "--no-hardlinks",
                "--no-checkout",
                str(self.repo_root),
                str(path),
            )
            # The local path is only an object-copy source, never a publishing
            # destination. The isolated clone has no remote after provisioning.
            self._workspace._git(path, "remote", "remove", "origin")
            self._workspace._git(path, "checkout", "--detach", start)
        for name, value in (
            ("agentmachinist-target-branch", branch),
            ("agentmachinist-start-sha", start),
            ("agentmachinist-owner.json", json.dumps(self._owner(), sort_keys=True)),
        ):
            self._workspace._write_git_marker(path, name, value)
        self._workspace.capture_git_custody(path, local_repository=True)
        self._workspace.assert_head(path, start)
        return path

    def git_custody(self, path: Path) -> dict[str, object]:
        token = self._workspace.git_custody(path)
        if token is None:
            raise WorkspaceError("Workshop has no local Git-custody checkpoint")
        return token

    def assert_git_custody(
        self, path: Path, expected: Mapping[str, object] | None = None
    ) -> None:
        self._workspace.assert_git_custody(path, expected)

    def resume(
        self,
        path: Path,
        *,
        branch: str,
        expected_sha: str,
        git_custody: Mapping[str, object] | None = None,
    ) -> Path:
        target = self._workspace.managed_path(path)
        token = (
            git_custody
            if git_custody is not None
            else self._workspace.git_custody(target)
        )
        if token is None or token.get("repository_mode") != "local":
            raise WorkspaceError("retained local Workshop needs a custody checkpoint")
        # No Git subprocess in a retained Workshop before its raw metadata
        # matches the persisted token, including ownership and branch markers.
        self._workspace.assert_git_custody(target, token)
        self._assert_owned(target)
        self._workspace.assert_branch(target, branch)
        self._workspace.assert_head(target, expected_sha)
        return target

    def head_sha(self, path: Path) -> str:
        return self._workspace.head_sha(path)

    def current_branch(self, path: Path | None = None) -> str | None:
        return self._workspace.current_branch(path or self.repo_root)

    def assert_head(self, path: Path, expected_sha: str) -> None:
        self._workspace.assert_head(path, expected_sha)

    def changed_files(self, path: Path) -> list[str]:
        return self._workspace.changed_files(path)

    def change_snapshot(self, path: Path) -> str:
        return self._workspace.change_snapshot(path)

    def has_changes(self, path: Path) -> bool:
        return self._workspace.has_changes(path)

    def path_changed(self, path: Path, relative: str) -> bool:
        return self._workspace.path_changed(path, relative)

    def diff_against(self, path: Path, base_ref: str, *, max_bytes: int) -> str:
        return self._workspace.diff_against(path, base_ref, max_bytes=max_bytes)

    def read_spec(self, path: Path, relative: str | Path) -> str:
        self._workspace.assert_git_custody(path)
        content = read_managed_text(path, relative)
        if content is None or not content.strip():
            raise WorkspaceError(f"local Spec {relative} is missing or empty")
        return content

    def commit_all(
        self, path: Path, message: str, *, allow_empty: bool = False
    ) -> None:
        if allow_empty:
            self._workspace.commit_all(path, message, allow_empty=True)
        else:
            self._workspace.commit_all(path, message)

    def prepare_commit(self, path: Path) -> str:
        """Stage verified output and return the tree to journal before commit."""
        self._workspace.assert_git_custody(path)
        self._workspace._git(path, "add", "-A")
        tree = self._workspace._git(path, "write-tree").strip()
        self._workspace._validate_sha(tree, label="prepared commit tree")
        self._workspace.assert_git_custody(path)
        return tree

    def commit_identity(self, path: Path) -> dict[str, object]:
        """Describe one exact HEAD for authenticated interrupted-commit recovery."""
        sha = self.head_sha(path)
        details = self._workspace._git(
            path, "show", "-s", "--format=%T%x00%P%x00%B", sha
        ).split("\0", 2)
        if len(details) != 3:
            raise WorkspaceError("could not inspect the exact local commit")
        tree, raw_parents, message = details
        self._workspace._validate_sha(tree, label="commit tree")
        parents = raw_parents.split()
        for parent in parents:
            self._workspace._validate_sha(parent, label="commit parent")
        return {
            "sha": sha,
            "tree": tree,
            "parents": parents,
            "message": message.rstrip("\n"),
        }

    def capture_harness_state(self, path: Path) -> dict[str, object]:
        self._controller_custody()
        self._workspace.assert_git_custody(path)
        return {
            "head": self.head_sha(path),
            "branch": self.current_branch(path),
            "refs": self._refs(path),
            "controller_head": self.head_sha(self.repo_root),
            "controller_branch": self.current_branch(),
            "controller_refs": self._refs(self.repo_root),
            "managed": self._managed_snapshot(path),
            "changes": self.change_snapshot(path),
        }

    def assert_harness_state(
        self,
        path: Path,
        before: Mapping[str, object],
        *,
        read_only: bool = False,
    ) -> None:
        observed = self.capture_harness_state(path)
        for field in (
            "head",
            "branch",
            "refs",
            "controller_head",
            "controller_branch",
            "controller_refs",
            "managed",
        ):
            if field not in before or observed[field] != before[field]:
                raise WorkspaceError(f"Harness changed controller-owned {field}")
        if read_only and observed["changes"] != before.get("changes"):
            raise WorkspaceError("Harness modified its read-only Workshop")

    def retain_candidate(
        self, path: Path, branch: str, *, expected_sha: str | None
    ) -> str:
        self._controller_custody()
        self._workspace.assert_git_custody(path)
        self._assert_owned(path)
        if self._workspace._read_target_branch(path) != branch:
            raise WorkspaceError("local candidate must use its Workshop target branch")
        candidate = self.head_sha(path)
        current = self.branch_sha(branch)
        if current == candidate:
            return candidate
        if current != expected_sha:
            raise WorkspaceError(
                "local candidate branch changed; refusing to overwrite"
            )
        worktrees = self._workspace._git(
            self.repo_root, "worktree", "list", "--porcelain"
        )
        if f"branch refs/heads/{branch}" in worktrees.splitlines():
            raise WorkspaceError(
                "candidate branch is checked out; refusing to move its ref"
            )
        if expected_sha is not None:
            self._workspace._validate_sha(
                expected_sha, label="expected local candidate"
            )
        if self.config.strategy is WorkspaceStrategy.CLONE:
            self._workspace._git(
                self.repo_root,
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                str(path),
                candidate,
            )
        self._workspace._git(
            self.repo_root,
            "update-ref",
            f"refs/heads/{branch}",
            candidate,
            expected_sha or "0" * len(candidate),
        )
        if self.branch_sha(branch) != candidate:
            raise WorkspaceError(
                "local candidate ref did not retain the intended commit"
            )
        return candidate

    def reset_branch_cas(self, branch: str, *, new_sha: str, expected_sha: str) -> None:
        """Compare-and-swap reset a non-checked-out branch back to ``new_sha``."""
        self._controller_custody()
        self._workspace._validate_branch(branch)
        self._workspace._validate_sha(new_sha, label="target commit")
        self._workspace._validate_sha(expected_sha, label="expected commit")
        worktrees = self._workspace._git(
            self.repo_root, "worktree", "list", "--porcelain"
        )
        if f"branch refs/heads/{branch}" in worktrees.splitlines():
            raise WorkspaceError(
                f"branch {branch} is checked out; refusing to move its ref"
            )
        result = self._workspace._run(
            self.repo_root,
            "update-ref",
            f"refs/heads/{branch}",
            new_sha,
            expected_sha,
        )
        if result.returncode != 0:
            detail = sanitize_diagnostic(result.stderr.strip() or result.stdout.strip())
            raise WorkspaceError(
                f"cannot reset branch {branch}: {detail or 'expected commit changed'}"
            )
        if self.branch_sha(branch) != new_sha:
            raise WorkspaceError(f"branch {branch} did not reset to target commit")

    def retain_rework_round(self, path: Path, round_branch: str) -> str:
        """Preserve a failed round's committed HEAD onto an auditable branch ref."""
        self._controller_custody()
        self._workspace.assert_git_custody(path)
        self._assert_owned(path)
        self._workspace._validate_branch(round_branch)
        candidate = self.head_sha(path)
        current = self.branch_sha(round_branch)
        if current == candidate:
            return candidate
        if current is not None:
            raise WorkspaceError(
                f"rework branch {round_branch} already exists at another commit"
            )
        worktrees = self._workspace._git(
            self.repo_root, "worktree", "list", "--porcelain"
        )
        if f"branch refs/heads/{round_branch}" in worktrees.splitlines():
            raise WorkspaceError(
                f"rework branch {round_branch} is checked out; refusing to move its ref"
            )
        if self.config.strategy is WorkspaceStrategy.CLONE:
            self._workspace._git(
                self.repo_root,
                "fetch",
                "--no-tags",
                "--no-write-fetch-head",
                str(path),
                candidate,
            )
        self._workspace._git(
            self.repo_root,
            "update-ref",
            f"refs/heads/{round_branch}",
            candidate,
            "0" * len(candidate),
        )
        if self.branch_sha(round_branch) != candidate:
            raise WorkspaceError(
                f"rework branch {round_branch} did not retain the intended commit"
            )
        return candidate

    def list_task_rework_branches(self, task_id: str) -> list[str]:
        """List local rework round refs strictly matching ``<prefix><task_id>-r<n>``."""
        self._controller_custody()
        if re.fullmatch(r"T[1-9][0-9]*", task_id) is None:
            raise WorkspaceError("local Task identifier must look like T1")
        pattern = rework_branch_pattern(self.config.branch_prefix, task_id)
        prefix = (
            self.config.branch_prefix
            if self.config.branch_prefix.endswith("/")
            else f"{self.config.branch_prefix}/"
        )
        output = self._workspace._git(
            self.repo_root,
            "for-each-ref",
            "--format=%(refname)",
            f"refs/heads/{prefix}",
        )
        matches = [
            line.strip().removeprefix("refs/heads/")
            for line in output.splitlines()
            if line.strip().startswith("refs/heads/")
            and pattern.fullmatch(line.strip().removeprefix("refs/heads/"))
        ]
        return sorted(matches, key=lambda branch: int(branch.rsplit("-r", 1)[1]))

    def delete_rework_branch(self, branch: str, *, task_id: str) -> None:
        """Delete one non-checked-out rework round branch strictly matching ``task_id``."""
        self._controller_custody()
        if re.fullmatch(r"T[1-9][0-9]*", task_id) is None:
            raise WorkspaceError("local Task identifier must look like T1")
        pattern = rework_branch_pattern(self.config.branch_prefix, task_id)
        if pattern.fullmatch(branch) is None:
            raise WorkspaceError(
                f"refusing to delete non-rework branch {branch!r} for {task_id}"
            )
        self._workspace._validate_branch(branch)
        worktrees = self._workspace._git(
            self.repo_root, "worktree", "list", "--porcelain"
        )
        if f"branch refs/heads/{branch}" in worktrees.splitlines():
            raise WorkspaceError(
                f"rework branch {branch} is checked out; refusing to delete its ref"
            )
        current = self.branch_sha(branch)
        if current is None:
            return
        self._workspace._git(
            self.repo_root, "update-ref", "-d", f"refs/heads/{branch}", current
        )

    def retain_commit_ref(self, commit_sha: str, branch: str) -> str:
        """Preserve one local commit onto an auditable branch without moving HEAD."""
        self._controller_custody()
        self._workspace._validate_sha(commit_sha, label="commit")
        self._workspace._validate_branch(branch)
        resolved = self.resolve_commit(commit_sha)
        current = self.branch_sha(branch)
        if current == resolved:
            return resolved
        if current is not None:
            raise WorkspaceError(f"branch {branch} already exists at another commit")
        worktrees = self._workspace._git(
            self.repo_root, "worktree", "list", "--porcelain"
        )
        if f"branch refs/heads/{branch}" in worktrees.splitlines():
            raise WorkspaceError(
                f"branch {branch} is checked out; refusing to move its ref"
            )
        self._workspace._git(
            self.repo_root,
            "update-ref",
            f"refs/heads/{branch}",
            resolved,
            "0" * len(resolved),
        )
        if self.branch_sha(branch) != resolved:
            raise WorkspaceError(f"branch {branch} did not retain the intended commit")
        return resolved

    def product_diff_stat(self, base_sha: str, candidate_sha: str) -> str:
        """Return ``git diff --stat`` between two commits excluding ``.machinist/``."""
        self._controller_custody()
        self._workspace._validate_sha(base_sha, label="base commit")
        self._workspace._validate_sha(candidate_sha, label="candidate commit")
        output = self._workspace._git(
            self.repo_root,
            "diff",
            "--stat",
            f"{base_sha}..{candidate_sha}",
            "--",
            ".",
            ":(exclude).machinist",
        )
        return output.strip("\n") if output.strip() else ""

    def origin_url(self) -> str:
        """Read one unambiguous forge origin without contacting it."""
        self._controller_custody()
        for pattern, reason in (
            (r"^remote\.origin\.pushurl$", "a separate pushurl"),
            (r"^url\..*\.(insteadof|pushinsteadof)$", "Git URL rewrites"),
        ):
            result = self._workspace._run(
                self.repo_root, "config", "--get-regexp", pattern
            )
            if result.returncode == 0 and result.stdout.strip():
                raise WorkspaceError(f"Git origin cannot use {reason}")
            if result.returncode not in (0, 1):
                raise WorkspaceError(
                    "could not verify Git origin transport configuration"
                )
        result = self._workspace._run(
            self.repo_root, "config", "--get-all", "remote.origin.url"
        )
        urls = result.stdout.splitlines()
        if result.returncode != 0 or len(urls) != 1:
            raise WorkspaceError(
                "configure exactly one Git origin URL for this repository"
            )
        origin = urls[0]
        self._validate_transport(origin)
        return origin

    def bind_publication_auth(self, provider: str, *, origin_url: str) -> None:
        """Select credentials only after publication binds an explicit forge."""
        if provider not in {"github", "gitlab"}:
            raise WorkspaceError("unsupported publication authentication provider")
        self._require_origin(origin_url)
        self._publication_auth = (provider, origin_url)

    def remote_sha(self, branch: str, *, origin_url: str) -> str | None:
        self._require_origin(origin_url)
        self._workspace._validate_branch(branch)
        output = self._network_git(
            "ls-remote", "--heads", origin_url, f"refs/heads/{branch}"
        )
        rows = output.splitlines()
        if not rows:
            return None
        fields = rows[0].split()
        if len(rows) != 1 or len(fields) != 2 or fields[1] != f"refs/heads/{branch}":
            raise WorkspaceError("remote did not return the exact requested branch")
        self._workspace._validate_sha(fields[0], label="remote head")
        return fields[0]

    def push_candidate(
        self,
        branch: str,
        *,
        expected_candidate_sha: str,
        expected_remote_sha: str | None,
        origin_url: str,
    ) -> str:
        self._require_origin(origin_url)
        self._workspace._validate_sha(expected_candidate_sha, label="candidate commit")
        if expected_remote_sha is not None:
            self._workspace._validate_sha(
                expected_remote_sha, label="expected remote head"
            )
        if self.branch_sha(branch) != expected_candidate_sha:
            raise WorkspaceError("local candidate branch changed before publication")
        current = self.remote_sha(branch, origin_url=origin_url)
        if current == expected_candidate_sha:
            return current
        if current != expected_remote_sha:
            raise WorkspaceError("remote branch changed; refusing to overwrite")
        self._require_origin(origin_url)
        self._network_git(
            "push",
            f"--force-with-lease=refs/heads/{branch}:{expected_remote_sha or ''}",
            origin_url,
            f"{expected_candidate_sha}:refs/heads/{branch}",
        )
        observed = self.remote_sha(branch, origin_url=origin_url)
        if observed != expected_candidate_sha:
            raise WorkspaceError(
                "publication did not retain the exact candidate commit"
            )
        return observed

    def _require_origin(self, expected: str) -> None:
        self._validate_transport(expected)
        if self.origin_url() != expected:
            raise WorkspaceError("origin changed since publication was prepared")

    def _network_git(self, *args: str) -> str:
        origin = self.origin_url()
        if self._publication_auth == ("gitlab", origin):
            environment = self._gitlab_network_environment(origin)
        else:
            environment = self._workspace._ephemeral_network_environment(origin)
        return self._workspace._git(
            self.repo_root,
            *args,
            env=environment,
        )

    def _gitlab_network_environment(self, origin: str) -> dict[str, str] | None:
        parsed = urlsplit(origin)
        if parsed.scheme != "https":
            return None
        host = parsed.netloc.casefold()
        auth_environment = credential_reduced_environment(
            gitlab_command_environment(host),
            allow=("GITLAB_TOKEN", "GITLAB_ACCESS_TOKEN", "OAUTH_TOKEN"),
        )
        try:
            result = self._workspace._auth_runner(
                ["glab", "config", "get", "token", "--host", host],
                capture_output=True,
                text=True,
                timeout=10,
                env=auth_environment,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired, OSError) as exc:
            raise WorkspaceError(
                f"GitLab authentication is unavailable; run glab auth login --hostname {host}"
            ) from exc
        token = result.stdout.strip()
        if (
            result.returncode != 0
            or not token
            or len(token) > 16_384
            or any(character.isspace() or character == "\0" for character in token)
        ):
            raise WorkspaceError(
                f"GitLab authentication returned no usable token; run glab auth login --hostname {host}"
            )
        encoded = base64.b64encode(f"oauth2:{token}".encode()).decode()
        environment = self._workspace._controller_git_environment()
        scope = f"https://{host}{parsed.path.rstrip('/')}/"
        environment.update(
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0=f"http.{scope}.extraheader",
            GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {encoded}",
        )
        return environment

    @staticmethod
    def _validate_transport(origin: str) -> None:
        if not origin or any(c in origin for c in "\0\n\r") or origin.startswith("-"):
            raise WorkspaceError("unsafe publishing origin")
        if Path(origin).is_absolute():
            return
        if (
            "://" not in origin
            and not origin.startswith("ext::")
            and re.fullmatch(r"(?:[A-Za-z0-9._-]+@)?[A-Za-z0-9.-]+:[^\s?#]+", origin)
        ):
            return
        try:
            parsed = urlsplit(origin)
            valid = (
                parsed.scheme in {"https", "ssh"}
                and parsed.hostname
                and parsed.path not in ("", "/")
                and not parsed.query
                and not parsed.fragment
                and parsed.password is None
                and (parsed.scheme == "ssh" or parsed.username is None)
                and parsed.port != 0
            )
        except ValueError:
            valid = False
        if not valid:
            raise WorkspaceError(
                "origin must use SSH or HTTPS without embedded credentials"
            )

    def integrate(
        self,
        branch: str,
        *,
        base_branch: str,
        expected_base_sha: str,
        expected_candidate_sha: str,
    ) -> str:
        """CAS a clean checked-out base to the exact candidate, then reconcile it.

        The caller journals intent before entry and completion afterward. If
        interrupted after the ref update, only an index/worktree still exactly
        at the old base is eligible for automatic checkout reconciliation.
        """
        self._controller_custody()
        self._workspace._validate_branch(base_branch)
        for value in (expected_base_sha, expected_candidate_sha):
            self._workspace._validate_sha(value, label="integration commit")
        if branch == base_branch:
            raise WorkspaceError(
                "candidate and integration base must be different branches"
            )
        if self.branch_sha(branch) != expected_candidate_sha:
            raise WorkspaceError("candidate branch changed since human review")
        if self.current_branch() != base_branch:
            raise WorkspaceError(
                f"check out base branch {base_branch!r} before integration"
            )
        actual_base = self.branch_sha(base_branch)
        if actual_base not in (expected_base_sha, expected_candidate_sha):
            raise WorkspaceError("base branch changed; revalidate the candidate")
        if (
            self._workspace._run(
                self.repo_root,
                "merge-base",
                "--is-ancestor",
                expected_base_sha,
                expected_candidate_sha,
            ).returncode
            != 0
        ):
            raise WorkspaceError("local integration requires a fast-forward candidate")
        if actual_base == expected_candidate_sha and self._tree_matches(
            expected_candidate_sha
        ):
            return expected_candidate_sha
        if not self._tree_matches(expected_base_sha):
            raise WorkspaceError(
                "integration requires a clean checkout at the expected base"
            )
        self._assert_no_untracked_collisions(expected_candidate_sha)
        if actual_base == expected_base_sha:
            self._workspace._git(
                self.repo_root,
                "update-ref",
                f"refs/heads/{base_branch}",
                expected_candidate_sha,
                expected_base_sha,
            )
        self._checkout_candidate(expected_base_sha, expected_candidate_sha, base_branch)
        if self.branch_sha(
            base_branch
        ) != expected_candidate_sha or not self._tree_matches(expected_candidate_sha):
            raise WorkspaceError(
                "local integration did not reach the exact clean candidate"
            )
        return expected_candidate_sha

    def assert_clean_base_for_integration(
        self, base_branch: str, expected_base_sha: str
    ) -> None:
        """Verify the user's checkout is cleanly on ``base_branch`` at ``expected_base_sha``."""
        self._controller_custody()
        self._workspace._validate_branch(base_branch)
        self._workspace._validate_sha(expected_base_sha, label="base commit")
        if self.current_branch() != base_branch:
            raise WorkspaceError(
                f"check out base branch {base_branch!r} before integration"
            )
        actual = self.branch_sha(base_branch)
        if actual != expected_base_sha:
            raise WorkspaceError("base branch changed; revalidate the candidate")
        if not self._tree_matches(expected_base_sha):
            raise WorkspaceError(
                "integration requires a clean checkout at the expected base"
            )

    def fetch_commit_from_workshop(self, workshop_path: Path, commit_sha: str) -> str:
        """Copy one verified commit object from an ephemeral clone into this repo."""
        self._controller_custody()
        self._workspace._validate_sha(commit_sha, label="rebased commit")
        self._workspace._git(
            self.repo_root,
            "fetch",
            "--no-tags",
            "--no-write-fetch-head",
            str(workshop_path),
            commit_sha,
        )
        return self.resolve_commit(commit_sha)

    def integrate_commit(
        self,
        commit_sha: str,
        *,
        base_branch: str,
        expected_base_sha: str,
    ) -> str:
        """CAS-fast-forward a clean checked-out ``base_branch`` to ``commit_sha``."""
        self._controller_custody()
        self._workspace._validate_branch(base_branch)
        for value in (expected_base_sha, commit_sha):
            self._workspace._validate_sha(value, label="integration commit")
        if self.current_branch() != base_branch:
            raise WorkspaceError(
                f"check out base branch {base_branch!r} before integration"
            )
        actual_base = self.branch_sha(base_branch)
        if actual_base not in (expected_base_sha, commit_sha):
            raise WorkspaceError("base branch changed; revalidate the candidate")
        if (
            self._workspace._run(
                self.repo_root,
                "merge-base",
                "--is-ancestor",
                expected_base_sha,
                commit_sha,
            ).returncode
            != 0
        ):
            raise WorkspaceError("local integration requires a fast-forward commit")
        if actual_base == commit_sha and self._tree_matches(commit_sha):
            return commit_sha
        if not self._tree_matches(expected_base_sha):
            raise WorkspaceError(
                "integration requires a clean checkout at the expected base"
            )
        self._assert_no_untracked_collisions(commit_sha)
        if actual_base == expected_base_sha:
            self._workspace._git(
                self.repo_root,
                "update-ref",
                f"refs/heads/{base_branch}",
                commit_sha,
                expected_base_sha,
            )
        self._checkout_candidate(expected_base_sha, commit_sha, base_branch)
        if self.branch_sha(base_branch) != commit_sha or not self._tree_matches(
            commit_sha
        ):
            raise WorkspaceError(
                "local integration did not reach the exact clean commit"
            )
        return commit_sha

    def replay_spec_onto(
        self,
        *,
        task_number: int,
        branch: str,
        expected_branch_sha: str,
        new_base_sha: str,
        spec_text: str,
    ) -> str:
        """Commit an identical approved Spec onto ``new_base_sha`` and advance ``branch``."""
        import tempfile

        self._controller_custody()
        self._workspace._validate_branch(branch)
        self._workspace._validate_sha(expected_branch_sha, label="previous branch head")
        self._workspace._validate_sha(new_base_sha, label="new base commit")
        if self.branch_sha(branch) != expected_branch_sha:
            raise WorkspaceError("local Task branch changed; refusing spec replay")
        worktrees = self._workspace._git(
            self.repo_root, "worktree", "list", "--porcelain"
        )
        if f"branch refs/heads/{branch}" in worktrees.splitlines():
            raise WorkspaceError("Task branch is checked out; refusing to move its ref")
        with tempfile.TemporaryDirectory(prefix="machinist-onto-head-") as folder:
            temporary = Path(folder).resolve()
            ephemeral_cfg = self.config.model_copy(
                update={
                    "root": temporary / "workshops",
                    "strategy": WorkspaceStrategy.CLONE,
                }
            )
            ephemeral = LocalWorkspace(self.repo_root, ephemeral_cfg)
            clone_path = ephemeral.provision(
                f"onto-head-task-{task_number}",
                f"{ephemeral_cfg.branch_prefix}onto-head-task-{task_number}",
                new_base_sha,
            )
            write_managed_text(
                clone_path,
                f".machinist/specs/task-{task_number}-spec.md",
                spec_text,
            )
            ephemeral.commit_all(
                clone_path,
                f"docs(spec): replay approved Spec for T{task_number} onto {new_base_sha[:12]}",
                allow_empty=True,
            )
            replayed_sha = ephemeral.head_sha(clone_path)
            self.fetch_commit_from_workshop(clone_path, replayed_sha)
        self._workspace._git(
            self.repo_root,
            "update-ref",
            f"refs/heads/{branch}",
            replayed_sha,
            expected_branch_sha,
        )
        if self.branch_sha(branch) != replayed_sha:
            raise WorkspaceError("Task branch did not retain the replayed Spec commit")
        return replayed_sha

    def _checkout_candidate(self, base: str, candidate: str, base_branch: str) -> None:
        if self.current_branch() != base_branch:
            raise WorkspaceError("checked-out branch changed during integration")
        self._assert_no_untracked_collisions(candidate)
        self._workspace._git(self.repo_root, "read-tree", "-m", "-u", base, candidate)

    def _assert_no_untracked_collisions(self, candidate: str) -> None:
        """Protect ignored user data that Git's read-tree otherwise discards."""
        self._controller_custody()
        untracked = self._workspace._git(self.repo_root, "ls-files", "--others", "-z")
        if not untracked:
            return
        tracked = self._workspace._git(
            self.repo_root, "ls-tree", "-r", "--name-only", "-z", candidate
        )
        case_setting = self._workspace._run(
            self.repo_root, "config", "--bool", "core.ignorecase"
        )
        ignore_case = (
            case_setting.returncode == 0 and case_setting.stdout.strip() == "true"
        )
        candidate_paths = {
            name.casefold() if ignore_case else name
            for name in tracked.split("\0")
            if name
        }
        ordered = sorted(candidate_paths)
        for raw in untracked.split("\0"):
            if not raw:
                continue
            name = raw.rstrip("/")
            if ignore_case:
                name = name.casefold()
            descendants = name + "/"
            index = bisect_left(ordered, descendants)
            ancestor_collision = any(
                str(parent) in candidate_paths for parent in PurePosixPath(name).parents
            )
            if (
                name in candidate_paths
                or ancestor_collision
                or (index < len(ordered) and ordered[index].startswith(descendants))
            ):
                raise WorkspaceError(
                    f"candidate would overwrite untracked or ignored path {raw!r}; "
                    "move that local data before integration"
                )

    def _tree_matches(self, sha: str) -> bool:
        self._controller_custody()
        for args in (
            ("diff", "--quiet", "--no-ext-diff"),
            ("diff", "--quiet", "--no-ext-diff", "--cached", sha, "--"),
        ):
            if self._workspace._run(self.repo_root, *args).returncode != 0:
                return False
        return not self._workspace._git(
            self.repo_root, "ls-files", "--others", "--exclude-standard", "-z"
        )

    def cleanup(self, path: Path, *, success: bool) -> None:
        if self.config.cleanup is CleanupPolicy.NEVER or (
            self.config.cleanup is CleanupPolicy.ON_SUCCESS and not success
        ):
            return
        target = self._workspace.managed_path(path)
        self._workspace.assert_git_custody(target)
        self._assert_owned(target)
        head = self.head_sha(target)
        start = self._workspace._read_start_sha(target)
        branch = self._workspace._read_target_branch(target)
        if head != start and (branch is None or self.branch_sha(branch) != head):
            raise WorkspaceError(
                "retain the local candidate before removing its Workshop"
            )
        self._controller_custody()
        if self.config.strategy is WorkspaceStrategy.WORKTREE:
            self._workspace._git(
                self.repo_root, "worktree", "remove", "--force", str(target)
            )
        else:
            shutil.rmtree(target)

    def _controller_custody(self) -> None:
        self._workspace.assert_git_custody(self.repo_root)

    def _refs(self, path: Path) -> str:
        return self._workspace._git(
            path, "for-each-ref", "--format=%(refname) %(objectname)"
        )

    def _managed_snapshot(self, path: Path) -> str:
        return self._workspace._fingerprint_metadata(
            path / ".machinist", recursive=True, budget=_MetadataFingerprintBudget()
        )

    def _owner(self) -> dict[str, str | int]:
        return {
            "schema_version": 1,
            "kind": "local-task",
            "controller_repository": str(self.repo_root),
        }

    def _is_owned(self, path: Path) -> bool:
        raw = self._workspace._read_git_marker(path, "agentmachinist-owner.json")
        try:
            return raw is not None and json.loads(raw) == self._owner()
        except (ValueError, TypeError):
            return False

    def _assert_owned(self, path: Path) -> None:
        if not self._is_owned(path):
            raise WorkspaceError(
                "local Workshop has no valid controller ownership marker"
            )

    def list_workspaces(self) -> list[Path]:
        """Retained local Workshops that this controller checkout owns."""
        root = self.config.resolved_root()
        if not root.exists():
            return []
        prefix = f"{self.repo_root.name}-task-"
        owned: list[Path] = []
        for path in root.iterdir():
            if path.is_symlink() or not path.is_dir():
                continue
            if not path.name.startswith(prefix):
                continue
            try:
                if self._is_owned(path):
                    owned.append(path.resolve())
            except (OSError, WorkspaceError):
                continue
        return sorted(owned)

    def list_task_workspaces(self, number: int) -> list[Path]:
        """Every retained Workshop of one local Task, across its Phases."""
        prefix = f"{self.repo_root.name}-task-{number}-"
        return [path for path in self.list_workspaces() if path.name.startswith(prefix)]

    def check_removable_workspace(self, path: Path, *, force: bool = False) -> None:
        target = self._workspace.managed_path(path)
        if not target.exists() and not target.is_symlink():
            return
        try:
            owned = self._is_owned(target)
        except WorkspaceError:
            # A directory without readable Git metadata cannot prove ownership.
            owned = False
        if not owned:
            raise WorkspaceError(
                f"local Workshop {target} has no valid controller ownership marker"
            )
        self._workspace._check_removable_owned_workspace(
            target, force=force, local_repository=True
        )

    def remove_workspace(self, path: Path, *, force: bool = False) -> None:
        target = self._workspace.managed_path(path)
        if not target.exists() and not target.is_symlink():
            return
        try:
            owned = self._is_owned(target)
        except WorkspaceError:
            # A directory without readable Git metadata cannot prove ownership.
            owned = False
        if not owned:
            raise WorkspaceError(
                f"local Workshop {target} has no valid controller ownership marker"
            )
        self._workspace._remove_owned_workspace(
            target, force=force, local_repository=True
        )
