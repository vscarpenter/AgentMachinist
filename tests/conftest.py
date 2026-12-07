"""Shared fixtures for the AgentMachinist suite.

The suite never touches the network.  The advisory update check is the one
code path that would reach a package index on its own, so it is disabled for
every test; the tests that cover it inject their own probe or opener.
Foreground local commands send a best-effort notification when a Phase ends;
the suite records those instead of delivering them to the desktop.
"""

import pytest

from machinist.updates import SKIP_UPDATE_CHECK_ENV


@pytest.fixture(autouse=True)
def _disable_update_checks(monkeypatch):
    monkeypatch.setenv(SKIP_UPDATE_CHECK_ENV, "1")


@pytest.fixture(autouse=True)
def local_notifications(monkeypatch):
    sent = []
    monkeypatch.setattr(
        "machinist.local_cli.notify_event",
        lambda config, event, title, message, **kwargs: sent.append(
            (getattr(event, "value", event), title, message)
        ),
    )
    return sent
