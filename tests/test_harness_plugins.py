"""Versioned third-party Harness entry-point contract."""

import json
import subprocess

import pytest

from machinist.config import HarnessConfig
from machinist.harness import (
    HARNESS_ENTRY_POINT_GROUP,
    discover_harnesses,
    get_harness,
    list_harness_inventory,
)
from machinist.harness.base import (
    Harness,
    HarnessCIProfile,
    HarnessDescriptor,
    HarnessError,
)


class PluginHarness(Harness):
    name = "acme-reviewer"
    default_command = "acme"
    descriptor = HarnessDescriptor(
        contract_version=1,
        display_name="Acme Reviewer",
        documentation_url="https://example.com/acme",
        phases=frozenset({"spec", "execute", "review"}),
        structured_usage=True,
        ci_spec=HarnessCIProfile(
            install_argv=("uv", "tool", "install", "acme-harness==1.2.3"),
            secret_env="ACME_API_KEY",
        ),
    )

    def spec_argv(self, prompt):
        return [self.command, "spec", prompt]

    def implement_argv(self, prompt):
        return [self.command, "run", prompt]


class FakeEntryPoint:
    group = HARNESS_ENTRY_POINT_GROUP

    def __init__(self, name, value, loaded=None, error=None):
        self.name = name
        self.value = value
        self._loaded = loaded
        self._error = error

    def load(self):
        if self._error:
            raise self._error
        return self._loaded


def test_discovery_loads_valid_plugin_without_replacing_builtins():
    entry = FakeEntryPoint("acme-reviewer", "acme:PluginHarness", loaded=PluginHarness)

    registry = discover_harnesses(entry_points=[entry])

    assert "claude-code" in registry.adapters
    assert registry.adapters["acme-reviewer"] is PluginHarness
    assert registry.failures == ()


def test_get_harness_constructs_discovered_adapter_with_injected_runner():
    entry = FakeEntryPoint("acme-reviewer", "acme:PluginHarness", loaded=PluginHarness)

    def runner(*args, **kwargs):
        return subprocess.CompletedProcess(args, 0, "", "")

    config = HarnessConfig.model_validate({"name": "acme-reviewer"})

    harness = get_harness(config, runner=runner, entry_points=[entry])

    assert isinstance(harness, PluginHarness)
    assert harness.command == "acme"


@pytest.mark.parametrize(
    "entry, expected",
    [
        (
            FakeEntryPoint("claude-code", "acme:PluginHarness", loaded=PluginHarness),
            "reserved built-in",
        ),
        (
            FakeEntryPoint(
                "different-name", "acme:PluginHarness", loaded=PluginHarness
            ),
            "must match",
        ),
        (
            FakeEntryPoint("broken", "acme:broken", error=RuntimeError("boom")),
            "boom",
        ),
    ],
)
def test_discovery_isolates_invalid_or_broken_plugins(entry, expected):
    registry = discover_harnesses(entry_points=[entry])

    assert len(registry.failures) == 1
    assert expected in registry.failures[0].message
    assert "claude-code" in registry.adapters


def test_unknown_adapter_error_lists_group_and_load_failures():
    entry = FakeEntryPoint("broken", "acme:broken", error=RuntimeError("boom"))
    config = HarnessConfig.model_validate({"name": "missing-adapter"})

    with pytest.raises(HarnessError, match=HARNESS_ENTRY_POINT_GROUP) as raised:
        get_harness(config, entry_points=[entry])

    assert "broken" in str(raised.value)
    assert "claude-code" in str(raised.value)


def test_list_harness_inventory_orders_builtins_then_plugins_and_reports_failures():
    class ZetaPlugin(Harness):
        name = "zeta-helper"
        default_command = "zeta"
        descriptor = HarnessDescriptor(
            contract_version=1,
            display_name="Zeta Helper",
            documentation_url="https://example.com/zeta",
            phases=frozenset({"review", "spec"}),
        )

        def spec_argv(self, prompt):
            return [self.command, "spec", prompt]

        def implement_argv(self, prompt):
            return [self.command, "run", prompt]

    entries = [
        FakeEntryPoint("zeta-helper", "zeta:ZetaPlugin", loaded=ZetaPlugin),
        FakeEntryPoint("broken", "acme:broken", error=RuntimeError("boom")),
        FakeEntryPoint("acme-reviewer", "acme:PluginHarness", loaded=PluginHarness),
    ]
    paths = {"claude": "/usr/local/bin/claude", "acme": "/opt/bin/acme"}

    payload = list_harness_inventory(which=paths.get, entry_points=entries)

    assert payload["schema_version"] == 1
    assert json.loads(json.dumps(payload)) == payload

    harnesses = payload["harnesses"]
    names = [item["name"] for item in harnesses]
    assert names == [
        "claude-code",
        "codex",
        "opencode",
        "pi",
        "goose",
        "acme-reviewer",
        "zeta-helper",
    ]
    by_name = {item["name"]: item for item in harnesses}

    for builtin_name in ("claude-code", "codex", "opencode", "pi", "goose"):
        assert by_name[builtin_name]["builtin"] is True
        assert by_name[builtin_name]["phases"] == ["spec", "execute", "review"]
    for plugin_name in ("acme-reviewer", "zeta-helper"):
        assert by_name[plugin_name]["builtin"] is False

    assert by_name["claude-code"]["spec_custody"] == "cli-enforced"
    assert by_name["codex"]["spec_custody"] == "cli-enforced"
    assert by_name["pi"]["spec_custody"] == "cli-enforced"
    assert by_name["opencode"]["spec_custody"] == "advisory"
    assert by_name["goose"]["spec_custody"] == "advisory"
    assert by_name["acme-reviewer"]["spec_custody"] == "advisory"

    assert by_name["claude-code"]["installed"] is True
    assert by_name["claude-code"]["executable_path"] == "/usr/local/bin/claude"
    assert by_name["acme-reviewer"]["installed"] is True
    assert by_name["acme-reviewer"]["executable_path"] == "/opt/bin/acme"
    assert by_name["codex"]["installed"] is False
    assert by_name["codex"]["executable_path"] is None
    assert by_name["zeta-helper"]["installed"] is False
    assert by_name["zeta-helper"]["executable_path"] is None

    assert by_name["goose"]["auto_select"] is False
    for auto_name in ("claude-code", "codex", "opencode", "pi"):
        assert by_name[auto_name]["auto_select"] is True
    assert by_name["goose"]["supports_ci_spec"] is False
    assert by_name["claude-code"]["supports_ci_spec"] is True
    assert by_name["acme-reviewer"]["supports_ci_spec"] is True
    assert by_name["zeta-helper"]["supports_ci_spec"] is False
    assert by_name["zeta-helper"]["phases"] == ["spec", "review"]
    assert by_name["acme-reviewer"]["documentation_url"] == "https://example.com/acme"

    assert payload["plugin_failures"] == [
        {"entry_point": "broken", "value": "acme:broken", "message": "boom"}
    ]


def test_list_harness_inventory_sanitizes_failures_and_handles_empty_commands():
    class EmptyCommandPlugin(Harness):
        name = "empty-cmd"
        default_command = ""
        descriptor = HarnessDescriptor(
            contract_version=1,
            display_name="Empty Cmd",
            documentation_url="https://example.com/empty",
            phases=frozenset({"spec"}),
        )

        def spec_argv(self, prompt):
            return ["empty", "spec", prompt]

        def implement_argv(self, prompt):
            return ["empty", "run", prompt]

    looked_up: list[str] = []

    def fake_which(command: str) -> str | None:
        looked_up.append(command)
        return "" if command == "codex" else None

    entries = [
        FakeEntryPoint("empty-cmd", "empty:Plugin", loaded=EmptyCommandPlugin),
        FakeEntryPoint(
            "leaky",
            "acme:leaky",
            error=RuntimeError("bad api_key=sk-secret123\x1b[31m"),
        ),
    ]

    payload = list_harness_inventory(which=fake_which, entry_points=entries)

    assert "" not in looked_up
    by_name = {item["name"]: item for item in payload["harnesses"]}
    assert by_name["empty-cmd"]["installed"] is False
    assert by_name["empty-cmd"]["executable_path"] is None
    assert by_name["codex"]["installed"] is False
    assert by_name["codex"]["executable_path"] is None
    failure = payload["plugin_failures"][0]
    assert failure["entry_point"] == "leaky"
    assert "sk-secret123" not in failure["message"]
    assert "\x1b" not in failure["message"]
    assert "[REDACTED]" in failure["message"]


def test_plugin_with_missing_or_none_default_command_is_isolated():
    class MissingCommandPlugin(Harness):
        name = "missing-cmd"
        descriptor = HarnessDescriptor(
            contract_version=1,
            display_name="Missing Cmd",
            documentation_url="https://example.com/missing",
            phases=frozenset({"spec"}),
        )

        def spec_argv(self, prompt):
            return ["missing", "spec", prompt]

        def implement_argv(self, prompt):
            return ["missing", "run", prompt]

    class NoneCommandPlugin(Harness):
        name = "none-cmd"
        default_command = None  # type: ignore[assignment]
        descriptor = HarnessDescriptor(
            contract_version=1,
            display_name="None Cmd",
            documentation_url="https://example.com/none",
            phases=frozenset({"spec"}),
        )

        def spec_argv(self, prompt):
            return ["none", "spec", prompt]

        def implement_argv(self, prompt):
            return ["none", "run", prompt]

    class WhitespaceCommandPlugin(Harness):
        name = "space-cmd"
        default_command = "   "
        descriptor = HarnessDescriptor(
            contract_version=1,
            display_name="Space Cmd",
            documentation_url="https://example.com/space",
            phases=frozenset({"spec"}),
        )

        def spec_argv(self, prompt):
            return ["space", "spec", prompt]

        def implement_argv(self, prompt):
            return ["space", "run", prompt]

    looked_up: list[str] = []

    def fake_which(command: str) -> str | None:
        looked_up.append(command)
        return "/usr/bin/fake" if command == "None" else None

    entries = [
        FakeEntryPoint("missing-cmd", "acme:missing", loaded=MissingCommandPlugin),
        FakeEntryPoint("none-cmd", "acme:none", loaded=NoneCommandPlugin),
        FakeEntryPoint("space-cmd", "acme:space", loaded=WhitespaceCommandPlugin),
    ]

    registry = discover_harnesses(entry_points=entries)
    assert "missing-cmd" not in registry.adapters
    assert "none-cmd" not in registry.adapters
    assert "space-cmd" in registry.adapters

    payload = list_harness_inventory(which=fake_which, entry_points=entries)
    assert "None" not in looked_up
    assert "   " not in looked_up
    by_name = {item["name"]: item for item in payload["harnesses"]}
    assert "missing-cmd" not in by_name
    assert "none-cmd" not in by_name
    assert by_name["space-cmd"]["installed"] is False
    assert by_name["space-cmd"]["executable_path"] is None
    failures = {
        item["entry_point"]: item["message"] for item in payload["plugin_failures"]
    }
    assert failures == {
        "missing-cmd": "adapter must define a string default_command",
        "none-cmd": "adapter must define a string default_command",
    }
