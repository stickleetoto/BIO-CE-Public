# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_revision_authors.py for features v0.5 removes
(the inbox move kept for D-114 until it closed, the review queue, capture candidates, curation suggestions), moved here
unchanged. The V5 delete commit deletes this file.
"""

from __future__ import annotations

from datetime import datetime, timezone
import unittest

from bio_ce.auto_memory import ReviewService
from bio_ce.authorship import UNKNOWN, ai_author, author_of, handled_by_of
from bio_ce.capture.judge import NEW, USER, Judgement
from bio_ce.capture.service import CaptureService
from bio_ce.core.models import SourceProvenance
from bio_ce.inbox import kept_scope
from tests.integration.test_revision_authors import CLIENT, GENERAL, INBOX, _Fixture, stored_rows


class InboxMoveTests(_Fixture):
    def test_moving_an_ai_item_from_the_inbox_keeps_its_ai_author(self):
        """The defect (fixed here): the moved memory's source became "user-entered" and the AI author was gone."""
        source = SourceProvenance("ai-auto-memory", f"codex:{self.grant.connection_id}",
                                  {"host": "codex", "connection_id": self.grant.connection_id, "stage": "inbox",
                                   "author": self.codex_author()})
        item = self.store().add(INBOX, title="Deploy day", content="The user deploys only on Fridays.", source=source)
        moved = self.service.move_inbox(self.control, item.memory_id, title=item.title, content=item.content or "")
        metadata = dict(moved.source.metadata)
        self.assertEqual(metadata.get("author", {}).get("kind"), "ai", metadata)
        self.assertEqual(metadata["author"]["host"], "codex")
        self.assertEqual(metadata.get("handled_by"), {"kind": "user_app", "via": "inbox"})
        self.assertEqual(metadata.get("origin"), {"source_type": "ai-auto-memory",
                                                  "source_ref": f"codex:{self.grant.connection_id}",
                                                  "host": "codex",
                                                  "author": self.codex_author()})  # owner A1 2026-11-22: added

    def test_an_item_saved_through_the_writer_and_moved_keeps_the_connection_as_author(self):
        # Rule change, v0.5 V4 (BIO_CE_V05_MODEL.md §1.1): the writer no longer saves to the inbox; the item is one
        # the v0.4 collect mode saved, with the source it wrote (AutoMemoryWriter._source with stage "inbox").
        source = SourceProvenance("ai-auto-memory", f"codex:{self.grant.connection_id}",
                                  {"host": "codex", "connection_id": self.grant.connection_id, "kind": "decision",
                                   "confidence": "high", "evidence": "user_stated", "reason": "", "stage": "inbox",
                                   "author": ai_author("codex", self.grant.connection_id, client=CLIENT)})
        result = {"memory_id": self.store().add(INBOX, title="Deploy day", content="The user deploys only on Fridays.",
                                                source=source).memory_id}
        item = self.service.read_inbox(result["memory_id"])
        self.assertEqual(author_of(item)["host"], "codex")
        moved = self.service.move_inbox(self.control, item.memory_id, title=item.title, content=item.content or "")
        self.assertEqual(author_of(moved)["kind"], "ai")
        self.assertEqual(author_of(moved)["host"], "codex")
        self.assertEqual(author_of(moved)["connection_id"], self.grant.connection_id)
        self.assertEqual(handled_by_of(moved), {"kind": "user_app", "via": "inbox"})

    def test_an_item_the_user_rewrote_while_moving_is_the_users_text(self):
        source = SourceProvenance("ai-auto-memory", "codex:x", {"host": "codex", "author": self.codex_author()})
        item = self.store().add(INBOX, title="Deploy day", content="The user deploys only on Fridays.", source=source)
        moved = self.service.move_inbox(self.control, item.memory_id, title="Deploy day",
                                        content="We deploy on Fridays, never on Mondays.")
        self.assertEqual(author_of(moved), {"kind": "user_app"})
        self.assertEqual(handled_by_of(moved), {"kind": "user_app", "via": "inbox"})
        self.assertEqual(moved.source.metadata["origin"]["host"], "codex")
        # Owner A1 (2026-11-22): the AI that wrote the text the user rewrote stays on record in the origin.
        self.assertEqual(author_of(moved.source.metadata["origin"]), self.codex_author())

    def test_an_old_item_without_an_author_passes_on_unknown_and_its_rows_stay_as_they_were(self):
        # What an earlier version saved: an AI source with a host, but no author. The host is not used to guess one.
        legacy = SourceProvenance("ai-auto-memory", "codex:old", {"host": "codex", "stage": "inbox"})
        item = self.store().add(INBOX, title="Tea", content="The user drinks barley tea.", source=legacy)
        before = stored_rows(self.database, item.memory_id)
        moved = self.service.move_inbox(self.control, item.memory_id, title=item.title, content=item.content or "")
        self.assertEqual(author_of(moved), {"kind": UNKNOWN})
        self.assertEqual(handled_by_of(moved), {"kind": "user_app", "via": "inbox"})
        self.assertEqual(stored_rows(self.database, item.memory_id), before, "the kept item's rows are unchanged")
        self.assertEqual(self.store().read(kept_scope(GENERAL), item.memory_id).source, legacy)

    def test_undoing_a_move_into_a_memory_puts_its_text_back_as_a_revert(self):
        earlier = self.service.add(title="Deploy day", content="The user deploys on Thursdays.", source_ref="t")
        source = SourceProvenance("ai-auto-memory", "codex:x", {"host": "codex", "author": self.codex_author()})
        item = self.store().add(INBOX, title="Deploy day", content="The user deploys only on Fridays.", source=source)
        moved = self.service.move_inbox(self.control, item.memory_id, title=item.title, content=item.content or "",
                                        update=earlier)
        self.assertEqual(author_of(moved)["host"], "codex")
        back = self.service.undo_move_inbox(self.control, item.memory_id, moved)
        self.assertEqual(author_of(back), {"kind": "revert", "reverted_to": earlier.revision_id})
        history = {revision.revision_id: revision for revision in self.service.history(earlier.memory_id)}
        self.assertEqual(author_of(history[earlier.revision_id]), {"kind": "user_app"})
        self.assertEqual(author_of(history[moved.revision_id])["host"], "codex")


class ReviewTests(_Fixture):
    def queue_a_guess(self) -> int:
        # Rule change, v0.5 V4 (BIO_CE_V05_MODEL.md §1.1): a guess is refused now; the waiting guess is one the v0.4
        # writer queued, with the author it recorded (the migration approves such items).
        return self.control.enqueue_review(
            host="codex", connection_id=self.grant.connection_id, kind="create", title="Theme",
            content="The user seems to like dark themes.", review_reason="inferred",
            metadata={"project": GENERAL.project, "namespace": GENERAL.namespace,
                      "author": ai_author("codex", self.grant.connection_id, client=CLIENT)})

    def test_an_approved_ai_proposal_keeps_the_connection_as_author(self):
        review_id = self.queue_a_guess()
        revision = ReviewService(self.store(), self.control, GENERAL).approve(review_id)
        self.assertEqual(author_of(revision)["host"], "codex")
        self.assertEqual(author_of(revision)["client"], CLIENT)
        self.assertEqual(handled_by_of(revision), {"kind": "user_app", "via": "review"})

    def test_a_proposal_the_user_edited_before_approving_is_the_users_text(self):
        review_id = self.queue_a_guess()
        revision = ReviewService(self.store(), self.control, GENERAL).approve(
            review_id, content="The user likes dark themes at night only.")
        self.assertEqual(author_of(revision), {"kind": "user_app"})
        self.assertEqual(handled_by_of(revision), {"kind": "user_app", "via": "review"})
        origin = revision.source.metadata["origin"]  # owner A1: the proposing AI stays on record
        self.assertEqual(author_of(origin)["host"], "codex")
        self.assertEqual(origin["review_id"], review_id)

    def test_undoing_an_approval_is_a_revert(self):
        """Owner A3 (2026-11-22): the app's Undo after approving a review is recorded as an undo (revert), not as the
        user's own edit: a change approved is put back to the revision before it; a memory made is retracted."""
        before = self.service.add(title="Theme", content="The user likes light themes.", source_ref="t")
        review_id = self.control.enqueue_review(
            host="codex", connection_id=self.grant.connection_id, kind="update", title="Theme",
            content="The user likes dark themes.", memory_id=before.memory_id,
            expected_revision_id=before.revision_id, review_reason="medium",
            metadata={"author": self.codex_author()})
        after = ReviewService(self.store(), self.control, GENERAL).approve(review_id)
        back = self.service.revert_to(after.memory_id, expected_revision_id=after.revision_id,
                                      target_revision_id=before.revision_id)
        self.assertEqual((back.title, back.content), (before.title, before.content))
        self.assertEqual(author_of(back), {"kind": "revert", "reverted_to": before.revision_id})
        made_id = self.queue_a_guess()
        made = ReviewService(self.store(), self.control, GENERAL).approve(made_id)
        gone = self.service.undo_by_retracting(made.memory_id, expected_revision_id=made.revision_id)
        self.assertEqual(author_of(gone), {"kind": "revert", "undo_of": made.revision_id})

    def test_an_item_queued_by_an_earlier_version_passes_on_unknown(self):
        review_id = self.control.enqueue_review(host="codex", connection_id=self.grant.connection_id, kind="create",
                                                title="Tea", content="The user drinks barley tea.",
                                                review_reason="inferred")
        revision = ReviewService(self.store(), self.control, GENERAL).approve(review_id)
        self.assertEqual(author_of(revision), {"kind": UNKNOWN})
        self.assertEqual(handled_by_of(revision), {"kind": "user_app", "via": "review"})


class OtherPathTests(_Fixture):
    def test_an_approved_capture_candidate_is_written_by_capture_unless_the_user_rewrote_it(self):
        store = self.store()
        space = self.control.spaces()[0]
        capture = CaptureService(store, self.control, self.control.spaces())
        now = datetime(2026, 12, 2, 9, 0, tzinfo=timezone.utc)
        first = capture.submit(space, title="", content="The user deploys on Fridays only.", rule_id="R4",
                               host="claude-code", quote="deploys on Fridays", now=now)
        kept = capture.approve(first.candidate_id, Judgement(NEW, USER, title="Deploys",
                                                             content="The user deploys on Fridays only."), now=now)
        self.assertEqual(author_of(kept), {"kind": "capture"})
        self.assertEqual(handled_by_of(kept), {"kind": "user_app", "via": "capture"})
        self.assertEqual(kept.source.metadata["host"], "claude-code")
        second = capture.submit(space, title="", content="The user keeps release notes in the wiki.", rule_id="R4",
                                host="claude-code", quote="release notes", now=now)
        rewritten = capture.approve(second.candidate_id, Judgement(NEW, USER, title="Notes",
                                                                   content="Release notes live in the team wiki."),
                                    now=now)
        self.assertEqual(author_of(rewritten), {"kind": "user_app"})


class SuggestionResultTests(unittest.TestCase):
    """Owner A2 (2026-11-22): never "unknown" for an approved suggestion. The text that survives keeps its author and
    the other items go into the origin list; only a text BIO CE put together from several is "several authors"."""

    CODEX = {"kind": "ai", "host": "codex", "connection_id": "conn_a"}
    CLAUDE = {"kind": "ai", "host": "claude", "connection_id": "conn_b"}

    def part(self, number: int, content: str, author: dict | None):
        from types import SimpleNamespace
        metadata = {"host": author["host"]} if author else {}
        if author:
            metadata["author"] = author
        return SimpleNamespace(memory_id=f"mem_part{number:08d}", revision_id="rev_" + f"{number:x}" * 64,
                               title="Deploys", content=content,
                               source=SourceProvenance("ai-auto-memory", f"x:{number}", metadata))

    def test_the_surviving_text_keeps_its_author_and_the_rest_are_its_origin(self):
        from bio_ce.curation import result_authorship
        first = self.part(1, "The user deploys on Fridays.", self.CODEX)
        second = self.part(2, "The user deploys on Fridays only.", self.CLAUDE)
        author, origin = result_authorship([first, second], "Deploys", "The user deploys on Fridays only.",
                                           "Deploys", "The user deploys on Fridays only.")
        self.assertEqual(author, self.CLAUDE)
        self.assertEqual([entry["memory_id"] for entry in origin["from"]], [first.memory_id])
        self.assertEqual(author_of(origin["from"][0]), self.CODEX)

    def test_a_text_put_together_by_bio_ce_is_written_by_bio_ce_cleanup(self):
        """Owner 2026-11-22 (A2 detail, replaces "several authors"): BIO CE is the author of a text it put together;
        every item it used is in the origin, with its own author."""
        from bio_ce.curation import result_authorship
        parts = [self.part(1, "The user deploys on Fridays.", self.CODEX),
                 self.part(2, "Never on Mondays.", self.CLAUDE), self.part(3, "Release notes go out first.", None)]
        author, origin = result_authorship(parts, "Deploys", "The user deploys on Fridays. Never on Mondays. "
                                           "Release notes go out first.", "Deploys",
                                           "The user deploys on Fridays. Never on Mondays. Release notes go out first.")
        self.assertEqual(author, {"kind": "curation"})
        self.assertEqual([author_of(entry) for entry in origin["from"]], [self.CODEX, self.CLAUDE, {"kind": UNKNOWN}])

    def test_a_text_put_together_from_one_authors_items_is_still_bio_ces(self):
        from bio_ce.curation import result_authorship
        parts = [self.part(1, "The user deploys on Fridays.", self.CODEX), self.part(2, "Never on Mondays.", self.CODEX)]
        author, _origin = result_authorship(parts, "Deploys", "The user deploys on Fridays. Never on Mondays.",
                                            "Deploys", "The user deploys on Fridays. Never on Mondays.")
        self.assertEqual(author, {"kind": "curation"})

    def test_a_draft_the_user_rewrote_is_theirs_with_every_item_in_the_origin(self):
        from bio_ce.curation import result_authorship
        parts = [self.part(1, "The user deploys on Fridays.", self.CODEX), self.part(2, "Never on Mondays.", None)]
        author, origin = result_authorship(parts, "Deploys", "Fridays only, at noon.", "Deploys",
                                           "The user deploys on Fridays. Never on Mondays.")
        self.assertEqual(author, {"kind": "user_app"})
        self.assertEqual(len(origin["from"]), 2)
