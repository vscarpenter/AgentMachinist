"""Deterministic before/after visual evidence capture for local independent Review.

Visual evidence is captured by the controller in disposable isolated Workshops
against ``base_sha`` and ``candidate_sha`` and stored under
``.machinist/runs/local/<task>/evidence/{before,after}/``. Artifacts remain
strictly outside Git history unless a user explicitly opts in elsewhere.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from machinist.config import MachinistConfig, WorkspaceStrategy
from machinist.criteria import AcceptanceCriterion
from machinist.diagnostics import sanitize_diagnostic
from machinist.doctor import CheckLevel, DoctorCheck
from machinist.local_workspace import LocalWorkspace
from machinist.process import (
    ProcessCancelledError,
    ProcessOutputLimitError,
    ProcessStartError,
    ProcessStragglerError,
    credential_reduced_environment,
    run_supervised,
)
from machinist.runtime_paths import (
    RuntimeDirectory,
    RuntimePathError,
    atomic_write_text_file,
    read_text_file,
    regular_file_exists,
)
from machinist.workspace import WorkspaceError

_FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_MAX_EVIDENCE_FILES = 200
_MAX_FILE_BYTES = 16 * 1024 * 1024
_MAX_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_MANIFEST_BYTES = 1024 * 1024
_SHELL_BUILTINS = frozenset({".", ":", "cd", "eval", "exec", "export", "set", "source"})


class VisualEvidenceError(Exception):
    """Visual evidence capture or inspection could not complete safely."""


@dataclass(frozen=True)
class VisualEvidenceSummary:
    """Controller-owned summary of captured before/after visual artifacts."""

    base_sha: str
    candidate_sha: str
    command: str
    before_dir: str
    after_dir: str
    before_files: tuple[str, ...]
    after_files: tuple[str, ...]
    paired_files: tuple[str, ...]
    before_only: tuple[str, ...]
    after_only: tuple[str, ...]
    captured_at: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "base_sha": self.base_sha,
            "candidate_sha": self.candidate_sha,
            "command": self.command,
            "before_dir": self.before_dir,
            "after_dir": self.after_dir,
            "before_files": list(self.before_files),
            "after_files": list(self.after_files),
            "paired_files": list(self.paired_files),
            "before_only": list(self.before_only),
            "after_only": list(self.after_only),
            "captured_at": self.captured_at,
        }


def should_capture_visual_evidence(
    config: MachinistConfig,
    spec_criteria: Sequence[AcceptanceCriterion],
    *,
    force: bool = False,
) -> bool:
    """Return whether controller visual-evidence capture should run for this Task."""
    configured = config.evidence.screenshot_cmd is not None
    if force and not configured:
        raise VisualEvidenceError(
            "--capture-evidence requires evidence.screenshot_cmd in configuration"
        )
    if not configured:
        return False
    return force or any(item.verify == "screenshot" for item in spec_criteria)


def capture_visual_evidence(
    repo_root: Path,
    config: MachinistConfig,
    *,
    task_id: str,
    base_sha: str,
    candidate_sha: str,
    runner: Callable[..., Any] = run_supervised,
    cancel_check: Callable[[], bool] | None = None,
) -> VisualEvidenceSummary:
    """Run ``evidence.screenshot_cmd`` in isolated Workshops at base and candidate."""
    command = config.evidence.screenshot_cmd
    if not command:
        raise VisualEvidenceError("evidence.screenshot_cmd is not configured")
    for label, sha in (("base_sha", base_sha), ("candidate_sha", candidate_sha)):
        if not isinstance(sha, str) or _FULL_SHA.fullmatch(sha) is None:
            raise VisualEvidenceError(f"visual evidence requires a full {label}")

    runtime = _evidence_runtime_dir(repo_root, task_id)
    try:
        runtime.ensure(create=True)
    except RuntimePathError as exc:
        raise VisualEvidenceError(
            f"cannot prepare visual evidence directory: {exc}"
        ) from exc

    before_target = runtime.path / "before"
    after_target = runtime.path / "after"

    try:
        with tempfile.TemporaryDirectory(prefix="machinist-evidence-") as folder:
            temporary = Path(folder).resolve()
            settings = config.workspace.model_copy(
                update={
                    "root": temporary / "workshops",
                    "strategy": WorkspaceStrategy.CLONE,
                }
            )
            workspace = LocalWorkspace(repo_root, settings)
            workspace.cancel_check = cancel_check

            staged: dict[str, Path] = {}
            for stage, sha in (("before", base_sha), ("after", candidate_sha)):
                _check_cancelled(cancel_check, f"before {stage} visual evidence")
                workshop_path = workspace.provision(
                    f"evidence-{task_id.lower()}-{stage}",
                    f"{settings.branch_prefix}evidence-{task_id.lower()}-{stage}",
                    sha,
                )
                before_state = workspace.capture_harness_state(workshop_path)
                stage_out = temporary / f"out-{stage}"
                stage_out.mkdir(mode=0o700, parents=True, exist_ok=True)
                _run_screenshot_command(
                    command,
                    cwd=workshop_path,
                    output_dir=stage_out,
                    stage=stage,
                    sha=sha,
                    timeout_seconds=config.evidence.timeout_seconds,
                    runner=runner,
                    cancel_check=cancel_check,
                )
                workspace.assert_harness_state(
                    workshop_path, before_state, read_only=False
                )
                staged[stage] = stage_out

            before_files = _install_stage_outputs(staged["before"], before_target)
            after_files = _install_stage_outputs(staged["after"], after_target)
    except (WorkspaceError, RuntimePathError, OSError) as exc:
        raise VisualEvidenceError(f"visual evidence capture failed: {exc}") from exc

    before_set = set(before_files)
    after_set = set(after_files)
    summary = VisualEvidenceSummary(
        base_sha=base_sha,
        candidate_sha=candidate_sha,
        command=command,
        before_dir=str(before_target),
        after_dir=str(after_target),
        before_files=before_files,
        after_files=after_files,
        paired_files=tuple(sorted(before_set & after_set)),
        before_only=tuple(sorted(before_set - after_set)),
        after_only=tuple(sorted(after_set - before_set)),
        captured_at=datetime.now(UTC).isoformat(),
    )
    try:
        encoded = (
            json.dumps(
                summary.as_dict(),
                indent=2,
                ensure_ascii=False,
                sort_keys=True,
                allow_nan=False,
            )
            + "\n"
        )
        atomic_write_text_file(runtime.path / "manifest.json", encoded)
    except (RuntimePathError, OSError, ValueError) as exc:
        raise VisualEvidenceError(
            f"cannot write visual evidence manifest: {exc}"
        ) from exc
    return summary


def snapshot_visual_evidence(repo_root: Path, task_id: str) -> dict[str, str]:
    """Hash every regular file in ``evidence/{before,after}`` for read-only checks."""
    runtime = _evidence_runtime_dir(repo_root, task_id)
    try:
        runtime.ensure(create=False)
    except RuntimePathError as exc:
        raise VisualEvidenceError(
            f"cannot inspect visual evidence directory: {exc}"
        ) from exc

    digests: dict[str, str] = {}
    for stage in ("before", "after"):
        stage_dir = runtime.path / stage
        if not stage_dir.exists():
            continue
        if stage_dir.is_symlink() or not stage_dir.is_dir():
            raise VisualEvidenceError(
                f"visual evidence path {stage_dir} must be a regular directory"
            )
        for rel_path, full_path in _collect_stage_files(stage_dir):
            digest = hashlib.sha256(full_path.read_bytes()).hexdigest()
            digests[f"{stage}/{rel_path}"] = digest
    return digests


def load_visual_evidence(repo_root: Path, task_id: str) -> dict[str, Any] | None:
    """Read captured visual-evidence metadata without creating directories."""
    try:
        runtime = _evidence_runtime_dir(repo_root, task_id)
        runtime.ensure(create=False)
    except (VisualEvidenceError, RuntimePathError):
        return None
    manifest_path = runtime.path / "manifest.json"
    if regular_file_exists(manifest_path):
        try:
            parsed = json.loads(
                read_text_file(manifest_path, max_bytes=_MAX_MANIFEST_BYTES)
            )
        except (RuntimePathError, ValueError, UnicodeError):
            return None
        if isinstance(parsed, dict):
            return parsed

    before_dir = runtime.path / "before"
    after_dir = runtime.path / "after"
    if not before_dir.is_dir() and not after_dir.is_dir():
        return None
    try:
        before_files = (
            tuple(rel for rel, _ in _collect_stage_files(before_dir))
            if before_dir.is_dir()
            else ()
        )
        after_files = (
            tuple(rel for rel, _ in _collect_stage_files(after_dir))
            if after_dir.is_dir()
            else ()
        )
    except VisualEvidenceError:
        return None
    if not before_files and not after_files:
        return None
    before_set = set(before_files)
    after_set = set(after_files)
    return {
        "schema_version": 1,
        "before_dir": str(before_dir),
        "after_dir": str(after_dir),
        "before_files": list(before_files),
        "after_files": list(after_files),
        "paired_files": sorted(before_set & after_set),
        "before_only": sorted(before_set - after_set),
        "after_only": sorted(after_set - before_set),
    }


def format_review_visual_evidence_section(
    summary: VisualEvidenceSummary | Mapping[str, Any],
) -> str:
    """Build the read-only visual-evidence block added to the local Review prompt."""
    data = summary.as_dict() if isinstance(summary, VisualEvidenceSummary) else summary
    before_dir = data.get("before_dir") or ""
    after_dir = data.get("after_dir") or ""
    paired = list(data.get("paired_files") or ())
    before_only = list(data.get("before_only") or ())
    after_only = list(data.get("after_only") or ())

    lines = [
        "## Visual Evidence (Read-Only)",
        "",
        "The controller deterministically captured before/after visual artifacts "
        "in isolated Workshops. Both directories are strictly read-only; inspect "
        "them to verify `(verify: screenshot)` acceptance criteria and never "
        "modify them.",
        f"- Before (`base_sha`): `{before_dir}`",
        f"- After (`candidate_sha`): `{after_dir}`",
    ]
    if paired:
        lines.append("- Paired artifacts:")
        for name in paired:
            lines.append(f"  - `{name}` (`before/{name}` vs `after/{name}`)")
    if before_only:
        lines.append("- Before-only artifacts:")
        for name in before_only:
            lines.append(f"  - `before/{name}`")
    if after_only:
        lines.append("- After-only artifacts:")
        for name in after_only:
            lines.append(f"  - `after/{name}`")
    if not paired and not before_only and not after_only:
        lines.append("- No files were written by `evidence.screenshot_cmd`.")
    return "\n".join(lines) + "\n"


def probe_screenshot_command(
    config: MachinistConfig,
    root: Path,
    which: Callable[[str], str | None],
) -> DoctorCheck | None:
    """Verify configured ``evidence.screenshot_cmd`` has an executable entry point."""
    command = config.evidence.screenshot_cmd
    if command is None:
        return None
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        return DoctorCheck(
            CheckLevel.FAIL,
            "visual evidence",
            f"invalid evidence.screenshot_cmd syntax: {command}",
        )
    executable = next(
        (word for word in words if "=" not in word or word.startswith(("/", "./"))),
        None,
    )
    if executable is None:
        return DoctorCheck(
            CheckLevel.FAIL,
            "visual evidence",
            f"evidence.screenshot_cmd has no executable entry point: {command}",
        )
    if executable in _SHELL_BUILTINS:
        return DoctorCheck(
            CheckLevel.PASS,
            "visual evidence",
            f"evidence.screenshot_cmd configured ({command})",
        )
    if "/" in executable:
        candidate = Path(executable)
        if not candidate.is_absolute():
            candidate = root / candidate
        available = candidate.is_file() and os.access(candidate, os.X_OK)
        resolved = str(candidate) if available else None
    else:
        try:
            resolved = which(executable)
        except Exception:  # noqa: BLE001 - diagnostics aggregate PATH failures
            resolved = None
        available = resolved is not None
    if not available:
        return DoctorCheck(
            CheckLevel.FAIL,
            "visual evidence",
            f"evidence.screenshot_cmd executable '{executable}' is not available",
        )
    return DoctorCheck(
        CheckLevel.PASS,
        "visual evidence",
        f"evidence.screenshot_cmd executable resolved at {resolved}",
    )


def _evidence_runtime_dir(repo_root: Path, task_id: str) -> RuntimeDirectory:
    raw_root = Path(repo_root).expanduser().absolute()
    try:
        return RuntimeDirectory.bind(
            raw_root / ".machinist/runs/local" / task_id / "evidence",
            repo_root=raw_root,
        )
    except (RuntimePathError, OSError, ValueError) as exc:
        raise VisualEvidenceError(
            f"unsafe visual evidence directory for {task_id}: {exc}"
        ) from exc


def _run_screenshot_command(
    command: str,
    *,
    cwd: Path,
    output_dir: Path,
    stage: str,
    sha: str,
    timeout_seconds: int,
    runner: Callable[..., Any],
    cancel_check: Callable[[], bool] | None,
) -> None:
    rendered = command.replace("{output_dir}", shlex.quote(str(output_dir)))
    env = credential_reduced_environment()
    env.update(
        {
            "MACHINIST_EVIDENCE_OUTPUT_DIR": str(output_dir),
            "MACHINIST_EVIDENCE_STAGE": stage,
            "MACHINIST_EVIDENCE_SHA": sha,
        }
    )
    selected_runner = run_supervised if runner is subprocess.run else runner
    kwargs: dict[str, Any] = {
        "cwd": cwd,
        "timeout": timeout_seconds,
        "capture_output": True,
        "text": True,
        "env": env,
    }
    if selected_runner is run_supervised:
        kwargs["cancel_check"] = cancel_check
    try:
        result = selected_runner(["/bin/sh", "-c", rendered], **kwargs)
    except subprocess.TimeoutExpired as exc:
        raise VisualEvidenceError(
            f"visual evidence ({stage}) timed out after {timeout_seconds}s"
        ) from exc
    except ProcessCancelledError as exc:
        raise VisualEvidenceError(f"visual evidence ({stage}) was cancelled") from exc
    except (
        ProcessOutputLimitError,
        ProcessStartError,
        ProcessStragglerError,
        OSError,
    ) as exc:
        raise VisualEvidenceError(
            f"visual evidence ({stage}) could not run: {sanitize_diagnostic(str(exc))}"
        ) from exc
    if result.returncode != 0:
        detail = sanitize_diagnostic(
            (result.stderr or result.stdout or "").strip(), limit=1_000
        )
        suffix = f": {detail}" if detail else ""
        raise VisualEvidenceError(
            f"visual evidence ({stage}) exited with code {result.returncode}{suffix}"
        )


def _install_stage_outputs(source_dir: Path, target_dir: Path) -> tuple[str, ...]:
    collected = _collect_stage_files(source_dir)
    if target_dir.is_symlink():
        raise VisualEvidenceError(
            f"visual evidence target {target_dir} cannot be a symlink"
        )
    if target_dir.exists():
        _remove_stage_tree(target_dir)
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

    relative_names: list[str] = []
    for rel_posix, src_file in collected:
        dest = target_dir / rel_posix
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(src_file, dest)
        os.chmod(dest, 0o444)
        relative_names.append(rel_posix)
    return tuple(relative_names)


def _remove_stage_tree(root: Path) -> None:
    for current_root, _dirs, files in os.walk(root):
        os.chmod(current_root, 0o700)
        for name in files:
            candidate = Path(current_root) / name
            if not candidate.is_symlink():
                os.chmod(candidate, 0o600)
    shutil.rmtree(root)


def _collect_stage_files(stage_dir: Path) -> list[tuple[str, Path]]:
    results: list[tuple[str, Path]] = []
    total_bytes = 0
    for current_root, dirs, files in os.walk(stage_dir, followlinks=False):
        dirs.sort()
        files.sort()
        current_path = Path(current_root)
        for dirname in dirs:
            candidate_dir = current_path / dirname
            if candidate_dir.is_symlink():
                raise VisualEvidenceError(
                    f"visual evidence output must not contain symlinks ({dirname})"
                )
        for filename in files:
            candidate = current_path / filename
            info = os.lstat(candidate)
            if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
                raise VisualEvidenceError(
                    f"visual evidence output must contain regular files only ({filename})"
                )
            if info.st_size > _MAX_FILE_BYTES:
                raise VisualEvidenceError(
                    f"visual evidence file {filename} exceeds {_MAX_FILE_BYTES} bytes"
                )
            total_bytes += info.st_size
            if total_bytes > _MAX_TOTAL_BYTES:
                raise VisualEvidenceError(
                    f"visual evidence output exceeds {_MAX_TOTAL_BYTES} total bytes"
                )
            rel = candidate.relative_to(stage_dir).as_posix()
            results.append((rel, candidate))
            if len(results) > _MAX_EVIDENCE_FILES:
                raise VisualEvidenceError(
                    f"visual evidence output exceeds {_MAX_EVIDENCE_FILES} files"
                )
    return results


def _check_cancelled(check: Callable[[], bool] | None, stage: str) -> None:
    if check is not None and check():
        raise VisualEvidenceError(f"visual evidence cancelled {stage}")
