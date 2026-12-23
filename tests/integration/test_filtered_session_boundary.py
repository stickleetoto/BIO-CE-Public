# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""Continuity of a hidden base without disclosing its evidence or retaining its text."""

import json

import pytest

from bio_ce.handoff_review import project_page
from bio_ce.native_review import _document
from bio_ce.state_drafts import DraftQueue, Unavailable
from bio_ce.storage.project_session import ProjectSession
from tests.integration.test_project_session import project  # noqa: F401
from tests.integration.test_stored_policy_split import MARKER, USER, append, lookup, original, stricter


@pytest.fixture
def hidden(project, monkeypatch):
    p = project
    previous = original(p, with_ref=True)
    p.ref, = previous.sources
    p.base = append(p, previous)
    p.other_row = p.store.add(p.space.curated, title="Unrelated", content="Independent basis", source=USER)
    stricter(monkeypatch, "detect_injection")
    assert not p.state.sources and p.read() is None
    assert lookup(p, p.cid, p.token) == {"status": "filtered", "revision": p.base}
    return p


def _display(p):
    return ProjectSession.for_display(p.path, p.binding, p.state, p.base, peer_live=lambda: p.peer.live)


def _render(p, ui):
    view = ui.current(p.binding)
    assert view.filtered and view.revision == p.base and view.current is None and not view.sources
    queue = DraftQueue(ui.current, lambda *_: None)
    ticket = queue.propose(p.binding, p.state)
    try:
        review = queue.review(ticket)
        page = project_page(review, view.current, review.deadline)
        rows = ui.evidence_for_review()
        assert rows == ()
        document = _document(page, p.binding, rows)
        assert p.base in document and "전체 상태를 교체" in document and p.note.body in document
        for private in (MARKER, "Synthetic basis", p.ref.memory_id, p.ref.revision_id):
            assert private not in document and private.encode() not in page.payload
        return ui.review_digest()
    finally:
        queue.cancel(ticket)


def _mark_then_clear(p, ref):
    scope = p.space.curated
    p.control.flag_wrong(ref.memory_id, ref.revision_id, project=scope.project, namespace=scope.namespace)
    assert p.control.close_flag(ref.memory_id, "cleared", closed_by="user_app")
    assert not p.control.open_flags()
    assert p.store.read(scope, ref.memory_id).revision_id == ref.revision_id


def test_hidden_only_source_mark_cycle_retires_native_review(hidden):
    p = hidden
    with _display(p) as ui:
        _render(p, ui)
        _mark_then_clear(p, p.ref)
        with pytest.raises(Unavailable):
            ui.review_digest()
        assert ui.current(p.binding) is None


@pytest.mark.parametrize("related", [True, False], ids=["hidden-source", "unrelated"])
def test_replacement_writer_rechecks_hidden_only_source_after_display(hidden, related):
    p = hidden
    with p.session(p.state, p.base) as writer:
        with _display(p) as ui:
            digest = _render(p, ui)
        _mark_then_clear(p, p.ref if related else p.other_row)

        def commit():
            return writer.commit_review(p.state.encode(), generation=0, confirm=lambda: True,
                                        evidence_digest=digest)

        if related:
            with pytest.raises(Unavailable):
                commit()
            assert writer.current(p.binding) is None
            assert p.store._connection.execute("SELECT rev FROM state_revision").fetchall()[0][0] == p.base
            assert p.store._connection.execute("SELECT COUNT(*) FROM state_revision").fetchone()[0] == 1
            assert lookup(p, p.cid, p.token) == {"status": "filtered", "revision": p.base}
        else:
            saved = commit()
            snapshot = p.read()
            assert snapshot["revision"] == saved and snapshot["payload"] == json.loads(p.state.encode())
            assert MARKER not in json.dumps(snapshot) and p.ref.memory_id not in json.dumps(snapshot)


@pytest.mark.parametrize("role", ["display", "writer"])
def test_closing_filtered_session_releases_unscreened_original(hidden, role):
    p = hidden
    session = _display(p) if role == "display" else p.session(p.state, p.base)
    with session:
        if role == "display":
            _render(p, session)
        else:
            assert session.current(p.binding).filtered
    # A delivered slot can retain the closed session until the result arrives.
    assert session.current(p.binding) is None
    for attr in ("_original", "_initial", "_before", "_proposal", "_presented", "_evidence"):
        assert getattr(session, attr, None) is None, attr
