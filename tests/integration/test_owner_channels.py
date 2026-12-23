# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Restorable deletion and owner-initiated sharing are not a decision to clear a mark."""

import pytest

from bio_ce.flags import flagged_ids
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.webview.bridge import Bridge
from tests.integration.test_desktop_presentation import desk  # noqa: F401


@pytest.fixture(params=[False, True], ids=["ordinary", "activated"])
def marked(desk, request):
    d = desk
    if request.param:
        ensure_schema(d.app._store, initialize=True)
        with d.control.held_write():
            d.control.install_flag_cutover()
    d.bridge = Bridge(d.context, current_only=request.param)
    assert d.bridge.flag_wrong("general", d.a.memory_id)["ok"]
    d.mark, = d.control.open_flags()
    assert d.mark["memory_id"] == d.a.memory_id
    return d


def test_owner_restore_does_not_imply_clear_mark(marked):
    d = marked
    key = d.a.memory_id
    d.app.retract(d.a, control=d.control)
    deleted = d.bridge.deleted("general")
    assert deleted["ok"] and [row["id"] for row in deleted["rows"]] == [key]
    assert d.app.flag_of(d.control, key) is None  # unavailable while deleted
    assert d.bridge.restore("general", key)["ok"]
    restored = d.app.read(key)
    assert restored.content == d.a.content and restored.revision_id != d.a.revision_id
    assert key in flagged_ids(d.control, d.app._store)
    assert d.app.flag_of(d.control, key)["revision"].revision_id == restored.revision_id
    detail = d.bridge.memory("general", key)
    assert detail["ok"] and detail["flag"]["on"] and detail["memory"]["content"] == d.a.content


@pytest.mark.parametrize("channel", ["copy", "export"])
def test_owner_output_omits_marked_memory_and_keeps_unmarked_neighbor(marked, channel):
    d = marked
    if channel == "copy":
        assert d.bridge.copy_context(["general"])["ok"]
        d.context.clipboard.assert_called_once()
        text = d.context.clipboard.call_args.args[0]
        assert not d.output.exists()
    else:
        result = d.bridge.export_memories(["general"])
        assert result["ok"]
        text = d.output.read_text(encoding="utf-8")
        d.context.clipboard.assert_not_called()
    assert d.b.content in text
    assert d.a.title not in text and d.a.content not in text and d.old.content not in text
    if channel == "export":
        assert result["count"] == 1
    assert d.control.open_flags() == (d.mark,)


@pytest.mark.parametrize("channel", ["copy", "export"])
@pytest.mark.parametrize("activated,failure", [(False, "mark"), (False, "query"), (True, "query")])
def test_unverified_owner_output_never_reaches_the_sink(desk, monkeypatch, channel, activated, failure):
    from bio_ce import context_copy, exporter

    d = desk
    if activated:
        ensure_schema(d.app._store, initialize=True)
        with d.control.held_write():
            d.control.install_flag_cutover()
    bridge = Bridge(d.context, current_only=activated)
    module, name = (context_copy, "build_copy_text") if channel == "copy" else (exporter, "build_export")
    original = getattr(module, name)
    formatted = []

    def failed_read():
        raise RuntimeError(d.a.content)

    def interrupt(*args, **kwargs):
        result = original(*args, **kwargs)
        formatted.append(result.text)
        if failure == "mark":
            d.app.flag_wrong(d.control, d.a.memory_id)
        else:
            monkeypatch.setattr(d.control, "open_flags", failed_read)
        return result

    monkeypatch.setattr(module, name, interrupt)
    send = bridge.copy_context if channel == "copy" else bridge.export_memories
    result = send(["general"])
    assert len(formatted) == 1 and d.a.content in formatted[0]
    assert not result["ok"] and d.a.content not in str(result)
    d.context.clipboard.assert_not_called()
    assert not d.output.exists()
