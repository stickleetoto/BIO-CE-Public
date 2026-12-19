# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""v1.2 search (owner 2026-12-18; replaces the v0.5 V2b search order). Synthetic data only.

1. A memory the person marked wrong is left out before the limit: however many flagged memories rank first, the
   search still returns ``limit`` unflagged ones. The prompt hook and the session-start choice search the same way.
2. Without space, General and every other space the connection may read (never Personal) are ranked together by the
   same score; ties go to the later last change, then the memory id, so space names never decide the order. They are
   found with one query (``SQLiteMemoryStore.search_scopes``), with the pool and recency rules of one space.
3. A named space is searched alone. When it has nothing, the answer has no memory of another space, only
   ``matches_in_other_spaces``: how many match in the spaces a search without space covers (never Personal, never a
   space the connection may not read).
4. Review of the release candidate (owner 2026-12-19): an empty or blank space is no space; a connection that may not
   read General still searches, without space, every space it may read (refused only when it may read none); one
   match elsewhere is "1 memory in another space".
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from mcp import Client

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.host_hooks import USER_PROMPT, HookRequest, build_context
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import create_mcp_server
from bio_ce.spaces import GENERAL_SPACE_ID, PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

GENERAL = MemoryScope("bio-ce-personal", "default")
USER = SourceProvenance("user-entered", "test")


def payload(result) -> dict:
    if getattr(result, "structured_content", None):
        return dict(result.structured_content)
    return json.loads(result.content[0].text)


class _Data(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-v12-search-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.database = self.root / "data" / "memories.sqlite3"
        self.control = ControlStore(control_database_for(self.database))
        self.addCleanup(self.control.close)
        self.store = SQLiteMemoryStore(self.database)
        self.addCleanup(self.store.close)
        self.grant, self.token = self.control.create_grant("codex")
        self.control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def add(self, scope: MemoryScope, title: str, content: str):
        return self.store.add(scope, title=title, content=content, source=USER)

    def call(self, **arguments):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        self.addCleanup(close)

        async def run():
            async with Client(server, raise_exceptions=True) as client:
                return await client.call_tool("bio_memory_search", arguments)
        return asyncio.run(run())

    def search(self, **arguments) -> dict:
        return payload(self.call(**arguments))


class FlaggedBeforeTheLimitTests(_Data):
    def test_more_flagged_memories_than_the_limit_ranking_first_still_leave_limit_unflagged_ones(self) -> None:
        flagged = []
        for index in range(45):  # the words in the title: these rank above every unflagged one
            revision = self.add(GENERAL, f"oolong tea oolong tea note {index}", "The user drinks oolong tea.")
            self.control.flag_wrong(revision.memory_id, revision.revision_id, project=GENERAL.project,
                                    namespace=GENERAL.namespace)
            flagged.append(revision.memory_id)
        kept = [self.add(GENERAL, f"Drink note {index}", "Once the user mentioned oolong tea.").memory_id
                for index in range(12)]
        result = self.search(query="oolong tea", limit=10)
        ids = [hit["memory_id"] for hit in result["results"]]
        self.assertEqual(len(ids), 10, "flagged memories took places before the limit")
        self.assertFalse(set(ids) & set(flagged))
        self.assertTrue(set(ids) <= set(kept))

    def test_the_largest_limit_with_more_flagged_than_fifty(self) -> None:
        for index in range(60):
            revision = self.add(GENERAL, f"oolong tea oolong tea note {index}", "The user drinks oolong tea.")
            self.control.flag_wrong(revision.memory_id, revision.revision_id, project=GENERAL.project,
                                    namespace=GENERAL.namespace)
        for index in range(55):
            self.add(GENERAL, f"Drink note {index}", "Once the user mentioned oolong tea.")
        self.assertEqual(len(self.search(query="oolong tea", limit=50)["results"]), 50)

    def flag_many(self, count: int) -> list[str]:
        titles = []
        for index in range(count):
            title = f"oolong tea oolong tea flagged {index}"
            revision = self.add(GENERAL, title, "The user drinks oolong tea.")
            self.control.flag_wrong(revision.memory_id, revision.revision_id, project=GENERAL.project,
                                    namespace=GENERAL.namespace)
            titles.append(title)
        return titles

    def test_the_prompt_hook_leaves_flagged_memories_out_before_its_limit(self):
        flagged = self.flag_many(60)  # before: 3 + 60 asked of a search that takes at most 50
        self.add(GENERAL, "Drink note", "Once the user mentioned oolong tea.")
        context = build_context(HookRequest(USER_PROMPT, "claude", self.database, self.grant.connection_id,
                                            self.token), {"cwd": str(self.root), "prompt": "oolong tea"})
        self.assertIn("Drink note", context)
        self.assertFalse([title for title in flagged if title in context])

    def test_the_session_start_choice_leaves_flagged_memories_out_before_its_limit(self):
        from bio_ce.host_hooks import _recent

        kept = self.add(GENERAL, "Drink note", "Once the user mentioned oolong tea.").memory_id  # the oldest
        self.flag_many(60)
        for index in range(10):  # newer, without the folder's words: what the newest-first list adds
            self.add(GENERAL, f"Plain note {index}", "Nothing about drinks.")
        store = SQLiteMemoryStore(self.database, read_only=True)
        self.addCleanup(store.close)
        skip = set(self.flagged_ids())
        chosen = _recent(store, GENERAL, {"cwd": str(self.root / "oolong" / "tea")}, limit=5, skip=skip, window=0)
        self.assertEqual(list(chosen)[0], kept, "the folder's words find the unflagged memory first")
        self.assertEqual(len(chosen), 5)
        self.assertFalse(set(chosen) & skip)

    def flagged_ids(self) -> list[str]:
        from bio_ce.flags import flagged_ids

        store = SQLiteMemoryStore(self.database, read_only=True)
        try:
            return sorted(flagged_ids(self.control, store))
        finally:
            store.close()


class RankedTogetherTests(_Data):
    def test_the_best_memory_of_a_space_named_last_comes_first(self) -> None:
        early = self.control.create_space("Aaa")
        late = self.control.create_space("Zzz")
        self.add(GENERAL, "Kitchen shelf", "A tin of oolong tea sits on the shelf.")
        self.add(early.curated, "Shopping", "Buy oolong tea some day.")
        best = self.add(late.curated, "Oolong tea", "Oolong tea is the user's favourite tea.").memory_id
        results = self.search(query="oolong tea", limit=10)["results"]
        self.assertEqual(results[0]["memory_id"], best)
        self.assertEqual(results[0]["space"], "Zzz")
        self.assertEqual({hit["space"] for hit in results}, {"General", "Aaa", "Zzz"})
        self.assertEqual([hit["rank"] for hit in results], [1, 2, 3])

    def test_renaming_every_space_keeps_the_order(self) -> None:
        spaces = [self.control.create_space(name) for name in ("Alpha", "Beta", "Gamma")]
        self.control.set_space_recall(spaces[2].space_id, "always")
        for number, item in enumerate(spaces):
            self.add(item.curated, "Tea note", "The user drinks oolong tea.")  # the same score in every space
            self.add(item.curated, f"Oolong tea {number}", "Oolong tea " * (number + 1))
        self.add(GENERAL, "Tea note", "The user drinks oolong tea.")
        before = [hit["memory_id"] for hit in self.search(query="oolong tea", limit=10)["results"]]
        for item, name in zip(spaces, ("Zulu", "Yankee", "Xray")):
            self.control.rename_space(item.space_id, name)
        after = [hit["memory_id"] for hit in self.search(query="oolong tea", limit=10)["results"]]
        self.assertEqual(len(before), 7)
        self.assertEqual(after, before)
        ties = [hit for hit in self.search(query="oolong tea", limit=10)["results"] if hit["title"] == "Tea note"]
        self.assertEqual([hit["memory_id"] for hit in ties], sorted(hit["memory_id"] for hit in ties),
                         "equal scores on the same day: by memory id")

    def test_one_query_gives_what_merging_each_space_gives(self) -> None:
        """The one-query search (owner 2026-12-18) against the per-space search merged by the same order."""
        spaces = [self.control.create_space(name) for name in ("North", "South", "West")]
        scopes = [GENERAL] + [item.curated for item in spaces]
        words = ("oolong", "tea", "kettle", "leaf", "cup")
        for number in range(40):
            scope = scopes[number % len(scopes)]
            picked = " ".join(words[(number + step) % len(words)] for step in range(1 + number % 4))
            self.add(scope, f"Note {number} {picked}", f"{picked} {'tea ' * (number % 5)}".strip())
        store = SQLiteMemoryStore(self.database, read_only=True)
        self.addCleanup(store.close)
        for query in ("oolong tea", "kettle", "cup leaf tea"):
            for limit in (1, 5, 10):
                with self.subTest(query=query, limit=limit):
                    together = store.search_scopes(scopes, query, limit=limit)
                    merged = sorted(((scope, hit) for scope in scopes for hit in store.search(scope, query, limit=limit)),
                                    key=lambda pair: (-pair[1].score, pair[1].memory_id))[:limit]
                    self.assertEqual([(scope, hit.memory_id) for scope, hit in together],
                                     [(scope, hit.memory_id) for scope, hit in merged])
                    self.assertEqual([hit.rank for _scope, hit in together], list(range(1, len(together) + 1)))

    def test_one_query_leaves_flagged_out_and_keeps_the_limit(self) -> None:
        other = self.control.create_space("Other")
        flagged = self.flag_many_in(other.curated, 12)
        kept = {self.add(GENERAL, f"Drink note {n}", "Once the user mentioned oolong tea.").memory_id for n in range(3)}
        store = SQLiteMemoryStore(self.database, read_only=True)
        self.addCleanup(store.close)
        found = store.search_scopes([GENERAL, other.curated], "oolong tea", limit=3, exclude=flagged)
        self.assertEqual({hit.memory_id for _scope, hit in found}, kept)
        self.assertEqual({scope for scope, _hit in found}, {GENERAL})

    def flag_many_in(self, scope: MemoryScope, count: int) -> set[str]:
        ids = set()
        for index in range(count):
            revision = self.add(scope, f"oolong tea oolong tea flagged {index}", "The user drinks oolong tea.")
            self.control.flag_wrong(revision.memory_id, revision.revision_id, project=scope.project,
                                    namespace=scope.namespace)
            ids.add(revision.memory_id)
        return ids

    def test_the_answer_without_space_names_no_space_and_says_every_readable_one(self) -> None:
        late = self.control.create_space("Zzz")
        self.add(GENERAL, "Kitchen shelf", "A tin of oolong tea sits on the shelf.")
        self.add(late.curated, "Oolong tea", "Oolong tea is the user's favourite tea.")
        without = self.search(query="oolong tea")
        self.assertIsNone(without["space"])
        self.assertEqual(without["space_resolution"], "all_readable")
        self.assertEqual({hit["space"] for hit in without["results"]}, {"General", "Zzz"})
        named = self.search(query="oolong tea", space="General")
        self.assertEqual(named["space"]["name"], "General")
        self.assertEqual(named["space_resolution"], "exact")


class NamedSpaceTests(_Data):
    def setUp(self) -> None:
        super().setUp()
        self.alpha = self.control.create_space("Alpha")
        self.beta = self.control.create_space("Beta")
        self.control.set_personal_enabled(True)
        self.control.set_personal_access(self.grant.connection_id, can_read=True, can_write=False)

    def test_a_named_space_mixes_in_nothing_from_another_space(self) -> None:
        self.add(GENERAL, "General oolong", "Oolong tea in General.")
        self.add(self.alpha.curated, "Alpha oolong", "Oolong tea in Alpha.")
        beta = {self.add(self.beta.curated, f"Beta oolong {n}", "Oolong tea in Beta.").memory_id for n in range(2)}
        self.add(PERSONAL_SPACE.curated, "Personal oolong", "Oolong tea in Personal.")
        result = self.search(query="oolong tea", space="Beta", limit=10)
        self.assertEqual({hit["memory_id"] for hit in result["results"]}, beta)
        self.assertEqual({hit["space"] for hit in result["results"]}, {"Beta"})
        self.assertNotIn("matches_in_other_spaces", result, "only when the space has nothing")

    def test_a_named_space_with_nothing_gives_only_how_many_match_elsewhere(self) -> None:
        self.add(GENERAL, "General oolong 1", "Oolong tea in General.")
        self.add(GENERAL, "General oolong 2", "More oolong tea in General.")
        self.add(self.alpha.curated, "Alpha note", "Nothing about drinks.")
        self.add(self.beta.curated, "Beta oolong", "Oolong tea in Beta.")
        self.add(PERSONAL_SPACE.curated, "Personal oolong", "Oolong tea in Personal.")  # never counted
        result = self.search(query="oolong tea", space="Alpha", limit=10)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["matches_in_other_spaces"], 3)
        text = json.dumps(result)
        self.assertFalse([word for word in ("General oolong", "Beta oolong", "Personal oolong") if word in text])
        self.assertIn("other words", result["next_step"])

    def test_spaces_the_connection_may_not_read_are_not_counted(self) -> None:
        self.control.set_connection_settings(self.grant.connection_id, all_projects=False)
        self.add(self.beta.curated, "Beta oolong", "Oolong tea in Beta.")  # Beta can't be read now
        self.add(PERSONAL_SPACE.curated, "Personal oolong", "Oolong tea in Personal.")
        result = self.search(query="oolong tea", space="General", limit=10)
        self.assertEqual(result["results"], [])
        self.assertEqual(result["matches_in_other_spaces"], 0)
        self.assertNotIn("search without space", result["next_step"])
        named_personal = self.search(query="oolong tea", space="Personal", limit=10)
        self.assertEqual([hit["title"] for hit in named_personal["results"]], ["Personal oolong"])


    def test_one_match_elsewhere_is_said_in_the_singular(self) -> None:
        self.add(self.beta.curated, "Beta oolong", "Oolong tea in Beta.")
        one = self.search(query="oolong tea", space="Alpha", limit=10)
        self.assertEqual(one["matches_in_other_spaces"], 1)
        self.assertIn("1 memory in another space matches these words", one["next_step"])
        self.assertNotIn("memories", one["next_step"])
        self.add(GENERAL, "General oolong", "Oolong tea in General.")
        two = self.search(query="oolong tea", space="Alpha", limit=10)
        self.assertIn("2 memories in other spaces match these words", two["next_step"])


class ReviewOfTheCandidateTests(_Data):
    """Review of the release candidate (owner 2026-12-19)."""

    def test_an_empty_or_blank_space_is_the_same_as_no_space(self) -> None:
        alpha = self.control.create_space("Alpha")
        self.add(GENERAL, "General oolong", "Oolong tea in General.")
        self.add(alpha.curated, "Alpha oolong", "Oolong tea in Alpha.")
        without = self.search(query="oolong tea")
        self.assertIsNone(without["space"])
        self.assertEqual(without["space_resolution"], "all_readable")
        self.assertEqual({hit["space"] for hit in without["results"]}, {"General", "Alpha"})
        for blank in ("", "  "):
            self.assertEqual(self.search(query="oolong tea", space=blank), without, repr(blank))

    def _general_closed_and_only(self, *opened) -> None:
        """General may not be read; of the other spaces, only ``opened`` (project spaces off, one row each)."""
        self.control.set_connection_settings(self.grant.connection_id, all_projects=False)
        with closing(sqlite3.connect(self.control.path)) as raw:
            raw.execute("UPDATE connection_spaces SET can_read = 0, can_write = 0 WHERE connection_id = ? AND "
                        "space_id = ?", (self.grant.connection_id, GENERAL_SPACE_ID))
            for space in opened:
                raw.execute("INSERT INTO connection_spaces VALUES (?, ?, 1, 0)",
                            (self.grant.connection_id, space.space_id))
            raw.commit()

    def test_without_general_a_search_without_space_gives_only_the_space_it_may_read(self) -> None:
        alpha = self.control.create_space("Alpha")
        beta = self.control.create_space("Beta")
        self.add(GENERAL, "General oolong", "Oolong tea in General.")
        alpha_id = self.add(alpha.curated, "Alpha oolong", "Oolong tea in Alpha.").memory_id
        self.add(beta.curated, "Beta oolong", "Oolong tea in Beta.")
        self._general_closed_and_only(alpha)
        result = self.search(query="oolong tea", limit=10)
        self.assertEqual([hit["memory_id"] for hit in result["results"]], [alpha_id])
        self.assertEqual([hit["space"] for hit in result["results"]], ["Alpha"])
        self.assertIsNone(result["space"])
        self.assertEqual(result["space_resolution"], "all_readable")
        self.assertNotIn("General oolong", json.dumps(result))
        named = self.call(query="oolong tea", space="General")
        self.assertTrue(named.is_error, "naming General is still refused")
        self.assertIn("no read access", named.content[0].text)

    def test_without_any_readable_space_a_search_without_space_is_refused_as_before(self) -> None:
        self.control.create_space("Alpha")
        self.add(GENERAL, "General oolong", "Oolong tea in General.")
        self._general_closed_and_only()
        refused = self.call(query="oolong tea")
        self.assertTrue(refused.is_error)
        self.assertIn("no read access to the BIO CE space 'General'", refused.content[0].text)
        self.assertNotIn("General oolong", refused.content[0].text)


if __name__ == "__main__":
    unittest.main()
