"""Contract tests for Phase 6 run-ledger analytics (machinist stats) and kaizen log."""

from __future__ import annotations

import json
import os
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from click.testing import CliRunner

from machinist.cli import main
from machinist.kaizen import (
    KAIZEN_RELATIVE_PATH,
    KaizenError,
    append_kaizen_entry,
    load_kaizen_entries,
)
from machinist.stats import (
    StatsError,
    build_stats_report,
    load_run_ledgers,
    render_stats_report,
)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=root, check=True, capture_output=True, text=True
    ).stdout.strip()


def _make_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "maintenance.auto", "false")
    _git(root, "config", "user.name", "Stats Tester")
    _git(root, "config", "user.email", "stats@example.com")
    (root / "README.md").write_text("# Demo\n")
    _git(root, "add", ".")
    _git(root, "commit", "-qm", "init")
    return root


def _write_ledger(repo: Path, task_id: str, payload: dict) -> Path:
    target = repo / ".machinist/runs/local" / task_id / "run.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2) + "\n")
    return target


def _sample_ledgers() -> list[dict]:
    return [
        # T1: First-pass PASS on Round 1 (standard risk, claude-code)
        {
            "schema_version": 1,
            "task_id": "T1",
            "created_at": "2026-12-10T10:00:00+00:00",
            "completed_at": "2026-12-10T10:05:00+00:00",
            "outcome": "integrated",
            "risk_tier": "standard",
            "tripwires": [],
            "review_parse_status": "valid",
            "review_verdict": "PASS",
            "review_override_reasons": [],
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "claude-code",
                    "review_harness": "codex",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "PASS",
                    "failed_criteria": [],
                    "duration_seconds": 120.0,
                }
            ],
            "phase_durations_seconds": {
                "spec": 30.0,
                "execute": 100.0,
                "verify": 20.0,
                "review": 40.0,
                "integrate": 10.0,
            },
        },
        # T2: Round 1 gate fail (pytest) -> Round 2 recovered PASS (elevated risk)
        {
            "schema_version": 1,
            "task_id": "T2",
            "created_at": "2026-12-10T12:00:00+00:00",
            "completed_at": "2026-12-10T12:12:00+00:00",
            "outcome": "integrated",
            "risk_tier": "elevated",
            "tripwires": [
                {
                    "rule": "protected_path",
                    "pattern": "**/migrations/**",
                    "matches": ["db/migrations/001.sql"],
                }
            ],
            "review_parse_status": "valid",
            "review_verdict": "PASS",
            "review_override_reasons": [],
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "claude-code",
                    "review_harness": None,
                    "gate_status": "fail",
                    "failing_gates": ["pytest -q"],
                    "review_verdict": None,
                    "failed_criteria": [],
                    "duration_seconds": 80.0,
                },
                {
                    "round": 2,
                    "implement_harness": "claude-code",
                    "review_harness": "codex",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "PASS",
                    "failed_criteria": [],
                    "duration_seconds": 95.0,
                },
            ],
            "phase_durations_seconds": {
                "spec": 40.0,
                "execute": 180.0,
                "verify": 45.0,
                "review": 55.0,
                "integrate": 20.0,
            },
        },
        # T3: Round 1 review FAIL -> escalated needs_human (repeated_failure_signature)
        {
            "schema_version": 1,
            "task_id": "T3",
            "created_at": "2026-12-11T08:00:00+00:00",
            "completed_at": None,
            "outcome": "needs_human",
            "needs_human_reason": "repeated_failure_signature",
            "risk_tier": "elevated",
            "tripwires": [
                {
                    "rule": "protected_path",
                    "pattern": "**/migrations/**",
                    "matches": ["db/migrations/002.sql"],
                },
                {
                    "rule": "protected_path",
                    "pattern": "pyproject.toml",
                    "matches": ["pyproject.toml"],
                },
            ],
            "review_parse_status": "invalid",
            "review_verdict": "NEEDS_HUMAN",
            "review_override_reasons": ["incomplete_criterion_coverage"],
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "codex",
                    "review_harness": "codex",
                    "gate_status": "fail",
                    "failing_gates": ["pytest -q"],
                    "review_verdict": "FAIL",
                    "failed_criteria": ["AC-2"],
                    "duration_seconds": 150.0,
                }
            ],
            "phase_durations_seconds": {
                "spec": 50.0,
                "execute": 240.0,
                "verify": 60.0,
                "review": 70.0,
            },
        },
        # T4: Round 1 PASS, then rebase logical collision on integrate
        {
            "schema_version": 1,
            "task_id": "T4",
            "created_at": "2026-12-11T09:00:00+00:00",
            "completed_at": None,
            "outcome": "integration_gate_failed",
            "integration_status": "integration_gate_failed",
            "integration_failed_gates": ["pytest -q"],
            "risk_tier": "standard",
            "tripwires": [],
            "review_parse_status": "valid",
            "review_verdict": "PASS",
            "review_override_reasons": [],
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "claude-code",
                    "review_harness": "claude-code",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "PASS",
                    "failed_criteria": [],
                    "duration_seconds": 110.0,
                }
            ],
            "phase_durations_seconds": {
                "spec": 20.0,
                "execute": 140.0,
                "verify": 30.0,
                "review": 45.0,
            },
        },
        # T5: Old run outside 30d window
        {
            "schema_version": 1,
            "task_id": "T5",
            "created_at": "2026-01-01T00:00:00+00:00",
            "completed_at": "2026-01-01T00:10:00+00:00",
            "outcome": "integrated",
            "risk_tier": "standard",
            "tripwires": [],
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "pi",
                    "review_harness": "pi",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "PASS",
                    "failed_criteria": [],
                    "duration_seconds": 60.0,
                }
            ],
            "phase_durations_seconds": {"spec": 10.0, "execute": 50.0},
        },
    ]


def test_stats_math_filtering_and_kaizen_matching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    append_kaizen_entry(
        repo,
        task_id="T2",
        station="verify",
        symptom="Flaky pytest fixture under parallel runs",
        fix="Pin deterministic seed in tests/conftest.py",
        entry_date=date(2026, 12, 10),
    )
    append_kaizen_entry(
        repo,
        task_id="T3",
        station="review",
        symptom="Reviewer skipped AC-2 evidence",
        fix="Keep AC criteria list concise in CLAUDE.md",
        entry_date=date(2026, 12, 11),
    )
    kaizen_entries = load_kaizen_entries(repo)

    now = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)
    report = build_stats_report(
        _sample_ledgers(),
        since="30d",
        kaizen_entries=kaizen_entries,
        now=now,
    )

    # T5 excluded by 30d window -> 4 tasks remain
    assert report.total_tasks == 4
    assert report.evaluated_tasks == 4
    # T1 and T4 passed Round 1 -> 2/4 = 0.5
    assert report.first_pass_yield == {"passed": 2, "total": 4, "rate": 0.5}
    # T2 (recovered) and T3 (escalated needs_human) failed Round 1 -> 1/2 = 0.5
    assert report.rework_recovery == {
        "recovered": 1,
        "escalated_needs_human": 1,
        "total_round1_failures": 2,
        "recovery_rate": 0.5,
    }

    causes = {item["cause"]: item["count"] for item in report.top_failure_causes}
    assert causes["gate:pytest -q"] == 3  # T2 R1 + T3 R1 + T4 integration collision
    assert causes["review_parse_status:invalid"] == 1
    assert causes["incomplete_criterion_coverage"] == 1
    assert causes["rebase_logical_collision"] == 1
    assert causes["repeated_failure_signature"] == 1

    assert report.risk_distribution["standard"] == 2
    assert report.risk_distribution["elevated"] == 2
    assert report.risk_distribution["top_protected_paths"] == [
        {"pattern": "**/migrations/**", "count": 2},
        {"pattern": "pyproject.toml", "count": 1},
    ]

    # Phase latency: execute samples = [100, 140, 180, 240] -> median=160, p90=240
    assert report.phase_latency_seconds["execute"] == {
        "count": 4,
        "median": 160.0,
        "p90": 240.0,
    }
    assert report.phase_latency_seconds["integrate"] == {
        "count": 2,
        "median": 15.0,
        "p90": 20.0,
    }

    # Both verify (3 gate failures + 1 collision) and review (invalid + incomplete + repeat) >= 2
    matched_stations = {m["station"] for m in report.open_kaizen_matches}
    assert matched_stations == {"verify", "review"}

    # Harness filter accepts "claude" alias for "claude-code"
    claude_only = build_stats_report(
        _sample_ledgers(), since="30d", harness="claude", now=now
    )
    assert claude_only.harness_filter == "claude-code"
    assert claude_only.total_tasks == 3  # T1, T2, T4 (not T3 codex-only)

    text = render_stats_report(report)
    assert "First-pass yield: 50.0% (2/4 evaluated)" in text
    assert "Rework recovery: 50.0%" in text
    assert "gate:pytest -q: 3" in text
    assert "Open Kaizen items matching repeated failures:" in text

    with pytest.raises(StatsError):
        build_stats_report([], since="bad-window")


def test_kaizen_add_appends_without_mutating_git_index_and_cli_stats_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    for ledger in _sample_ledgers()[:2]:
        _write_ledger(repo, ledger["task_id"], ledger)

    monkeypatch.chdir(repo)
    runner = CliRunner()

    # Add two Kaizen entries via CLI
    res1 = runner.invoke(
        main,
        [
            "kaizen",
            "add",
            "--task",
            "T1",
            "--station",
            "review",
            "--symptom",
            "Missed edge case on DST transition",
            "--fix",
            "Add DST test pattern to CLAUDE.md",
        ],
    )
    assert res1.exit_code == 0, res1.output

    res2 = runner.invoke(
        main,
        [
            "kaizen",
            "add",
            "--task",
            "T2",
            "--station",
            "verify",
            "--symptom",
            "Flaky timeout in pytest",
            "--fix",
            "Use deterministic fake clock",
        ],
    )
    assert res2.exit_code == 0, res2.output

    # Git index MUST remain completely unmutated!
    assert _git(repo, "diff", "--cached") == ""
    assert KAIZEN_RELATIVE_PATH not in _git(repo, "ls-files").splitlines()
    kaizen_file = repo / KAIZEN_RELATIVE_PATH
    assert kaizen_file.is_file()
    content = kaizen_file.read_text()
    assert "## " in content
    assert "- **Task:** T1" in content
    assert "- **Station:** review" in content
    assert "Missed edge case on DST transition" in content
    assert "Add DST test pattern to CLAUDE.md" in content

    # kaizen list --json round-trips both entries cleanly
    listed = runner.invoke(main, ["kaizen", "list", "--json"])
    assert listed.exit_code == 0, listed.output
    parsed_list = json.loads(listed.output)
    assert len(parsed_list["entries"]) == 2
    assert parsed_list["entries"][0]["task_id"] == "T1"
    assert parsed_list["entries"][1]["station"] == "verify"

    # stats CLI reads ledgers from disk and emits valid JSON
    loaded = load_run_ledgers(repo)
    assert [item["task_id"] for item in loaded] == ["T1", "T2"]

    stats_res = runner.invoke(main, ["stats", "--json"])
    assert stats_res.exit_code == 0, stats_res.output
    stats_payload = json.loads(stats_res.output)
    assert stats_payload["schema_version"] == 1
    assert stats_payload["total_tasks"] == 2
    assert stats_payload["first_pass_yield"]["passed"] == 1

    # Validation errors fail closed
    with pytest.raises(KaizenError):
        append_kaizen_entry(repo, task_id="bad", station="review", symptom="x", fix="y")
    with pytest.raises(KaizenError):
        append_kaizen_entry(repo, task_id="T1", station="unknown", symptom="x", fix="y")
    with pytest.raises(KaizenError):
        append_kaizen_entry(
            repo, task_id="T1", station="review", symptom="   ", fix="y"
        )


def test_run_ledger_round_trips_all_canonical_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from machinist.lifecycle import TaskLifecycle
    from machinist.local_artifacts import read_task_json_artifact, sync_run_ledger
    from machinist.local_tasks import LocalTaskStore

    repo = _make_repo(tmp_path, monkeypatch)
    base_sha = _git(repo, "rev-parse", "HEAD")
    store = LocalTaskStore(repo)
    lifecycle = TaskLifecycle(repo / ".machinist/runs/local", repo_root=repo)

    scenarios = [
        (
            "integrated",
            {
                "spec_sha": "a" * 40,
                "candidate_sha": "b" * 40,
                "integration": {
                    "status": "integrated",
                    "reverified_base_sha": "c" * 40,
                    "integrated_sha": "d" * 40,
                    "observed_sha": "d" * 40,
                    "duration_seconds": 4.2,
                },
            },
        ),
        (
            "needs_human",
            {
                "spec_sha": "a" * 40,
                "rework": {
                    "status": "needs_human",
                    "reason": "rework_round_cap_reached",
                },
            },
        ),
        (
            "needs_rebase",
            {
                "spec_sha": "a" * 40,
                "candidate_sha": "b" * 40,
                "integration": {
                    "status": "needs_rebase",
                    "conflicting_paths": ["shared.py"],
                },
            },
        ),
        (
            "integration_gate_failed",
            {
                "spec_sha": "a" * 40,
                "candidate_sha": "b" * 40,
                "integration": {
                    "status": "integration_gate_failed",
                    "verification_report": {
                        "success": False,
                        "gates": [
                            {
                                "name": "tests",
                                "command": "pytest -q",
                                "required": True,
                                "status": "failed",
                            }
                        ],
                    },
                },
            },
        ),
        (
            "ready_to_integrate",
            {
                "spec_sha": "a" * 40,
                "candidate_sha": "b" * 40,
                "review_report": {
                    "completed": True,
                    "reviewed_sha": "b" * 40,
                    "verdict": "PASS",
                    "criteria": [],
                    "findings": [],
                },
            },
        ),
    ]

    for expected_outcome, updates in scenarios:
        task = store.create(
            f"Outcome {expected_outcome}", "Body", "main", base_sha, "machinist/"
        )
        task = store.update(task, **updates)
        sync_run_ledger(repo, task, lifecycle=lifecycle)
        loaded = read_task_json_artifact(repo, task.id, "run.json")
        assert loaded is not None
        assert loaded["schema_version"] == 1
        assert loaded["task_id"] == task.id
        assert loaded["outcome"] == expected_outcome
        if expected_outcome == "integrated":
            assert loaded["reverified_base_sha"] == "c" * 40
            assert loaded["integrated_sha"] == "d" * 40
            assert loaded["phase_durations_seconds"]["integrate"] == 4.2
        if expected_outcome == "integration_gate_failed":
            assert loaded["integration_failed_gates"] == ["pytest -q"]


def test_stats_single_round_advisory_review_fail_not_counted_as_rework_recovery() -> (
    None
):
    now = datetime(2026, 12, 12, 12, 0, tzinfo=UTC)
    ledgers = [
        {
            "schema_version": 1,
            "task_id": "T1",
            "created_at": "2026-12-11T10:00:00+00:00",
            "completed_at": "2026-12-11T10:05:00+00:00",
            "outcome": "ready_to_integrate",
            "risk_tier": "standard",
            "tripwires": [],
            "review_parse_status": "valid",
            "review_verdict": "FAIL",
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "codex",
                    "review_harness": "codex",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "FAIL",
                    "failed_criteria": ["AC-1"],
                }
            ],
            "phase_durations_seconds": {},
        },
        {
            "schema_version": 1,
            "task_id": "T2",
            "created_at": "2026-12-11T11:00:00+00:00",
            "completed_at": "2026-12-11T11:05:00+00:00",
            "outcome": "integrated",
            "risk_tier": "standard",
            "tripwires": [],
            "review_parse_status": "valid",
            "review_verdict": "FAIL",
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "codex",
                    "review_harness": "codex",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "FAIL",
                    "failed_criteria": ["AC-1"],
                }
            ],
            "phase_durations_seconds": {},
        },
        {
            "schema_version": 1,
            "task_id": "T3",
            "created_at": "2026-12-11T12:00:00+00:00",
            "completed_at": "2026-12-11T12:15:00+00:00",
            "outcome": "integrated",
            "risk_tier": "standard",
            "tripwires": [],
            "review_parse_status": "valid",
            "review_verdict": "PASS",
            "rounds": [
                {
                    "round": 1,
                    "implement_harness": "codex",
                    "review_harness": "codex",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "FAIL",
                    "failed_criteria": ["AC-1"],
                },
                {
                    "round": 2,
                    "implement_harness": "codex",
                    "review_harness": "codex",
                    "gate_status": "pass",
                    "failing_gates": [],
                    "review_verdict": "PASS",
                    "failed_criteria": [],
                },
            ],
            "phase_durations_seconds": {},
        },
    ]

    report = build_stats_report(ledgers, now=now)
    assert report.first_pass_yield["passed"] == 0
    assert report.first_pass_yield["total"] == 3
    assert report.rework_recovery["total_round1_failures"] == 3
    assert report.rework_recovery["recovered"] == 1
    assert report.rework_recovery["escalated_needs_human"] == 0
    assert report.rework_recovery["recovery_rate"] == round(1 / 3, 4)


def test_kaizen_add_and_list_json_include_stable_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    runner = CliRunner()

    add1 = runner.invoke(
        main,
        [
            "kaizen",
            "add",
            "--task",
            "T1",
            "--station",
            "verify",
            "--symptom",
            "Flaky pytest fixture",
            "--fix",
            "Pin seed in conftest.py",
            "--json",
        ],
    )
    assert add1.exit_code == 0, add1.output
    payload1 = json.loads(add1.output)
    assert payload1["schema_version"] == 1
    assert payload1["path"].endswith(".machinist/kaizen.md")
    assert payload1["entry"]["index"] == 1
    assert payload1["entry"]["task_id"] == "T1"
    assert payload1["entry"]["station"] == "verify"
    assert payload1["entry"]["status"] == "open"

    add2 = runner.invoke(
        main,
        [
            "kaizen",
            "add",
            "--task",
            "T2",
            "--station",
            "review",
            "--symptom",
            "Missing AC check",
            "--fix",
            "Tighten review checklist",
            "--json",
        ],
    )
    assert add2.exit_code == 0, add2.output
    payload2 = json.loads(add2.output)
    assert payload2["schema_version"] == 1
    assert payload2["path"].endswith(".machinist/kaizen.md")
    assert payload2["entry"]["index"] == 2
    assert payload2["entry"]["task_id"] == "T2"
    assert payload2["entry"]["station"] == "review"
    assert payload2["entry"]["status"] == "open"

    closed = runner.invoke(main, ["kaizen", "close", "--index", "1", "--json"])
    assert closed.exit_code == 0, closed.output
    closed_payload = json.loads(closed.output)
    assert closed_payload["schema_version"] == 1
    assert closed_payload["path"].endswith(".machinist/kaizen.md")
    assert closed_payload["entry"]["index"] == 1
    assert closed_payload["entry"]["status"] == "closed"

    open_json = runner.invoke(main, ["kaizen", "list", "--status", "open", "--json"])
    assert open_json.exit_code == 0, open_json.output
    open_entries = json.loads(open_json.output)["entries"]
    assert len(open_entries) == 1
    assert open_entries[0]["index"] == 2
    assert open_entries[0]["task_id"] == "T2"

    open_text = runner.invoke(main, ["kaizen", "list", "--status", "open"])
    assert open_text.exit_code == 0, open_text.output
    assert open_text.output.startswith("#2 ")

    all_json = runner.invoke(main, ["kaizen", "list", "--status", "all", "--json"])
    assert all_json.exit_code == 0, all_json.output
    all_entries = json.loads(all_json.output)["entries"]
    assert [(item["index"], item["status"]) for item in all_entries] == [
        (1, "closed"),
        (2, "open"),
    ]
    assert _git(repo, "diff", "--cached") == ""


def test_kaizen_close_by_index_preserves_custom_prose_and_git_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    kaizen_path = repo / KAIZEN_RELATIVE_PATH
    kaizen_path.parent.mkdir(parents=True, exist_ok=True)
    entry1_block = (
        "## 2026-12-10 — T1 [verify] (open)\n\n"
        "- **Task:** T1\n"
        "- **Station:** verify\n"
        "- **Status:** open\n"
        "- **Symptom:** Flaky test\n"
        "- **Fix:** Pin clock\n"
    )
    middle_prose = "\n### Operator Notes\n\nKeep every single byte of this prose.\n\n"
    entry2_heading = "## 2026-12-11 — T1 [review] (open)\n"
    entry2_body = (
        "\n"
        "- **Task:** T1\n"
        "- **Station:** review\n"
        "- **Status:** open\n"
        "- **Symptom:** Missed edge case\n"
        "- **Fix:** Update checklist\n"
        "\n"
        "Trailing operator note stays untouched.\n"
    )
    intro = "# Custom Kaizen Header\n\nIntro prose before entries.\n\n"
    original = intro + entry1_block + middle_prose + entry2_heading + entry2_body
    kaizen_path.write_bytes(original.encode("utf-8"))
    _git(repo, "add", KAIZEN_RELATIVE_PATH)
    _git(repo, "commit", "-qm", "track kaizen")

    monkeypatch.chdir(repo)
    runner = CliRunner()
    res = runner.invoke(main, ["kaizen", "close", "--index", "2", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["schema_version"] == 1
    assert payload["path"].endswith(".machinist/kaizen.md")
    assert payload["entry"]["index"] == 2
    assert payload["entry"]["status"] == "closed"

    expected = (
        intro
        + entry1_block
        + middle_prose
        + "## 2026-12-11 — T1 [review] (closed)\n"
        + "\n"
        "- **Task:** T1\n"
        "- **Station:** review\n"
        "- **Status:** closed\n"
        "- **Symptom:** Missed edge case\n"
        "- **Fix:** Update checklist\n"
        "\n"
        "Trailing operator note stays untouched.\n"
    )
    assert kaizen_path.read_bytes() == expected.encode("utf-8")
    assert _git(repo, "diff", "--cached") == ""


def test_kaizen_close_by_task_station_and_ambiguity_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    runner = CliRunner()

    missing = runner.invoke(main, ["kaizen", "close", "--index", "1"])
    assert missing.exit_code == 1
    assert "no Kaizen entries" in missing.output

    for task_id, station, symptom, fix in (
        ("T1", "verify", "Flaky suite", "Pin clock"),
        ("T1", "review", "Missed AC-2", "Add checklist item"),
        ("T2", "spec", "Ambiguous scope", "Require examples"),
    ):
        added = runner.invoke(
            main,
            [
                "kaizen",
                "add",
                "--task",
                task_id,
                "--station",
                station,
                "--symptom",
                symptom,
                "--fix",
                fix,
            ],
        )
        assert added.exit_code == 0, added.output

    ambiguous = runner.invoke(main, ["kaizen", "close", "--task", "T1"])
    assert ambiguous.exit_code == 1
    assert "#1" in ambiguous.output
    assert "#2" in ambiguous.output

    unique = runner.invoke(
        main, ["kaizen", "close", "--task", "T1", "--station", "review"]
    )
    assert unique.exit_code == 0, unique.output
    assert "#2" in unique.output

    already_closed_filter = runner.invoke(
        main, ["kaizen", "close", "--task", "T1", "--station", "review"]
    )
    assert already_closed_filter.exit_code == 1
    assert "already closed" in already_closed_filter.output

    already_closed_index = runner.invoke(main, ["kaizen", "close", "--index", "2"])
    assert already_closed_index.exit_code == 1
    assert "already closed" in already_closed_index.output

    no_match = runner.invoke(main, ["kaizen", "close", "--task", "T9"])
    assert no_match.exit_code == 1

    for bad_index in ("0", "-1", "99"):
        oob = runner.invoke(main, ["kaizen", "close", "--index", bad_index])
        assert oob.exit_code == 1, f"expected exit 1 for --index {bad_index}"

    for bad_args in (
        ["kaizen", "close", "--index", "1", "--task", "T1"],
        ["kaizen", "close"],
        ["kaizen", "close", "--station", "verify"],
        ["kaizen", "close", "--index", "1", "--station", "verify"],
    ):
        bad = runner.invoke(main, bad_args)
        assert bad.exit_code == 2, f"expected exit 2 for {bad_args}: {bad.output}"

    remaining = runner.invoke(main, ["kaizen", "close", "--task", "T1", "--json"])
    assert remaining.exit_code == 0, remaining.output
    assert json.loads(remaining.output)["entry"]["index"] == 1
    assert _git(repo, "diff", "--cached") == ""


def test_kaizen_close_inserts_missing_status_and_preserves_crlf(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    kaizen_path = repo / KAIZEN_RELATIVE_PATH
    kaizen_path.parent.mkdir(parents=True, exist_ok=True)
    original = (
        "# Log\r\n"
        "\r\n"
        "## 2026-12-12 — T1 [verify] (open)\r\n"
        "\r\n"
        "- **Task:** T1\r\n"
        "- **Station:** verify\r\n"
        "- **Symptom:** Flaky test\r\n"
        "- **Fix:** Fix fixture\r\n"
    )
    kaizen_path.write_bytes(original.encode("utf-8"))

    monkeypatch.chdir(repo)
    runner = CliRunner()
    res = runner.invoke(main, ["kaizen", "close", "--index", "1", "--json"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["entry"]["status"] == "closed"

    expected = (
        "# Log\r\n"
        "\r\n"
        "## 2026-12-12 — T1 [verify] (closed)\r\n"
        "\r\n"
        "- **Task:** T1\r\n"
        "- **Station:** verify\r\n"
        "- **Status:** closed\r\n"
        "- **Symptom:** Flaky test\r\n"
        "- **Fix:** Fix fixture\r\n"
    )
    assert kaizen_path.read_bytes() == expected.encode("utf-8")


def test_kaizen_close_task_reports_unsupported_status_separately(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    kaizen_path = repo / KAIZEN_RELATIVE_PATH
    kaizen_path.parent.mkdir(parents=True, exist_ok=True)
    kaizen_path.write_text(
        "# Log\n\n"
        "## 2026-12-12 — T1 [verify] (open)\n\n"
        "- **Task:** T1\n"
        "- **Station:** verify\n"
        "- **Status:** deferred\n"
        "- **Symptom:** Flaky test\n"
        "- **Fix:** Fix fixture\n",
        encoding="utf-8",
    )

    monkeypatch.chdir(repo)
    res = CliRunner().invoke(main, ["kaizen", "close", "--task", "T1"])
    assert res.exit_code == 1
    assert "already closed" not in res.output
    assert "unsupported status" in res.output
    assert "deferred" in res.output


def test_stats_counts_abandoned_tasks_without_skewing_evaluated_yield(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    ledgers = _sample_ledgers()[:2]
    abandoned_ledger = {
        "schema_version": 1,
        "task_id": "T9",
        "created_at": "2026-12-11T10:00:00+00:00",
        "completed_at": "2026-12-11T11:00:00+00:00",
        "outcome": "abandoned",
        "risk_tier": None,
        "tripwires": [],
        "rounds": [],
        "phase_durations_seconds": {"spec": 15.0},
    }
    for ledger in (*ledgers, abandoned_ledger):
        _write_ledger(repo, ledger["task_id"], ledger)

    now = datetime(2026, 12, 11, 16, 0, tzinfo=UTC)
    report = build_stats_report([*ledgers, abandoned_ledger], since="30d", now=now)
    assert report.total_tasks == 3
    assert report.evaluated_tasks == 2
    assert report.abandoned_tasks == 1
    assert report.to_dict()["abandoned_tasks"] == 1

    monkeypatch.chdir(repo)
    res = CliRunner().invoke(main, ["stats", "--json"])
    assert res.exit_code == 0, res.output
    payload = json.loads(res.output)
    assert payload["abandoned_tasks"] == 1
    assert payload["evaluated_tasks"] == 2


def test_kaizen_add_accepts_positional_task_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = _make_repo(tmp_path, monkeypatch)
    monkeypatch.chdir(repo)
    runner = CliRunner()

    positional = runner.invoke(
        main,
        [
            "kaizen",
            "add",
            "T1",
            "--station",
            "verify",
            "--symptom",
            "Flaky fixture",
            "--fix",
            "Pin random seed",
            "--json",
        ],
    )
    assert positional.exit_code == 0, positional.output
    entry1 = json.loads(positional.output)["entry"]

    flagged = runner.invoke(
        main,
        [
            "kaizen",
            "add",
            "--task",
            "T1",
            "--station",
            "verify",
            "--symptom",
            "Flaky fixture",
            "--fix",
            "Pin random seed",
            "--json",
        ],
    )
    assert flagged.exit_code == 0, flagged.output
    entry2 = json.loads(flagged.output)["entry"]
    assert {k: v for k, v in entry1.items() if k != "index"} == {
        k: v for k, v in entry2.items() if k != "index"
    }

    for bad_args in (
        [
            "kaizen",
            "add",
            "T1",
            "--task",
            "T1",
            "--station",
            "verify",
            "--symptom",
            "s",
            "--fix",
            "f",
        ],
        [
            "kaizen",
            "add",
            "T1",
            "--task",
            "T2",
            "--station",
            "verify",
            "--symptom",
            "s",
            "--fix",
            "f",
        ],
        [
            "kaizen",
            "add",
            "--station",
            "verify",
            "--symptom",
            "s",
            "--fix",
            "f",
        ],
        [
            "kaizen",
            "add",
            "42",
            "--station",
            "verify",
            "--symptom",
            "s",
            "--fix",
            "f",
        ],
    ):
        bad = runner.invoke(main, bad_args)
        assert bad.exit_code == 2, (bad_args, bad.output)
