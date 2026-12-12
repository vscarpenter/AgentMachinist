"""Unit tests for Phase 4 rework config, fingerprinting, eligibility, and prompts."""

from __future__ import annotations

from pathlib import Path

import pytest

from machinist.config import MachinistConfig, VerificationGateConfig
from machinist.rework import (
    ReworkPromptContext,
    extract_gate_failure_details,
    failure_fingerprint,
    is_rework_eligible_gate_failure,
    render_rework_prompt,
    rework_branch_name,
)


def test_rework_config_defaults_bounds_and_mutual_exclusion() -> None:
    default = MachinistConfig()
    assert default.rework.max_rounds == 0
    assert default.rework.on_cap == "needs_human"
    assert default.rework.stop_on_repeat_failure is True
    assert default.rework.trigger_on_gate_fail is True
    assert default.rework.trigger_on_review_fail is True

    valid = MachinistConfig.model_validate(
        {
            "rework": {
                "max_rounds": 3,
                "on_cap": "needs_human",
                "stop_on_repeat_failure": False,
                "trigger_on_gate_fail": True,
                "trigger_on_review_fail": False,
            }
        }
    )
    assert valid.rework.max_rounds == 3
    assert valid.rework.stop_on_repeat_failure is False

    # Rejects invalid on_cap, out-of-range max_rounds, or simultaneous repair + rework
    for bad in (
        {"rework": {"on_cap": "fail"}},
        {"rework": {"on_cap": "auto_merge"}},
        {"rework": {"max_rounds": -1}},
        {"rework": {"max_rounds": 4}},
        {"rework": {"max_rounds": True}},
        {
            "verification": {"repair": {"max_attempts": 1}},
            "rework": {"max_rounds": 1},
        },
    ):
        with pytest.raises(ValueError):
            MachinistConfig.model_validate(bad)


def test_rework_branch_name_respects_prefix() -> None:
    assert rework_branch_name("machinist/", "T1", 1) == "machinist/T1-r1"
    assert rework_branch_name("agent/", "T12", 2) == "agent/T12-r2"
    assert rework_branch_name("custom", "T3", 3) == "custom/T3-r3"


def test_is_rework_eligible_gate_failure_rejects_cancelled_and_mutation() -> None:
    assert is_rework_eligible_gate_failure(
        {
            "success": False,
            "gates": [
                {
                    "name": "tests",
                    "command": "pytest",
                    "required": True,
                    "status": "failed",
                    "returncode": 1,
                }
            ],
        }
    )
    assert not is_rework_eligible_gate_failure({"success": True, "gates": []})
    assert not is_rework_eligible_gate_failure(
        {
            "success": False,
            "gates": [
                {
                    "name": "tests",
                    "command": "pytest",
                    "required": True,
                    "status": "cancelled",
                }
            ],
        }
    )
    assert not is_rework_eligible_gate_failure(
        {
            "success": False,
            "gates": [
                {
                    "name": "fmt",
                    "command": "ruff",
                    "required": True,
                    "status": "mutation_detected",
                }
            ],
        }
    )


def test_failure_fingerprint_is_deterministic_and_criterion_order_independent() -> None:
    fp_a = failure_fingerprint(
        trigger="review_fail", failing_criterion_ids=["AC-3", "AC-1", "AC-3"]
    )
    fp_b = failure_fingerprint(
        trigger="review_fail", failing_criterion_ids=["AC-1", "AC-3"]
    )
    fp_c = failure_fingerprint(trigger="review_fail", failing_criterion_ids=["AC-2"])
    fp_gate = failure_fingerprint(trigger="gate_fail", failing_gates=[("pytest -q", 1)])
    fp_gate_code2 = failure_fingerprint(
        trigger="gate_fail", failing_gates=[("pytest -q", 2)]
    )

    assert fp_a == fp_b
    assert fp_a.startswith("sha256:")
    assert fp_a != fp_c
    assert fp_gate != fp_gate_code2
    assert fp_a != fp_gate


def test_extract_gate_failure_details_reads_bounded_sanitized_log(
    tmp_path: Path,
) -> None:
    log_file = tmp_path / "tests.log"
    log_file.write_text("AssertionError: expected 2 got 1\n")
    report = {
        "success": False,
        "gates": [
            {
                "name": "tests",
                "command": "pytest -q",
                "required": True,
                "status": "failed",
                "returncode": 1,
                "log_path": str(log_file),
            }
        ],
    }

    failing, tail = extract_gate_failure_details(report)
    assert failing == [("pytest -q", 1)]
    assert "Gate `tests`" in tail
    assert "AssertionError: expected 2 got 1" in tail


def test_render_rework_prompt_includes_only_approved_spec_state_and_failure() -> None:
    spec = "## Summary\nReturn 2.\n\n## Acceptance Criteria\n- [AC-1] Returns 2. (verify: unit)\n"
    gate_prompt = render_rework_prompt(
        task_id="T1",
        spec_sha="a" * 40,
        spec=spec,
        context=ReworkPromptContext(
            round_number=2,
            trigger="gate_fail",
            parent_sha="b" * 40,
            round_branch="machinist/T1-r1",
            diff_stat=" app.py | 2 +-\n 1 file changed",
            gate_failure_tail="AssertionError: expected 2",
        ),
        gates=(VerificationGateConfig(name="tests", command="pytest -q"),),
    )
    assert "fresh-session Rework Round 2" in gate_prompt
    assert "no prior conversation history" in gate_prompt
    assert "a" * 40 in gate_prompt
    assert "b" * 40 in gate_prompt
    assert "machinist/T1-r1" in gate_prompt
    assert "AssertionError: expected 2" in gate_prompt
    assert "## Independent Review Failure" not in gate_prompt

    review_prompt = render_rework_prompt(
        task_id="T1",
        spec_sha="a" * 40,
        spec=spec,
        context=ReworkPromptContext(
            round_number=2,
            trigger="review_fail",
            parent_sha="b" * 40,
            round_branch="machinist/T1-r1",
            diff_stat=" app.py | 2 +-",
            unmet_criteria=(
                {
                    "id": "AC-1",
                    "verify": "unit",
                    "met": False,
                    "gap": "Still returns 1",
                },
            ),
            findings=(
                {"severity": "high", "title": "Wrong return value", "file": "app.py"},
            ),
            review_summary="AC-1 not met.",
        ),
    )
    assert "## Independent Review Failure" in review_prompt
    assert "Still returns 1" in review_prompt
    assert "Wrong return value" in review_prompt
    assert "## Failing Verification Gate Output" not in review_prompt
