"""Ownership ratchets: module boundaries the suite enforces mechanically.

Each allowlist below is exact.  A module that starts building `gh`, `glab`, or
`git` command lines, spawning processes, or calling a Phase entry point fails
here until the list changes in the same commit, and a module that stops doing
so must leave the list.  Shrink these lists when you can; grow them only with
a reason a reviewer can read in the diff.
"""

import ast
import subprocess
from collections import defaultdict
from pathlib import Path

import pytest

from machinist.harness import _BUILTINS

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SOURCE_ROOT = _REPO_ROOT / "src" / "machinist"

# `GitHubClient` owns `gh`; the other entries are diagnostics, printed
# copy-paste commands, and one credential-helper probe.
_GH_ARGV_MODULES = {"cli.py", "doctor.py", "github.py", "workspace.py"}
_GLAB_ARGV_MODULES = {"gitlab.py", "local_workspace.py"}
# `Workspace` and `LocalWorkspace` build Git commands through helpers; these
# modules additionally spell a literal `["git", ...]` argv for read-only
# probes.  New Git behavior belongs in the Workshop modules.
_GIT_ARGV_LITERAL_MODULES = {
    "cli.py",
    "doctor.py",
    "local_inspection.py",
    "local_workflow.py",
    "onboarding.py",
    "portfolio.py",
}
_SUBPROCESS_MODULES = {
    "cli.py",
    "doctor.py",
    "forge.py",
    "github.py",
    "gitlab.py",
    "harness/__init__.py",
    "harness/base.py",
    "harness/claude_code.py",
    "harness/codex.py",
    "harness/opencode.py",
    "harness/pi.py",
    "local_doctor.py",
    "local_workspace.py",
    "notify.py",
    "onboarding.py",
    "phases/execute.py",
    "phases/local.py",
    "portfolio.py",
    "process.py",
    "rehearsal.py",
    "service.py",
    "verification.py",
    "workspace.py",
}
# `TaskDispatcher` constructs every claimed Task Run.  `cli.py` imports the
# legacy entry points only to inject them into the dispatcher.
_PHASE_ENTRY_POINT_IMPORTERS = {
    "preview_spec_phase": {"cli.py", "dispatch.py"},
    "run_spec_phase": {"cli.py", "dispatch.py"},
    "run_execute_phase": {"cli.py", "dispatch.py"},
    "run_review_phase": {"cli.py", "dispatch.py"},
    "run_local_spec": {"dispatch.py"},
    "run_local_execute": {"dispatch.py"},
    "run_local_review": {"dispatch.py"},
}
# An adapter is an argv profile, not a subsystem.  Shared mechanics belong in
# `harness/base.py`.
_ADAPTER_LINE_LIMIT = 100


def _modules() -> dict[str, ast.Module]:
    return {
        path.relative_to(_SOURCE_ROOT).as_posix(): ast.parse(path.read_text())
        for path in sorted(_SOURCE_ROOT.rglob("*.py"))
    }


def _argv_literal_modules(executable: str) -> set[str]:
    found = set()
    for name, tree in _modules().items():
        for node in ast.walk(tree):
            if (
                isinstance(node, (ast.List, ast.Tuple))
                and len(node.elts) > 1
                and isinstance(node.elts[0], ast.Constant)
                and node.elts[0].value == executable
            ):
                found.add(name)
    return found


def _importers(module_prefix: str) -> dict[str, set[str]]:
    """Map each name imported from `module_prefix` to the modules importing it."""
    importers: dict[str, set[str]] = defaultdict(set)
    for name, tree in _modules().items():
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name == module_prefix:
                        importers[module_prefix].add(name)
            elif (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.startswith(module_prefix)
            ):
                importers[module_prefix].add(name)
                for alias in node.names:
                    importers[alias.name].add(name)
    return importers


@pytest.mark.parametrize(
    ("executable", "allowed"),
    [
        ("gh", _GH_ARGV_MODULES),
        ("glab", _GLAB_ARGV_MODULES),
        ("git", _GIT_ARGV_LITERAL_MODULES),
    ],
)
def test_forge_and_git_command_lines_stay_in_their_owning_modules(executable, allowed):
    assert _argv_literal_modules(executable) == allowed


def test_only_listed_modules_spawn_processes():
    assert _importers("subprocess")["subprocess"] == _SUBPROCESS_MODULES


def test_phase_entry_points_are_reached_only_through_the_dispatcher():
    importers = _importers("machinist.phases")
    actual = {name: importers.get(name, set()) for name in _PHASE_ENTRY_POINT_IMPORTERS}
    assert actual == _PHASE_ENTRY_POINT_IMPORTERS


@pytest.mark.parametrize("name", sorted(_BUILTINS))
def test_builtin_adapter_stays_small_tested_and_documented(name):
    source = Path(_modules_file(_BUILTINS[name]))
    assert len(source.read_text().splitlines()) <= _ADAPTER_LINE_LIMIT, source
    assert f'"{name}"' in (_REPO_ROOT / "tests/test_harness.py").read_text()
    assert f"`{name}`" in (_REPO_ROOT / "docs/harnesses.md").read_text()


def _modules_file(cls: type) -> str:
    import inspect

    return inspect.getsourcefile(cls) or ""


def test_runtime_state_and_workshops_are_never_tracked():
    if not (_REPO_ROOT / ".git").exists():
        pytest.skip("repository-only test (no Git metadata in an sdist)")
    tracked = subprocess.run(
        ["git", "ls-files", "-z", "--", ".machinist/runs", ".machinist/workspaces"],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert tracked == ""


def test_pull_request_target_workflows_never_check_out_code():
    # `pull_request_target` runs with repository secrets, so a workflow using
    # it must never fetch or execute pull-request code.
    workflows = [
        *(_REPO_ROOT / ".github" / "workflows").glob("*.yml"),
        *(_SOURCE_ROOT / "templates" / "github").glob("*.yml"),
    ]
    privileged = [
        path for path in workflows if "pull_request_target" in path.read_text()
    ]
    assert privileged, "expected the managed approval workflow"
    for path in privileged:
        assert "actions/checkout" not in path.read_text(), path


def test_docs_never_claim_a_harness_has_no_git_access():
    if not (_REPO_ROOT / "docs").exists():
        pytest.skip("repository-only test (paths absent from sdist)")
    # The trust model is credential reduction and detection, not isolation.
    # Its one normative sentence may quote the claim in order to forbid it.
    pages = [
        _REPO_ROOT / "README.md",
        _REPO_ROOT / "SECURITY.md",
        *(_REPO_ROOT / "docs").glob("*.md"),
        *(_REPO_ROOT / "docs").glob("*.html"),
    ]
    claims = [
        (path.name, line.strip())
        for path in pages
        for line in path.read_text().splitlines()
        if "no git access" in line.lower()
    ]
    assert [name for name, _ in claims] == ["trust-model.md"], claims
    assert "must not claim" in claims[0][1]
