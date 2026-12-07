"""Deterministic blast-radius and protected-path risk evaluation.

All tripwires are evaluated purely in Python from Git diff statistics and the
repository's configured ``risk_policy``. ``machinist.yaml`` and
``.machinist/**`` are always enforced as immutable built-in protected paths so
a Task can never silently weaken its own guardrails.
"""

from __future__ import annotations

import fnmatch
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from machinist.config import IMMUTABLE_PROTECTED_PATHS, RiskPolicyConfig
from machinist.workspace import Workspace

if TYPE_CHECKING:
    from machinist.local_workspace import LocalWorkspace

RiskTier = Literal["standard", "elevated"]
_EXCLUDED_RUNTIME_PREFIXES: tuple[str, ...] = (".machinist/runs/",)


@dataclass(frozen=True)
class NumstatEntry:
    path: str
    insertions: int
    deletions: int
    binary: bool = False


@dataclass(frozen=True)
class RiskEvaluation:
    schema_version: int
    tier: RiskTier
    diff_lines: int
    files_changed: int
    tripwires: tuple[dict[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "tier": self.tier,
            "diff_lines": self.diff_lines,
            "files_changed": self.files_changed,
            "tripwires": [dict(item) for item in self.tripwires],
        }


def match_protected_path(relative_path: str, pattern: str) -> bool:
    """Match a POSIX relative path against a glob supporting ``**`` segments."""
    clean_path = relative_path.strip("/")
    if clean_path.startswith("./"):
        clean_path = clean_path[2:]
    clean_pattern = pattern.strip("/")
    if not clean_path or not clean_pattern:
        return False
    return _match_segments(
        tuple(clean_path.split("/")), tuple(clean_pattern.split("/"))
    )


@lru_cache(maxsize=4096)
def _match_segments(
    path_parts: tuple[str, ...], pattern_parts: tuple[str, ...]
) -> bool:
    n, m = len(path_parts), len(pattern_parts)
    dp = [[False] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = True
    for j in range(1, m + 1):
        if pattern_parts[j - 1] == "**":
            dp[0][j] = dp[0][j - 1]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            pat = pattern_parts[j - 1]
            if pat == "**":
                dp[i][j] = dp[i][j - 1] or dp[i - 1][j]
            elif fnmatch.fnmatchcase(path_parts[i - 1], pat):
                dp[i][j] = dp[i - 1][j - 1]
    return dp[n][m]


def parse_numstat_z(output: str) -> tuple[NumstatEntry, ...]:
    """Parse ``git diff --numstat -z --no-renames`` output safely."""
    entries: list[NumstatEntry] = []
    for record in output.split("\0"):
        if not record:
            continue
        parts = record.split("\t", 2)
        if len(parts) != 3:
            continue
        ins_raw, del_raw, path = parts
        if not path:
            continue
        if ins_raw == "-" or del_raw == "-":
            entries.append(
                NumstatEntry(path=path, insertions=0, deletions=0, binary=True)
            )
        else:
            entries.append(
                NumstatEntry(
                    path=path,
                    insertions=int(ins_raw),
                    deletions=int(del_raw),
                    binary=False,
                )
            )
    return tuple(entries)


def evaluate_risk(
    entries: Sequence[NumstatEntry],
    policy: RiskPolicyConfig,
    *,
    excluded_paths: Collection[str] = (),
    excluded_prefixes: Sequence[str] = _EXCLUDED_RUNTIME_PREFIXES,
) -> RiskEvaluation:
    """Compute deterministic ``standard``/``elevated`` risk tier and tripwires."""
    excluded = frozenset(excluded_paths)
    included = tuple(
        entry
        for entry in entries
        if entry.path not in excluded
        and not any(entry.path.startswith(prefix) for prefix in excluded_prefixes)
    )
    diff_lines = sum(entry.insertions + entry.deletions for entry in included)
    files_changed = len(included)
    patterns = list(policy.protected_paths)
    for immutable in IMMUTABLE_PROTECTED_PATHS:
        if immutable not in patterns:
            patterns.append(immutable)

    tripwires: list[dict[str, Any]] = []
    for pattern in patterns:
        matches = sorted(
            entry.path
            for entry in included
            if match_protected_path(entry.path, pattern)
        )
        if matches:
            tripwires.append(
                {
                    "rule": "protected_path",
                    "pattern": pattern,
                    "matches": matches,
                }
            )
    if diff_lines > policy.max_diff_lines:
        tripwires.append(
            {
                "rule": "max_diff_lines",
                "limit": policy.max_diff_lines,
                "actual": diff_lines,
            }
        )
    if files_changed > policy.max_files_changed:
        tripwires.append(
            {
                "rule": "max_files_changed",
                "limit": policy.max_files_changed,
                "actual": files_changed,
            }
        )
    tier: RiskTier = "elevated" if tripwires else "standard"
    return RiskEvaluation(
        schema_version=1,
        tier=tier,
        diff_lines=diff_lines,
        files_changed=files_changed,
        tripwires=tuple(tripwires),
    )


def evaluate_git_risk(
    repo_root: Path,
    workspace: LocalWorkspace,
    *,
    base_sha: str,
    candidate_sha: str,
    policy: RiskPolicyConfig,
    spec_sha: str | None = None,
    task_spec_path: str | None = None,
) -> RiskEvaluation:
    """Inspect exact committed Git diff statistics under controller custody."""
    for sha in (base_sha, candidate_sha):
        workspace.resolve_commit(sha)
    git = Workspace(repo_root, workspace.config)
    raw = git._git(
        repo_root,
        "--no-optional-locks",
        "diff",
        "--no-ext-diff",
        "--no-textconv",
        "--no-renames",
        "--numstat",
        "-z",
        base_sha,
        candidate_sha,
        "--",
    )
    entries = parse_numstat_z(raw)

    # Exclude the Task's own controller-committed Spec file only when Execute
    # left it untouched between spec_sha and candidate_sha.
    excluded: list[str] = []
    if task_spec_path is not None:
        spec_modified = False
        if spec_sha is not None:
            workspace.resolve_commit(spec_sha)
            changed_after_spec = git._git(
                repo_root,
                "--no-optional-locks",
                "diff",
                "--no-ext-diff",
                "--no-textconv",
                "--name-only",
                "-z",
                spec_sha,
                candidate_sha,
                "--",
                task_spec_path,
            )
            spec_modified = bool(changed_after_spec.strip("\0"))
        if not spec_modified:
            excluded.append(task_spec_path)
    return evaluate_risk(entries, policy, excluded_paths=excluded)


def format_risk_banner(risk: Mapping[str, Any]) -> str:
    """Format the one-line risk banner for ``status``, ``inspect``, and ``integrate``."""
    tier = str(risk.get("tier", "standard")).upper()
    diff_lines = int(risk.get("diff_lines", 0))
    files_changed = int(risk.get("files_changed", 0))
    tripwires = risk.get("tripwires") or []
    line_noun = "line" if diff_lines == 1 else "lines"
    file_noun = "file" if files_changed == 1 else "files"
    if not tripwires:
        return (
            f"Risk: {tier} (0 tripwires, {diff_lines} {line_noun} "
            f"across {files_changed} {file_noun})"
        )
    parts: list[str] = []
    for item in tripwires:
        if not isinstance(item, Mapping):
            continue
        rule = item.get("rule")
        if rule == "protected_path":
            matches = item.get("matches") or []
            shown = ", ".join(str(path) for path in matches[:3])
            if len(matches) > 3:
                shown += f" +{len(matches) - 3} more"
            parts.append(f"protected_path [{shown}]")
        elif rule in {"max_diff_lines", "max_files_changed"}:
            parts.append(f"{rule} [{item.get('actual')} > {item.get('limit')}]")
        elif rule:
            parts.append(str(rule))
    noun = "tripwire" if len(tripwires) == 1 else "tripwires"
    return f"Risk: {tier} ({len(tripwires)} {noun}: {', '.join(parts)})"


def detect_starter_risk_policy(repo_root: Path) -> dict[str, Any]:
    """Build starter ``risk_policy`` defaults tailored to detected repo manifests."""
    root = Path(repo_root).resolve()
    protected: list[str] = [
        "machinist.yaml",
        ".machinist/**",
        ".github/workflows/**",
        ".gitlab-ci.yml",
        "**/migrations/**",
        "**/auth/**",
        "**/billing/**",
        "infra/**",
        "terraform/**",
    ]
    manifest_groups: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("pyproject.toml", ("pyproject.toml", "uv.lock")),
        ("requirements.txt", ("requirements.txt",)),
        ("poetry.lock", ("poetry.lock",)),
        ("package.json", ("package.json", "package-lock.json")),
        ("pnpm-lock.yaml", ("pnpm-lock.yaml",)),
        ("yarn.lock", ("yarn.lock",)),
        ("bun.lock", ("bun.lock",)),
        ("Cargo.toml", ("Cargo.toml", "Cargo.lock")),
        ("go.mod", ("go.mod", "go.sum")),
    )
    detected_any = False
    for trigger, patterns in manifest_groups:
        if (root / trigger).is_file():
            detected_any = True
            for pattern in patterns:
                if pattern not in protected:
                    protected.append(pattern)
    if not detected_any:
        for fallback in (
            "pyproject.toml",
            "uv.lock",
            "package.json",
            "package-lock.json",
            "Cargo.lock",
        ):
            if fallback not in protected:
                protected.append(fallback)
    return {
        "max_diff_lines": 400,
        "max_files_changed": 15,
        "require_elevated_ack": True,
        "protected_paths": protected,
    }
