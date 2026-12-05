"""Shared fixtures for the AgentMachinist suite.

The suite never touches the network.  The advisory update check is the one
code path that would reach a package index on its own, so it is disabled for
every test; the tests that cover it inject their own probe or opener.

Git reads the developer's global and system configuration by default, which
makes Git tests depend on the machine: commit signing, an identity derived
from the OS account, and detached `git maintenance` runs whose lock files race
`.git` snapshots.  Every test therefore runs Git against no global or system
configuration, with identity derivation and automatic maintenance disabled.
"""

import os

import pytest

from machinist.updates import SKIP_UPDATE_CHECK_ENV


@pytest.fixture(autouse=True)
def _disable_update_checks(monkeypatch):
    monkeypatch.setenv(SKIP_UPDATE_CHECK_ENV, "1")


_HERMETIC_GIT_CONFIG = {
    # A missing identity fails everywhere instead of being derived from the
    # OS account, which developer machines set and CI runners leave empty.
    "user.useConfigOnly": "true",
    # Git detaches `maintenance run --auto` after commits; its lock file
    # races fixtures that snapshot `.git`.
    "maintenance.auto": "false",
    "gc.auto": "0",
    "commit.gpgsign": "false",
    "tag.gpgsign": "false",
}


@pytest.fixture(autouse=True)
def _hermetic_git_configuration(monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_COUNT", str(len(_HERMETIC_GIT_CONFIG)))
    for index, (key, value) in enumerate(_HERMETIC_GIT_CONFIG.items()):
        monkeypatch.setenv(f"GIT_CONFIG_KEY_{index}", key)
        monkeypatch.setenv(f"GIT_CONFIG_VALUE_{index}", value)
