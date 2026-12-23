# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Only the native irreversible-delete prompt may authorize loss of an evidence reference."""

from unittest.mock import Mock

import pytest

from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.state_ledger import StateLedger
from bio_ce.webview.bridge import Bridge, Context
from tests.integration.test_handoff_restore import append, live  # noqa: F401


def install(p):
    ensure_schema(p.app._store, initialize=True)
    with p.control.held_write():
        p.control.install_flag_cutover()


def owner(p, mode, monkeypatch, language="en"):
    p.ask = Mock(return_value=False)
    dialogs = Mock(confirm_native=p.ask)
    bridge = Bridge(Context(paths=None, dialogs=dialogs, service=p.app, control=p.control), current_only=mode)
    monkeypatch.setattr(bridge, "_language", lambda: language)
    return bridge


@pytest.mark.parametrize("language", ["ko", "en"])
@pytest.mark.parametrize("history_only", [False, True])
def test_permanent_delete_names_irrecoverable_state_impact_without_disclosing_state(live, monkeypatch, language,
                                                                                   history_only):
    p = live
    install(p)
    head, _ = append(p, None, "Private project task")
    ledger = StateLedger(p.app._store, "general")
    if history_only:
        with p.app._store.together():
            head = ledger.withdraw(head)
    bridge = owner(p, True, monkeypatch, language)
    assert bridge.forget("general", p.b.memory_id)["refused"]
    p.ask.assert_called_once()
    message = p.ask.call_args.args[1]
    terms = ("승인", "상태", "이력", "복구") if language == "ko" else ("approved", "state", "history", "restore")
    assert all(term in message.lower() for term in terms)
    assert "Current" in message and "Private project task" not in message and "Current decision" not in message
    assert p.app.read(p.b.memory_id).revision_id == p.b.revision_id and ledger.head().revision == head


@pytest.mark.parametrize("active", [False, True])
def test_an_unreferenced_memory_has_only_the_original_confirmation(live, monkeypatch, active):
    if active:
        install(live)
        append(live, None, "Other task")
    bridge = owner(live, active, monkeypatch)
    assert bridge.forget("general", live.a.memory_id)["refused"]
    assert live.ask.call_args.args[1] == bridge._t("forget.native.message", title="Original")


@pytest.mark.parametrize("fault", ["mode", "partial", "missing-cutover", "late-mode", "late-approval"])
def test_unverifiable_or_changed_impact_does_not_start_deletion(live, monkeypatch, fault):
    p = live
    install(p)
    if fault == "partial":
        with p.app._store.together():
            p.app._store._connection.execute("DROP TRIGGER state_erased")
    if fault == "missing-cutover":
        with p.control.held_write():
            p.control._connection.execute("DELETE FROM app_settings WHERE key='flags.cutover.v1'")

    def mode():
        if fault == "mode" or (fault == "late-mode" and p.ask.called):
            raise RuntimeError("Private migration diagnostic")
        return True

    bridge = owner(p, mode, monkeypatch)

    def confirm(*args):
        if fault == "late-approval":
            append(p, None, "Newly approved before confirmation")
        return True

    p.ask.side_effect = confirm
    erase = Mock()
    monkeypatch.setattr(p.app, "forget", erase)
    answer = bridge.forget("general", p.b.memory_id)
    erase.assert_not_called()
    assert not answer["ok"] and "Private migration diagnostic" not in str(answer)
    assert p.ask.call_count == int(fault.startswith("late-"))
    assert p.app.read(p.b.memory_id).revision_id == p.b.revision_id


def test_discard_decision_is_fenced_again_under_locks(live, monkeypatch):
    from bio_ce.control_store import CURATION_CLEANUP_PENDING
    p = live
    install(p)
    bridge = owner(p, True, monkeypatch)
    p.ask.return_value = True
    original = p.app.forget
    calls = []

    def interleave(*args, **kwargs):
        calls.append(append(p, None, "Approved at the last boundary"))
        return original(*args, **kwargs)

    monkeypatch.setattr(p.app, "forget", interleave)
    result = bridge.forget("general", p.b.memory_id)
    assert len(calls) == 1 and not result["ok"]
    assert not p.control.curation_items(statuses=(CURATION_CLEANUP_PENDING,))
    assert p.app.read(p.b.memory_id).revision_id == p.b.revision_id
    assert StateLedger(p.app._store, "general").head().revision == calls[0][0]


def test_pending_deletion_blocks_new_evidence_without_disclosing_it(live):
    from bio_ce.storage.project_session import require_evidence
    from bio_ce.state_drafts import Unavailable
    p = live
    install(p)
    _, state = append(p, None, "Will be deleted")
    where = p.control.space("general")
    assert require_evidence(p.app._store, p.control, where, state)
    p.control.open_discard([p.a.memory_id])
    assert require_evidence(p.app._store, p.control, where, state)
    p.control.open_discard([p.b.memory_id])
    with pytest.raises(Unavailable):
        require_evidence(p.app._store, p.control, where, state)
