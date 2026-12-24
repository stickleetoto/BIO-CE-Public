# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Current process only. Never open a pipe or contact an installed application."""

import sqlite3
import sys
from unittest.mock import Mock

import pytest

from bio_ce import handoff_peer as peer
from bio_ce import handoff_pipe as pipe
from tests.windows_ci import elevated


@pytest.mark.parametrize("role", ("gui", "mcp"))
def test_windows_process_boundary(role, monkeypatch, request):
    if sys.platform != "win32":
        with pytest.raises(pytest.UsageError):
            elevated()
        return
    trust = Mock(return_value=True)
    high = elevated()
    request.node.user_properties.extend([
        ("windows_lane", "elevated" if high else "ordinary"),
        ("sqlite_version", sqlite3.sqlite_version),
    ])
    if not high:
        identity = peer.local_identity(role, trust)
        assert identity.integrity == 0x2000 and identity.elevated is False
        assert identity.session > 0 and identity.role == role
        trust.assert_called_once_with(identity)
        request.node.user_properties.append(("process_boundary", "interactive-medium"))
        return

    # A random transport failure cannot establish a privilege refusal.
    read_sid = peer._sid
    levels = []

    def observe(pointer):
        value = read_sid(pointer)
        if value.startswith("S-1-16-"):
            levels.append(value)
        return value

    def unexpected(*args, **kwargs):
        pytest.fail("An elevated process reached the pipe endpoint")

    monkeypatch.setattr(peer, "_sid", observe)
    monkeypatch.setattr(peer, "create_server", unexpected)
    monkeypatch.setattr(pipe, "_dial", unexpected)
    with pytest.raises(peer.PipeError):
        if role == "gui":
            with pipe.PipeServer(trust):
                pytest.fail("Elevated listener")
        else:
            with pipe.connect(trust):
                pytest.fail("Elevated client")
    assert levels == ["S-1-16-12288"]
    trust.assert_not_called()
    request.node.user_properties.append(("process_boundary", "high-refused-before-transport"))
