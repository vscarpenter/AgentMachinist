"""Tracked process-improvement ledger at ``.machinist/kaizen.md``.

Unlike ``.machinist/runs/local/`` (which stays Git-ignored),
``.machinist/kaizen.md`` is an optional, committed Markdown file recording
recurring factory defects and process fixes. ``append_kaizen_entry`` updates
the working-tree file without touching the Git index or auto-committing.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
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

    def as_dict(self) -> dict[str, Any]:
        return {
            "date": self.date,
            "task_id": self.task_id,
            "station": self.station,
            "status": self.status,
            "symptom": self.symptom,
            "fix": self.fix,
        }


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

    entry = KaizenEntry(
        date=stamped,
        task_id=resolved_task,
        station=resolved_station,
        status="open",
        symptom=clean_symptom,
        fix=clean_fix,
    )
    root = Path(repo_root).expanduser().resolve()
    try:
        existing = read_managed_text(
            root, KAIZEN_RELATIVE_PATH, max_bytes=_MAX_KAIZEN_BYTES
        )
    except ManagedPathError as exc:
        raise KaizenError(f"cannot safely read {KAIZEN_RELATIVE_PATH}: {exc}") from exc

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
    entries: list[KaizenEntry] = []
    current_meta: tuple[str, str, str, str] | None = None
    fields: dict[str, str] = {}

    def flush() -> None:
        nonlocal current_meta, fields
        if current_meta is None:
            return
        entry_date, task_id, station, status = current_meta
        symptom = fields.get("symptom", "").strip()
        fix = fields.get("fix", "").strip()
        if symptom or fix:
            entries.append(
                KaizenEntry(
                    date=entry_date,
                    task_id=fields.get("task", task_id).strip() or task_id,
                    station=fields.get("station", station).strip().casefold()
                    or station,
                    status=fields.get("status", status).strip().casefold() or status,
                    symptom=symptom,
                    fix=fix,
                )
            )
        current_meta = None
        fields = {}

    for line in text.splitlines():
        heading = _ENTRY_HEADING.match(line.strip())
        if heading:
            flush()
            current_meta = (
                heading.group(1),
                heading.group(2),
                heading.group(3),
                heading.group(4),
            )
            continue
        if current_meta is None:
            continue
        matched = _FIELD_LINE.match(line.strip())
        if matched:
            fields[matched.group(1).casefold()] = matched.group(2).strip()
    flush()
    return tuple(entries)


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
