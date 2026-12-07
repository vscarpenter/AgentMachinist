"""Contract tests for Spec acceptance-criteria binding and structured Review verdicts."""

from __future__ import annotations

import json

import pytest

from machinist.criteria import (
    ALLOWED_VERIFY_METHODS,
    StructuredReviewParseError,
    check_spec_criteria,
    evaluate_structured_review,
    format_criteria_checklist,
    invalid_review_verdict,
    parse_spec_criteria,
)

SPEC_SHA = "a" * 40
CANDIDATE_SHA = "b" * 40

SAMPLE_SPEC = """\
# Spec: Timezone validation (T1)

## Summary
Reject invalid timezones cleanly.

## Acceptance Criteria
- [AC-1] Invalid timezone strings raise `ValueError` with the offending value in the message. (verify: unit)
- [AC-2] CLI exits with code 2 and prints guidance without a traceback. (verify: command)
- [AC-3] Error banner renders cleanly at 1280px and 390px viewports. (verify: screenshot)

## Requirements
- Validate IANA names.

## Proposed approach
Update tz parser and CLI handler.

## Risks
None identified.

## Testing plan
Run unit tests and CLI smoke tests.

## Out of scope
DST migration.

## Open questions
None.
"""


def test_parse_spec_criteria_extracts_stable_ids_and_verify_methods():
    result = parse_spec_criteria(SAMPLE_SPEC)

    assert not result.legacy_unstructured
    assert result.warnings == ()
    assert [(item.id, item.verify) for item in result.criteria] == [
        ("AC-1", "unit"),
        ("AC-2", "command"),
        ("AC-3", "screenshot"),
    ]
    assert "offending value" in result.criteria[0].text
    assert set(ALLOWED_VERIFY_METHODS) == {
        "unit",
        "e2e",
        "command",
        "screenshot",
        "inspection",
    }


def test_parse_spec_criteria_supports_all_verify_tags_and_legacy_fallback():
    spec_all = (
        "## Acceptance Criteria\n"
        "- [AC-1] Unit check. (verify: unit)\n"
        "* [AC-2] End-to-end check. (verify: e2e)\n"
        "- [AC-3] Command check. (verify: command)\n"
        "- [AC-4] Screenshot check. (verify: screenshot)\n"
        "- [AC-5] Inspection check. (verify: inspection)\n"
    )
    parsed = parse_spec_criteria(spec_all)
    assert [item.verify for item in parsed.criteria] == [
        "unit",
        "e2e",
        "command",
        "screenshot",
        "inspection",
    ]
    assert not parsed.legacy_unstructured
    assert parsed.warnings == ()

    legacy = parse_spec_criteria("# Spec\n\n## Requirements\n- Keep it simple.\n")
    assert legacy.criteria == ()
    assert legacy.legacy_unstructured is True
    assert any(
        "0" in warning or "legacy" in warning.lower() for warning in legacy.warnings
    )


def test_parse_spec_criteria_emits_non_blocking_warning_above_eight_criteria():
    lines = ["## Acceptance Criteria"] + [
        f"- [AC-{index}] Criterion {index}. (verify: unit)" for index in range(1, 10)
    ]
    result = parse_spec_criteria("\n".join(lines) + "\n")

    assert len(result.criteria) == 9
    assert not result.legacy_unstructured
    assert any("9" in warning and "8" in warning for warning in result.warnings)


def test_parse_spec_criteria_warns_on_duplicate_id_and_unknown_verify_tag():
    spec = (
        "## Acceptance Criteria\n"
        "- [AC-1] First check. (verify: unit)\n"
        "- [AC-1] Duplicate ID. (verify: command)\n"
        "- [AC-2] Invalid method. (verify: vibes)\n"
    )
    result = parse_spec_criteria(spec)

    assert [item.id for item in result.criteria] == ["AC-1"]
    assert any("duplicate" in warning.lower() for warning in result.warnings)
    assert any("vibes" in warning for warning in result.warnings)


def test_check_spec_criteria_returns_json_safe_summary():
    summary = check_spec_criteria(SAMPLE_SPEC)
    assert summary["count"] == 3
    assert summary["legacy_unstructured"] is False
    assert summary["warnings"] == []
    assert [entry["id"] for entry in summary["criteria"]] == ["AC-1", "AC-2", "AC-3"]


def test_evaluate_structured_review_valid_pass_and_stamps_controller_fields():
    spec_criteria = parse_spec_criteria(SAMPLE_SPEC).criteria
    raw = (
        "Reviewed all criteria independently.\n\n"
        "```json\n"
        + json.dumps(
            {
                "schema_version": 1,
                "task_id": "SPOOFED",
                "round": 99,
                "spec_sha": "0" * 40,
                "candidate_sha": "1" * 40,
                "verdict": "PASS",
                "criteria": [
                    {
                        "id": "AC-1",
                        "verify": "unit",
                        "met": True,
                        "evidence": "pytest passed test_invalid_tz",
                        "gap": None,
                    },
                    {
                        "id": "AC-2",
                        "verify": "command",
                        "met": True,
                        "evidence": "exit code 2 verified in CLI test",
                        "gap": None,
                    },
                    {
                        "id": "AC-3",
                        "verify": "screenshot",
                        "met": True,
                        "evidence": "inspected viewport layout tests",
                        "gap": None,
                    },
                ],
                "findings": [],
                "summary": "All acceptance criteria satisfied within Spec scope.",
            }
        )
        + "\n```\n"
    )

    verdict, prose = evaluate_structured_review(
        raw,
        task_id="T1",
        round_number=1,
        spec_sha=SPEC_SHA,
        candidate_sha=CANDIDATE_SHA,
        spec_criteria=spec_criteria,
    )

    assert verdict.verdict == "PASS"
    assert verdict.review_parse_status == "valid"
    assert verdict.override_reasons == ()
    assert verdict.task_id == "T1"
    assert verdict.round == 1
    assert verdict.spec_sha == SPEC_SHA
    assert verdict.candidate_sha == CANDIDATE_SHA
    assert prose == "Reviewed all criteria independently."


def test_evaluate_structured_review_overrides_pass_to_fail_when_any_criterion_unmet():
    spec_criteria = parse_spec_criteria(SAMPLE_SPEC).criteria
    raw = json.dumps(
        {
            "schema_version": 1,
            "verdict": "PASS",
            "criteria": [
                {
                    "id": "AC-1",
                    "verify": "unit",
                    "met": True,
                    "evidence": "unit test passes",
                    "gap": None,
                },
                {
                    "id": "AC-2",
                    "verify": "command",
                    "met": False,
                    "evidence": "CLI exited with code 1 and traceback",
                    "gap": "Missing exit code 2 handling",
                },
                {
                    "id": "AC-3",
                    "verify": "screenshot",
                    "met": True,
                    "evidence": "layout checked",
                    "gap": None,
                },
            ],
            "findings": [],
            "summary": "Looks mostly good.",
        }
    )

    verdict, _prose = evaluate_structured_review(
        raw,
        task_id="T1",
        round_number=1,
        spec_sha=SPEC_SHA,
        candidate_sha=CANDIDATE_SHA,
        spec_criteria=spec_criteria,
    )

    assert verdict.verdict == "FAIL"
    assert "unmet_criterion" in verdict.override_reasons
    assert format_criteria_checklist(verdict.as_review_json()) == [
        "[PASS] AC-1 (unit)",
        "[FAIL] AC-2 (command)",
        "[PASS] AC-3 (screenshot)",
    ]


def test_evaluate_structured_review_overrides_to_needs_human_on_incomplete_coverage():
    spec_criteria = parse_spec_criteria(SAMPLE_SPEC).criteria
    raw = json.dumps(
        {
            "schema_version": 1,
            "verdict": "PASS",
            "criteria": [
                {
                    "id": "AC-1",
                    "verify": "unit",
                    "met": True,
                    "evidence": "unit test passes",
                    "gap": None,
                }
            ],
            "findings": [],
            "summary": "AC-1 passed.",
        }
    )

    verdict, _prose = evaluate_structured_review(
        raw,
        task_id="T1",
        round_number=1,
        spec_sha=SPEC_SHA,
        candidate_sha=CANDIDATE_SHA,
        spec_criteria=spec_criteria,
    )

    assert verdict.verdict == "NEEDS_HUMAN"
    assert "incomplete_criterion_coverage" in verdict.override_reasons
    assert verdict.missing_criteria == ("AC-2", "AC-3")


def test_evaluate_structured_review_preserves_legacy_v1_for_unstructured_spec():
    raw = json.dumps(
        {
            "version": 1,
            "summary": "Candidate matches the legacy Spec.",
            "findings": [],
        }
    )

    verdict, _prose = evaluate_structured_review(
        raw,
        task_id="T1",
        round_number=1,
        spec_sha=SPEC_SHA,
        candidate_sha=CANDIDATE_SHA,
        spec_criteria=(),
    )

    assert verdict.verdict == "PASS"
    assert verdict.review_parse_status == "legacy"
    assert verdict.criteria == ()
    assert verdict.override_reasons == ()


def test_evaluate_structured_review_legacy_payload_triggers_incomplete_coverage_for_structured_spec():
    spec_criteria = parse_spec_criteria(SAMPLE_SPEC).criteria
    raw = json.dumps(
        {
            "version": 1,
            "summary": "Looks good.",
            "findings": [],
        }
    )

    verdict, _prose = evaluate_structured_review(
        raw,
        task_id="T1",
        round_number=1,
        spec_sha=SPEC_SHA,
        candidate_sha=CANDIDATE_SHA,
        spec_criteria=spec_criteria,
    )

    assert verdict.verdict == "NEEDS_HUMAN"
    assert "incomplete_criterion_coverage" in verdict.override_reasons
    assert verdict.missing_criteria == ("AC-1", "AC-2", "AC-3")


@pytest.mark.parametrize(
    "bad_output",
    [
        "Not JSON at all.",
        '{"schema_version": 1, "verdict": "MAYBE", "criteria": [], "findings": [], "summary": "x"}',
        '{"schema_version": 2, "verdict": "PASS", "criteria": [], "findings": [], "summary": "x"}',
        '{"schema_version": 1, "verdict": "PASS", "criteria": [{"id": "AC-1", "verify": "unit", "met": "yes", "evidence": "ok", "gap": null}], "findings": [], "summary": "x"}',
        '{"schema_version": 1, "verdict": "PASS", "criteria": [{"id": "AC-1", "verify": "bogus", "met": true, "evidence": "ok", "gap": null}], "findings": [], "summary": "x"}',
        '```json\n{"schema_version": 1}\n```\n```json\n{"schema_version": 1}\n```',
    ],
)
def test_evaluate_structured_review_rejects_malformed_or_invalid_schema(bad_output):
    with pytest.raises(StructuredReviewParseError):
        evaluate_structured_review(
            bad_output,
            task_id="T1",
            round_number=1,
            spec_sha=SPEC_SHA,
            candidate_sha=CANDIDATE_SHA,
            spec_criteria=(),
        )


def test_invalid_review_verdict_never_masquerades_as_pass():
    verdict = invalid_review_verdict(
        task_id="T1",
        round_number=1,
        spec_sha=SPEC_SHA,
        candidate_sha=CANDIDATE_SHA,
        error="review report must be valid JSON",
    )

    payload = verdict.as_review_json()
    assert payload["schema_version"] == 1
    assert payload["verdict"] == "NEEDS_HUMAN"
    assert verdict.review_parse_status == "invalid"
    assert "invalid_review_json" in payload["override_reasons"]
