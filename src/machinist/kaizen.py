"""Tracked process-improvement ledger at ``.machinist/kaizen.md``.

Unlike ``.machinist/runs/local/`` (which stays Git-ignored),
``.machinist/kaizen.md`` is an optional, committed Markdown file recording
recurring factory defects and process fixes. ``append_kaizen_entry`` and
``close_kaizen_entry`` update the working-tree file without touching the Git
index or auto-committing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Any

from machinist.managed_paths import (
    ManagedPathError,
    read_managed_text,
    write_managed_text,
)

KAIZEN_RELATIVE_PATH = ".machinist/kaizen.md"
ALLOWED_KAIZEN_STATIONS: tuple[str, ...] = (
    "spec",
    "execute",
    "implement",
    "verify",
    "review",
    "integrate",
    "publish",
)
_ALLOWED_STATION_SET = frozenset(ALLOWED_KAIZEN_STATIONS)
_TASK_ID = re.compile(r"^T[1-9][0-9]*$")
_ENTRY_HEADING = re.compile(
    r"^##\s+(\d{4}-\d{2}-\d{2})\s+[—-]\s+(T[1-9][0-9]*)\s+\[([a-z]+)\]\s+\((open|closed)\)\s*$"
)
_FIELD_LINE = re.compile(r"^-\s+\*\*([A-Za-z]+):\*\*\s*(.*)$")
_HEADING_OPEN_SUFFIX = re.compile(r"\(open\)(\s*)$")
_STATUS_FIELD_LINE = re.compile(
    r"^(\s*-\s+\*\*Status:\*\*\s*)([^\r\n]*?)(\s*)$", re.IGNORECASE
)
_MAX_FIELD_CHARS = 2_000
_MAX_KAIZEN_BYTES = 2 * 1024 * 1024

_KAIZEN_HEADER = (
    "# AgentMachinist Kaizen Log\n\n"
    "Tracked process improvements for recurring factory defects.\n"
)


class KaizenError(Exception):
    """A Kaizen entry or ledger file is invalid or unsafe."""


@dataclass(frozen=True)
class KaizenEntry:
    """One dated structured entry in ``.machinist/kaizen.md``."""

    date: str
    task_id: str
    station: str
    status: str
    symptom: str
    fix: str
    index: int = 1

    def as_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "date": self.date,
            "task_id": self.task_id,
            "station": self.station,
            "status": self.status,
            "symptom": self.symptom,
            "fix": self.fix,
        }


@dataclass(frozen=True)
class _ParsedKaizenSection:
    entry: KaizenEntry
    heading_line_idx: int
    status_line_indices: tuple[int, ...]
    task_line_idx: int | None
    station_line_idx: int | None
    first_field_line_idx: int | None


def append_kaizen_entry(
    repo_root: Path,
    *,
    task_id: str,
    station: str,
    symptom: str,
    fix: str,
    entry_date: date | None = None,
) -> tuple[Path, KaizenEntry]:
    """Append one dated structured entry to ``.machinist/kaizen.md`` without staging."""
    resolved_task = task_id.strip()
    if _TASK_ID.fullmatch(resolved_task) is None:
        raise KaizenError("task_id must look like T1")
    resolved_station = station.strip().casefold()
    if resolved_station not in _ALLOWED_STATION_SET:
        allowed = ", ".join(ALLOWED_KAIZEN_STATIONS)
        raise KaizenError(f"station must be one of: {allowed}")
    clean_symptom = _validate_text(symptom, "symptom")
    clean_fix = _validate_text(fix, "fix")
    stamped = (entry_date or date.today()).isoformat()

    root = Path(repo_root).expanduser().resolve()
    try:
        existing = read_managed_text(
            root, KAIZEN_RELATIVE_PATH, max_bytes=_MAX_KAIZEN_BYTES
        )
    except ManagedPathError as exc:
        raise KaizenError(f"cannot safely read {KAIZEN_RELATIVE_PATH}: {exc}") from exc

    existing_count = (
        len(parse_kaizen_markdown(existing)) if existing and existing.strip() else 0
    )
    entry = KaizenEntry(
        date=stamped,
        task_id=resolved_task,
        station=resolved_station,
        status="open",
        symptom=clean_symptom,
        fix=clean_fix,
        index=existing_count + 1,
    )
    block = _format_entry(entry)
    if existing is None or not existing.strip():
        updated = _KAIZEN_HEADER + "\n" + block
    else:
        updated = existing.rstrip() + "\n\n" + block

    if len(updated.encode("utf-8")) > _MAX_KAIZEN_BYTES:
        raise KaizenError(f"{KAIZEN_RELATIVE_PATH} exceeds {_MAX_KAIZEN_BYTES} bytes")

    try:
        write_managed_text(root, KAIZEN_RELATIVE_PATH, updated)
    except ManagedPathError as exc:
        raise KaizenError(f"cannot safely write {KAIZEN_RELATIVE_PATH}: {exc}") from exc
    return root / KAIZEN_RELATIVE_PATH, entry


def close_kaizen_entry(
    repo_root: Path,
    *,
    index: int | None = None,
    task_id: str | None = None,
    station: str | None = None,
) -> tuple[Path, KaizenEntry]:
    """Mark one open entry closed in ``.machinist/kaizen.md`` without staging."""
    if (index is None) == (task_id is None):
        raise KaizenError("specify exactly one of index or task_id")
    if station is not None and task_id is None:
        raise KaizenError("station can only be used with task_id")

    resolved_task: str | None = None
    resolved_station: str | None = None
    if index is not None:
        if isinstance(index, bool) or index < 1:
            raise KaizenError(f"Kaizen entry index must be >= 1 (got {index})")
    else:
        assert task_id is not None
        resolved_task = task_id.strip()
        if _TASK_ID.fullmatch(resolved_task) is None:
            raise KaizenError("task_id must look like T1")
        if station is not None:
            resolved_station = station.strip().casefold()
            if resolved_station not in _ALLOWED_STATION_SET:
                allowed = ", ".join(ALLOWED_KAIZEN_STATIONS)
                raise KaizenError(f"station must be one of: {allowed}")

    root = Path(repo_root).expanduser().resolve()
    try:
        content = read_managed_text(
            root, KAIZEN_RELATIVE_PATH, max_bytes=_MAX_KAIZEN_BYTES
        )
    except ManagedPathError as exc:
        raise KaizenError(f"cannot safely read {KAIZEN_RELATIVE_PATH}: {exc}") from exc
    if not content or not content.strip():
        raise KaizenError(f"no Kaizen entries found in {KAIZEN_RELATIVE_PATH}")

    sections = _parse_kaizen_sections(content)
    if not sections:
        raise KaizenError(f"no Kaizen entries found in {KAIZEN_RELATIVE_PATH}")

    if index is not None:
        if index > len(sections):
            raise KaizenError(
                f"Kaizen entry #{index} not found (valid range: 1..{len(sections)})"
            )
        target = sections[index - 1]
        if target.entry.status == "closed":
            raise KaizenError(f"Kaizen entry #{index} is already closed")
        if target.entry.status != "open":
            raise KaizenError(
                f"Kaizen entry #{index} has unsupported status '{target.entry.status}'"
            )
    else:
        assert resolved_task is not None
        matching = [
            section
            for section in sections
            if section.entry.task_id == resolved_task
            and (resolved_station is None or section.entry.station == resolved_station)
        ]
        open_matches = [
            section for section in matching if section.entry.status == "open"
        ]
        label = (
            f"{resolved_task} [{resolved_station}]"
            if resolved_station is not None
            else resolved_task
        )
        if not open_matches:
            if matching:
                indices = ", ".join(f"#{section.entry.index}" for section in matching)
                if all(section.entry.status == "closed" for section in matching):
                    raise KaizenError(
                        f"Kaizen entries matching {label} are already closed ({indices})"
                    )
                statuses = ", ".join(
                    sorted({section.entry.status for section in matching})
                )
                raise KaizenError(
                    f"Kaizen entries matching {label} have unsupported status "
                    f"({statuses}: {indices})"
                )
            raise KaizenError(f"no open Kaizen entry found for {label}")
        if len(open_matches) > 1:
            choices = ", ".join(
                f"#{section.entry.index} [{section.entry.station}]"
                for section in open_matches
            )
            hint = "pass --index" if resolved_station else "pass --index or --station"
            raise KaizenError(
                f"multiple open Kaizen entries match {label}: {choices}; {hint}"
            )
        target = open_matches[0]

    lines = content.splitlines(keepends=True)
    heading_body, heading_ending = _split_line_ending(lines[target.heading_line_idx])
    lines[target.heading_line_idx] = (
        _HEADING_OPEN_SUFFIX.sub(r"(closed)\1", heading_body, count=1) + heading_ending
    )
    if target.status_line_indices:
        for status_idx in target.status_line_indices:
            status_body, status_ending = _split_line_ending(lines[status_idx])
            status_match = _STATUS_FIELD_LINE.match(status_body)
            if status_match is not None:
                lines[status_idx] = (
                    f"{status_match.group(1)}closed{status_match.group(3)}"
                    f"{status_ending}"
                )
    else:
        default_ending = heading_ending or "\n"
        if target.station_line_idx is not None:
            insert_idx = target.station_line_idx + 1
        elif target.task_line_idx is not None:
            insert_idx = target.task_line_idx + 1
        else:
            assert target.first_field_line_idx is not None
            insert_idx = target.first_field_line_idx
        if insert_idx > 0 and not lines[insert_idx - 1].endswith(("\n", "\r")):
            lines[insert_idx - 1] += default_ending
        lines.insert(insert_idx, f"- **Status:** closed{default_ending}")

    updated = "".join(lines)
    if len(updated.encode("utf-8")) > _MAX_KAIZEN_BYTES:
        raise KaizenError(f"{KAIZEN_RELATIVE_PATH} exceeds {_MAX_KAIZEN_BYTES} bytes")

    try:
        write_managed_text(root, KAIZEN_RELATIVE_PATH, updated)
    except ManagedPathError as exc:
        raise KaizenError(f"cannot safely write {KAIZEN_RELATIVE_PATH}: {exc}") from exc
    return root / KAIZEN_RELATIVE_PATH, replace(target.entry, status="closed")


def load_kaizen_entries(repo_root: Path) -> tuple[KaizenEntry, ...]:
    """Read structured entries from ``.machinist/kaizen.md`` if present."""
    root = Path(repo_root).expanduser().resolve()
    try:
        content = read_managed_text(
            root, KAIZEN_RELATIVE_PATH, max_bytes=_MAX_KAIZEN_BYTES
        )
    except ManagedPathError as exc:
        raise KaizenError(f"cannot safely read {KAIZEN_RELATIVE_PATH}: {exc}") from exc
    if not content:
        return ()
    return parse_kaizen_markdown(content)


def parse_kaizen_markdown(text: str) -> tuple[KaizenEntry, ...]:
    """Parse structured entries out of Kaizen Markdown text."""
    return tuple(section.entry for section in _parse_kaizen_sections(text))


def _parse_kaizen_sections(text: str) -> list[_ParsedKaizenSection]:
    sections: list[_ParsedKaizenSection] = []
    current_meta: tuple[str, str, str, str] | None = None
    heading_line_idx = 0
    fields: dict[str, str] = {}
    status_line_indices: list[int] = []
    task_line_idx: int | None = None
    station_line_idx: int | None = None
    first_field_line_idx: int | None = None

    def flush() -> None:
        nonlocal current_meta, heading_line_idx, fields
        nonlocal status_line_indices, task_line_idx, station_line_idx
        nonlocal first_field_line_idx
        if current_meta is None:
            return
        entry_date, task_id, station, status = current_meta
        symptom = fields.get("symptom", "").strip()
        fix = fields.get("fix", "").strip()
        if symptom or fix:
            entry = KaizenEntry(
                date=entry_date,
                task_id=fields.get("task", task_id).strip() or task_id,
                station=fields.get("station", station).strip().casefold() or station,
                status=fields.get("status", status).strip().casefold() or status,
                symptom=symptom,
                fix=fix,
                index=len(sections) + 1,
            )
            sections.append(
                _ParsedKaizenSection(
                    entry=entry,
                    heading_line_idx=heading_line_idx,
                    status_line_indices=tuple(status_line_indices),
                    task_line_idx=task_line_idx,
                    station_line_idx=station_line_idx,
                    first_field_line_idx=first_field_line_idx,
                )
            )
        current_meta = None
        heading_line_idx = 0
        fields = {}
        status_line_indices = []
        task_line_idx = None
        station_line_idx = None
        first_field_line_idx = None

    for line_idx, raw_line in enumerate(text.splitlines(keepends=True)):
        stripped = raw_line.strip()
        heading = _ENTRY_HEADING.match(stripped)
        if heading:
            flush()
            current_meta = (
                heading.group(1),
                heading.group(2),
                heading.group(3),
                heading.group(4),
            )
            heading_line_idx = line_idx
            continue
        if current_meta is None:
            continue
        matched = _FIELD_LINE.match(stripped)
        if matched:
            key = matched.group(1).casefold()
            fields[key] = matched.group(2).strip()
            if first_field_line_idx is None:
                first_field_line_idx = line_idx
            if key == "status":
                status_line_indices.append(line_idx)
            elif key == "task":
                task_line_idx = line_idx
            elif key == "station":
                station_line_idx = line_idx
    flush()
    return sections


def _split_line_ending(line: str) -> tuple[str, str]:
    body = line.rstrip("\r\n")
    return body, line[len(body) :]


def _format_entry(entry: KaizenEntry) -> str:
    return (
        f"## {entry.date} — {entry.task_id} [{entry.station}] ({entry.status})\n\n"
        f"- **Task:** {entry.task_id}\n"
        f"- **Station:** {entry.station}\n"
        f"- **Status:** {entry.status}\n"
        f"- **Symptom:** {entry.symptom}\n"
        f"- **Fix:** {entry.fix}\n"
    )


def _validate_text(value: str, field: str) -> str:
    if not isinstance(value, str) or "\x00" in value:
        raise KaizenError(f"{field} must be text without NUL bytes")
    collapsed = " ".join(value.splitlines()).strip()
    if not collapsed:
        raise KaizenError(f"{field} must not be empty")
    if len(collapsed) > _MAX_FIELD_CHARS:
        raise KaizenError(f"{field} cannot exceed {_MAX_FIELD_CHARS} characters")
    return collapsed
