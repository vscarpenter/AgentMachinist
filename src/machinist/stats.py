"""Local run-ledger analytics for ``machinist stats`` (Factory Hardening Phase 6)."""

from __future__ import annotations

import json
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from machinist.kaizen import KaizenEntry
from machinist.reporting import ReportingError, parse_since_duration
from machinist.runtime_paths import (
    RuntimeDirectory,
    RuntimePathError,
    list_directory_names,
    read_text_file,
    regular_file_exists,
)

_TASK_DIR = re.compile(r"^T([1-9][0-9]*)$")
_MAX_LEDGER_BYTES = 8 * 1024 * 1024
_HARNESS_ALIASES = {"claude": "claude-code"}
_PHASE_ORDER = ("spec", "execute", "verify", "review", "integrate")
_CAUSE_STATIONS: dict[str, frozenset[str]] = {
    "review_parse_status:invalid": frozenset({"review"}),
    "incomplete_criterion_coverage": frozenset({"review"}),
    "rebase_logical_collision": frozenset({"integrate", "verify"}),
    "rebase_conflict": frozenset({"integrate"}),
    "repeated_failure_signature": frozenset({"execute", "implement", "review"}),
    "rework_round_cap_reached": frozenset({"execute", "implement", "review"}),
}


class StatsError(Exception):
    """Run ledger analytics could not be computed."""


@dataclass(frozen=True)
class StatsReport:
    """Aggregated factory performance metrics from local ``run.json`` ledgers."""

    generated_at: str
    since: str | None
    harness_filter: str | None
    total_tasks: int
    evaluated_tasks: int
    first_pass_yield: dict[str, int | float | None]
    rework_recovery: dict[str, int | float | None]
    top_failure_causes: tuple[dict[str, Any], ...]
    risk_distribution: dict[str, Any]
    phase_latency_seconds: dict[str, dict[str, int | float | None]]
    open_kaizen_matches: tuple[dict[str, Any], ...]
    abandoned_tasks: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": 1,
            "generated_at": self.generated_at,
            "since": self.since,
            "harness_filter": self.harness_filter,
            "total_tasks": self.total_tasks,
            "evaluated_tasks": self.evaluated_tasks,
            "abandoned_tasks": self.abandoned_tasks,
            "first_pass_yield": dict(self.first_pass_yield),
            "rework_recovery": dict(self.rework_recovery),
            "top_failure_causes": list(self.top_failure_causes),
            "risk_distribution": dict(self.risk_distribution),
            "phase_latency_seconds": {
                phase: dict(stats)
                for phase, stats in self.phase_latency_seconds.items()
            },
            "open_kaizen_matches": list(self.open_kaizen_matches),
        }


def normalize_harness_filter(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip().casefold()
    if not cleaned:
        raise StatsError("--harness filter must not be empty")
    return _HARNESS_ALIASES.get(cleaned, cleaned)


def load_run_ledgers(repo_root: Path) -> tuple[dict[str, Any], ...]:
    """Read all ``.machinist/runs/local/T*/run.json`` ledgers without mutating disk."""
    raw_root = Path(repo_root).expanduser().absolute()
    try:
        runtime = RuntimeDirectory.bind(
            raw_root / ".machinist/runs/local", repo_root=raw_root
        )
        runtime.ensure(create=False)
    except (RuntimePathError, OSError, ValueError) as exc:
        raise StatsError(f"cannot safely inspect local runs directory: {exc}") from exc

    if not runtime.path.exists():
        return ()

    try:
        names = list_directory_names(runtime.path)
    except RuntimePathError as exc:
        raise StatsError(f"cannot list local runs directory: {exc}") from exc

    matched: list[tuple[int, str]] = []
    for name in names:
        hit = _TASK_DIR.fullmatch(name)
        if hit:
            matched.append((int(hit.group(1)), name))
    matched.sort(key=lambda item: item[0])

    ledgers: list[dict[str, Any]] = []
    for _num, name in matched:
        ledger_path = runtime.path / name / "run.json"
        try:
            if not regular_file_exists(ledger_path):
                continue
            parsed = json.loads(
                read_text_file(ledger_path, max_bytes=_MAX_LEDGER_BYTES)
            )
        except (RuntimePathError, ValueError, UnicodeError) as exc:
            raise StatsError(f"invalid run ledger {ledger_path}: {exc}") from exc
        if isinstance(parsed, dict):
            ledgers.append(parsed)
    return tuple(ledgers)


def build_stats_report(
    ledgers: Sequence[Mapping[str, Any]],
    *,
    since: str | None = None,
    harness: str | None = None,
    kaizen_entries: Sequence[KaizenEntry] = (),
    now: datetime | None = None,
) -> StatsReport:
    """Aggregate factory yield, rework recovery, failures, risk, and latency."""
    current_time = (now or datetime.now(UTC)).astimezone(UTC)
    cutoff: datetime | None = None
    if since is not None:
        try:
            delta = parse_since_duration(since.strip())
        except ReportingError as exc:
            raise StatsError(str(exc)) from exc
        cutoff = current_time - delta

    normalized_harness = normalize_harness_filter(harness)
    selected = [
        ledger
        for ledger in ledgers
        if _within_window(ledger, cutoff)
        and _matches_harness(ledger, normalized_harness)
    ]

    evaluated_tasks = 0
    abandoned_tasks = 0
    first_pass_passed = 0
    round1_failures = 0
    rework_recovered = 0
    rework_escalated = 0
    failure_causes: Counter[str] = Counter()
    risk_counts: Counter[str] = Counter({"standard": 0, "elevated": 0, "unknown": 0})
    protected_path_counts: Counter[str] = Counter()
    phase_samples: dict[str, list[float]] = {phase: [] for phase in _PHASE_ORDER}

    for ledger in selected:
        rounds = _extract_rounds(ledger)
        outcome = str(ledger.get("outcome") or "")
        if outcome == "abandoned":
            abandoned_tasks += 1

        if rounds:
            evaluated_tasks += 1
            first = rounds[0]
            first_gate_failed = first.get("gate_status") == "fail"
            first_verdict = first.get("review_verdict")
            if not first_gate_failed and first_verdict == "PASS":
                first_pass_passed += 1
            elif first_gate_failed or first_verdict == "FAIL":
                round1_failures += 1
                if any(
                    r.get("gate_status") != "fail" and r.get("review_verdict") == "PASS"
                    for r in rounds[1:]
                ):
                    rework_recovered += 1
                elif outcome == "needs_human":
                    rework_escalated += 1

        # Failure causes
        for item in rounds:
            failing_gates = item.get("failing_gates")
            if isinstance(failing_gates, list):
                for cmd in failing_gates:
                    if isinstance(cmd, str) and cmd.strip():
                        failure_causes[f"gate:{cmd.strip()}"] += 1
        integ_gates = ledger.get("integration_failed_gates")
        if isinstance(integ_gates, list):
            for cmd in integ_gates:
                if isinstance(cmd, str) and cmd.strip():
                    failure_causes[f"gate:{cmd.strip()}"] += 1

        if ledger.get("review_parse_status") == "invalid":
            failure_causes["review_parse_status:invalid"] += 1

        overrides = ledger.get("review_override_reasons")
        needs_reason = ledger.get("needs_human_reason")
        if (
            isinstance(overrides, list) and "incomplete_criterion_coverage" in overrides
        ) or needs_reason == "incomplete_criterion_coverage":
            failure_causes["incomplete_criterion_coverage"] += 1

        if (
            outcome == "integration_gate_failed"
            or ledger.get("integration_status") == "integration_gate_failed"
        ):
            failure_causes["rebase_logical_collision"] += 1
        if (
            outcome == "needs_rebase"
            or ledger.get("integration_status") == "needs_rebase"
        ):
            failure_causes["rebase_conflict"] += 1
        if needs_reason in {"repeated_failure_signature", "rework_round_cap_reached"}:
            failure_causes[str(needs_reason)] += 1

        # Risk distribution
        tier = ledger.get("risk_tier")
        if tier in {"standard", "elevated"}:
            risk_counts[str(tier)] += 1
        else:
            risk_counts["unknown"] += 1
        tripwires = ledger.get("tripwires")
        if isinstance(tripwires, list):
            for wire in tripwires:
                if isinstance(wire, Mapping) and wire.get("rule") == "protected_path":
                    pattern = wire.get("pattern")
                    if isinstance(pattern, str) and pattern.strip():
                        protected_path_counts[pattern.strip()] += 1

        # Phase latency samples
        durations = ledger.get("phase_durations_seconds")
        if isinstance(durations, Mapping):
            for phase in _PHASE_ORDER:
                raw_val = durations.get(phase)
                if raw_val is None and phase == "execute":
                    raw_val = durations.get("implement")
                if isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
                    if math.isfinite(float(raw_val)) and float(raw_val) >= 0:
                        phase_samples[phase].append(float(raw_val))

    first_pass_rate = (
        round(first_pass_passed / evaluated_tasks, 4) if evaluated_tasks else None
    )
    recovery_rate = (
        round(rework_recovered / round1_failures, 4) if round1_failures else None
    )
    ranked_failures = tuple(
        {"cause": cause, "count": count}
        for cause, count in sorted(
            failure_causes.items(), key=lambda pair: (-pair[1], pair[0])
        )
    )
    ranked_protected = [
        {"pattern": pattern, "count": count}
        for pattern, count in sorted(
            protected_path_counts.items(), key=lambda pair: (-pair[1], pair[0])
        )
    ]
    phase_latency: dict[str, dict[str, int | float | None]] = {}
    for phase in _PHASE_ORDER:
        samples = sorted(phase_samples[phase])
        phase_latency[phase] = {
            "count": len(samples),
            "median": _median(samples),
            "p90": _percentile(samples, 0.90),
        }

    open_kaizen_matches = _match_open_kaizen(failure_causes, kaizen_entries)

    return StatsReport(
        generated_at=current_time.isoformat(),
        since=cutoff.isoformat() if cutoff is not None else None,
        harness_filter=normalized_harness,
        total_tasks=len(selected),
        evaluated_tasks=evaluated_tasks,
        first_pass_yield={
            "passed": first_pass_passed,
            "total": evaluated_tasks,
            "rate": first_pass_rate,
        },
        rework_recovery={
            "recovered": rework_recovered,
            "escalated_needs_human": rework_escalated,
            "total_round1_failures": round1_failures,
            "recovery_rate": recovery_rate,
        },
        top_failure_causes=ranked_failures,
        risk_distribution={
            "standard": risk_counts["standard"],
            "elevated": risk_counts["elevated"],
            "unknown": risk_counts["unknown"],
            "top_protected_paths": ranked_protected,
        },
        phase_latency_seconds=phase_latency,
        open_kaizen_matches=open_kaizen_matches,
        abandoned_tasks=abandoned_tasks,
    )


def render_stats_report(report: StatsReport) -> str:
    """Format ``StatsReport`` for human terminal inspection."""
    header = f"AgentMachinist Stats ({report.total_tasks} local Task(s))"
    filters = []
    if report.since:
        filters.append(f"since={report.since}")
    if report.harness_filter:
        filters.append(f"harness={report.harness_filter}")
    if filters:
        header += f" [{', '.join(filters)}]"

    lines = [header]

    fpy = report.first_pass_yield
    fpy_pct = f"{fpy['rate'] * 100:.1f}%" if isinstance(fpy["rate"], float) else "n/a"
    lines.append(
        f"First-pass yield: {fpy_pct} ({fpy['passed']}/{fpy['total']} evaluated)"
    )

    rec = report.rework_recovery
    rec_pct = (
        f"{rec['recovery_rate'] * 100:.1f}%"
        if isinstance(rec["recovery_rate"], float)
        else "n/a"
    )
    lines.append(
        f"Rework recovery: {rec_pct} "
        f"({rec['recovered']} recovered, {rec['escalated_needs_human']} needs_human "
        f"out of {rec['total_round1_failures']} Round-1 failure(s))"
    )

    risk = report.risk_distribution
    lines.append(
        f"Risk distribution: standard={risk['standard']}, "
        f"elevated={risk['elevated']}, unknown={risk['unknown']}"
    )
    if risk["top_protected_paths"]:
        top_paths = ", ".join(
            f"{item['pattern']} ({item['count']})"
            for item in risk["top_protected_paths"][:5]
        )
        lines.append(f"Top protected paths: {top_paths}")

    if report.top_failure_causes:
        lines.append("Top failure causes:")
        for item in report.top_failure_causes[:10]:
            lines.append(f"  - {item['cause']}: {item['count']}")
    else:
        lines.append("Top failure causes: none")

    lines.append("Phase latency (median / p90 seconds):")
    for phase in _PHASE_ORDER:
        stats = report.phase_latency_seconds[phase]
        if stats["count"]:
            lines.append(
                f"  - {phase}: median={stats['median']}s, "
                f"p90={stats['p90']}s (n={stats['count']})"
            )
        else:
            lines.append(f"  - {phase}: n/a")

    if report.open_kaizen_matches:
        lines.append("Open Kaizen items matching repeated failures:")
        for match in report.open_kaizen_matches:
            lines.append(
                f"  - [{match['station']}] {match['task_id']} ({match['date']}, "
                f"{match['failure_count']} matching failures): "
                f"{match['symptom']} -> Fix: {match['fix']}"
            )

    return "\n".join(lines)


def _within_window(ledger: Mapping[str, Any], cutoff: datetime | None) -> bool:
    if cutoff is None:
        return True
    raw_ts = ledger.get("completed_at") or ledger.get("created_at")
    if not isinstance(raw_ts, str):
        return False
    try:
        parsed = datetime.fromisoformat(raw_ts)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC) >= cutoff


def _matches_harness(ledger: Mapping[str, Any], harness: str | None) -> bool:
    if harness is None:
        return True
    for item in _extract_rounds(ledger):
        for key in ("implement_harness", "review_harness"):
            raw = item.get(key)
            if (
                isinstance(raw, str)
                and _HARNESS_ALIASES.get(raw.casefold(), raw.casefold()) == harness
            ):
                return True
    return False


def _extract_rounds(ledger: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    raw = ledger.get("rounds")
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, Mapping)]


def _match_open_kaizen(
    failure_causes: Counter[str], kaizen_entries: Sequence[KaizenEntry]
) -> tuple[dict[str, Any], ...]:
    station_counts: Counter[str] = Counter()
    for cause, count in failure_causes.items():
        if cause.startswith("gate:"):
            for station in ("verify", "execute", "implement"):
                station_counts[station] += count
        else:
            for station in _CAUSE_STATIONS.get(cause, ()):
                station_counts[station] += count

    matches: list[dict[str, Any]] = []
    for entry in kaizen_entries:
        if entry.status != "open":
            continue
        count = station_counts.get(entry.station, 0)
        if count >= 2:
            matches.append(
                {
                    **entry.as_dict(),
                    "failure_count": count,
                }
            )
    return tuple(matches)


def _median(values: list[float]) -> float | None:
    if not values:
        return None
    mid = len(values) // 2
    if len(values) % 2 == 1:
        return round(values[mid], 3)
    return round((values[mid - 1] + values[mid]) / 2.0, 3)


def _percentile(values: list[float], fraction: float) -> float | None:
    if not values:
        return None
    index = max(0, min(len(values) - 1, math.ceil(fraction * len(values)) - 1))
    return round(values[index], 3)
