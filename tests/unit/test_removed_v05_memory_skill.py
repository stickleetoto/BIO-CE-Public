# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""V5 split (move only; BIO_CE_V05_MODEL.md §9.3): the tests of test_memory_skill.py for a feature v0.5 removes (the
collect saving mode and its skill text), moved here unchanged with copies of the class attributes and set-up they use.
The V5 delete commit deletes this file.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest

from bio_ce import memory_skill
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore
from tests.unit.test_memory_skill import FakeHosts


class SkillV2Tests(unittest.TestCase):
    curated = memory_skill.render()
    collect = memory_skill.render(mode="collect")

    def test_collect_mode_text(self):
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §9.4): collect mode is gone; both modes get the one text, and
        # the shipped collect texts (v2-v4, unchanged) are older BIO CE text.
        self.assertEqual(self.collect, self.curated)
        for phrase in ("inbox", "include_inbox", "proposes discarding it", "review"):
            with self.subTest(phrase=phrase):
                self.assertNotIn(phrase, self.collect)
        old = memory_skill._SKILL_V4_COLLECT.replace(memory_skill.VERSION_PLACEHOLDER, "0.4.5-dev11")
        for phrase in ("inbox", 'evidence` "inferred"', "include_inbox", "proposes discarding it"):
            self.assertIn(phrase, old)
        self.assertEqual(memory_skill.text_state(old, "collect"), memory_skill.OUTDATED)
        self.assertEqual(memory_skill.text_state(old), memory_skill.OUTDATED)
        self.assertEqual(memory_skill.text_state(self.collect, "collect"), memory_skill.CURRENT)
        self.assertEqual(memory_skill.text_state(self.collect + "\nmine\n", "collect"), memory_skill.MODIFIED)


class ManagerSkillTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-skill-")
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        database = root / "personal.sqlite3"
        store = SQLiteMemoryStore(database)
        store.add(MemoryScope("bio-ce-personal", "default"), title="Synthetic", content="synthetic skill test",
                  source=SourceProvenance("fixture", "fixture:skill"))
        store.close()
        self.codex_home, self.claude_dir = root / "codex", root / "claude"
        self.codex_home.mkdir()
        self.claude_dir.mkdir()
        env = dict(os.environ, CODEX_HOME=str(self.codex_home), CLAUDE_CONFIG_DIR=str(self.claude_dir),
                   USERPROFILE=str(root), HOME=str(root))
        self.manager = FakeHosts(database, root / "appdata", env=env)
        self.addCleanup(self.manager.close)
        for host in ("codex", "claude"):
            grant, token = self.manager.control.create_grant(host, project="bio-ce-personal", namespace="default")
            command, args = self.manager._mcp_server_command(grant.connection_id)
            if host == "codex":
                (self.codex_home / "config.toml").write_text(
                    f"[mcp_servers.bio-ce]\ncommand = {json.dumps(command)}\nargs = {json.dumps(list(args))}\n\n"
                    f'[mcp_servers.bio-ce.env]\nBIO_CE_CONNECTION_TOKEN = "{token}"\n', encoding="utf-8")
            else:
                (self.claude_dir / ".claude.json").write_text(json.dumps({"mcpServers": {"bio-ce": {
                    "type": "stdio", "command": command, "args": list(args),
                    "env": {"BIO_CE_CONNECTION_TOKEN": token}}}}), encoding="utf-8")

    def test_the_skill_follows_the_saving_mode(self):
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §9.4): there are no saving modes any more; the skill is one text,
        # so the old collect setting leaves it current. A v4 collect-mode file is an older BIO CE text (Update).
        skill = self.manager.install_memory_skill("claude", approved=True)[0]
        connection = self.manager.status("claude").connection_id
        self.manager.control.set_connection_settings(connection, save_mode="collect")
        self.assertEqual(self.manager.status("claude").skill, memory_skill.CURRENT)
        self.assertEqual(skill.path.read_text(encoding="utf-8"), memory_skill.render(mode="collect"))
        old = memory_skill._SKILL_V4_COLLECT.replace(memory_skill.VERSION_PLACEHOLDER, "0.4.5-dev11")
        skill.path.write_text(old, encoding="utf-8")
        self.assertEqual(self.manager.status("claude").skill, memory_skill.OUTDATED)
        self.assertEqual(self.manager.install_memory_skill("claude", approved=True)[0].state, "updated")
        self.assertEqual(self.manager.status("claude").skill, memory_skill.CURRENT)
        self.assertEqual(self.manager.remove_memory_skill("claude", approved=True)[0].state, "removed")
