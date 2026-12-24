# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""A peer may change access while a hook records the question it prepared."""

import json

import pytest

from bio_ce import flags, host_hooks as hooks, recalls
from bio_ce.control_store import MODE_PAUSED, MODE_READ_ONLY
from tests.integration.test_hook_peer_writes import PUBLIC, pair  # noqa: F401


@pytest.mark.parametrize("change", ["audit", "pause-resume"])
def test_access_change_during_receipt_write_preserves_prior_receipts(pair, monkeypatch, change):
    p = pair
    cid = p.first.connection_id
    earlier = {recalls.session_hash("older-conversation"): "2026-01-02T03:04:05+00:00",
               "mark-" + recalls.session_hash("earlier-mark"): "2026-01-02T03:04:05+00:00"}
    p.note_path.parent.mkdir(parents=True, exist_ok=True)
    p.note_path.write_text(json.dumps(earlier), encoding="utf-8")
    write = hooks._write_runtime_json
    interrupted = []

    def write_then_change(path, notes):
        write(path, notes)
        if path == p.note_path and not interrupted:
            if change == "audit":
                p.control.record(host="claude", connection_id=p.peer.connection_id, action="search", outcome="ok")
            else:
                p.control.set_mode(cid, MODE_PAUSED)
                p.control.set_mode(cid, MODE_READ_ONLY)
            interrupted.append(flags.mark_key(p.flag) in flags.question_notes(path))

    with monkeypatch.context() as patch:
        patch.setattr(hooks, "_write_runtime_json", write_then_change)
        assert p.emit() == ""
    assert interrupted == [True]
    assert flags.question_notes(p.note_path) == earlier
    assert recalls.missed_recalls(p.tmp_path, None, cid) == int(change == "audit")
    delivered = p.emit()
    assert PUBLIC in delivered and flags.QUESTION in delivered
    assert earlier.items() <= flags.question_notes(p.note_path).items()
    assert flags.QUESTION not in p.emit()
