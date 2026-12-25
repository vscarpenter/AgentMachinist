"""Bounded, shareable controller diagnostics without consulting credentials.

Recognized credential syntax is redacted as defense in depth. Arbitrary output
can still contain secrets in unrecognized forms; this is not a secret detector.
"""

from __future__ import annotations

import re
from typing import Any

_REDACTED = "[REDACTED]"
_TRUNCATED = "\n… [truncated]"

# Remove payload-bearing terminal commands, not just their escape introducer.
# OSC includes hyperlinks and clipboard writes; DCS/SOS/PM/APC end at ST.
_TERMINAL_STRINGS = re.compile(
    r"(?:\x1b\]|\x9d)[\s\S]*?(?:\x07|\x1b\\|\x9c|$)"
    r"|(?:\x1b[PX^_]|[\x90\x98\x9e\x9f])[\s\S]*?(?:\x1b\\|\x9c|$)"
)
_TERMINAL_SEQUENCES = re.compile(
    r"(?:\x1b\[|\x9b)[0-?]*[ -/]*(?:[@-~]|$)|\x1b[ -/]*[@-Z\\-_]"
)
_BIDIRECTIONAL = r"\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069"
_CONTROLS = re.compile(rf"[\x00-\x08\x0b-\x1f\x7f-\x9f{_BIDIRECTIONAL}]")
# Characters a terminal draws nothing for, most suspicious kind first. Tag
# characters spell ASCII that a model reads as text. A carriage return hides
# text only when no line feed follows it.
_HIDDEN = re.compile(
    r"(?P<tag>[\U000e0000-\U000e007f])"
    rf"|(?P<bidirectional>[{_BIDIRECTIONAL}])"
    r"|(?P<control>[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]|\r(?!\n))"
    r"|(?P<zero_width>[\u200b-\u200d\u2060\ufeff])"
)
_HIDDEN_KINDS = tuple(_HIDDEN.groupindex)
_URL_USERINFO = re.compile(
    r"(?<![a-z0-9+.-])(?P<scheme>[a-z][a-z0-9+.-]*://)[^\s/?#<>\"']+@",
    re.IGNORECASE,
)

# Quoted values may contain spaces and escaped quotes. An unterminated quoted
# value consumes the rest of the message rather than exposing its contents.
_VALUE = (
    r'"(?:\\[\s\S]|[^"\\])*(?:"|$)'
    r"|'(?:\\[\s\S]|[^'\\])*(?:'|$)"
    r"|(?:\\[\s\S]|[^\s,;&\\\"'<>])+"
)
_AUTHORIZATION = re.compile(
    r"(?P<prefix>\b(?:proxy[-_])?authorization[\"']?[ \t]*[:=][ \t]*)"
    r"(?P<scheme>(?:bearer|basic)[ \t]+)?(?P<value>" + _VALUE + r")",
    re.IGNORECASE,
)
_SECRET_ASSIGNMENT = re.compile(
    r"(?P<prefix>(?<![\w-])(?:[a-z0-9_-]*"
    r"(?:token|password|passwd|secret|api[_-]?key|access[_-]?key|private[_-]?key|credentials?))"
    r"[\"']?[ \t]*[:=][ \t]*)(?P<value>" + _VALUE + r")",
    re.IGNORECASE,
)


def _redact_value(match: re.Match[str]) -> str:
    value = match["value"]
    quote = value[0] if value[0] in "\"'" else ""
    scheme = match.groupdict().get("scheme") or ""
    return match["prefix"] + scheme + quote + _REDACTED + quote


def sanitize_diagnostic(value: object, *, limit: int = 2000) -> str:
    """Redact recognized secrets and controls, then bound the complete message.

    Newlines and tabs remain useful for troubleshooting. ``limit`` counts
    characters including the truncation notice; zero returns an empty string.
    Callers should pass the complete rendered message so prefixes are bounded
    too. This helper never reads the environment or changes successful output.
    """
    if limit < 0:
        raise ValueError("diagnostic limit must not be negative")
    text = (
        value.decode("utf-8", errors="replace")
        if isinstance(value, bytes)
        else str(value)
    )
    text = _TERMINAL_STRINGS.sub("", text)
    text = _TERMINAL_SEQUENCES.sub("", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROLS.sub("", text)
    text = _URL_USERINFO.sub(lambda match: match["scheme"] + _REDACTED + "@", text)
    text = _AUTHORIZATION.sub(_redact_value, text)
    text = _SECRET_ASSIGNMENT.sub(_redact_value, text).strip()
    if len(text) <= limit:
        return text
    if limit <= len(_TRUNCATED):
        return _TRUNCATED[:limit]
    return text[: limit - len(_TRUNCATED)] + _TRUNCATED


def display_hidden_characters(text: str) -> str:
    """Show hidden code points in a terminal without changing the saved text."""
    return _HIDDEN.sub(lambda match: ascii(match[0])[1:-1], text)


def hidden_characters(text: str) -> dict[str, Any] | None:
    """Count characters a terminal does not show, by kind.

    A human approves the text they can read, and a Harness reads every
    character. Each kind reports the line it first appears on, so a joiner
    inside an emoji cannot stand in for tag characters further down. Lines
    count line feeds only. Text with nothing hidden returns None.
    """
    kinds: dict[str, dict[str, int]] = {}
    for match in _HIDDEN.finditer(text):
        kind = str(match.lastgroup)
        if kind in kinds:
            kinds[kind]["count"] += 1
        else:
            kinds[kind] = {
                "count": 1,
                "first_line": text.count("\n", 0, match.start()) + 1,
            }
    if not kinds:
        return None
    return {
        "count": sum(entry["count"] for entry in kinds.values()),
        "kinds": kinds,
    }


def describe_hidden_characters(found: dict[str, Any]) -> str:
    """List each kind with its count and first line, most suspicious first."""
    return ", ".join(
        f"{found['kinds'][kind]['count']} {kind.replace('_', '-')} "
        f"(from line {found['kinds'][kind]['first_line']})"
        for kind in _HIDDEN_KINDS
        if kind in found["kinds"]
    )
