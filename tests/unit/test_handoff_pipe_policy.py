# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Synthetic Windows identity, local pipe and wire limits. No registry or desktop access."""

from dataclasses import replace

import pytest

from bio_ce import handoff_pipe as pipe


GUI = pipe.Identity(pid=101, created=1234567, user_sid="S-1-5-21-1-2-3-1001", logon_sid="S-1-5-5-10-99",
                    session=3, integrity=8192, elevated=False, image=r"C:\Synthetic\gui.exe", role="gui")
MCP = replace(GUI, pid=102, created=1234579, image=r"C:\Synthetic\mcp.exe", role="mcp")


def test_separate_roles_and_process_instances_are_required_in_both_directions():
    pipe._check_pair(GUI, MCP)
    pipe._check_pair(MCP, GUI)
    pipe._check_pair(GUI, MCP, MCP)


@pytest.mark.parametrize("change", [
    {"pid": 0}, {"pid": GUI.pid}, {"created": 0}, {"user_sid": "S-1-5-21-1-2-3-1002"},
    {"user_sid": ""}, {"logon_sid": "S-1-5-5-10-98"}, {"logon_sid": ""}, {"session": 9},
    {"integrity": 4096}, {"integrity": 12288}, {"elevated": True}, {"image": ""},
    {"role": "gui"}, {"role": "other"},
])
def test_peer_rejection_is_symmetric_and_does_not_echo_identity(change):
    bad = replace(MCP, **change)
    for left, right in [(GUI, bad), (bad, GUI)]:
        with pytest.raises(pipe.PipeError) as error:
            pipe._check_pair(left, right)
        assert "Synthetic" not in str(error.value) and "S-1-" not in str(error.value)


@pytest.mark.parametrize("change", [
    {"integrity": 4096}, {"integrity": 12288}, {"elevated": True}, {"session": 0},
    {"logon_sid": "S-1-5-7"}, {"logon_sid": "S-1-5-2"}, {"logon_sid": "S-1-5-5-1-2)"},
    {"user_sid": "S-1-5-7"}, {"user_sid": "S-1-5-2"},
])
def test_even_matching_noninteractive_or_privileged_tokens_are_rejected(change):
    with pytest.raises(pipe.PipeError):
        pipe._check_pair(replace(GUI, **change), replace(MCP, **change))


@pytest.mark.parametrize("change", [
    {"pid": 777}, {"created": MCP.created + 1}, {"image": GUI.image}, {"session": 4}, {"role": "gui"},
])
def test_reconnect_must_match_the_original_process(change):
    with pytest.raises(pipe.PipeError):
        pipe._check_pair(GUI, MCP, replace(MCP, **change))


def test_local_name_partition_and_least_privilege_dacl():
    name = pipe._pipe_name(GUI.logon_sid)
    assert name.startswith("\\\\.\\pipe\\") and name == pipe._pipe_name(MCP.logon_sid)
    assert name != pipe._pipe_name("S-1-5-5-10-100")
    # Keep the explicit request narrower than the same-logon DACL.
    # Both masks must exclude FILE_CREATE_PIPE_INSTANCE (0x4).
    assert pipe._CLIENT_RIGHTS == 0x00100003
    assert pipe._security_descriptor(GUI.logon_sid) == (
        "D:P(D;;GA;;;AN)(D;;GA;;;NU)(A;;0x00100083;;;S-1-5-5-10-99)"
    )
    for sid in ("", "S-1-5-2", GUI.user_sid, GUI.logon_sid + ")(A;;GA;;;WD)", GUI.logon_sid + "\n"):
        with pytest.raises(pipe.PipeError):
            pipe._security_descriptor(sid)
        with pytest.raises(pipe.PipeError):
            pipe._pipe_name(sid)


@pytest.mark.parametrize("size", [1, 255, 256, 65536])
def test_wire_size_is_unsigned_little_endian(size):
    payload = b"x" * size
    header = size.to_bytes(4, "little")
    assert pipe._header(payload) == header
    assert pipe._length(header) == size


@pytest.mark.parametrize("header", [b"", b"\1", b"\1\0\0", b"\0" * 4, b"\1\0\1\0", b"\xff" * 4, b"\1" * 5])
def test_reject_bad_header_before_allocation(header):
    with pytest.raises(pipe.PipeError):
        pipe._length(header)


@pytest.mark.parametrize("payload", [b"", b"x" * 65537, "not bytes", None], ids=["empty", "oversize", "str", "none"])
def test_reject_bad_outbound_body_without_echoing_it(payload):
    with pytest.raises(pipe.PipeError) as error:
        pipe._header(payload)
    assert "not bytes" not in str(error.value) and "xxxxxxxx" not in str(error.value)


def test_listener_reports_terminal_handle_loss_separately_from_busy(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(pipe.peer, "local_identity", lambda *_: GUI)
    monkeypatch.setattr(pipe.peer, "create_server", lambda *_: 123)
    monkeypatch.setattr(pipe.os, "get_handle_inheritable", lambda _: False, raising=False)
    monkeypatch.setattr(pipe, "win", SimpleNamespace(CloseHandle=lambda _: None), raising=False)
    with pipe.PipeServer(lambda _: True) as listener:
        assert not listener.closed
        listener._busy = True
        try:
            assert not listener.closed
        finally:
            listener._busy = False
    assert listener.closed
