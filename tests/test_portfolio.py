"""Atomic multi-repository registry and read-only local status."""

import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest

from machinist.lifecycle import Phase, TaskLifecycle
from machinist.portfolio import (
    CorruptPortfolioError,
    PortfolioError,
    PortfolioRegistry,
    collect_local_status,
)


def _git_repository(path):
    subprocess.run(
        ["git", "init", "-q", "-b", "main", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    return path.resolve()


def test_add_resolves_nested_path_to_git_root_and_deduplicates(tmp_path):
    repository = _git_repository(tmp_path / "project")
    nested = repository / "src" / "nested"
    nested.mkdir(parents=True)
    registry_path = tmp_path / "state" / "portfolio.json"
    registry = PortfolioRegistry(registry_path)

    assert registry.add(nested) == repository
    assert registry.add(repository) == repository
    assert registry.list() == (repository,)
    assert json.loads(registry_path.read_text()) == {
        "schema_version": 1,
        "repositories": [str(repository)],
    }
    assert registry_path.stat().st_mode & 0o777 == 0o600
    assert not list(registry_path.parent.glob(".portfolio.json.*.tmp"))


def test_list_missing_registry_is_read_only(tmp_path):
    path = tmp_path / "absent" / "portfolio.json"

    assert PortfolioRegistry(path).list() == ()
    assert not path.parent.exists()


def test_remove_accepts_nested_checkout_and_stale_exact_root(tmp_path):
    first = _git_repository(tmp_path / "z-project")
    second = _git_repository(tmp_path / "a-project")
    child = first / "child"
    child.mkdir()
    registry = PortfolioRegistry(tmp_path / "portfolio.json")
    registry.add(first)
    registry.add(second)

    assert registry.list() == (second, first)
    assert registry.remove(child) is True
    second.rename(tmp_path / "moved")
    assert registry.remove(second) is True
    assert registry.remove(first) is False
    assert registry.list() == ()


@pytest.mark.parametrize(
    "payload",
    [
        "{not-json}",
        '{"schema_version":99,"repositories":[]}',
        '{"schema_version":1,"repositories":["relative"]}',
        '{"schema_version":1,"repositories":["/tmp/a","/tmp/a"]}',
        '{"schema_version":1,"repositories":["/tmp/z","/tmp/a"]}',
    ],
)
def test_corrupt_registry_fails_closed_without_overwrite(tmp_path, payload):
    path = tmp_path / "portfolio.json"
    path.write_text(payload)
    repository = _git_repository(tmp_path / "project")
    registry = PortfolioRegistry(path)

    with pytest.raises(CorruptPortfolioError):
        registry.list()
    with pytest.raises(CorruptPortfolioError):
        registry.add(repository)
    assert path.read_text() == payload


def test_failed_atomic_replace_preserves_previous_registry(tmp_path, monkeypatch):
    first = _git_repository(tmp_path / "first")
    second = _git_repository(tmp_path / "second")
    path = tmp_path / "portfolio.json"
    registry = PortfolioRegistry(path)
    registry.add(first)
    before = path.read_bytes()

    def fail_replace(source, target):
        raise OSError("disk unavailable")

    monkeypatch.setattr("machinist.portfolio.os.replace", fail_replace)
    with pytest.raises(PortfolioError, match="disk unavailable"):
        registry.add(second)

    assert path.read_bytes() == before
    assert not list(tmp_path.glob(".portfolio.json.*.tmp"))


def test_concurrent_registry_additions_do_not_lose_updates(tmp_path):
    roots = []
    for index in range(12):
        root = tmp_path / f"project-{index:02d}"
        root.mkdir()
        roots.append(root.resolve())
    registry = PortfolioRegistry(
        tmp_path / "portfolio.json",
        git_root_loader=lambda path: path,
    )

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(registry.add, roots))

    assert registry.list() == tuple(sorted(roots, key=str))


def test_default_status_reads_lifecycle_without_mutating_repository(tmp_path):
    repository = _git_repository(tmp_path / "project")
    lifecycle = TaskLifecycle(repository / ".machinist" / "runs")
    lifecycle.run(7, Phase.SPEC, lambda claim: None)
    registry = PortfolioRegistry(tmp_path / "portfolio.json")
    registry.add(repository)
    before = {
        path.relative_to(repository): path.stat().st_mtime_ns
        for path in repository.rglob("*")
        if path.is_file()
    }

    (status,) = collect_local_status(registry)
    payload = status.to_dict()

    assert status.ok
    assert payload["report"]["current"][0]["issue"] == 7
    after = {
        path.relative_to(repository): path.stat().st_mtime_ns
        for path in repository.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_injected_status_loader_isolates_repository_failures(tmp_path):
    first = (tmp_path / "first").resolve()
    second = (tmp_path / "second").resolve()
    first.mkdir()
    second.mkdir()
    roots = {first, second}
    registry = PortfolioRegistry(
        tmp_path / "portfolio.json",
        git_root_loader=lambda path: next(
            root for root in roots if root == path.resolve()
        ),
    )
    registry.add(second)
    registry.add(first)

    def loader(path):
        if path == first:
            return {"tasks": 2}
        raise RuntimeError("local state unavailable")

    statuses = collect_local_status(registry, loader=loader)

    assert [status.path for status in statuses] == [first, second]
    assert statuses[0].to_dict()["report"] == {"tasks": 2}
    assert statuses[1].to_dict()["error"] == {
        "type": "RuntimeError",
        "message": "local state unavailable",
    }


def test_default_status_reports_missing_registered_repository_without_creating_it(
    tmp_path,
):
    missing = (tmp_path / "missing").resolve()
    path = tmp_path / "portfolio.json"
    path.write_text(
        json.dumps({"schema_version": 1, "repositories": [str(missing)]}) + "\n"
    )

    (status,) = collect_local_status(PortfolioRegistry(path))

    assert not status.ok
    assert status.error_type == "PortfolioError"
    assert not missing.exists()


def test_git_root_probe_is_bounded(tmp_path):
    repository = tmp_path / "project"
    repository.mkdir()
    calls = []

    def runner(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, f"{repository}\n", "")

    registry = PortfolioRegistry(tmp_path / "portfolio.json", runner=runner)

    assert registry.add(repository) == repository.resolve()
    assert calls[0][1]["timeout"] == 10


def _git_repo_with_commit(path):
    repository = _git_repository(path)
    for key, value in (
        ("user.name", "Test Operator"),
        ("user.email", "test@example.invalid"),
        ("user.useConfigOnly", "true"),
        ("maintenance.auto", "false"),
    ):
        subprocess.run(["git", "-C", str(repository), "config", key, value], check=True)
    (repository / "README.md").write_text("seed\n")
    subprocess.run(["git", "-C", str(repository), "add", "README.md"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-q", "-m", "init"], check=True
    )
    head = subprocess.run(
        ["git", "-C", str(repository), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return repository, head


def test_default_status_reads_local_tasks_without_mutating_repository(tmp_path):
    from machinist.local_tasks import LocalTaskStore

    repository, head = _git_repo_with_commit(tmp_path / "project")
    workshops = tmp_path / "workshops"
    config_path = repository / ".machinist" / "runs" / "local" / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        "version: 1\n"
        "harness:\n"
        "  name: codex\n"
        "tests:\n"
        "  command: pytest\n"
        "workspace:\n"
        f"  root: {workshops}\n"
        "review:\n"
        "  enabled: true\n"
        "github:\n"
        "  spec_source: local\n"
        "  manage_workflows: false\n"
    )
    LocalTaskStore(repository).create(
        "Read-only check",
        "Ensure portfolio does not mutate.",
        base_branch="main",
        base_sha=head,
        branch_prefix="machinist/",
    )
    registry = PortfolioRegistry(tmp_path / "portfolio.json")
    registry.add(repository)
    before = {
        path.relative_to(repository): path.stat().st_mtime_ns
        for path in repository.rglob("*")
        if path.is_file()
    }

    (status,) = collect_local_status(registry)
    payload = status.to_dict()

    assert status.ok
    assert payload["error"] is None
    assert payload["local_configured"] is True
    assert payload["local_error"] is None
    assert payload["local_tasks"][0]["id"] == "T1"
    assert payload["local_tasks"][0]["title"] == "Read-only check"
    after = {
        path.relative_to(repository): path.stat().st_mtime_ns
        for path in repository.rglob("*")
        if path.is_file()
    }
    assert after == before


def test_default_status_preserves_local_tasks_when_legacy_loader_fails(tmp_path):
    from machinist.local_tasks import LocalTaskStore

    repository, head = _git_repo_with_commit(tmp_path / "project")
    workshops = tmp_path / "workshops"
    config_path = repository / ".machinist" / "runs" / "local" / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        "version: 1\n"
        "harness:\n"
        "  name: codex\n"
        "tests:\n"
        "  command: pytest\n"
        "workspace:\n"
        f"  root: {workshops}\n"
        "review:\n"
        "  enabled: true\n"
        "github:\n"
        "  spec_source: local\n"
        "  manage_workflows: false\n"
    )
    LocalTaskStore(repository).create(
        "Still visible",
        "Visible despite legacy failure.",
        base_branch="main",
        base_sha=head,
        branch_prefix="machinist/",
    )
    registry = PortfolioRegistry(tmp_path / "portfolio.json")
    registry.add(repository)

    def fail_legacy(path):
        raise RuntimeError("legacy runs corrupt")

    (status,) = collect_local_status(registry, loader=fail_legacy)
    payload = status.to_dict()

    assert not status.ok
    assert payload["error"] == {
        "type": "RuntimeError",
        "message": "legacy runs corrupt",
    }
    assert payload["local_configured"] is True
    assert payload["local_error"] is None
    assert payload["local_tasks"][0]["id"] == "T1"


def test_portfolio_status_includes_abandoned_local_task_in_snapshot(tmp_path):
    from machinist.local_tasks import LocalTaskStore

    repository, head = _git_repo_with_commit(tmp_path / "project")
    workshops = tmp_path / "workshops"
    config_path = repository / ".machinist" / "runs" / "local" / "config.yaml"
    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(
        "version: 1\n"
        "harness:\n"
        "  name: codex\n"
        "tests:\n"
        "  command: pytest\n"
        "workspace:\n"
        f"  root: {workshops}\n"
        "review:\n"
        "  enabled: true\n"
        "github:\n"
        "  spec_source: local\n"
        "  manage_workflows: false\n"
    )
    store = LocalTaskStore(repository)
    task = store.create(
        "Abandoned work",
        "Superseded task.",
        base_branch="main",
        base_sha=head,
        branch_prefix="machinist/",
    )
    store.update(
        task,
        abandoned={
            "abandoned_at": "2026-12-22T20:00:00+00:00",
            "previous_state": "awaiting approval",
            "reason": "Superseded",
        },
    )
    registry = PortfolioRegistry(tmp_path / "portfolio.json")
    registry.add(repository)

    (status,) = collect_local_status(registry)
    payload = status.to_dict()
    assert payload["local_tasks"][0]["id"] == "T1"
    assert payload["local_tasks"][0]["state"] == "abandoned"
