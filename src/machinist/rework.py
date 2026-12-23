"""Bounded fresh-session rework prompts, eligibility, and loop-breaking hashes.

Rework never resumes a prior Harness session. Each rework round starts a fresh
Implementation Harness from the controller-preserved prior round commit using
only the unchanged approved Spec, current workshop HEAD/diff summary, and the
structured failure context (gate tail or unmet Review criteria/findings).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from machinist.config import VerificationGateConfig
from machinist.diagnostics import sanitize_diagnostic
from machinist.runtime_paths import RuntimePathError, read_text_file

_MAX_LOG_READ_BYTES = 512 * 1024
_DEFAULT_TAIL_CHARS = 8_000


@dataclass(frozen=True)
class ReworkPromptContext:
    """Deterministic, zero-carryover input for one fresh-session rework round."""

    round_number: int
    trigger: Literal["gate_fail", "review_fail"]
    parent_sha: str
    round_branch: str
    diff_stat: str
    gate_failure_tail: str | None = None
    unmet_criteria: tuple[dict[str, Any], ...] = ()
    findings: tuple[dict[str, Any], ...] = ()
    review_summary: str | None = None


def rework_branch_name(branch_prefix: str, task_id: str, round_number: int) -> str:
    """Return the auditable branch name preserving one failed round commit."""
    prefix = branch_prefix if branch_prefix.endswith("/") else f"{branch_prefix}/"
    return f"{prefix}{task_id}-r{round_number}"


def rework_branch_pattern(branch_prefix: str, task_id: str) -> re.Pattern[str]:
    """Return a strict matcher for one Task's rework round branches only."""
    prefix = branch_prefix if branch_prefix.endswith("/") else f"{branch_prefix}/"
    return re.compile(rf"^{re.escape(prefix)}{re.escape(task_id)}-r[1-9][0-9]*\Z")


def is_rework_eligible_gate_failure(report: Mapping[str, Any] | None) -> bool:
    """Return True only for ordinary required Verification gate failures."""
    if not isinstance(report, Mapping) or report.get("success") is not False:
        return False
    gates = report.get("gates")
    if not isinstance(gates, list) or not gates:
        return False
    has_required_failure = False
    for gate in gates:
        if not isinstance(gate, Mapping):
            return False
        status = gate.get("status")
        if status in {"cancelled", "mutation_detected"}:
            return False
        if gate.get("required", True) and status != "passed":
            has_required_failure = True
    return has_required_failure


def extract_gate_failure_details(
    report: Mapping[str, Any],
    *,
    max_tail_chars: int = _DEFAULT_TAIL_CHARS,
) -> tuple[list[tuple[str, int | str]], str]:
    """Extract failing required gate tuples and bounded sanitized output tail."""
    failing_gates: list[tuple[str, int | str]] = []
    tail_sections: list[str] = []
    gates = report.get("gates")
    if not isinstance(gates, list):
        return failing_gates, ""

    for gate in gates:
        if not isinstance(gate, Mapping):
            continue
        status = str(gate.get("status") or "failed")
        if not gate.get("required", True) or status == "passed":
            continue
        command = str(gate.get("command") or gate.get("name") or "unknown-gate")
        returncode = gate.get("returncode")
        normalized_code: int | str = returncode if type(returncode) is int else status
        failing_gates.append((command, normalized_code))

        gate_name = str(gate.get("name") or command)
        parts: list[str] = []
        for label, log_key, excerpt_key in (
            ("stderr", "stderr_log", "stderr_excerpt"),
            ("stdout", "stdout_log", "stdout_excerpt"),
        ):
            text = _read_gate_log_tail(gate.get(log_key), max_chars=max_tail_chars)
            if not text:
                raw_excerpt = gate.get(excerpt_key)
                if isinstance(raw_excerpt, str) and raw_excerpt.strip():
                    text = sanitize_diagnostic(
                        raw_excerpt, limit=max_tail_chars
                    ).strip()
            if text:
                parts.append(f"[{label}]\n{text}")
        if not parts:
            legacy_log = _read_gate_log_tail(
                gate.get("log_path"), max_chars=max_tail_chars
            )
            if legacy_log:
                parts.append(legacy_log)
            elif isinstance(gate.get("error"), str) and gate["error"].strip():
                parts.append(
                    sanitize_diagnostic(gate["error"], limit=max_tail_chars).strip()
                )
        excerpt = "\n\n".join(parts)
        header = f"### Gate `{gate_name}` (`{command}`, exit={normalized_code}, status={status})"
        if excerpt:
            tail_sections.append(f"{header}\n```text\n{excerpt}\n```")
        else:
            tail_sections.append(f"{header}\n_(no captured gate log output)_")

    combined = "\n\n".join(tail_sections)
    if len(combined) > max_tail_chars:
        combined = combined[-max_tail_chars:]
    return failing_gates, combined


def failure_fingerprint(
    *,
    trigger: Literal["gate_fail", "review_fail"],
    failing_gates: Sequence[tuple[str, int | str]] = (),
    failing_criterion_ids: Sequence[str] = (),
) -> str:
    """Compute a deterministic repeat-failure signature for loop breaking.

    Hashes ``(failing_gate_cmd, normalized_exit_code, sorted_failing_criterion_ids)``
    together with the trigger kind so identical consecutive failures stop
    immediately instead of burning remaining rework rounds.
    """
    payload = {
        "trigger": trigger,
        "failing_gates": [
            {
                "command": str(command),
                "exit_code": code if type(code) is int else str(code),
            }
            for command, code in failing_gates
        ],
        "failing_criteria": sorted(
            {
                str(item)
                for item in failing_criterion_ids
                if isinstance(item, str) and item
            }
        ),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return "sha256:" + hashlib.sha256(encoded).hexdigest()


def render_rework_prompt(
    *,
    task_id: str,
    spec_sha: str,
    spec: str,
    context: ReworkPromptContext,
    instructions: str = "",
    gates: Sequence[VerificationGateConfig] = (),
) -> str:
    """Build the deterministic fresh-session rework prompt with zero carry-over."""
    diff_summary = (context.diff_stat or "").strip() or "(no product diff against base)"
    lines = [
        f"You are running fresh-session Rework Round {context.round_number} for "
        f"Local Task {task_id}.",
        "",
        "This is a brand-new session with no prior conversation history. "
        "Fix only the reported failure(s) while staying strictly within the "
        "unchanged approved Spec.",
        "",
        "## Controller Custody Rules",
        "",
        "- Do NOT commit, amend, rebase, reset, or push Git history; the "
        "controller owns all commits and refs.",
        "- Do NOT modify any file under `.machinist/`, including the approved Spec.",
        "- Make targeted edits inside this Workshop to resolve the exact failure below.",
        "",
        "## Approved Spec (Unchanged)",
        "",
        f"Approved Spec SHA: `{spec_sha}`",
        "",
        spec.rstrip(),
        "",
        "## Current Workshop State",
        "",
        f"- Current Workshop HEAD SHA: `{context.parent_sha}`",
        f"- Preserved prior round branch: `{context.round_branch}`",
        "",
        "### Product Diff Summary from Base",
        "",
        "```text",
        diff_summary,
        "```",
    ]

    if context.trigger == "gate_fail":
        tail = (
            context.gate_failure_tail or ""
        ).strip() or "_(no gate output recorded)_"
        lines.extend(
            [
                "",
                "## Failing Verification Gate Output",
                "",
                tail,
            ]
        )
    else:
        lines.extend(
            [
                "",
                "## Independent Review Failure (`review.json`)",
            ]
        )
        if context.review_summary:
            lines.extend(["", f"Summary: {context.review_summary.strip()}"])
        if context.unmet_criteria:
            lines.extend(
                [
                    "",
                    "### Unmet Acceptance Criteria (`met: false`)",
                    "",
                    "```json",
                    json.dumps(list(context.unmet_criteria), indent=2, sort_keys=True),
                    "```",
                ]
            )
        if context.findings:
            lines.extend(
                [
                    "",
                    "### Review Findings",
                    "",
                    "```json",
                    json.dumps(list(context.findings), indent=2, sort_keys=True),
                    "```",
                ]
            )

    if gates:
        lines.extend(
            [
                "",
                "## Verification Gates",
                "",
                "Run these controller verification commands to confirm your fix before finishing:",
                *[f"- `{gate.name}`: `{gate.command}`" for gate in gates],
            ]
        )

    if instructions.strip():
        lines.extend(
            [
                "",
                "## Repository Implementation Instructions",
                "",
                instructions.strip(),
            ]
        )

    return "\n".join(lines) + "\n"


def _read_gate_log_tail(log_path: object, *, max_chars: int) -> str:
    if not isinstance(log_path, str) or not log_path:
        return ""
    path = Path(log_path)
    if not path.is_file():
        return ""
    try:
        raw = read_text_file(path, max_bytes=_MAX_LOG_READ_BYTES)
    except (RuntimePathError, OSError, UnicodeError):
        return ""
    sanitized = sanitize_diagnostic(raw, limit=max_chars)
    return sanitized.strip()
