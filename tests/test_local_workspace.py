"""Local Git custody and integration contracts against real repositories."""

import base64
import subprocess
from pathlib import Path

import pytest

from machinist.config import WorkspaceConfig, WorkspaceStrategy
from machinist.local_workspace import LocalWorkspace
from machinist.workspace import WorkspaceError


def git(path: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=path, capture_output=True, text=True, check=True
    ).stdout.strip()


@pytest.fixture
def local_repo(tmp_path):
    path = tmp_path / "repo"
    path.mkdir()
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.name", "Local Developer")
    git(path, "config", "user.email", "local@example.com")
    (path / "README.md").write_text("baseline\n")
    (path / ".gitignore").write_text("/.machinist/runs/\n")
    git(path, "add", "-A")
    git(path, "commit", "-qm", "baseline")
    return path


def workshop(local_repo, tmp_path, strategy=WorkspaceStrategy.WORKTREE):
    return LocalWorkspace(
        local_repo, WorkspaceConfig(root=tmp_path / "workshops", strategy=strategy)
    )


@pytest.mark.parametrize("strategy", list(WorkspaceStrategy))
def test_provision_uses_exact_local_commit_without_origin_or_controller_ref_changes(
    local_repo, tmp_path, strategy
):
    source = workshop(local_repo, tmp_path, strategy)
    base = git(local_repo, "rev-parse", "HEAD")
    refs = git(local_repo, "show-ref")

    path = source.provision("task-1", "agent/task-1", base)

    assert source.head_sha(path) == base
    assert git(path, "branch", "--show-current") == ""
    assert git(path, "remote") == ""
    assert git(local_repo, "show-ref") == refs
    assert source.git_custody(path)["repository_mode"] == "local"


@pytest.mark.parametrize("strategy", list(WorkspaceStrategy))
def test_commit_retains_candidate_with_cas_and_survives_workshop_cleanup(
    local_repo, tmp_path, strategy
):
    source = workshop(local_repo, tmp_path, strategy)
    base = source.resolve_commit("HEAD")
    path = source.provision("task-1", "agent/task-1", base)
    (path / "change.txt").write_text("implementation\n")
    source.commit_all(path, "feat: implement locally")

    candidate = source.retain_candidate(path, "agent/task-1", expected_sha=None)
    assert source.retain_candidate(path, "agent/task-1", expected_sha=None) == candidate
    assert source.resolve_commit("agent/task-1") == candidate
    source.cleanup(path, success=True)

    assert not path.exists()
    assert source.resolve_commit("agent/task-1") == candidate
    assert source.resolve_commit("main") == base


def test_candidate_cas_rejects_unexpected_existing_branch(local_repo, tmp_path):
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    (path / "change.txt").write_text("implementation\n")
    source.commit_all(path, "feat: implement locally")
    git(local_repo, "branch", "agent/task-1", base)

    with pytest.raises(WorkspaceError, match="candidate branch changed"):
        source.retain_candidate(path, "agent/task-1", expected_sha=None)
    assert source.resolve_commit("agent/task-1") == base


@pytest.mark.parametrize("tamper", ["head", "ref", "managed", "metadata"])
def test_harness_cannot_change_controller_owned_state(local_repo, tmp_path, tamper):
    source = workshop(local_repo, tmp_path)
    path = source.provision("task-1", "agent/task-1", source.resolve_commit())
    before = source.capture_harness_state(path)
    if tamper == "head":
        git(path, "commit", "--allow-empty", "-qm", "unauthorized")
    elif tamper == "ref":
        git(path, "branch", "harness-created")
    elif tamper == "managed":
        target = path / ".machinist/runs/hidden.json"
        target.parent.mkdir(parents=True)
        target.write_text("{}")
    else:
        git(path, "config", "core.fsmonitor", "evil-monitor")

    with pytest.raises(WorkspaceError):
        source.assert_harness_state(path, before)


def test_harness_edits_allowed_but_read_only_mutation_rejected(local_repo, tmp_path):
    source = workshop(local_repo, tmp_path)
    path = source.provision("task-1", "agent/task-1", source.resolve_commit())
    before = source.capture_harness_state(path)
    (path / "README.md").write_text("updated\n")

    source.assert_harness_state(path, before)
    with pytest.raises(WorkspaceError, match="read-only"):
        source.assert_harness_state(path, before, read_only=True)


def test_resume_authenticates_metadata_before_workshop_git(local_repo, tmp_path):
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    token = source.git_custody(path)
    (path / "README.md").write_text("retained operator change\n")
    resumed = workshop(local_repo, tmp_path)
    assert (
        resumed.resume(
            path, branch="agent/task-1", expected_sha=base, git_custody=token
        )
        == path
    )
    git(path, "config", "core.fsmonitor", "evil-monitor")
    calls = []
    resumed._workspace._runner = lambda *a, **k: calls.append((a, k))

    with pytest.raises(WorkspaceError, match="metadata changed"):
        resumed.resume(
            path, branch="agent/task-1", expected_sha=base, git_custody=token
        )
    assert calls == []


def candidate_fixture(local_repo, tmp_path):
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    (path / "README.md").write_text("implemented\n")
    source.commit_all(path, "feat: local candidate")
    candidate = source.retain_candidate(path, "agent/task-1", expected_sha=None)
    return source, base, candidate


def test_integrate_fast_forwards_exact_candidate_and_is_idempotent(
    local_repo, tmp_path
):
    source, base, candidate = candidate_fixture(local_repo, tmp_path)

    for _ in range(2):
        assert (
            source.integrate(
                "agent/task-1",
                base_branch="main",
                expected_base_sha=base,
                expected_candidate_sha=candidate,
            )
            == candidate
        )

    assert git(local_repo, "rev-parse", "HEAD") == candidate
    assert (local_repo / "README.md").read_text() == "implemented\n"
    assert git(local_repo, "status", "--porcelain") == ""


def test_integrate_rejects_dirty_checkout(local_repo, tmp_path):
    source, base, candidate = candidate_fixture(local_repo, tmp_path)
    (local_repo / "personal.txt").write_text("keep me\n")

    with pytest.raises(WorkspaceError, match="clean"):
        source.integrate(
            "agent/task-1",
            base_branch="main",
            expected_base_sha=base,
            expected_candidate_sha=candidate,
        )
    assert source.resolve_commit("main") == base
    assert (local_repo / "personal.txt").read_text() == "keep me\n"


def test_integrate_rejects_advanced_base(local_repo, tmp_path):
    source, base, candidate = candidate_fixture(local_repo, tmp_path)
    git(local_repo, "commit", "--allow-empty", "-qm", "parallel change")
    advanced = source.resolve_commit("main")

    with pytest.raises(WorkspaceError, match="base branch changed"):
        source.integrate(
            "agent/task-1",
            base_branch="main",
            expected_base_sha=base,
            expected_candidate_sha=candidate,
        )
    assert source.resolve_commit("main") == advanced


def test_integrate_reconciles_crash_after_ref_update(local_repo, tmp_path, monkeypatch):
    source, base, candidate = candidate_fixture(local_repo, tmp_path)
    checkout = source._checkout_candidate
    monkeypatch.setattr(source, "_checkout_candidate", lambda *args: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        source.integrate(
            "agent/task-1",
            base_branch="main",
            expected_base_sha=base,
            expected_candidate_sha=candidate,
        )
    assert source.resolve_commit("main") == candidate
    monkeypatch.setattr(source, "_checkout_candidate", checkout)

    source.integrate(
        "agent/task-1",
        base_branch="main",
        expected_base_sha=base,
        expected_candidate_sha=candidate,
    )
    assert git(local_repo, "status", "--porcelain") == ""
    assert (local_repo / "README.md").read_text() == "implemented\n"


def test_runtime_exclusion_is_local_idempotent_and_preserves_source(
    local_repo, tmp_path
):
    (local_repo / ".gitignore").write_text("*.cache\n")
    git(local_repo, "add", ".gitignore")
    git(local_repo, "commit", "-qm", "unconfigured runtime")
    source = workshop(local_repo, tmp_path)
    before_head = source.resolve_commit()

    source.ensure_runtime_ignored()
    source.ensure_runtime_ignored()
    runtime = local_repo / ".machinist/runs/local"
    runtime.mkdir(parents=True)
    (runtime / "config.yaml").write_text("mode: local\n")

    assert not source.has_changes(local_repo)
    assert source.resolve_commit() == before_head
    assert (local_repo / ".gitignore").read_text() == "*.cache\n"
    exclude = (local_repo / ".git/info/exclude").read_text()
    assert exclude.count("/.machinist/runs/") == 1


def test_runtime_exclusion_preflight_is_read_only_and_shared_with_setup(
    local_repo, tmp_path
):
    (local_repo / ".gitignore").write_text("*.cache\n")
    git(local_repo, "add", ".gitignore")
    git(local_repo, "commit", "-qm", "no runtime exclusion")
    source = workshop(local_repo, tmp_path)
    exclude = local_repo / ".git/info/exclude"
    before = exclude.read_bytes()

    assert source.runtime_exclusion_needs_update()
    assert exclude.read_bytes() == before
    assert not (local_repo / ".machinist").exists()
    source.ensure_runtime_ignored()
    assert not source.runtime_exclusion_needs_update()
    assert exclude.read_text().count("/.machinist/runs/") == 1


def test_read_at_commit_checks_size_and_mode_in_one_listing(
    local_repo, tmp_path, monkeypatch
):
    (local_repo / "link").symlink_to("README.md")
    git(local_repo, "add", "link")
    git(local_repo, "commit", "-qm", "add link")
    source = workshop(local_repo, tmp_path)
    sha = source.resolve_commit()
    commands = []
    run = source._workspace._run

    def record(cwd, *args, **kwargs):
        commands.append(args)
        return run(cwd, *args, **kwargs)

    monkeypatch.setattr(source._workspace, "_run", record)
    with pytest.raises(WorkspaceError, match="regular file"):
        source.read_at_commit(sha, "link", max_bytes=100)
    with pytest.raises(WorkspaceError, match="byte limit"):
        source.read_at_commit(sha, "README.md", max_bytes=2)
    assert not any(args[0] == "cat-file" for args in commands)


@pytest.mark.parametrize("old_git", [False, True])
def test_batched_specs_bound_each_blob_and_preserve_text(
    local_repo, tmp_path, monkeypatch, old_git
):
    specs = local_repo / ".machinist/specs"
    specs.mkdir(parents=True)
    git(local_repo, "config", "core.autocrlf", "false")
    expected = {1: "Café\r\nsecond line\r", 2: "no newline", 3: "abcd\x00ef\n"}
    for number, text in expected.items():
        (specs / f"task-{number}-spec.md").write_bytes(text.encode())
    (specs / "task-4-spec.md").symlink_to("task-1-spec.md")
    git(local_repo, "add", ".machinist/specs")
    git(local_repo, "commit", "-qm", "save plans")
    source = workshop(local_repo, tmp_path)
    sha = source.resolve_commit()
    run = source._workspace._run
    calls = []

    def trace(workspace, cwd, *args, **kwargs):
        calls.append(args)
        if old_git and args[0] == "cat-file" and args[1].startswith("--batch-check"):
            return subprocess.CompletedProcess(args, 128, "", "unknown format element")
        return run.__func__(workspace, cwd, *args, **kwargs)

    monkeypatch.setattr("machinist.local_workspace.Workspace._run", trace)
    requests = {n: sha for n in expected}
    assert source.read_task_specs(requests, max_bytes=40) == expected
    if not old_git and ("cat-file", "--batch") in calls:
        assert sum(args[0] == "cat-file" for args in calls) == 2
    with pytest.raises(WorkspaceError, match="exceeds"):
        source.read_task_specs(requests, max_bytes=12)
    with pytest.raises(WorkspaceError, match="regular file"):
        source.read_task_specs({1: sha, 4: sha}, max_bytes=40)
    with pytest.raises(WorkspaceError, match="regular file"):
        source.read_task_specs({1: sha, 5: sha}, max_bytes=40)


def test_branch_snapshot_checks_controller_custody(local_repo, tmp_path):
    source = workshop(local_repo, tmp_path)
    assert source.branch_shas(["main", "missing"]) == {"main": source.resolve_commit()}
    (local_repo / ".git/hooks/pre-commit").write_text("changed\n")
    with pytest.raises(WorkspaceError, match="metadata changed"):
        source.branch_shas(["main"])


@pytest.mark.parametrize(
    "fault", ["missing", "invalid_oid", "wrong_blob", "incomplete", "extra"]
)
def test_batched_specs_refuse_malformed_git_output(
    local_repo, tmp_path, monkeypatch, fault
):
    source = workshop(local_repo, tmp_path)
    oid = b"b" * (41 if fault == "invalid_oid" else 40)
    listing = b"100644 blob " + oid + b" 4\n"
    blob = oid + b" blob 4\nplan\n"
    if fault == "missing":
        listing = b""
    elif fault == "wrong_blob":
        blob = blob.replace(oid, b"c" * 40)
    elif fault == "incomplete":
        blob = blob[:-2]
    elif fault == "extra":
        blob += b"\n"

    def batch(option, queries, limit):
        output = blob if option == "--batch" else listing
        return subprocess.CompletedProcess(["git"], 0, output, b"")

    monkeypatch.setattr(source, "_cat_file_batch", batch)
    with pytest.raises(WorkspaceError, match="Spec"):
        source.read_task_specs({1: "a" * 40}, max_bytes=100)


def test_read_at_commit_reads_exact_bounded_regular_file(local_repo, tmp_path):
    source = workshop(local_repo, tmp_path)
    sha = source.resolve_commit()
    (local_repo / "README.md").write_text("uncommitted content\n")

    assert source.read_at_commit(sha, "README.md", max_bytes=100) == "baseline\n"
    with pytest.raises(WorkspaceError, match="exceeds"):
        source.read_at_commit(sha, "README.md", max_bytes=3)
    with pytest.raises(WorkspaceError, match="relative"):
        source.read_at_commit(sha, "../README.md", max_bytes=100)


@pytest.mark.parametrize("ending", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr"])
def test_read_at_commit_preserves_decoded_blob_line_endings(
    local_repo, tmp_path, ending
):
    git(local_repo, "config", "maintenance.auto", "false")
    git(local_repo, "config", "core.autocrlf", "false")
    content = f"# Caf\u00e9{ending}{ending}Exact committed text.{ending}".encode(
        "utf-8"
    )
    (local_repo / "README.md").write_bytes(content)
    git(local_repo, "add", "README.md")
    git(local_repo, "commit", "-qm", "preserve blob line endings")
    source = workshop(local_repo, tmp_path)
    sha = source.resolve_commit()

    assert source.read_at_commit(sha, "README.md", max_bytes=len(content)) == (
        content.decode("utf-8")
    )
    with pytest.raises(WorkspaceError, match="exceeds"):
        source.read_at_commit(sha, "README.md", max_bytes=len(content) - 1)


def test_publication_uses_exact_candidate_and_lease_without_touching_base(
    local_repo, tmp_path
):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(local_repo, "remote", "add", "origin", str(remote))
    source, base, candidate = candidate_fixture(local_repo, tmp_path)

    assert source.remote_sha("agent/task-1", origin_url=source.origin_url()) is None
    for _ in range(2):
        assert (
            source.push_candidate(
                "agent/task-1",
                expected_candidate_sha=candidate,
                expected_remote_sha=None,
                origin_url=str(remote),
            )
            == candidate
        )

    assert git(remote, "rev-parse", "agent/task-1") == candidate
    assert source.resolve_commit("main") == base


def test_publication_refuses_unexpected_remote_head(local_repo, tmp_path):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(local_repo, "remote", "add", "origin", str(remote))
    source, base, candidate = candidate_fixture(local_repo, tmp_path)
    git(local_repo, "push", "origin", f"{base}:refs/heads/agent/task-1")

    with pytest.raises(WorkspaceError, match="remote branch changed"):
        source.push_candidate(
            "agent/task-1",
            expected_candidate_sha=candidate,
            expected_remote_sha=None,
            origin_url=str(remote),
        )
    assert git(remote, "rev-parse", "agent/task-1") == base


@pytest.mark.parametrize(
    "url",
    [
        "https://token@example.com/owner/repo.git",
        "https://example.com/owner/repo?token=secret",
        "ext::sh -c evil",
        "http://example.com/owner/repo.git",
    ],
)
def test_publication_rejects_unsafe_or_credentialed_origins(local_repo, tmp_path, url):
    git(local_repo, "remote", "add", "origin", url)
    source = workshop(local_repo, tmp_path)

    with pytest.raises(WorkspaceError):
        source.origin_url()


def test_publication_rejects_split_push_destination(local_repo, tmp_path):
    git(local_repo, "remote", "add", "origin", "https://example.com/owner/repo.git")
    git(
        local_repo,
        "config",
        "remote.origin.pushurl",
        "https://elsewhere.test/other.git",
    )
    source = workshop(local_repo, tmp_path)

    with pytest.raises(WorkspaceError, match="pushurl"):
        source.origin_url()


def test_retention_cannot_target_another_branch_or_checked_out_task(
    local_repo, tmp_path
):
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    (path / "change.txt").write_text("implementation\n")
    source.commit_all(path, "feat: implementation")
    with pytest.raises(WorkspaceError, match="target branch"):
        source.retain_candidate(path, "main", expected_sha=base)
    git(local_repo, "checkout", "-qb", "agent/task-1")
    with pytest.raises(WorkspaceError, match="checked out"):
        source.retain_candidate(path, "agent/task-1", expected_sha=base)
    assert source.resolve_commit("main") == base
    assert source.resolve_commit("agent/task-1") == base


def test_missing_custody_and_wrong_controller_resume_fail_without_workshop_git(
    local_repo, tmp_path, monkeypatch
):
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    token = source.git_custody(path)
    token["controller_repository"] = str(tmp_path / "somewhere-else")
    calls = []
    monkeypatch.setattr(source._workspace, "_runner", lambda *a, **k: calls.append(a))
    with pytest.raises(WorkspaceError, match="another controller"):
        source.resume(path, branch="agent/task-1", expected_sha=base, git_custody=token)
    assert calls == []


def test_runtime_exclusion_refuses_symlink_target(local_repo, tmp_path):
    (local_repo / ".gitignore").write_text("*.cache\n")
    git(local_repo, "add", ".gitignore")
    git(local_repo, "commit", "-qm", "no runtime exclusion")
    target = tmp_path / "personal-exclude"
    target.write_text("keep me\n")
    exclude = local_repo / ".git/info/exclude"
    exclude.unlink()
    exclude.symlink_to(target)
    source = workshop(local_repo, tmp_path)
    with pytest.raises(WorkspaceError, match="safely exclude"):
        source.ensure_runtime_ignored()
    assert target.read_text() == "keep me\n"


def test_base_cas_rejects_change_between_preflight_and_integration(
    local_repo, tmp_path, monkeypatch
):
    source, base, candidate = candidate_fixture(local_repo, tmp_path)
    original = source._workspace._runner
    advanced = []

    def race(argv, **kwargs):
        if "update-ref" in argv and "refs/heads/main" in argv:
            git(local_repo, "commit", "--allow-empty", "-qm", "concurrent base")
            advanced.append(git(local_repo, "rev-parse", "HEAD"))
        return original(argv, **kwargs)

    monkeypatch.setattr(source._workspace, "_runner", race)
    with pytest.raises(WorkspaceError, match="update-ref"):
        source.integrate(
            "agent/task-1",
            base_branch="main",
            expected_base_sha=base,
            expected_candidate_sha=candidate,
        )
    assert source.resolve_commit("main") == advanced[0]
    assert (local_repo / "README.md").read_text() == "baseline\n"


def test_actual_push_lease_rejects_remote_race(local_repo, tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(local_repo, "remote", "add", "origin", str(remote))
    source, base, candidate = candidate_fixture(local_repo, tmp_path)
    original = source._workspace._runner

    def race(argv, **kwargs):
        if "push" in argv:
            git(local_repo, "push", str(remote), f"{base}:refs/heads/agent/task-1")
        return original(argv, **kwargs)

    monkeypatch.setattr(source._workspace, "_runner", race)
    with pytest.raises(WorkspaceError, match="push"):
        source.push_candidate(
            "agent/task-1",
            expected_candidate_sha=candidate,
            expected_remote_sha=None,
            origin_url=str(remote),
        )
    assert git(remote, "rev-parse", "agent/task-1") == base


def test_runtime_exclusion_reports_overriding_repository_rules(local_repo, tmp_path):
    (local_repo / ".gitignore").write_text("!/.machinist/runs/\n")
    git(local_repo, "add", ".gitignore")
    git(local_repo, "commit", "-qm", "explicit unignore")
    source = workshop(local_repo, tmp_path)
    with pytest.raises(WorkspaceError, match="override"):
        source.ensure_runtime_ignored()


@pytest.mark.parametrize(
    "collision", ["same-file", "file-ancestor", "directory-ancestor"]
)
def test_integration_preserves_ignored_files_before_advancing_base(
    local_repo, tmp_path, collision
):
    (local_repo / ".gitignore").write_text("/.machinist/runs/\nprivate\n")
    git(local_repo, "add", ".gitignore")
    git(local_repo, "commit", "-qm", "ignore local user data")
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    candidate_file = path / (
        "private/tracked.txt" if collision == "file-ancestor" else "private"
    )
    candidate_file.parent.mkdir(parents=True, exist_ok=True)
    candidate_file.write_text("candidate configuration\n")
    git(path, "add", "-f", str(candidate_file))
    source.commit_all(path, "feat: candidate tracks formerly ignored path")
    candidate = source.retain_candidate(path, "agent/task-1", expected_sha=None)
    valuable = local_repo / (
        "private/valuable.txt" if collision == "directory-ancestor" else "private"
    )
    valuable.parent.mkdir(parents=True, exist_ok=True)
    valuable.write_text("valuable local configuration\n")

    with pytest.raises(WorkspaceError, match="untracked|ignored"):
        source.integrate(
            "agent/task-1",
            base_branch="main",
            expected_base_sha=base,
            expected_candidate_sha=candidate,
        )

    assert source.resolve_commit("main") == base
    assert valuable.read_text() == "valuable local configuration\n"


def test_integration_allows_unrelated_ignored_files(local_repo, tmp_path):
    (local_repo / ".gitignore").write_text("/.machinist/runs/\n.venv/\n")
    git(local_repo, "add", ".gitignore")
    git(local_repo, "commit", "-qm", "ignore local environment")
    source, base, candidate = candidate_fixture(local_repo, tmp_path)
    personal = local_repo / ".venv/valuable.txt"
    personal.parent.mkdir()
    personal.write_text("keep local environment\n")

    source.integrate(
        "agent/task-1",
        base_branch="main",
        expected_base_sha=base,
        expected_candidate_sha=candidate,
    )

    assert personal.read_text() == "keep local environment\n"


def test_gitlab_https_auth_is_explicit_host_scoped_and_ephemeral(
    local_repo, tmp_path, monkeypatch
):
    origin = "https://gitlab.example:8443/team/project.git"
    git(local_repo, "remote", "add", "origin", origin)
    monkeypatch.setenv("GITLAB_TOKEN", "ambient-other-host")
    monkeypatch.setenv("GITLAB_HOST", "other.example")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "unrelated-cloud-secret")
    source = workshop(local_repo, tmp_path)
    config_before = (local_repo / ".git/config").read_text()
    calls = []
    requests = []
    original = source._workspace._runner

    def auth(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "glpat-local-test\n", "")

    def request(argv, **kwargs):
        if "ls-remote" in argv:
            requests.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, "", "")
        return original(argv, **kwargs)

    monkeypatch.setattr(source._workspace, "_auth_runner", auth)
    monkeypatch.setattr(source._workspace, "_runner", request)
    source.resolve_commit()
    assert calls == []
    source.bind_publication_auth("gitlab", origin_url=origin)
    source.remote_sha("agent/task-1", origin_url=origin)

    assert calls[0][0] == [
        "glab",
        "config",
        "get",
        "token",
        "--host",
        "gitlab.example:8443",
    ]
    assert "GITLAB_TOKEN" not in calls[0][1]["env"]
    assert "AWS_SECRET_ACCESS_KEY" not in calls[0][1]["env"]
    environment = requests[0][1]["env"]
    assert "GITLAB_TOKEN" not in environment
    assert "AWS_SECRET_ACCESS_KEY" not in environment
    assert (
        environment["GIT_CONFIG_KEY_0"]
        == "http.https://gitlab.example:8443/team/project.git/.extraheader"
    )
    header = environment["GIT_CONFIG_VALUE_0"].removeprefix("AUTHORIZATION: basic ")
    assert base64.b64decode(header).decode() == "oauth2:glpat-local-test"
    assert "glpat-local-test" not in repr(requests[0][0])
    assert (local_repo / ".git/config").read_text() == config_before


@pytest.mark.parametrize(
    "payload",
    ["", "two\nsecrets", "x" * 16385],
    ids=["empty", "multiline", "oversized"],
)
def test_gitlab_auth_rejects_invalid_tokens_without_echo(
    local_repo, tmp_path, monkeypatch, payload
):
    origin = "https://gitlab.example/team/project.git"
    git(local_repo, "remote", "add", "origin", origin)
    source = workshop(local_repo, tmp_path)
    monkeypatch.setattr(
        source._workspace,
        "_auth_runner",
        lambda argv, **kwargs: subprocess.CompletedProcess(
            argv, 0, payload, "hidden diagnostic"
        ),
    )
    source.bind_publication_auth("gitlab", origin_url=origin)
    with pytest.raises(WorkspaceError, match="GitLab authentication") as caught:
        source.remote_sha("agent/task-1", origin_url=origin)
    assert "hidden diagnostic" not in str(caught.value)
    assert "two" not in str(caught.value)


def test_unbound_https_origin_does_not_assume_gitlab_auth(
    local_repo, tmp_path, monkeypatch
):
    origin = "https://other.example/team/project.git"
    git(local_repo, "remote", "add", "origin", origin)
    source = workshop(local_repo, tmp_path)
    original = source._workspace._runner
    monkeypatch.setattr(
        source._workspace,
        "_auth_runner",
        lambda *a, **k: pytest.fail("unexpected authentication"),
    )

    def request(argv, **kwargs):
        if "ls-remote" in argv:
            assert "GIT_CONFIG_VALUE_0" not in kwargs["env"]
            return subprocess.CompletedProcess(argv, 0, "", "")
        return original(argv, **kwargs)

    monkeypatch.setattr(source._workspace, "_runner", request)
    source.remote_sha("agent/task-1", origin_url=origin)


def test_prepared_tree_identifies_exact_controller_commit_for_recovery(
    local_repo, tmp_path
):
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    (path / "README.md").write_text("verified implementation\n")
    (path / "added.txt").write_text("new file\n")

    tree = source.prepare_commit(path)
    assert source.head_sha(path) == base
    source.commit_all(path, "feat: exact verified implementation")
    identity = source.commit_identity(path)

    assert identity == {
        "sha": source.head_sha(path),
        "tree": tree,
        "parents": [base],
        "message": "feat: exact verified implementation",
    }
    assert not source.has_changes(path)


def test_recovery_preserves_ignored_data_created_after_ref_advancement(
    local_repo, tmp_path, monkeypatch
):
    (local_repo / ".gitignore").write_text("/.machinist/runs/\nprivate\n")
    git(local_repo, "add", ".gitignore")
    git(local_repo, "commit", "-qm", "ignore user data")
    source = workshop(local_repo, tmp_path)
    base = source.resolve_commit()
    path = source.provision("task-1", "agent/task-1", base)
    (path / "private").write_text("candidate\n")
    git(path, "add", "-f", "private")
    source.commit_all(path, "feat: private candidate path")
    candidate = source.retain_candidate(path, "agent/task-1", expected_sha=None)
    checkout = source._checkout_candidate

    def concurrent_local_data(*args):
        (local_repo / "private").write_text("valuable new local data\n")
        return checkout(*args)

    monkeypatch.setattr(source, "_checkout_candidate", concurrent_local_data)
    with pytest.raises(WorkspaceError, match="untracked or ignored"):
        source.integrate(
            "agent/task-1",
            base_branch="main",
            expected_base_sha=base,
            expected_candidate_sha=candidate,
        )
    assert source.resolve_commit("main") == candidate
    saved = tmp_path / "saved-local-data"
    (local_repo / "private").rename(saved)
    monkeypatch.setattr(source, "_checkout_candidate", checkout)

    source.integrate(
        "agent/task-1",
        base_branch="main",
        expected_base_sha=base,
        expected_candidate_sha=candidate,
    )

    assert saved.read_text() == "valuable new local data\n"
    assert (local_repo / "private").read_text() == "candidate\n"


def test_lists_and_removes_only_owned_local_workshops(local_repo, tmp_path):
    ws = workshop(local_repo, tmp_path)
    head = git(local_repo, "rev-parse", "HEAD")
    first = ws.provision("task-1-spec", "agent/task-1", head, attempt=1)
    second = ws.provision("task-2-execute", "agent/task-2", head, attempt=1)
    stranger = tmp_path / "workshops" / f"{local_repo.name}-task-9-spec-attempt-1"
    stranger.mkdir()
    (stranger / "keep.txt").write_text("not ours\n")

    assert ws.list_workspaces() == [first, second]
    assert ws.list_task_workspaces(2) == [second]

    ws.remove_workspace(first, force=True)

    assert not first.exists()
    assert ws.list_workspaces() == [second]
    assert (stranger / "keep.txt").read_text() == "not ours\n"
    with pytest.raises(WorkspaceError, match="ownership"):
        ws.remove_workspace(stranger, force=True)


@pytest.mark.parametrize("strategy", list(WorkspaceStrategy))
def test_check_removable_workspace_enforces_ownership_dirty_and_unretained_commits(
    local_repo, tmp_path, strategy
):
    ws = workshop(local_repo, tmp_path, strategy)
    head = git(local_repo, "rev-parse", "HEAD")

    stranger = tmp_path / "workshops" / f"{local_repo.name}-task-9-spec-attempt-1"
    stranger.mkdir(parents=True)
    with pytest.raises(WorkspaceError, match="ownership"):
        ws.check_removable_workspace(stranger)

    clean = ws.provision("task-1-spec", "agent/task-1", head, attempt=1)
    ws.check_removable_workspace(clean, force=False)
    assert clean.exists()

    dirty_file = clean / "scratch.txt"
    dirty_file.write_text("keep me\n")
    with pytest.raises(WorkspaceError, match="uncommitted changes"):
        ws.check_removable_workspace(clean, force=False)
    assert dirty_file.read_text() == "keep me\n"
    ws.check_removable_workspace(clean, force=True)
    dirty_file.unlink()

    (clean / "saved.txt").write_text("unretained commit\n")
    ws.commit_all(clean, "feat: local only commit")
    with pytest.raises(WorkspaceError, match="unretained commits"):
        ws.check_removable_workspace(clean, force=False)
    assert clean.exists()
    ws.check_removable_workspace(clean, force=True)

    ws.retain_candidate(clean, "agent/task-1", expected_sha=None)
    ws.check_removable_workspace(clean, force=False)
    ws.remove_workspace(clean, force=False)
    assert not clean.exists()


@pytest.mark.parametrize("strategy", list(WorkspaceStrategy))
def test_check_removable_workspace_allows_retained_ancestor_spec_workshop(
    local_repo, tmp_path, strategy
):
    ws = workshop(local_repo, tmp_path, strategy)
    base = git(local_repo, "rev-parse", "HEAD")

    spec_ws = ws.provision("task-1-spec", "agent/task-1", base, attempt=1)
    (spec_ws / "spec.md").write_text("# Spec\n")
    ws.commit_all(spec_ws, "docs(spec): save spec")
    spec_sha = ws.retain_candidate(spec_ws, "agent/task-1", expected_sha=None)

    exec_ws = ws.provision("task-1-execute", "agent/task-1", spec_sha, attempt=2)
    (exec_ws / "impl.py").write_text("VALUE = 1\n")
    ws.commit_all(exec_ws, "feat: implement spec")
    ws.retain_candidate(exec_ws, "agent/task-1", expected_sha=spec_sha)

    # spec_ws HEAD is now an ancestor of agent/task-1 (not exact tip); still safe.
    ws.check_removable_workspace(spec_ws, force=False)
    ws.remove_workspace(spec_ws, force=False)
    assert not spec_ws.exists()


def test_check_removable_workspace_rejects_locked_worktree_without_force(
    local_repo, tmp_path
):
    ws = workshop(local_repo, tmp_path, WorkspaceStrategy.WORKTREE)
    head = git(local_repo, "rev-parse", "HEAD")
    path = ws.provision("task-1-spec", "agent/task-1", head, attempt=1)
    git(local_repo, "worktree", "lock", "--reason", "keep", str(path))

    with pytest.raises(WorkspaceError, match="locked"):
        ws.check_removable_workspace(path, force=False)
    assert path.exists()

    ws.check_removable_workspace(path, force=True)
    git(local_repo, "worktree", "unlock", str(path))
    ws.remove_workspace(path, force=False)
    assert not path.exists()


def test_reset_branch_cas_updates_only_matching_expected_sha(local_repo, tmp_path):
    ws, base, candidate = candidate_fixture(local_repo, tmp_path)
    assert ws.branch_sha("agent/task-1") == candidate

    with pytest.raises(WorkspaceError, match="changed|reset"):
        ws.reset_branch_cas("agent/task-1", new_sha=base, expected_sha="f" * 40)
    assert ws.branch_sha("agent/task-1") == candidate

    ws.reset_branch_cas("agent/task-1", new_sha=base, expected_sha=candidate)
    assert ws.branch_sha("agent/task-1") == base

    # Refuse resetting the currently checked-out branch.
    with pytest.raises(WorkspaceError, match="checked out"):
        ws.reset_branch_cas("main", new_sha=candidate, expected_sha=base)


@pytest.mark.parametrize("prefix", ["agent/", "feat.v1/"])
def test_list_and_delete_task_rework_branches_strictly_scoped(
    local_repo, tmp_path, prefix
):
    cfg = WorkspaceConfig(root=tmp_path / "workshops", branch_prefix=prefix)
    ws = LocalWorkspace(local_repo, cfg)
    base = git(local_repo, "rev-parse", "HEAD")
    normalized = prefix if prefix.endswith("/") else f"{prefix}/"

    for suffix in (
        "task-1",
        "T1-r1",
        "T1-r2",
        "T1-r10",
        "T1-r0",
        "T1-r01",
        "T10-r1",
        "T1-r1-extra",
        "T2-r1",
    ):
        git(local_repo, "branch", f"{normalized}{suffix}", base)

    assert ws.list_task_rework_branches("T1") == [
        f"{normalized}T1-r1",
        f"{normalized}T1-r2",
        f"{normalized}T1-r10",
    ]

    with pytest.raises(WorkspaceError, match="non-rework"):
        ws.delete_rework_branch(f"{normalized}task-1", task_id="T1")
    with pytest.raises(WorkspaceError, match="non-rework"):
        ws.delete_rework_branch(f"{normalized}T2-r1", task_id="T1")
    with pytest.raises(WorkspaceError, match="non-rework"):
        ws.delete_rework_branch(f"{normalized}T1-r0", task_id="T1")

    git(local_repo, "checkout", f"{normalized}T1-r2")
    with pytest.raises(WorkspaceError, match="checked out"):
        ws.delete_rework_branch(f"{normalized}T1-r2", task_id="T1")
    git(local_repo, "checkout", "main")

    ws.delete_rework_branch(f"{normalized}T1-r1", task_id="T1")
    assert ws.branch_sha(f"{normalized}T1-r1") is None
    assert ws.branch_sha(f"{normalized}task-1") == base
    assert ws.branch_sha(f"{normalized}T1-r2") == base
    assert ws.branch_sha(f"{normalized}T1-r10") == base
    assert ws.branch_sha(f"{normalized}T2-r1") == base
    assert ws.branch_sha(f"{normalized}T10-r1") == base
    # Already-deleted valid ref is a no-op.
    ws.delete_rework_branch(f"{normalized}T1-r1", task_id="T1")
