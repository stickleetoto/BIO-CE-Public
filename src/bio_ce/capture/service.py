# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Capture candidates: kept, judged, approved (design R2 stage C4: §7.1-§7.5, §7.3a B, §11.1, §11.3).

A candidate is one sentence found in a conversation that may be worth keeping. It lives in ``control.sqlite3``
(``capture_candidates``), never in the memories file, until the user approves it on its card.

- **Submit** (the collection path, 2-C): the quick check, then the five similar ones, then a card
  (``judge.card_view``). Already there by the quick check is kept as ``duplicate`` (``judged_by_quick``) with its
  text emptied at once; anything else waits as ``pending``, or ``held`` past the daily limit (D6: 10 a day, R9
  ones at most 3) or, from a collection pass, until its session has been quiet 15 minutes (§7.1; ``promote``),
  with the memory it relates to. A later one in the same session replaces a held one only when the earlier one is
  already there in it, by the quick check (``_replace_restated``). The same sentence (its HMAC signature) never
  becomes a second candidate: it counts
  ``seen_count`` up, also after it was rejected or expired (§7.2). A candidate expires 14 days after it was made.
- **Decide** (the card): ``approve(candidate_id, judgement)`` with the user's ``Judgement``. ``exists`` writes no
  memory (``duplicate``); ``update`` revises the chosen memory only while it is still the revision the card showed
  (``store.revise`` refuses otherwise, nothing changes); ``new`` adds a memory. The memory's source names the
  candidate (``capture:<id>``) and carries the quote, ``judged_by`` and the judgement (§6 D7, Q5). The final text
  goes through ``prepare_text`` like every write: a secret or an instruction is refused and nothing is written.
- **Once:** the control write lock comes first and the candidate must still be pending inside it, so a second
  approval (a double click, another process) finds it decided and changes nothing. A crash after the memory was
  written but before the candidate was marked leaves it pending; approving again finds the memory by its source
  (``store.made_by``) and only marks it.
- **Text emptied** (§11.3): a decided candidate keeps no title, text or quote; secure_delete is on for the control
  file and the write-ahead log is folded in when no reader holds it (else at the next decision).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import hmac

from bio_ce.authorship import VIA_CAPTURE, capture_author, handled, user_author, with_author
from bio_ce.capture.judge import NEW, USER, Judgement, card_view
from bio_ce.capture.match import EXISTS, UPDATE, quick_match
from bio_ce.control_store import CAPTURE_SHOWN_R9_KEY, CaptureCandidate, ControlStore
from bio_ce.core.models import MemoryNotFoundError, RevisionConflictError, SourceProvenance
from bio_ce.curation import topic_overlap
from bio_ce.importer import make_title
from bio_ce.inbox import inbox_scope
from bio_ce.memory_policy import normalize, prepare_text
from bio_ce.spaces import Space

APPROVED_SOURCE_TYPE = "conversation-capture-user-approved"
DAILY_LIMIT = 10  # D6: candidates shown a day; the rest wait (held)
R9_DAILY_LIMIT = 3  # R2 §7.2: of those, R9 ones (the short replies) at most 3
EXPIRE_DAYS = 14  # D6: from the day a candidate was made
QUIET = timedelta(minutes=15)  # R2 §7.1: a session's candidates wait until its file has not grown this long
RESTATED_OVERLAP = 0.6  # R2 §7.3: candidates on the same topic share one card
CAPTURE_HOST = "bio-ce-capture"


class CaptureError(ValueError):
    """A candidate can't be decided (already decided, gone, or its text is refused). Nothing was changed."""


def _stamp(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


class CaptureService:
    def __init__(self, store, control: ControlStore, spaces, *, profile: str | None = None) -> None:
        self.store = store
        self.control = control
        self.spaces = {space.space_id: space for space in spaces}
        self.profile = profile

    # Signature -----------------------------------------------------------------------------------------------

    def signature(self, title: str, content: str) -> str:
        """HMAC of the normalized sentence (§11.1): the same sentence again is the same candidate."""
        key = self.control.capture_key()
        text = " ".join(normalize(f"{title}\n{content}").split())
        return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()

    # Submit ----------------------------------------------------------------------------------------------------

    def submit(self, space: Space, *, title: str, content: str, rule_id: str, host: str, category: str = "recurring_fact",
               evidence: str = "user_stated", quote: str = "", session_id: str = "", record_ref: str = "",
               said_at: str | None = None, flags: tuple[str, ...] = (), now: datetime | None = None,
               asked: bool = False, hold: bool = False
               ) -> CaptureCandidate | None:
        """Keep one candidate; None when the same sentence was a candidate before (only counted). ``hold``: it
        waits ``held`` whatever today's count (a collection pass: its session may still be going, §7.1)."""
        moment = now or datetime.now(timezone.utc)
        signature = self.signature(title, content)
        if self.control.count_capture_signature(signature):
            return None
        view = card_view(self.store, space, title, content)
        if not view.needs_card:  # already there: the quick check decided, no card
            quick = view.quick
            return self.control.add_capture_candidate(
                created_at=_stamp(moment), host=host, session_id=session_id, record_ref=record_ref,
                said_at=said_at, space_id=space.space_id, rule_id=rule_id, category=category, evidence=evidence,
                title="", content="", quote="", flags=[*flags, *quick.flags()], related_memory_id=quick.memory_id,
                related_revision_id=quick.revision_id, signature=signature, status="duplicate",
                expires_at=None, decided_at=_stamp(moment))
        related = view.similar[0] if view.similar and view.expanded else None
        day = _stamp(moment)[:10]
        room = self.control.capture_candidates_shown_on(day) < DAILY_LIMIT and (
            not rule_id.startswith("R9")
            or self.control.capture_candidates_shown_on(day, key=CAPTURE_SHOWN_R9_KEY) < R9_DAILY_LIMIT)
        # A pasted conversation (R2 §8.2) is the user's own request: its candidates come up at once, outside the limit.
        status = "pending" if asked or (room and not hold) else "held"
        extra = list(view.quick.flags()) if view.quick is not None else []  # the quick check saw an update
        if hold and session_id:
            self._replace_restated(host, session_id, space.space_id, title, content, moment, record_ref=record_ref)
        return self.control.add_capture_candidate(counted=not asked,
            created_at=_stamp(moment), host=host, session_id=session_id, record_ref=record_ref, said_at=said_at,
            space_id=space.space_id, rule_id=rule_id, category=category, evidence=evidence, title=title,
            content=content, quote=quote, flags=[*flags, *extra],
            related_memory_id=related.memory_id if related else None,
            related_revision_id=related.revision_id if related else None, signature=signature, status=status,
            expires_at=_stamp(moment + timedelta(days=EXPIRE_DAYS)), decided_at=None)

    def _replace_restated(self, host: str, session_id: str, space_id: str, title: str, content: str,
                          moment: datetime, *, record_ref: str = "") -> None:
        """Said again in the same session (R2 §7.1, owner 2026-11-21): the earlier one, still held (no card shown
        yet), closes as ``duplicate`` (flag ``restated``) with its text emptied **only** when the quick check
        (``match.quick_match``) finds it already there in the later one, word for word in order and with the same
        negations: the later one says all it said, so nothing is lost. A later sentence on the same topic that says
        something else ("라멘 좋아함", then "돈코츠는 싫음") replaces nothing: both wait, and the card of their topic
        shows both for the user to choose (``group``). One already shown stays: its card may be on screen. One found
        in the same message (an R8 whole message and a sentence of it) is not a correction of it."""
        closed = 0
        later = [("later", title, content)]
        for earlier in self.control.capture_candidates(status="held", session=(host, session_id), limit=500):
            if record_ref and earlier.record_ref == record_ref:
                continue
            found = quick_match(earlier.title, earlier.content, later)
            if earlier.space_id == space_id and found is not None and found.kind == EXISTS:
                if self.control.decide_capture_candidate(earlier.candidate_id, status="duplicate",
                                                         flags=("restated",), decided_at=_stamp(moment)):
                    closed += 1
        if closed:
            self.control.bump_metric("restated", closed)
            self.control.checkpoint()  # §11.3: the emptied text leaves the write-ahead log too

    def group(self, candidates) -> list[tuple[CaptureCandidate, list[CaptureCandidate]]]:
        """R2 §7.3 (last row): waiting candidates of one space on the same topic (overlap 0.6 or more with any of
        the group) make one card. The most detailed (longest text, then the newest) is chosen at first (v0.4.4
        §9.1); the card shows every one of them and the user chooses which to save (owner 2026-11-21). Deciding one
        decides only that one: the others keep waiting. Returns (lead, others) in the order the first of each group
        came."""
        groups: list[list[CaptureCandidate]] = []
        for candidate in candidates:
            text = f"{candidate.title}\n{candidate.content}"
            for found in groups:
                if found[0].space_id == candidate.space_id and any(
                        topic_overlap(text, f"{other.title}\n{other.content}") >= RESTATED_OVERLAP for other in found):
                    found.append(candidate)
                    break
            else:
                groups.append([candidate])
        result = []
        for found in groups:
            lead = max(found, key=lambda item: (len(item.content.strip()), item.created_at, item.candidate_id))
            result.append((lead, [item for item in found if item is not lead]))
        return result

    def expire(self, now: datetime | None = None) -> int:
        """Candidates past their 14 days are emptied and expired (§7.2); returns how many."""
        expired = self.control.expire_capture_candidates(_stamp(now or datetime.now(timezone.utc)))
        if expired:
            self.control.bump_metric("decided.expired", expired)
        return expired

    def promote(self, now: datetime | None = None) -> int:
        """Held candidates come up while today's limit allows (§7.2 order, R9 at most 3 a day), except those whose
        session's file grew in the last 15 minutes (§7.1); returns how many."""
        moment = now or datetime.now(timezone.utc)
        day = _stamp(moment)[:10]
        room = DAILY_LIMIT - self.control.capture_candidates_shown_on(day)
        r9_room = R9_DAILY_LIMIT - self.control.capture_candidates_shown_on(day, key=CAPTURE_SHOWN_R9_KEY)
        return self.control.promote_capture_candidates(room, _stamp(moment), quiet_before=_stamp(moment - QUIET),
                                                       r9_room=max(0, r9_room))

    def view(self, candidate: CaptureCandidate):
        """What the candidate's card shows now (``judge.card_view``: the quick check, the five similar ones)."""
        space = self.spaces.get(candidate.space_id)
        if space is None:
            raise CaptureError("This candidate's space is gone.")
        return card_view(self.store, space, candidate.title, candidate.content)

    def views_apart(self, groups) -> list[tuple[CaptureCandidate, list[CaptureCandidate], object]]:
        """``view`` for each group's lead (``group``), for a worker thread (dev7, owner 2026-11-21): over a
        read-only store of its own on the same file, so this service's connection (the UI's) is never used from
        another thread. A lead whose space is gone or whose view fails is left out. Returns (lead, others, view)."""
        from bio_ce.storage.sqlite_store import SQLiteMemoryStore

        store = SQLiteMemoryStore(self.store.path, read_only=True)
        try:
            views = []
            for lead, others in groups:
                space = self.spaces.get(lead.space_id)
                if space is None:
                    continue  # as ``view`` refuses it
                try:
                    views.append((lead, others, card_view(store, space, lead.title, lead.content)))
                except Exception:  # noqa: BLE001 - a card that can't be drawn is left out; the rest still show
                    continue
            return views
        finally:
            store.close()

    # Decide ----------------------------------------------------------------------------------------------------

    def _pending(self, candidate_id: int) -> CaptureCandidate:
        candidate = self.control.capture_candidate(candidate_id)
        if candidate is None:
            raise CaptureError("This candidate is gone.")
        if candidate.status not in ("pending", "held"):
            raise CaptureError("This candidate was already decided. Nothing was changed.")
        return candidate

    def approve(self, candidate_id: int, judgement: Judgement, *, now: datetime | None = None):
        """Apply the card's judgement; returns the memory revision written (None for "already there")."""
        moment = now or datetime.now(timezone.utc)
        candidate = self._pending(candidate_id)
        space = self.spaces.get(candidate.space_id)
        if space is None:
            raise CaptureError("This candidate's space is gone.")
        if judgement.kind == EXISTS:
            with self.control.held_write():
                if not self.control.decide_capture_candidate(
                        candidate_id, status="duplicate", flags=judgement.flags(), decided_at=_stamp(moment),
                        related_memory_id=judgement.memory_id, related_revision_id=judgement.revision_id):
                    raise CaptureError("This candidate was already decided. Nothing was changed.")
                self.control.record(host=CAPTURE_HOST, connection_id=None, action="capture-exists",
                                    outcome="decided", memory_id=judgement.memory_id, title=None)
                self.control.bump_metric(f"decided.duplicate.{candidate.rule_id}.{candidate.host}")
            self.control.checkpoint()
            return None
        title = (judgement.title or candidate.title).strip()
        content = (judgement.content or candidate.content).strip()
        edited = (title, content) != (candidate.title.strip(), candidate.content.strip())  # by the user, on the card
        if not title and content:  # a candidate without a title (a paste, a test): one from its text, as imports do
            title = make_title(content)
        prepared = prepare_text(title, content, profile=self.profile)
        if prepared.rejection is not None:
            raise CaptureError("BIO CE won't store this text: it has a password, token, or key, or an instruction "
                               "for an AI. Edit it and save again.")
        if prepared.absolute_paths:
            raise CaptureError("This text still names a folder on this PC. Edit it out and save again.")
        scope = (inbox_scope(space.curated) if judgement.inbox else space.curated) if judgement.kind == UPDATE \
            else space.curated
        source_ref = f"capture:{candidate_id}"
        source = SourceProvenance(APPROVED_SOURCE_TYPE, source_ref, {
            "host": candidate.host, "session_id": candidate.session_id, "said_at": candidate.said_at or "",
            "quote": candidate.quote, "rule_id": candidate.rule_id, **judgement.provenance()})
        # Work A: a capture rule found this text (the tool whose conversation it was stays in "host"); a text the user
        # rewrote on the card is theirs (a candidate found without a title takes its title from the card, so only its
        # text counts). The user is recorded as who approved it.
        rewritten = content != candidate.content.strip() or bool(candidate.title.strip() and
                                                                  title != candidate.title.strip())
        source = with_author(source, user_author() if rewritten else capture_author(),
                             handled_by=handled(VIA_CAPTURE),  # owner A1: what found it stays on record
                             origin={"capture_candidate": candidate_id, "host": candidate.host,
                                     "author": capture_author()})
        failed: Exception | None = None
        with self.control.held_write():
            if self.control.capture_candidate(candidate_id).status not in ("pending", "held"):
                raise CaptureError("This candidate was already decided. Nothing was changed.")
            made = self.store.made_by(scope, source_ref)
            revision = None
            if made:  # a crash after the memory write: it is there; only mark the candidate
                memory_id, revision_id = made[-1]
                revision = self.store.read(scope, memory_id)
            else:
                try:
                    if judgement.kind == NEW:
                        revision = self.store.add(scope, title=prepared.title, content=prepared.content,
                                                  source=source)
                    else:
                        revision = self.store.revise(scope, judgement.memory_id,
                                                     expected_revision_id=judgement.revision_id,
                                                     title=prepared.title, content=prepared.content, source=source)
                except (RevisionConflictError, MemoryNotFoundError) as exc:
                    failed = exc
            if failed is None:
                self.control.decide_capture_candidate(
                    candidate_id, status="approved", flags=judgement.flags(), decided_at=_stamp(moment),
                    result_memory_id=revision.memory_id, result_revision_id=revision.revision_id,
                    related_memory_id=judgement.memory_id, related_revision_id=judgement.revision_id)
                self.control.record(host=CAPTURE_HOST, connection_id=None, action=f"capture-{judgement.kind}",
                                    outcome="approved", memory_id=revision.memory_id,
                                    revision_id=revision.revision_id, title=prepared.title)
                self.control.bump_metric(f"decided.approved.{candidate.rule_id}.{candidate.host}")
                if edited:
                    self.control.bump_metric("approved.edited")
        if failed is not None:
            raise CaptureError("The memory changed after this card was shown. Nothing was changed.") from failed
        self.control.checkpoint()
        return revision

    def reject(self, candidate_id: int, *, now: datetime | None = None) -> bool:
        """Discard a candidate: its text is emptied, and the same sentence never comes back (§7.2)."""
        moment = now or datetime.now(timezone.utc)
        candidate = self.control.capture_candidate(candidate_id)
        with self.control.held_write():
            done = self.control.decide_capture_candidate(candidate_id, status="rejected",
                                                         flags=[f"judged_by_{USER}"], decided_at=_stamp(moment))
            if done and candidate is not None:
                self.control.bump_metric(f"decided.rejected.{candidate.rule_id}.{candidate.host}")
        self.control.checkpoint()
        return done


__all__ = ["APPROVED_SOURCE_TYPE", "CAPTURE_HOST", "CaptureError", "CaptureService", "DAILY_LIMIT", "EXPIRE_DAYS"]
