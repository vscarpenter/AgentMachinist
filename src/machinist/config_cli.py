"""Presentation-neutral helpers for ``machinist config`` commands.

The CLI owns terminal formatting and exit codes.  This module keeps config
loading, effective-value normalization, and schema output independently
testable so other integrations can use the same behavior.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from machinist.config import (
    CONFIG_FILENAME,
    ConfigError,
    MachinistConfig,
    config_json_schema,
    load_config,
    read_config_text,
    strict_yaml_load,
)


class ConfigValidationErrorKind(str, Enum):
    """Stable machine-readable categories for config validation failures."""

    NOT_FOUND = "not_found"
    YAML = "yaml"
    VALIDATION = "validation"
    IO = "io"


@dataclass(frozen=True)
class ConfigValidationError:
    """A config validation failure safe to render without a traceback."""

    kind: ConfigValidationErrorKind
    path: str
    message: str

    def as_dict(self) -> dict[str, str]:
        """Return a JSON- and YAML-safe error payload."""
        return {
            "kind": self.kind.value,
            "path": self.path,
            "message": self.message,
        }


@dataclass(frozen=True)
class ConfigValidationResult:
    """Structured success or failure returned by :func:`validate`."""

    path: str
    config: MachinistConfig | None = None
    error: ConfigValidationError | None = None

    def __post_init__(self) -> None:
        if (self.config is None) == (self.error is None):
            raise ValueError("a validation result must contain config or error")

    @property
    def ok(self) -> bool:
        return self.error is None

    @property
    def valid(self) -> bool:
        """Readable alias for callers that prefer ``result.valid``."""
        return self.ok

    def as_dict(self) -> dict[str, Any]:
        """Return validation status without serializing the config model."""
        return {
            "ok": self.ok,
            "path": self.path,
            "error": self.error.as_dict() if self.error is not None else None,
        }

    def require(self) -> MachinistConfig:
        """Return the loaded config or raise its user-facing ``ConfigError``."""
        if self.config is not None:
            return self.config
        assert self.error is not None  # Protected by __post_init__.
        raise ConfigError(self.error.message)


def render_starter_config(
    *,
    harness_name: str | None,
    test_command: str | None,
    manage_workflows: bool,
    spec_source: str | None = None,
    notification_backend: str | None = None,
    notification_events: list[str] | None = None,
    risk_policy: dict[str, Any] | None = None,
) -> str:
    """Render the model-owned sparse starter projection as stable YAML."""
    try:
        projection = MachinistConfig.starter_projection(
            harness_name=harness_name,
            test_command=test_command,
            manage_workflows=manage_workflows,
            spec_source=spec_source,
            notification_backend=notification_backend,
            notification_events=notification_events,
            risk_policy=risk_policy,
        )
    except ValidationError as exc:
        raise ConfigError(f"generated machinist.yaml is invalid: {exc}") from exc
    lines = _starter_header_lines(projection)
    lines.extend(_starter_github_lines(projection["github"]))
    lines.extend(_starter_workspace_lines(projection))
    lines.extend(_starter_notification_lines(projection.get("notifications")))
    lines.extend(_starter_risk_policy_lines(projection.get("risk_policy")))
    return "\n".join(lines) + "\n"


def _starter_header_lines(projection: dict[str, Any]) -> list[str]:
    harness = projection["harness"]
    tests = projection["tests"]
    return [
        "# AgentMachinist configuration",
        "# See docs/getting-started.md for all options.",
        f"version: {projection['version']}",
        "",
        "harness:",
        f"  name: {harness['name']}",
        "",
        "tests:",
        f"  command: {json.dumps(tests['command'])}",
        "",
    ]


def _starter_github_lines(github: dict[str, Any]) -> list[str]:
    labels = github["labels"]
    lines = [
        "github:",
        f"  repo: {json.dumps(github['repo'])}",
        f"  spec_source: {github['spec_source']}",
    ]
    if "manage_workflows" in github:
        lines.append(f"  manage_workflows: {str(github['manage_workflows']).lower()}")
    lines.extend(
        [
            "  labels:",
            f"    trigger: {labels['trigger']}",
            f"    approved: {json.dumps(labels['approved'])}",
            f"  poll_interval_seconds: {github['poll_interval_seconds']}",
            "",
        ]
    )
    return lines


def _starter_workspace_lines(projection: dict[str, Any]) -> list[str]:
    workspace = projection["workspace"]
    review = projection["review"]
    return [
        "workspace:",
        f"  root: {workspace['root']}",
        f"  strategy: {workspace['strategy']}",
        f"  cleanup: {workspace['cleanup']}",
        f"  branch_prefix: {workspace['branch_prefix']}",
        "",
        "review:",
        f"  enabled: {str(review['enabled']).lower()}",
    ]


def _starter_notification_lines(notifications: object) -> list[str]:
    if not isinstance(notifications, dict):
        return []
    lines = ["", "notifications:"]
    if "backend" in notifications:
        lines.append(f"  backend: {notifications['backend']}")
    if "events" in notifications:
        lines.append(f"  events: [{', '.join(notifications['events'])}]")
    return lines


def _starter_risk_policy_lines(risk_policy: object) -> list[str]:
    if not isinstance(risk_policy, dict):
        return []
    lines = [
        "",
        "risk_policy:",
        f"  max_diff_lines: {risk_policy['max_diff_lines']}",
        f"  max_files_changed: {risk_policy['max_files_changed']}",
        f"  require_elevated_ack: {str(risk_policy['require_elevated_ack']).lower()}",
        "  protected_paths:",
    ]
    for pattern in risk_policy.get("protected_paths", ()):
        lines.append(f"    - {json.dumps(pattern)}")
    return lines


def validate(path: str | Path = CONFIG_FILENAME) -> ConfigValidationResult:
    """Validate one config file and return data instead of ``ConfigError``."""
    config_path = Path(path)
    display_path = str(config_path)
    try:
        if not config_path.exists():
            return _failure(
                display_path,
                ConfigValidationErrorKind.NOT_FOUND,
                f"{display_path} not found. Run 'machinist init' first.",
            )
        if not config_path.is_file():
            return _failure(
                display_path,
                ConfigValidationErrorKind.IO,
                f"{display_path} is not a regular file.",
            )
        config = load_config(config_path)
    except OSError as exc:
        kind = (
            ConfigValidationErrorKind.NOT_FOUND
            if isinstance(exc, FileNotFoundError)
            else ConfigValidationErrorKind.IO
        )
        return _failure(display_path, kind, f"cannot read {display_path}: {exc}")
    except ConfigError as exc:
        cause = exc.__cause__
        if isinstance(cause, yaml.YAMLError):
            kind = ConfigValidationErrorKind.YAML
        elif isinstance(cause, ValidationError):
            kind = ConfigValidationErrorKind.VALIDATION
        else:
            # ConfigError is the validation boundary exposed by config.py.  A
            # future loader-side validation check should remain fail-closed
            # even if it does not use Pydantic as its direct cause.
            kind = ConfigValidationErrorKind.VALIDATION
        return _failure(display_path, kind, str(exc))
    return ConfigValidationResult(path=display_path, config=config)


def show_effective(path: str | Path = CONFIG_FILENAME) -> dict[str, Any]:
    """Return a canonical JSON/YAML-safe view of effective runtime config.

    Legacy shared harness values and ``tests.command`` are normalized to the
    phase-specific harness and named-gate shapes.  The returned mapping is for
    presentation and inspection; it contains no Pydantic, Enum, or Path values.
    """
    return load_config(path).effective_projection()


def schema() -> dict[str, Any]:
    """Return AgentMachinist's generated JSON Schema as a safe mapping."""
    return config_json_schema()


def write_schema(path: str | Path, *, indent: int = 2) -> Path:
    """Atomically write the generated JSON Schema and return its target path."""
    if indent < 0:
        raise ValueError("indent must be zero or greater")

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = (
        json.dumps(
            schema(),
            allow_nan=False,
            indent=indent,
            sort_keys=True,
        )
        + "\n"
    )

    mode = 0o644
    if target.exists():
        mode = stat.S_IMODE(target.stat().st_mode)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, text=True
    )
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


def set_value(
    dotted_key: str,
    value_text: str,
    path: str | Path = CONFIG_FILENAME,
) -> MachinistConfig:
    """Validate and atomically set one dotted config value.

    The command deliberately rewrites the file as canonical YAML. Callers
    should show that fact in help text because YAML comments are not retained.
    """
    parts = dotted_key.split(".")
    if not parts or any(not part or part.startswith("_") for part in parts):
        raise ConfigError("config key must be a dotted public field name")
    target = Path(path)
    try:
        raw = strict_yaml_load(read_config_text(target))
        value = strict_yaml_load(value_text)
    except FileNotFoundError as exc:
        raise ConfigError(f"{target} not found. Run 'machinist init' first.") from exc
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot update {target}: {exc}") from exc
    if raw is None:
        raw = {}
    if not isinstance(raw, dict):
        raise ConfigError(f"{target} must contain a YAML mapping")

    cursor = raw
    for part in parts[:-1]:
        child = cursor.get(part)
        if child is None:
            child = {}
            cursor[part] = child
        if not isinstance(child, dict):
            raise ConfigError(f"cannot set {dotted_key}: {part} is not a mapping")
        cursor = child
    cursor[parts[-1]] = value
    try:
        config = MachinistConfig.model_validate(raw)
    except ValidationError as exc:
        raise ConfigError(f"refusing invalid config update: {exc}") from exc

    payload = yaml.safe_dump(raw, sort_keys=False)
    mode = stat.S_IMODE(target.stat().st_mode)
    descriptor, temporary = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=target.parent, text=True
    )
    try:
        os.fchmod(descriptor, mode)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return config


def _failure(
    path: str,
    kind: ConfigValidationErrorKind,
    message: str,
) -> ConfigValidationResult:
    return ConfigValidationResult(
        path=path,
        error=ConfigValidationError(kind=kind, path=path, message=message),
    )
