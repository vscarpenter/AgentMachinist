"""Contract tests for deterministic risk_policy configuration and tripwire evaluation."""

from __future__ import annotations

import pytest

from machinist.config import (
    IMMUTABLE_PROTECTED_PATHS,
    MachinistConfig,
    RiskPolicyConfig,
)
from machinist.risk import (
    NumstatEntry,
    detect_starter_risk_policy,
    evaluate_risk,
    format_risk_banner,
    match_protected_path,
    parse_numstat_z,
)


def test_risk_policy_defaults_are_backward_compatible_and_enforce_immutable_paths():
    default = MachinistConfig().risk_policy
    assert default.max_diff_lines == 400
    assert default.max_files_changed == 15
    assert default.require_elevated_ack is False
    for immutable in IMMUTABLE_PROTECTED_PATHS:
        assert immutable in default.protected_paths

    # Even when user config omits machinist.yaml and .machinist/**, the
    # controller always appends both as immutable built-in tripwires.
    custom = MachinistConfig.model_validate(
        {
            "risk_policy": {
                "max_diff_lines": 250,
                "max_files_changed": 10,
                "require_elevated_ack": True,
                "protected_paths": ["**/auth/**"],
            }
        }
    ).risk_policy
    assert custom.max_diff_lines == 250
    assert custom.max_files_changed == 10
    assert custom.require_elevated_ack is True
    assert custom.protected_paths == ["**/auth/**", "machinist.yaml", ".machinist/**"]


@pytest.mark.parametrize(
    "bad_pattern",
    [
        "",
        "   ",
        "/etc/passwd",
        "../outside/**",
        "foo\\bar",
        "bad\x00path",
    ],
)
def test_risk_policy_rejects_unsafe_protected_path_patterns(bad_pattern):
    with pytest.raises(ValueError):
        RiskPolicyConfig.model_validate({"protected_paths": [bad_pattern]})


@pytest.mark.parametrize(
    ("path", "pattern", "expected"),
    [
        ("machinist.yaml", "machinist.yaml", True),
        ("sub/machinist.yaml", "machinist.yaml", False),
        (".machinist/kaizen.md", ".machinist/**", True),
        (".machinist/specs/task-2-spec.md", ".machinist/**", True),
        ("db/migrations/0042_tz.sql", "**/migrations/**", True),
        ("migrations/0001_init.sql", "**/migrations/**", True),
        ("a/b/migrations/sub/001.sql", "**/migrations/**", True),
        ("db/migrations.py", "**/migrations/**", False),
        ("src/auth/tokens.py", "**/auth/**", True),
        ("auth/login.py", "**/auth/**", True),
        ("src/author/bio.py", "**/auth/**", False),
        ("infra/main.tf", "infra/**", True),
        ("infra/modules/net/vpc.tf", "infra/**", True),
        (".github/workflows/ci.yml", ".github/workflows/**", True),
        (".gitlab-ci.yml", ".gitlab-ci.yml", True),
    ],
)
def test_match_protected_path_handles_posix_double_star_globs(path, pattern, expected):
    assert match_protected_path(path, pattern) is expected


def test_parse_numstat_z_handles_text_and_binary_entries():
    raw = (
        "12\t3\tsrc/app.py\x00-\t-\tassets/logo.png\x004\t0\tdb/migrations/001.sql\x00"
    )
    entries = parse_numstat_z(raw)

    assert entries == (
        NumstatEntry(path="src/app.py", insertions=12, deletions=3, binary=False),
        NumstatEntry(path="assets/logo.png", insertions=0, deletions=0, binary=True),
        NumstatEntry(
            path="db/migrations/001.sql", insertions=4, deletions=0, binary=False
        ),
    )


def test_evaluate_risk_excludes_runtime_and_task_spec_and_computes_standard_tier():
    policy = RiskPolicyConfig()
    entries = (
        NumstatEntry(".machinist/specs/task-1-spec.md", 120, 0),
        NumstatEntry(".machinist/runs/local/T1/run.json", 500, 0),
        NumstatEntry("src/feature.py", 50, 10),
        NumstatEntry("tests/test_feature.py", 24, 0),
    )

    result = evaluate_risk(
        entries,
        policy,
        excluded_paths=(".machinist/specs/task-1-spec.md",),
    )

    assert result.schema_version == 1
    assert result.tier == "standard"
    assert result.diff_lines == 84
    assert result.files_changed == 2
    assert result.tripwires == ()
    assert (
        format_risk_banner(result.as_dict())
        == "Risk: STANDARD (0 tripwires, 84 lines across 2 files)"
    )


def test_evaluate_risk_flags_protected_paths_and_line_and_file_ceilings():
    policy = RiskPolicyConfig(
        max_diff_lines=400,
        max_files_changed=2,
        protected_paths=["**/migrations/**"],
    )
    entries = (
        NumstatEntry("db/migrations/0042_tz.sql", 200, 12),
        NumstatEntry("src/tz.py", 150, 50),
        NumstatEntry("machinist.yaml", 50, 0),
    )

    result = evaluate_risk(entries, policy)
    payload = result.as_dict()

    assert payload == {
        "schema_version": 1,
        "tier": "elevated",
        "diff_lines": 462,
        "files_changed": 3,
        "tripwires": [
            {
                "rule": "protected_path",
                "pattern": "**/migrations/**",
                "matches": ["db/migrations/0042_tz.sql"],
            },
            {
                "rule": "protected_path",
                "pattern": "machinist.yaml",
                "matches": ["machinist.yaml"],
            },
            {"rule": "max_diff_lines", "limit": 400, "actual": 462},
            {"rule": "max_files_changed", "limit": 2, "actual": 3},
        ],
    }
    banner = format_risk_banner(payload)
    assert banner.startswith("Risk: ELEVATED (4 tripwires: ")
    assert "protected_path [db/migrations/0042_tz.sql]" in banner
    assert "protected_path [machinist.yaml]" in banner
    assert "max_diff_lines [462 > 400]" in banner
    assert "max_files_changed [3 > 2]" in banner


def test_evaluate_risk_flags_other_dot_machinist_files_even_when_task_spec_excluded():
    policy = RiskPolicyConfig(protected_paths=[])
    entries = (
        NumstatEntry(".machinist/specs/task-1-spec.md", 20, 0),
        NumstatEntry(".machinist/specs/task-2-spec.md", 5, 0),
    )

    result = evaluate_risk(
        entries, policy, excluded_paths=(".machinist/specs/task-1-spec.md",)
    )

    assert result.tier == "elevated"
    assert result.tripwires == (
        {
            "rule": "protected_path",
            "pattern": ".machinist/**",
            "matches": [".machinist/specs/task-2-spec.md"],
        },
    )


def test_detect_starter_risk_policy_matches_repository_manifests(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\nname = 'demo'\n")
    (tmp_path / "uv.lock").write_text("")
    python_policy = detect_starter_risk_policy(tmp_path)
    assert "pyproject.toml" in python_policy["protected_paths"]
    assert "uv.lock" in python_policy["protected_paths"]
    assert "package.json" not in python_policy["protected_paths"]
    assert "machinist.yaml" in python_policy["protected_paths"]
    assert ".machinist/**" in python_policy["protected_paths"]
    assert python_policy["require_elevated_ack"] is True

    node_repo = tmp_path / "node"
    node_repo.mkdir()
    (node_repo / "package.json").write_text('{"name": "demo"}\n')
    (node_repo / "package-lock.json").write_text("{}\n")
    node_policy = detect_starter_risk_policy(node_repo)
    assert "package.json" in node_policy["protected_paths"]
    assert "package-lock.json" in node_policy["protected_paths"]
    assert "pyproject.toml" not in node_policy["protected_paths"]
