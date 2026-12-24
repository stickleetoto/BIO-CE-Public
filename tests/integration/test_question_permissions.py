# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The "marked wrong" question and a memory's move history follow each connection's read rights (v1.2, owner
2026-12-19).

A connection is asked only about a memory it may read the ordinary way (bio_memory_read): the candidates are narrowed
to the spaces it may read before one is chosen, so a memory it may not read leaves nothing behind: no title, text, id,
count or space name in bio_memory_start, bio_memory_pending or the two hooks, no "asked" note on the flag, and no use
of the conversation's one question. A move history names only the spaces the connection may read. Anything unclear
gives no question. Synthetic data only.
"""

from __future__ import annotations

import asyncio
from contextlib import closing
import json
from pathlib import Path
import shutil
import sqlite3
import tempfile
import unittest
from unittest import mock

from bio_ce import flags
from bio_ce.control_store import (MODE_AUTO_MEMORY, MODE_PAUSED, MODE_READ_ONLY, PERSONAL_ENABLED_KEY, ControlStore,
                                  ControlStoreError, control_database_for)
from bio_ce.core.models import SourceProvenance
from bio_ce.host_hooks import SESSION_START, USER_PROMPT, HookRequest, build_context
from bio_ce.mcp_server import create_mcp_server
from bio_ce.space_moves import move_memories
from bio_ce.spaces import PERSONAL_SPACE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

USER = SourceProvenance("user-entered", "test")
# key -> (memory id, title, content); each text has its own made-up words, found nowhere else.
MEMORIES = {
    "general": ("mem_" + "0" * 31 + "1", "Units qxgentitle", "The user prefers metric units qxgenbody for recipes."),
    "alpha": ("mem_" + "0" * 31 + "2", "Alpha build qxalphatitle", "Alpha App builds with the script qxalphabody."),
    "beta": ("mem_" + "0" * 31 + "3", "Beta ledger qxbetatitle", "The Beta budget note qxbetabody stays in Beta."),
    "personal": ("mem_" + "0" * 31 + "4", "Clinic visit qxperstitle", "A clinic appointment qxpersbody next month."),
    "roadmap": ("mem_" + "0" * 31 + "5", "Beta roadmap qxroadtitle", "The Beta roadmap qxroadbody has milestones."),
    "old": ("mem_" + "0" * 31 + "6", "Old plan qxoldtitle", "The old garden plan qxoldbody from last year."),
}
# words a user might type that match each memory, never one of the made-up words
TOPIC = {"general": "which units for the recipes", "alpha": "how does the script build", "beta": "the budget note",
         "personal": "when is the clinic appointment", "roadmap": "the roadmap milestones", "old": "the garden plan"}
QUESTION_WORDS = "marked this BIO CE memory wrong"
HIDDEN_SPACE = "a space this connection can't read"


def leaked(text: str, key: str) -> list[str]:
    memory_id, title, content = MEMORIES[key]
    marks = {"title": title.split()[-1], "content": next(word for word in content.split() if word.startswith("qx")),
             "memory_id": memory_id}
    return [what for what, value in marks.items() if value in text]


class _Data(unittest.TestCase):
    """One synthetic database, copied for each case; the copies differ in which memories carry an open mark."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.folder = tempfile.TemporaryDirectory(prefix="bio-ce-question-permissions-")
        cls.root = Path(cls.folder.name)
        base = cls.root / "base" / "memories.sqlite3"
        base.parent.mkdir(parents=True)
        cls.copies = 0
        with ControlStore(control_database_for(base)) as control:
            general = control.space("general")
            alpha, beta, old = (control.create_space(name) for name in ("Alpha App", "Beta Vault", "Old Space"))
            control.set_personal_enabled(True)
            cls.spaces = {"general": general, "alpha": alpha, "beta": beta, "personal": PERSONAL_SPACE,
                          "roadmap": beta, "old": old}
            with closing(SQLiteMemoryStore(base)) as store:
                cls.revisions = {key: store.add(cls.spaces[key].curated, title=title, content=content, source=USER,
                                                memory_id=memory_id, recorded_at="2026-12-01T00:00:00Z").revision_id
                                 for key, (memory_id, title, content) in MEMORIES.items()}
            cls.connections: dict[str, tuple[str, str, str]] = {}

            def connect(name: str, host: str = "claude", mode: str = MODE_AUTO_MEMORY, **bound) -> str:
                grant, token = control.create_grant(host, mode=mode, **bound)
                cls.connections[name] = (grant.connection_id, token, host)
                return grant.connection_id
            control.set_personal_access(connect("full"), can_read=True, can_write=True)
            connect("lim_row", "codex")  # Beta Vault denied below
            control.set_connection_settings(connect("lim_off"), all_projects=False)  # General only
            connect("lim_nogen", "codex")  # General denied below
            connect("bound", "codex", MODE_READ_ONLY, project=alpha.curated.project, namespace=alpha.curated.namespace)
            connect("ro_row", "claude", MODE_READ_ONLY)  # read-only, Beta Vault denied below
            control.set_connection_settings(connect("other", "other"), all_projects=False)  # an "Other AI tool"
            connect("paused", "claude", MODE_PAUSED)
            connect("ro_space", "codex")  # may read Beta Vault but not write it (row below)
            control.set_personal_access(connect("revoked"), can_read=True, can_write=True)
            control.revoke(cls.connections["revoked"][0])
            control.archive_space(old.space_id)
            control_path = control.path
        with closing(sqlite3.connect(control_path)) as raw:  # as test_spaces_mcp_and_hooks does: per-space rows
            for name, space in (("lim_row", beta), ("lim_nogen", general), ("ro_row", beta)):
                raw.execute("INSERT INTO connection_spaces (connection_id, space_id, can_read, can_write) "
                            "VALUES (?, ?, 0, 0) ON CONFLICT(connection_id, space_id) DO UPDATE SET can_read = 0, "
                            "can_write = 0", (cls.connections[name][0], space.space_id))
            raw.execute("INSERT INTO connection_spaces (connection_id, space_id, can_read, can_write) VALUES (?, ?, 1, 0) "
                        "ON CONFLICT(connection_id, space_id) DO UPDATE SET can_read = 1, can_write = 0",
                        (cls.connections["ro_space"][0], beta.space_id))
            raw.commit()
        cls.base = base

    @classmethod
    def tearDownClass(cls) -> None:
        cls.folder.cleanup()

    def copy(self, *marked: str, move: bool = False, personal_off: bool = False, archive: tuple = ()) -> Path:
        """A copy of the base with open marks on ``marked`` (oldest first); ``archive``: spaces archived in the copy
        (an archived space resolves as one that does not exist)."""
        type(self).copies += 1
        folder = self.root / f"copy-{self.copies}"
        shutil.copytree(self.base.parent, folder)
        database = folder / "memories.sqlite3"
        with ControlStore(control_database_for(database)) as control:
            for number, key in enumerate(marked):
                scope = self.spaces[key].curated
                with mock.patch("bio_ce.control_store._now", return_value=f"2026-12-0{number + 2}T00:00:00Z"):
                    control.flag_wrong(MEMORIES[key][0], self.revisions[key], project=scope.project,
                                       namespace=scope.namespace)
            if move:  # the person moves Beta roadmap from Beta Vault to Alpha App
                with closing(SQLiteMemoryStore(database)) as store:
                    move_memories(store, control, connection_id=None, source=self.spaces["beta"],
                                  target=self.spaces["alpha"], memory_ids=[MEMORIES["roadmap"][0]])
            for key in archive:
                control.archive_space(self.spaces[key].space_id)
            path = control.path
        if personal_off:  # Personal turned off while a connection's Personal row is still there (a hand-made file)
            with closing(sqlite3.connect(path)) as raw:
                raw.execute("UPDATE app_settings SET value = '0' WHERE key = ?", (PERSONAL_ENABLED_KEY,))
                raw.commit()
        return database

    # surfaces -------------------------------------------------------------------------------------------------

    def server(self, database: Path, name: str):
        connection_id, token, _host = self.connections[name]
        server, close = create_mcp_server(database, connection_id=connection_id, token=token)
        self.addCleanup(close)

        def call(tool: str, **arguments) -> tuple[bool, str]:
            async def go():
                try:
                    result = await server.call_tool(tool, arguments)
                except Exception as error:  # noqa: BLE001 - a refusal is an answer too
                    return True, str(error)
                content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
                return False, " ".join(getattr(item, "text", "") for item in content)
            return asyncio.run(go())
        return call

    def hook(self, database: Path, name: str, event: str, session: str, prompt: str = "") -> str:
        connection_id, token, host = self.connections[name]
        return build_context(HookRequest(event, host, database, connection_id, token),
                             {"cwd": "C:/work/sample", "prompt": prompt, "session_id": session})

    def flag_row(self, database: Path, key: str) -> dict | None:
        with closing(sqlite3.connect(control_database_for(database))) as raw:
            raw.row_factory = sqlite3.Row
            row = raw.execute("SELECT * FROM memory_flags WHERE memory_id = ?", (MEMORIES[key][0],)).fetchone()
        return None if row is None else dict(row)

    def asked_sessions(self, database: Path) -> dict:
        path = database.parent / "runtime" / "hooks" / "questions.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}

    def fresh_questions(self, name: str, key: str, *marked: str):
        # Asking consumes the mark across conversations. Give each surface an unasked copy.
        for surface in ("start", "pending", "session-start", "user-prompt"):
            db = self.copy(*marked)
            if surface == "start":
                result = self.server(db, name)("bio_memory_start")
            elif surface == "pending":
                result = self.server(db, name)("bio_memory_pending", topic=TOPIC[key])
            else:
                event = SESSION_START if surface == "session-start" else USER_PROMPT
                result = False, self.hook(db, name, event, surface, TOPIC[key])
            if surface in ("start", "pending"):
                self.assertEqual(self.flag_row(db, key)["asked_by"], self.connections[name][0])
            yield surface, db, result

    def surfaces(self, database: Path, name: str, key: str, session: str) -> dict[str, tuple[bool, str]]:
        """Each surface on its own conversation: start, pending, the session-start and the user-prompt hook."""
        return {"start": self.server(database, name)("bio_memory_start"),
                "pending": self.server(database, name)("bio_memory_pending", topic=TOPIC[key]),
                "session-start": (False, self.hook(database, name, SESSION_START, session + "-s")),
                "user-prompt": (False, self.hook(database, name, USER_PROMPT, session + "-p", TOPIC[key]))}


class ForbiddenQuestionTests(_Data):
    # (connection, where the marked memory is): the connection may not read that memory.
    FORBIDDEN = [("lim_row", "beta"), ("lim_row", "personal"), ("lim_off", "beta"), ("lim_off", "alpha"),
                 ("lim_nogen", "general"), ("bound", "beta"), ("bound", "general"),
                 # conditions beyond the first reproduction
                 ("lim_nogen", "personal"), ("bound", "personal"), ("ro_row", "beta"), ("other", "alpha"),
                 ("full", "old"), ("lim_row", "old"), ("paused", "general"), ("paused", "alpha")]

    def test_a_memory_the_connection_may_not_read_gives_no_question_anywhere(self):
        unmarked = self.copy()
        for name, key in self.FORBIDDEN:
            with self.subTest(connection=name, marked=key):
                database = self.copy(key)
                before = self.flag_row(database, key)
                got = self.surfaces(database, name, key, f"{name}-{key}")
                without = self.surfaces(unmarked, name, key, f"{name}-{key}")
                for surface, (_error, text) in got.items():
                    self.assertEqual(leaked(text, key), [], f"{surface}: {text[:400]}")
                    self.assertNotIn(QUESTION_WORDS, text, surface)
                    if not leaked(without[surface][1], key):  # the same answer as on the copy without the mark
                        self.assertEqual(text, without[surface][1], f"{surface}: the mark changes nothing")
                self.assertEqual(self.flag_row(database, key), before, "the flag is not touched")
                self.assertEqual(self.asked_sessions(database), {}, "no conversation used its one question")

    def test_personal_turned_off_gives_no_question_even_with_a_personal_row(self):
        database = self.copy("personal", personal_off=True)
        for surface, (_error, text) in self.surfaces(database, "full", "personal", "full-off").items():
            self.assertEqual(leaked(text, "personal"), [], surface)
        self.assertIsNone(self.flag_row(database, "personal")["asked_by"])

    def test_a_revoked_connection_gets_nothing(self):
        database = self.copy("personal")
        for event in (SESSION_START, USER_PROMPT):
            self.assertEqual(self.hook(database, "revoked", event, "revoked", TOPIC["personal"]), "")
        connection_id, token, _host = self.connections["revoked"]
        with self.assertRaises(Exception):
            create_mcp_server(database, connection_id=connection_id, token=token)
        self.assertIsNone(self.flag_row(database, "personal")["asked_by"])

    def test_a_forbidden_mark_does_not_use_up_the_conversations_question(self):
        # Beta Vault's mark is older (it would be chosen first); lim_row may read only Alpha App's.
        for surface, database, (error, text) in self.fresh_questions("lim_row", "alpha", "beta", "alpha"):
            self.assertFalse(error, surface)
            self.assertIsNone(self.flag_row(database, "beta")["asked_by"])
            self.assertIn("qxalphatitle", text, surface)
            self.assertEqual(leaked(text, "beta"), [], surface)
        database = self.copy("beta", "alpha")
        # a prompt that matches only the forbidden memory: no question, and the conversation keeps its question
        self.assertEqual(leaked(self.hook(database, "lim_row", USER_PROMPT, "later", TOPIC["beta"]), "beta"), [])
        self.assertNotIn(QUESTION_WORDS, self.hook(database, "lim_row", USER_PROMPT, "later", TOPIC["beta"]))
        self.assertIn("qxalphatitle", self.hook(database, "lim_row", USER_PROMPT, "later", TOPIC["alpha"]))
        self.assertIsNone(self.flag_row(database, "beta")["asked_by"])
        self.assertIsNone(self.flag_row(database, "alpha")["asked_by"])  # Hooks never write to the DB.

    def test_a_connection_that_reads_both_still_gets_the_oldest_first(self):
        database = self.copy("beta", "alpha")
        _error, text = self.server(database, "full")("bio_memory_start")
        self.assertIn("qxbetatitle", text)

    def test_the_stdio_server_gives_no_forbidden_question(self):
        import sys

        from mcp import Client, StdioServerParameters, stdio_client

        from bio_ce.mcp_server import TOKEN_ENVIRONMENT_VARIABLE
        database = self.copy("personal")
        connection_id, token, _host = self.connections["lim_row"]
        params = StdioServerParameters(command=sys.executable, args=[
            "-m", "bio_ce", "mcp-stdio", "--db", str(database), "--connection", connection_id],
            env={TOKEN_ENVIRONMENT_VARIABLE: token})

        async def go():
            with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errlog:
                async with Client(stdio_client(params, errlog=errlog)) as client:
                    start = await client.call_tool("bio_memory_start", {})
                    pending = await client.call_tool("bio_memory_pending", {"topic": TOPIC["personal"]})
            return [" ".join(getattr(item, "text", "") for item in result.content) for result in (start, pending)]
        for text in asyncio.run(asyncio.wait_for(go(), timeout=60)):
            self.assertEqual(leaked(text, "personal"), [], text[:400])
        self.assertIsNone(self.flag_row(database, "personal")["asked_by"])


class AllowedQuestionTests(_Data):
    def test_damaged_question_receipts_do_not_repeat_the_same_mark(self):
        for raw in (b'{"truncated":', b'\xff', b'[]', b'{"kept":"earlier","broken":null}'):
            with self.subTest(raw=raw):
                database = self.copy("beta")
                path = database.parent / "runtime" / "hooks" / "questions.json"
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(raw)
                answers = [self.hook(database, "full", SESSION_START, session)
                           for session in ("start", "start", "other")]
                self.assertEqual([MEMORIES["beta"][0] in text for text in answers], [True, False, False])
                notes = self.asked_sessions(database)
                self.assertEqual(sum(k.startswith("mark-") for k in notes), 1)
                if b"kept" in raw:
                    self.assertEqual(notes["kept"], "earlier")
                self.assertEqual(self.flag_row(database, "beta")["status"], "open")

    def test_inaccessible_question_receipts_are_never_overwritten(self):
        from bio_ce.host_hooks import _record_question

        notes = self.copy("beta").parent / "runtime" / "hooks" / "questions.json"
        notes.parent.mkdir(parents=True, exist_ok=True)
        notes.write_bytes(b'{"kept":"earlier"}')
        with mock.patch.object(Path, "read_text", side_effect=PermissionError):
            _record_question(notes, "next", "mark-next", valid=lambda: True)
        self.assertEqual(notes.read_bytes(), b'{"kept":"earlier"}')

    # (connection, where the marked memory is): the connection may read it, so the question still comes.
    ALLOWED = [("full", "beta"), ("full", "personal"), ("lim_row", "alpha"), ("lim_off", "general"),
               ("lim_nogen", "beta"), ("bound", "alpha"), ("ro_row", "general"), ("other", "general")]

    def test_a_memory_the_connection_may_read_still_gives_its_question(self):
        for name, key in self.ALLOWED:
            with self.subTest(connection=name, marked=key):
                for surface, database, (error, text) in self.fresh_questions(name, key, key):
                    self.assertFalse(error, f"{surface}: {text[:300]}")
                    self.assertIn(MEMORIES[key][1].split()[-1], text, surface)
                    self.assertIn(MEMORIES[key][0], text, surface)
                    self.assertEqual(self.flag_row(database, key)["status"], "open")


class MoveHistoryTests(_Data):
    def history(self, database: Path, name: str, **space) -> str:
        error, text = self.server(database, name)("bio_memory_history", memory_id=MEMORIES["roadmap"][0], **space)
        self.assertFalse(error, text[:300])
        return text

    def test_a_move_from_or_to_a_space_the_connection_may_not_read_is_not_listed(self):
        # Owner 2026-12-19: not even that such a move happened (no entry, no placeholder name, no move id).
        database = self.copy(move=True)
        full = json.loads(self.history(database, "full", space="Alpha App"))
        self.assertEqual([(move["from"], move["to"]) for move in full["moves"]], [("Beta Vault", "Alpha App")],
                         "a connection that may read both spaces still sees the move")
        move_id = full["moves"][0]["move_id"]
        for name, space in (("lim_row", {"space": "Alpha App"}), ("bound", {})):
            with self.subTest(connection=name):
                text = self.history(database, name, **space)
                self.assertNotIn("moves", json.loads(text))
                for word in ("Beta Vault", HIDDEN_SPACE, move_id, "beta-vault"):
                    self.assertNotIn(word, text)

    def test_the_history_of_a_memory_that_never_moved_lists_no_moves(self):
        database = self.copy()
        self.assertNotIn("moves", json.loads(self.history(database, "full", space="Beta Vault")))


class ResolveFlagTests(_Data):
    """bio_memory_resolve_flag on a memory the connection may not read answers exactly as for one without a mark."""

    def resolve(self, database: Path, name: str, key: str) -> tuple[bool, str]:
        return self.server(database, name)("bio_memory_resolve_flag", memory_id=MEMORIES[key][0], outcome="kept")

    def test_a_memory_the_connection_may_not_read_looks_unmarked(self):
        for name, key in (("lim_row", "beta"), ("lim_row", "personal"), ("lim_off", "alpha"), ("lim_nogen", "general"),
                          ("full", "old"), ("ro_row", "beta")):
            with self.subTest(connection=name, marked=key):
                marked, unmarked = self.copy(key), self.copy()
                before = self.flag_row(marked, key)
                got = self.resolve(marked, name, key)
                self.assertEqual(got, self.resolve(unmarked, name, key))
                for space in ("Beta Vault", "Alpha App", "Old Space", "Personal", "General"):
                    self.assertNotIn(space, got[1])
                self.assertEqual(self.flag_row(marked, key), before, "the mark is not touched")

    def test_a_permitted_suggestion_requires_the_user_in_the_app(self):
        database = self.copy("alpha")
        before = self.flag_row(database, "alpha")
        error, text = self.resolve(database, "lim_row", "alpha")
        self.assertFalse(error, text)
        self.assertEqual(json.loads(text)["status"], "user_action_required")
        self.assertEqual(self.flag_row(database, "alpha"), before)


class SpaceNameTests(_Data):
    """A name that is not a space this connection may read never brings back the name of one it may not read."""

    def test_close_spaces_are_only_spaces_the_connection_may_read(self):
        database = self.copy()
        for name, wanted, hidden in (("lim_off", "vault", "Beta Vault"), ("lim_off", "alpha", "Alpha App"),
                                     ("lim_row", "vault", "Beta Vault"), ("lim_row", "beta vaul", "Beta Vault"),
                                     ("lim_nogen", "genera", "General"), ("other", "app", "Alpha App")):
            for tool, arguments in (("bio_memory_search", {"query": "budget"}), ("bio_memory_list", {})):
                with self.subTest(connection=name, wanted=wanted, tool=tool):
                    error, text = self.server(database, name)(tool, space=wanted, **arguments)
                    self.assertTrue(error, text[:300])
                    close = text.split("Close spaces:", 1)[1].split("Nothing was", 1)[0]
                    self.assertNotIn(hidden, close)
                    self.assertNotIn("several spaces match", text)
                    if hidden != "General":  # General is built in; the refusal's own advice names it
                        self.assertNotIn(hidden, text)

    def test_a_connection_that_may_read_the_space_still_gets_it_suggested(self):
        database = self.copy()
        error, text = self.server(database, "full")("bio_memory_search", query="budget", space="vault")
        self.assertTrue(error)
        self.assertIn("Beta Vault", text)

    def test_creating_a_space_never_names_or_describes_one_the_connection_may_not_read(self):
        database = self.copy()
        with closing(sqlite3.connect(control_database_for(database))) as raw:
            beta_id = raw.execute("SELECT space_id FROM spaces WHERE display_name = 'Beta Vault'").fetchone()[0]
        error, text = self.server(database, "lim_off")("bio_space_create", name="Beta Vault", description="Budget")
        self.assertFalse(error, text)
        self.assertNotIn("Error executing tool", text)
        response = json.loads(text)
        self.assertEqual(response["status"], "refused")
        self.assertEqual(response["code"], "name_unavailable")
        self.assertEqual(response["message"], "This name can't be used for a new space.")
        self.assertEqual(response["reasons"], [response["message"]])
        self.assertEqual(response["next_step"], "Choose another name for the new space.")
        self.assertNotIn("Beta Vault", text)
        self.assertNotIn(beta_id, text)
        self.assertNotIn("space_exists", text)
        self.assertNotIn("already exists", text)
        error, text = self.server(database, "lim_off")("bio_space_create", name="Beta Vaults",
                                                       description="Budget notes")
        self.assertFalse(error, text[:300])
        self.assertNotIn("Beta Vault'", text)
        self.assertNotIn("similar_spaces", json.loads(text))
        error, text = self.server(database, "full")("bio_space_create", name="Beta Vault", description="Budget")
        self.assertIn("space_exists", text, "a connection that may read it is told as before")


class SpaceExistenceTests(_Data):
    """Owner 2026-12-19 (E1, E2): a space the connection may not read answers exactly as a space that does not exist,
    however it is named (display name, other case, slug, id, project value) and whichever tool names it. The same call
    is made on a copy where that space is archived (it then resolves as no space at all): the answers must be equal.
    The denial itself and the space's isolation stay: nothing is read or written there, and nothing goes to General.
    General and Personal are built in; their refusals still name them."""

    DENIED = [("lim_row", "beta"), ("lim_off", "beta"), ("lim_off", "alpha"), ("ro_row", "beta"), ("other", "alpha")]
    FACT = {"title": "Budget idea", "content": "The user wants a quarterly budget review noted.",
            "category": "work_context", "confidence": "high", "evidence": "user_stated"}

    def namings(self, key: str) -> dict[str, str]:
        space = self.spaces[key]
        return {"name": space.display_name, "other case": space.display_name.upper(), "slug": space.slug,
                "id": space.space_id, "project value": space.project}

    def calls(self, key: str, named: str) -> list[tuple[str, dict]]:
        memory_id = MEMORIES[key][0]
        return [("bio_memory_search", {"query": "budget", "space": named}),
                ("bio_memory_list", {"space": named}),
                ("bio_memory_read", {"memory_id": memory_id, "space": named}),
                ("bio_memory_history", {"memory_id": memory_id, "space": named}),
                ("bio_memory_create", {**self.FACT, "space": named}),
                ("bio_memory_move", {"memory_ids": [MEMORIES["general"][0]], "to_space": named}),
                ("bio_memory_move", {"memory_ids": [memory_id], "space": named, "to_space": "General"})]

    def test_a_space_the_connection_may_not_read_answers_as_one_that_does_not_exist(self):
        for name, key in self.DENIED:
            present, absent = self.copy(), self.copy(archive=(key,))
            hidden = self.spaces[key].display_name
            for how, named in self.namings(key).items():
                for tool, arguments in self.calls(key, named):
                    with self.subTest(connection=name, space=key, named=how, tool=tool, arguments=sorted(arguments)):
                        got = self.server(present, name)(tool, **arguments)
                        self.assertEqual(got, self.server(absent, name)(tool, **arguments))
                        self.assertTrue(got[0] or "\"status\":\"refused\"" in got[1].replace(" ", ""), got[1][:300])
                        if named != hidden:
                            self.assertNotIn(hidden, got[1])
                        self.assertNotIn("access to the BIO CE space", got[1])
            with closing(SQLiteMemoryStore(present, read_only=True)) as store:
                self.assertNotIn("Budget idea", {revision.title for revision in store.list_current(
                    self.spaces["general"].curated, limit=50)}, "a denial never writes to General")

    def test_naming_the_project_value_answers_as_an_unknown_project(self):
        for name, key in self.DENIED:
            present, absent = self.copy(), self.copy(archive=(key,))
            project = self.spaces[key].project
            for tool, arguments in (("bio_memory_search", {"query": "budget", "project": project}),
                                    ("bio_memory_list", {"project": project}),
                                    ("bio_memory_read", {"memory_id": MEMORIES[key][0], "project": project}),
                                    ("bio_memory_create", {**self.FACT, "project": project})):
                with self.subTest(connection=name, space=key, tool=tool):
                    got = self.server(present, name)(tool, **arguments)
                    self.assertEqual(got, self.server(absent, name)(tool, **arguments))
                    self.assertTrue(got[0])
                    self.assertNotIn(self.spaces[key].display_name, got[1])

    def test_paused_writes_are_denied_before_looking_up_spaces_or_flags(self):
        for connection in ("paused", "lim_off"):
            database = self.copy("beta")
            call = self.server(database, connection)
            with ControlStore(control_database_for(database)) as control:
                if connection == "lim_off":  # also pause a running server
                    control.set_mode(self.connections[connection][0], MODE_PAUSED)
                control.add_space_alias(self.spaces["beta"].space_id, "Ledger")
                before = control.spaces()
            with closing(sqlite3.connect(database)) as raw:
                original = list(raw.iterdump())
            flag = self.flag_row(database, "beta")
            memory = {"memory_id": MEMORIES["beta"][0], "expected_revision_id": self.revisions["beta"]}
            update = {key: value for key, value in self.FACT.items() if key != "category"}
            requests = [("bio_memory_create", self.FACT),
                        ("bio_memory_resolve_flag", {"memory_id": MEMORIES["beta"][0], "outcome": "kept"}),
                        ("bio_memory_resolve_flag", {"memory_id": MEMORIES["alpha"][0], "outcome": "kept"})]
            for named in ("Beta Vault", "Ledger", "Missing", "General"):
                requests.extend([
                    ("bio_memory_create", {**self.FACT, "space": named}),
                    ("bio_memory_update", {**update, **memory, "change_type": "correction", "space": named}),
                    ("bio_memory_retract", {**memory, "space": named}),
                    ("bio_memory_move", {"memory_ids": [memory["memory_id"]], "space": named, "to_space": "General"}),
                    ("bio_memory_move", {"memory_ids": [MEMORIES["general"][0]], "to_space": named}),
                    ("bio_space_create", {"name": named, "description": "Budget"}),
                ])
            for project in (self.spaces["beta"].project, "missing"):
                requests.append(("bio_memory_create", {**self.FACT, "project": project}))
            for tool, arguments in requests:
                with self.subTest(connection=connection, tool=tool, arguments=arguments):
                    error, text = call(tool, **arguments)
                    self.assertTrue(error, text)
                    self.assertEqual(text.removeprefix(f"Error executing tool {tool}: "),
                                     "BIO CE access is paused for this connection.")
            with closing(sqlite3.connect(database)) as raw:
                self.assertEqual(list(raw.iterdump()), original, "even General stays unchanged")
            with ControlStore(control_database_for(database)) as control:
                self.assertEqual(control.spaces(), before)
            self.assertEqual(self.flag_row(database, "beta"), flag)
            with closing(sqlite3.connect(control_database_for(database))) as raw:
                rows = raw.execute("SELECT outcome, detail_json FROM audit_log WHERE connection_id = ? AND "
                                   "action = 'write'", (self.connections[connection][0],)).fetchall()
            with self.subTest(connection=connection, check="audit"):
                self.assertEqual([(outcome, json.loads(detail)) for outcome, detail in rows],
                                 [("denied", {"mode": "paused"})] * len(requests))

    def test_readers_writers_and_built_in_spaces_answer_as_before(self):
        database = self.copy()
        error, text = self.server(database, "full")("bio_memory_search", query="budget", space="Beta Vault")
        self.assertFalse(error, text[:300])
        self.assertIn("qxbetatitle", text)
        error, text = self.server(database, "ro_space")("bio_memory_search", query="budget", space="Beta Vault")
        self.assertFalse(error, text[:300])
        error, text = self.server(database, "ro_space")("bio_memory_create", **self.FACT, space="Beta Vault")
        self.assertTrue(error)
        self.assertIn("no write access to the BIO CE space 'Beta Vault'", text, "a readable space may still say so")
        error, text = self.server(database, "lim_row")("bio_memory_search", query="clinic", space="Personal")
        self.assertTrue(error)
        self.assertIn("no read access to Personal", text)
        error, text = self.server(database, "lim_nogen")("bio_memory_search", query="units", space="General")
        self.assertTrue(error)
        self.assertIn("no read access to the BIO CE space 'General'", text)
        for named in ("Beta Vault", "No Such Space"):
            error, text = self.server(database, "paused")("bio_memory_search", query="budget", space=named)
            self.assertTrue(error)
            self.assertNotIn("space_unknown", text, "a paused connection gets the paused answer, as before")

    def test_unclear_rights_hide_every_user_space(self):
        database = self.copy()
        with mock.patch.object(ControlStore, "space_access", side_effect=ControlStoreError("gone")):
            error, text = self.server(database, "full")("bio_memory_search", query="budget", space="Beta Vault")
        self.assertTrue(error)
        self.assertNotIn("qxbetatitle", text)


class RecallPermissionTests(_Data):
    """The memories recalled at the start (bio_memory_start, the session-start hook) and on a message (the
    user-prompt hook) follow the same read rights as the question: a scope the connection may not read is not
    recalled, nor counted."""

    def recalled(self, database: Path, name: str, session: str) -> dict[str, str]:
        return {"start": self.server(database, name)("bio_memory_start")[1],
                "session-start": self.hook(database, name, SESSION_START, session + "-s"),
                "user-prompt": self.hook(database, name, USER_PROMPT, session + "-p", TOPIC["general"])}

    def test_session_start_hides_unreadable_folder_links_and_keeps_readable_ones(self):
        unlinked, linked = self.copy(), self.copy()
        with ControlStore(control_database_for(linked)) as control:
            control.link_folder(self.spaces["beta"].space_id, "C:/work/sample")
        for name in ("lim_off", "lim_row", "ro_row", "other"):
            with self.subTest(connection=name):
                expected = self.hook(unlinked, name, SESSION_START, "unlinked")
                self.assertIn("This folder isn't linked", expected)
                self.assertEqual(self.hook(linked, name, SESSION_START, "linked"), expected)
        self.assertIn("BIO CE space for this folder: 'Beta Vault'", self.hook(linked, "full", SESSION_START, "full"))

    def test_hidden_link_does_not_turn_a_folder_into_an_ambiguous_one(self):
        database = self.copy()
        with ControlStore(control_database_for(database)) as control:
            control.link_folder(self.spaces["alpha"].space_id, "C:/work/sample")
        expected = {"lim_off": self.hook(self.copy(), "lim_off", SESSION_START, "none"),
                    "lim_row": self.hook(database, "lim_row", SESSION_START, "one")}
        self.assertIn("This folder isn't linked", expected["lim_off"])
        self.assertIn("BIO CE space for this folder: 'Alpha App'", expected["lim_row"])
        with ControlStore(control_database_for(database)) as control:
            control.link_folder(self.spaces["beta"].space_id, "C:/work/sample")
        for name, context in expected.items():
            with self.subTest(connection=name):
                self.assertEqual(self.hook(database, name, SESSION_START, "both"), context)
        self.assertIn("couldn't decide", self.hook(database, "full", SESSION_START, "visible"))

    def test_a_connection_that_may_not_read_general_gets_nothing_from_it(self):
        database = self.copy()
        for surface, text in self.recalled(database, "lim_nogen", "nogen").items():
            self.assertEqual(leaked(text, "general"), [], f"{surface}: {text[:400]}")
        start = json.loads(self.server(database, "lim_nogen")("bio_memory_start")[1])
        self.assertEqual(start["always"], [])
        self.assertEqual(start["always_total"], 0, "General's memories are not counted either")

    def test_connections_that_may_read_general_still_get_it(self):
        database = self.copy()
        for name in ("full", "lim_row", "lim_off", "ro_row", "other"):
            for surface, text in self.recalled(database, name, f"may-{name}").items():
                with self.subTest(connection=name, surface=surface):
                    self.assertIn("qxgentitle", text)

    def test_a_bound_connection_still_gets_its_own_scope_and_nothing_else(self):
        database = self.copy()
        for event, prompt in ((SESSION_START, ""), (USER_PROMPT, TOPIC["alpha"])):
            text = self.hook(database, "bound", event, "bound", prompt)
            self.assertIn("qxalphatitle", text)
            self.assertEqual(leaked(text, "general"), [])
        start = self.server(database, "bound")("bio_memory_start")[1]
        self.assertIn("qxalphatitle", start)
        self.assertEqual(leaked(start, "general"), [])

    def test_unclear_rights_recall_nothing_of_the_connections_own_scope(self):
        database = self.copy()
        with mock.patch.object(ControlStore, "readable_scopes", side_effect=ControlStoreError("gone")):
            for surface, text in self.recalled(database, "full", "unclear").items():
                self.assertEqual(leaked(text, "general"), [], surface)
        with mock.patch.object(ControlStore, "readable_scopes", side_effect=sqlite3.OperationalError("locked")):
            self.assertEqual(leaked(self.hook(database, "full", SESSION_START, "locked"), "general"), [])


class ReadableScopesTests(_Data):
    def test_unclear_rights_give_no_question(self):
        found = {MEMORIES["general"][0]: {"memory_id": MEMORIES["general"][0], "project": "bio-ce-personal",
                                          "namespace": "default"}}
        broken = mock.Mock()
        for failure in (ControlStoreError("gone"), sqlite3.OperationalError("locked"), RuntimeError("odd")):
            with self.subTest(failure=type(failure).__name__):
                broken.readable_scopes.side_effect = failure
                self.assertEqual(flags.askable(broken, "conn_x", found), {})
        self.assertEqual(flags.askable(None, "conn_x", found), {})
        self.assertEqual(flags.askable(broken, None, found), {})

    def test_readable_scopes_follow_space_access(self):
        database = self.copy()
        with ControlStore(control_database_for(database)) as control:
            for name in self.connections:
                connection_id = self.connections[name][0]
                scopes = control.readable_scopes(connection_id)
                for key in ("general", "alpha", "beta", "personal", "old"):
                    space = self.spaces[key]
                    scope = (space.curated.project, space.curated.namespace)
                    if name == "bound":
                        expected = key == "alpha" and control.grant(connection_id).can_read
                    else:
                        live = next((item for item in control.spaces(include_archived=True)
                                     if item.space_id == space.space_id), space)
                        expected = control.space_access(connection_id, live)[0]
                    with self.subTest(connection=name, space=key):
                        self.assertEqual(scope in scopes, expected)
            self.assertEqual(control.readable_scopes("conn_unknown"), frozenset())


if __name__ == "__main__":
    unittest.main()
