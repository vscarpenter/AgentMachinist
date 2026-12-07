"""Spec acceptance-criteria binding and deterministic structured Review verdicts.

Specs may declare stable ``AC-n`` criteria with an explicit verification method
under ``## Acceptance Criteria``. Specs without those tags remain valid under a
legacy unstructured fallback so existing repositories require no migration.

Structured Review verdicts are controller-owned: the controller stamps exact
Task/SHA identity, enforces consistency (any ``met: false`` forces ``FAIL``)
and coverage (any missing Spec ``AC-n`` forces ``NEEDS_HUMAN``), and never lets
malformed Review output masquerade as ``PASS``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

from machinist.phases.review import ReviewPhaseError, _parse_finding

ALLOWED_VERIFY_METHODS: tuple[str, ...] = (
    "unit",
    "e2e",
    "command",
    "screenshot",
    "inspection",
)
_ALLOWED_VERIFY_SET = frozenset(ALLOWED_VERIFY_METHODS)
REVIEW_VERDICTS: tuple[str, ...] = ("PASS", "FAIL", "NEEDS_HUMAN")
_REVIEW_VERDICT_SET = frozenset(REVIEW_VERDICTS)
_MAX_REPORT_CHARS = 100_000
MAX_RECOMMENDED_CRITERIA_WARNING = 8

_HEADING = re.compile(r"^#{2,3}\s+(.+?)\s*#*\s*$")
_AC_LINE = re.compile(
    r"^\s*[-*]\s+\[(AC-[1-9][0-9]*)\]\s+(.+?)\s+\(verify:\s*([A-Za-z0-9_-]+)\)\.?\s*$",
    re.IGNORECASE,
)
_AC_CANDIDATE = re.compile(r"^\s*[-*]\s+\[(AC-[1-9][0-9]*)\]\s+(.+)$", re.IGNORECASE)
_AC_ID = re.compile(r"^AC-[1-9][0-9]*$")
_JSON_FENCE = re.compile(
    r"```json[ \t]*\r?\n(.*?)\r?\n[ \t]*```", re.DOTALL | re.IGNORECASE
)

Verdict = Literal["PASS", "FAIL", "NEEDS_HUMAN"]
ParseStatus = Literal["valid", "legacy", "invalid"]


class StructuredReviewParseError(ReviewPhaseError):
    """The Review Harness emitted missing, corrupt, or schema-invalid JSON."""


@dataclass(frozen=True)
class AcceptanceCriterion:
    id: str
    text: str
    verify: str


@dataclass(frozen=True)
class SpecCriteriaResult:
    criteria: tuple[AcceptanceCriterion, ...]
    legacy_unstructured: bool
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class CriterionEvaluation:
    id: str
    verify: str
    met: bool
    evidence: str
    gap: str | None = None


@dataclass(frozen=True)
class StructuredReviewVerdict:
    schema_version: int
    task_id: str
    round: int
    spec_sha: str
    candidate_sha: str
    verdict: Verdict
    criteria: tuple[CriterionEvaluation, ...]
    findings: tuple[dict[str, Any], ...]
    summary: str
    review_parse_status: ParseStatus
    override_reasons: tuple[str, ...] = ()
    missing_criteria: tuple[str, ...] = ()

    def as_review_json(self) -> dict[str, Any]:
        """Return the canonical ``review.json`` artifact payload."""
        return {
            "schema_version": self.schema_version,
            "task_id": self.task_id,
            "round": self.round,
            "spec_sha": self.spec_sha,
            "candidate_sha": self.candidate_sha,
            "verdict": self.verdict,
            "criteria": [asdict(item) for item in self.criteria],
            "findings": [dict(item) for item in self.findings],
            "summary": self.summary,
            "override_reasons": list(self.override_reasons),
            "missing_criteria": list(self.missing_criteria),
            "review_parse_status": self.review_parse_status,
        }

    def as_task_review_report(self) -> dict[str, Any]:
        """Return the LocalTask ``review_report`` payload preserving v1 compatibility."""
        return {
            "version": 1,
            "reviewed_sha": self.candidate_sha,
            "completed": True,
            **self.as_review_json(),
        }


def parse_spec_criteria(spec_text: str) -> SpecCriteriaResult:
    """Parse ``AC-n`` criteria and verify tags from ``## Acceptance Criteria``."""
    in_section = False
    criteria: list[AcceptanceCriterion] = []
    warnings: list[str] = []
    seen_ids: set[str] = set()

    for line in spec_text.splitlines():
        heading = _HEADING.match(line)
        if heading:
            in_section = heading.group(1).strip().casefold() == "acceptance criteria"
            continue
        if not in_section:
            continue
        matched = _AC_LINE.match(line)
        if matched:
            raw_id, text, raw_verify = matched.groups()
            criterion_id = raw_id.upper()
            verify = raw_verify.strip().casefold()
            if verify not in _ALLOWED_VERIFY_SET:
                allowed = ", ".join(ALLOWED_VERIFY_METHODS)
                warnings.append(
                    f"Criterion {criterion_id} has unrecognized verify tag '{raw_verify}' "
                    f"(allowed: {allowed})."
                )
                continue
            if criterion_id in seen_ids:
                warnings.append(
                    f"Duplicate acceptance criterion ID '{criterion_id}' ignored."
                )
                continue
            seen_ids.add(criterion_id)
            criteria.append(
                AcceptanceCriterion(id=criterion_id, text=text.strip(), verify=verify)
            )
            continue
        candidate = _AC_CANDIDATE.match(line)
        if candidate:
            criterion_id = candidate.group(1).upper()
            warnings.append(
                f"Criterion {criterion_id} is missing a valid '(verify: <method>)' tag."
            )

    legacy = len(criteria) == 0
    if legacy:
        warnings.append(
            "Spec has 0 structured acceptance criteria; legacy unstructured fallback applies."
        )
    elif len(criteria) > MAX_RECOMMENDED_CRITERIA_WARNING:
        warnings.append(
            f"Spec has {len(criteria)} acceptance criteria; target 3 to 6 "
            f"(exceeds {MAX_RECOMMENDED_CRITERIA_WARNING})."
        )
    return SpecCriteriaResult(
        criteria=tuple(criteria),
        legacy_unstructured=legacy,
        warnings=tuple(warnings),
    )


def check_spec_criteria(spec_text: str) -> dict[str, Any]:
    """Return JSON-safe acceptance criteria facts for ``check_spec`` and ``run.json``."""
    parsed = parse_spec_criteria(spec_text)
    return {
        "criteria": [asdict(item) for item in parsed.criteria],
        "count": len(parsed.criteria),
        "legacy_unstructured": parsed.legacy_unstructured,
        "warnings": list(parsed.warnings),
    }


def evaluate_structured_review(
    raw_output: str,
    *,
    task_id: str,
    round_number: int,
    spec_sha: str,
    candidate_sha: str,
    spec_criteria: tuple[AcceptanceCriterion, ...],
) -> tuple[StructuredReviewVerdict, str | None]:
    """Parse Review output and enforce deterministic controller verdict invariants."""
    if not isinstance(raw_output, str) or len(raw_output) > _MAX_REPORT_CHARS:
        raise StructuredReviewParseError(
            f"review report exceeds {_MAX_REPORT_CHARS} characters"
        )
    raw_obj, prose = _extract_review_json(raw_output)
    if not isinstance(raw_obj, dict):
        raise StructuredReviewParseError("review report must be a JSON object")

    structured = any(
        key in raw_obj for key in ("verdict", "criteria", "schema_version")
    )
    if structured:
        verdict_value, criteria, findings, summary = _parse_structured_payload(raw_obj)
        parse_status: ParseStatus = "valid"
    else:
        verdict_value, criteria, findings, summary = _parse_legacy_payload(raw_obj)
        parse_status = "legacy"

    final_verdict: Verdict = verdict_value
    overrides: list[str] = []

    # Consistency invariant: any met=false forces FAIL regardless of LLM verdict.
    if any(not item.met for item in criteria):
        if final_verdict != "FAIL":
            overrides.append("unmet_criterion")
        final_verdict = "FAIL"

    # Coverage invariant: every AC-n from the approved Spec must appear in criteria[].
    seen_ids = {item.id for item in criteria}
    missing = tuple(item.id for item in spec_criteria if item.id not in seen_ids)
    if missing:
        final_verdict = "NEEDS_HUMAN"
        overrides.append("incomplete_criterion_coverage")

    return (
        StructuredReviewVerdict(
            schema_version=1,
            task_id=task_id,
            round=round_number,
            spec_sha=spec_sha,
            candidate_sha=candidate_sha,
            verdict=final_verdict,
            criteria=criteria,
            findings=findings,
            summary=summary,
            review_parse_status=parse_status,
            override_reasons=tuple(overrides),
            missing_criteria=missing,
        ),
        prose,
    )


def invalid_review_verdict(
    *,
    task_id: str,
    round_number: int,
    spec_sha: str,
    candidate_sha: str,
    error: str,
) -> StructuredReviewVerdict:
    """Construct a fail-closed NEEDS_HUMAN verdict when Review output is unparsable."""
    return StructuredReviewVerdict(
        schema_version=1,
        task_id=task_id,
        round=round_number,
        spec_sha=spec_sha,
        candidate_sha=candidate_sha,
        verdict="NEEDS_HUMAN",
        criteria=(),
        findings=(),
        summary=f"Review output could not be parsed as valid JSON: {error}",
        review_parse_status="invalid",
        override_reasons=("invalid_review_json",),
        missing_criteria=(),
    )


def format_criteria_checklist(review_payload: Mapping[str, Any] | None) -> list[str]:
    """Render compact ``[PASS] AC-1 (unit)`` checklist lines for CLI status/inspect."""
    if not isinstance(review_payload, Mapping):
        return []
    raw_criteria = review_payload.get("criteria")
    if not isinstance(raw_criteria, list):
        return []
    lines: list[str] = []
    for item in raw_criteria:
        if not isinstance(item, Mapping):
            continue
        criterion_id = item.get("id")
        verify = item.get("verify")
        met = item.get("met")
        if (
            isinstance(criterion_id, str)
            and isinstance(verify, str)
            and type(met) is bool
        ):
            status = "PASS" if met else "FAIL"
            lines.append(f"[{status}] {criterion_id} ({verify})")
    missing = review_payload.get("missing_criteria")
    if isinstance(missing, list):
        for criterion_id in missing:
            if isinstance(criterion_id, str):
                lines.append(f"[MISSING] {criterion_id}")
    return lines


def render_review_markdown(
    *,
    task_id: str,
    title: str,
    candidate_sha: str,
    report: Mapping[str, Any],
    prose: str | None = None,
) -> str:
    """Render deterministic Review Markdown for ``T<n>-report.md`` and ``review.md``."""
    verdict = report.get("verdict")
    lines = [
        f"# Local Task {task_id}: {title}",
        "",
        f"Candidate: `{candidate_sha}`",
    ]
    if isinstance(verdict, str):
        lines.append(f"Verdict: `{verdict}`")
    overrides = report.get("override_reasons")
    if isinstance(overrides, list) and overrides:
        lines.append(f"Controller overrides: {', '.join(str(r) for r in overrides)}")
    lines.extend(
        [
            "",
            "Independent Review completed. Findings are advisory; human integration is a separate decision.",
            "",
            str(report.get("summary", "")),
        ]
    )
    if prose:
        lines.extend(["", "## Reviewer Notes", "", prose])
    checklist = format_criteria_checklist(report)
    if checklist:
        lines.extend(["", "## Acceptance Criteria", ""])
        for item in report.get("criteria", ()):
            if not isinstance(item, Mapping):
                continue
            status = "PASS" if item.get("met") is True else "FAIL"
            lines.append(
                f"- [{status}] {item.get('id')} ({item.get('verify')}): {item.get('evidence')}"
            )
            if item.get("gap"):
                lines.append(f"  - Gap: {item.get('gap')}")
        for missing_id in report.get("missing_criteria", ()):
            lines.append(f"- [MISSING] {missing_id}: omitted from Review output")
    findings = report.get("findings") or []
    lines.extend(["", f"## Findings ({len(findings)})"])
    for finding in findings:
        lines.extend(
            [
                "",
                f"### {finding['severity']}: {finding['file']}:{finding['line']}",
                "",
                finding["message"],
                "",
                f"Remediation: {finding['remediation']}",
            ]
        )
    if not findings:
        lines.extend(["", "No findings reported."])
    return "\n".join(lines) + "\n"


def _extract_review_json(payload: str) -> tuple[Any, str | None]:
    fenced = list(_JSON_FENCE.finditer(payload))
    if len(fenced) > 1:
        raise StructuredReviewParseError("review report contains multiple JSON blocks")
    if len(fenced) == 1:
        match = fenced[0]
        raw_json = match.group(1).strip()
        try:
            obj, end = json.JSONDecoder().raw_decode(raw_json)
        except (ValueError, TypeError) as exc:
            raise StructuredReviewParseError(
                "review report must be valid JSON"
            ) from exc
        if raw_json[end:].strip():
            raise StructuredReviewParseError(
                "review JSON block has trailing content after the object"
            )
        prose_parts = [
            payload[: match.start()].strip(),
            payload[match.end() :].strip(),
        ]
        prose = "\n\n".join(part for part in prose_parts if part) or None
        return obj, prose

    text = payload.strip()
    start = text.find("{")
    if start < 0:
        raise StructuredReviewParseError("review report must be valid JSON")
    try:
        obj, end = json.JSONDecoder().raw_decode(text, start)
    except (ValueError, TypeError) as exc:
        raise StructuredReviewParseError("review report must be valid JSON") from exc
    trailer = text[end:].strip()
    if trailer.startswith("```"):
        trailer = trailer[3:].strip()
    if trailer:
        raise StructuredReviewParseError(
            "review report has content after the JSON object"
        )
    leading = text[:start].strip()
    if leading.endswith("```"):
        leading = leading[:-3].strip()
    return obj, leading or None


def _parse_structured_payload(
    raw: dict[str, Any],
) -> tuple[Verdict, tuple[CriterionEvaluation, ...], tuple[dict[str, Any], ...], str]:
    schema_version = raw.get("schema_version")
    legacy_version = raw.get("version")
    if schema_version is not None:
        if type(schema_version) is not int or schema_version != 1:
            raise StructuredReviewParseError("review report schema_version must be 1")
    elif legacy_version is not None:
        if type(legacy_version) is not int or legacy_version != 1:
            raise StructuredReviewParseError("review report version must be 1")
    else:
        raise StructuredReviewParseError("review report schema_version must be 1")

    verdict = raw.get("verdict")
    if not isinstance(verdict, str) or verdict not in _REVIEW_VERDICT_SET:
        raise StructuredReviewParseError(
            "review report verdict must be PASS, FAIL, or NEEDS_HUMAN"
        )
    summary = _nonempty_text(raw.get("summary"), "summary")

    raw_criteria = raw.get("criteria")
    if not isinstance(raw_criteria, list):
        raise StructuredReviewParseError("review report criteria must be a list")
    criteria: list[CriterionEvaluation] = []
    seen_ids: set[str] = set()
    for item in raw_criteria:
        parsed_item = _parse_criterion(item)
        if parsed_item.id in seen_ids:
            raise StructuredReviewParseError(
                f"review report contains duplicate criterion '{parsed_item.id}'"
            )
        seen_ids.add(parsed_item.id)
        criteria.append(parsed_item)

    raw_findings = raw.get("findings")
    if not isinstance(raw_findings, list):
        raise StructuredReviewParseError("review report findings must be a list")
    findings = tuple(asdict(_parse_finding(item)) for item in raw_findings)
    return verdict, tuple(criteria), findings, summary  # type: ignore[return-value]


def _parse_legacy_payload(
    raw: dict[str, Any],
) -> tuple[Verdict, tuple[CriterionEvaluation, ...], tuple[dict[str, Any], ...], str]:
    version = raw.get("version")
    if type(version) is not int or version != 1:
        raise StructuredReviewParseError("review report version must be 1")
    summary = _nonempty_text(raw.get("summary"), "summary")
    raw_findings = raw.get("findings")
    if not isinstance(raw_findings, list):
        raise StructuredReviewParseError("review report findings must be a list")
    findings = tuple(asdict(_parse_finding(item)) for item in raw_findings)
    return "PASS", (), findings, summary


def _parse_criterion(raw: object) -> CriterionEvaluation:
    if not isinstance(raw, dict):
        raise StructuredReviewParseError("each review criterion must be an object")
    criterion_id = _nonempty_text(raw.get("id"), "criterion id").upper()
    if _AC_ID.fullmatch(criterion_id) is None:
        raise StructuredReviewParseError(
            f"review criterion id '{criterion_id}' must look like AC-1"
        )
    verify = _nonempty_text(raw.get("verify"), "criterion verify").casefold()
    if verify not in _ALLOWED_VERIFY_SET:
        allowed = ", ".join(ALLOWED_VERIFY_METHODS)
        raise StructuredReviewParseError(
            f"review criterion verify '{verify}' must be one of: {allowed}"
        )
    met = raw.get("met")
    if type(met) is not bool:
        raise StructuredReviewParseError("review criterion met must be a boolean")
    evidence = _nonempty_text(raw.get("evidence"), "criterion evidence")
    gap = raw.get("gap")
    if gap is not None:
        if not isinstance(gap, str) or "\x00" in gap:
            raise StructuredReviewParseError(
                "review criterion gap must be null or text without NUL bytes"
            )
        gap = gap.strip() or None
    return CriterionEvaluation(
        id=criterion_id,
        verify=verify,
        met=met,
        evidence=evidence,
        gap=gap,
    )


def _nonempty_text(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise StructuredReviewParseError(
            f"review report {field} must be non-empty text"
        )
    return value.strip()
