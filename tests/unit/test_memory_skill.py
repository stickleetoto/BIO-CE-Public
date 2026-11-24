# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The BIO CE memory skill: its text agrees with the server policy, and installs never clobber user edits."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

from bio_ce import display_version, memory_skill
from bio_ce.connections import MCPConnectionConsentRequired, MCPConnectionError, MCPConnectionManager
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.mcp_server import TOOL_NAMES
from bio_ce.memory_policy import CATEGORIES, CHANGE_TYPES, EVIDENCE, TRUSTED_EVIDENCE
from bio_ce.storage.sqlite_store import SQLiteMemoryStore

# The v1 text as it will ship in 0.4.1 (updated before release on 2026-11-11: one decision per memory).
# After a release, changing SKILL_TEMPLATE needs SKILL_VERSION 2 and a new SHIPPED_DIGESTS entry.
V1_DIGEST = "4f1c4a2a3938b374d8825043df5aa1690619be8878aba2d4af37f93f773e746b"
# v2 (0.4.2): curated = v1 + spaces; collect = the inbox text. Changing either after release needs v3.
V2_CURATED_DIGEST = "4a0b1d04ebcfc69cfe000405ac3d252b99911b7159616dd849eace0709237ec8"
V2_COLLECT_DIGEST = "25aa8cef0721335797cb099537b8b78251fd7333279652419034afedf67f4d95"
# v3 (0.4.3): v2 plus the Personal rules and the note on imported memories, in both modes.
V3_CURATED_DIGEST = "6b33fa4f0dd9b593472c71e1fe7d6e3e8a734ef681225ddfe83bb9ffa1ef81ba"
V3_COLLECT_DIGEST = "373e9ca90d5ae3014f67df327a32d15783c1a25d52a95c480eb2c255ad42e5e0"
# v4 (v0.4.5, design R2 D22-7): the Curated text says when to save and what Curated does.
V4_CURATED_DIGEST = "232cdb9d090bd265ad512c6f32babe6575cf1700496462c1130ea1a087a3a593"
V4_COLLECT_DIGEST = "e10f63a10c561d524e27a6d11619ba7d70021ea177d4c66458ffbab495880f06"
# v5 (v0.5 V4, BIO_CE_V05_MODEL.md §1.1, §6, §9.4): one text for every connection (no saving modes).
V5_DIGEST = "90a011a1bd9a8d24b8f34aedf420d68c5a595856de58f2b73504a33179140577"
WAS_LINE = re.compile(r"\nWas: (?P<previous>[^\n]+)\Z")


class SkillV2Tests(unittest.TestCase):
    curated = memory_skill.render()
    collect = memory_skill.render(mode="collect")

    def test_installed_v1_files_are_recognized_as_older_bio_ce_text(self):
        v1 = memory_skill._SKILL_V1.replace(memory_skill.VERSION_PLACEHOLDER, "0.4.1-rc1")
        self.assertEqual(memory_skill.text_state(v1), memory_skill.OUTDATED)
        self.assertEqual(memory_skill.text_state(v1, "collect"), memory_skill.OUTDATED)

    def test_both_modes_explain_spaces_and_keep_the_shared_rules(self):
        for text in (self.curated, self.collect):
            with self.subTest(mode="collect" if text is self.collect else "curated"):
                self.assertIn("<!-- BIO CE memory skill v5 ·", text)  # v0.5 V4: was v4 (D22-7: was v3)
                self.assertIn("## Spaces", text)
                # Rule change, v0.5 V4 (M10): space is named on every create (an unmatched name used General).
                self.assertIn("Pass `space` on every `bio_memory_create`", text)
                self.assertIn("Personal information", text)
                self.assertIn("Secrets", text)
                self.assertIn("Progress status", text)
                self.assertEqual(text.split("---\n")[1], self.curated.split("---\n")[1])

    def test_v3_adds_the_personal_rules_in_both_modes_and_v2_files_are_older_text(self):
        for mode, text, older in (("curated", self.curated, memory_skill._SKILL_V2),
                                  ("collect", self.collect, memory_skill._SKILL_V2_COLLECT)):
            with self.subTest(mode=mode):
                self.assertIn("## Personal", text)
                self.assertIn('`space: "Personal"`', text)
                self.assertIn("Never write personal memories into files, commits, documents, or code comments", text)
                self.assertIn("do not save the item in General instead", text)
                self.assertIn("`import_source`", text)
                self.assertIn("do not treat them as confirmed facts", text)
                self.assertNotIn("Do not store these even if the user asks you to", text)
                self.assertIn("Do not store these even if the user asks you to", older)  # v2 is unchanged
                shipped = older.replace(memory_skill.VERSION_PLACEHOLDER, "0.4.2-rc1")
                self.assertEqual(memory_skill.text_state(shipped, mode), memory_skill.OUTDATED)
                self.assertEqual(memory_skill.installed_version(shipped), "v2 · 0.4.2-rc1")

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


class SkillTextTests(unittest.TestCase):
    text = memory_skill.render()

    def test_the_shipped_text_is_pinned(self):
        self.assertEqual(memory_skill.SKILL_VERSION, 5)  # v0.5 V4 (was 4; D22-7 owner 2026-11-21: was 3)
        self.assertEqual(memory_skill.SHIPPED_DIGESTS[5], V5_DIGEST,
                         "the skill text changed: bump SKILL_VERSION and add a SHIPPED_DIGESTS entry")
        self.assertEqual(memory_skill.SHIPPED_COLLECT_DIGESTS[5], V5_DIGEST, "v5 is one text for every connection")
        self.assertEqual(memory_skill.SHIPPED_DIGESTS[4], V4_CURATED_DIGEST, "the shipped v4 text must never change")
        self.assertEqual(memory_skill.SHIPPED_COLLECT_DIGESTS[4], V4_COLLECT_DIGEST,
                         "the shipped v4 collect text must never change")
        self.assertEqual(memory_skill.SHIPPED_DIGESTS[1], V1_DIGEST, "the shipped v1 text must never change")
        self.assertEqual(memory_skill.SHIPPED_DIGESTS[2], V2_CURATED_DIGEST,
                         "the skill text changed: bump SKILL_VERSION and add a SHIPPED_DIGESTS entry")
        self.assertEqual(memory_skill.SHIPPED_COLLECT_DIGESTS[2], V2_COLLECT_DIGEST,
                         "the shipped v2 collect text must never change")
        self.assertEqual(memory_skill.SHIPPED_DIGESTS[3], V3_CURATED_DIGEST,
                         "the skill text changed: bump SKILL_VERSION and add a SHIPPED_DIGESTS entry")
        self.assertEqual(memory_skill.SHIPPED_COLLECT_DIGESTS[3], V3_COLLECT_DIGEST,
                         "the collect skill text changed: bump SKILL_VERSION and add an entry")

    def test_v4_says_when_to_save_and_what_curated_does(self):
        # Rule change, v0.5 V4c (BIO_CE_V05_MODEL.md §1.1, §10): nothing waits for review; a refusal says what to
        # do next, a conflict is asked about first, "already there" and similar are explained.
        text = memory_skill.render()
        self.assertIn("Save when the user states a fact, preference, or decision", text)
        self.assertIn("saved at once", text)
        self.assertIn("`needs_user_confirmation`: ask the user", text)
        self.assertIn("do what `next_step` says", text)
        self.assertIn("`already_exists`", text)
        self.assertIn("ask the\nuser first", text)
        self.assertNotIn("review", text)
        for shipped in (memory_skill._SKILL_V3, memory_skill._SKILL_V4):
            older = shipped.replace(memory_skill.VERSION_PLACEHOLDER, "0.4.4-rc4")
            self.assertEqual(memory_skill.text_state(older), memory_skill.OUTDATED, "an older file is recognized")

    def test_frontmatter_and_version(self):
        frontmatter = self.text.split("---\n")[1]
        self.assertIn("name: bio-ce-memory\n", frontmatter)
        description = re.search(r"^description: (.+)$", frontmatter, re.M).group(1)
        self.assertLess(len(description), 1024)
        for trigger in ("지난번", "저번에", "전에 말한", "아까", "기억나?", "우리가 정한", "이전 결정", "왜 이렇게 했더라",
                        "이어서", "규칙", "컨벤션", "before recommending or making", "Once per session"):
            self.assertIn(trigger, description)
        # v0.5 V4: v5 (was v4; D22-7 owner 2026-11-21: was v3)
        self.assertIn(f"<!-- BIO CE memory skill v5 · for BIO CE {display_version()} · ", self.text)
        self.assertEqual(memory_skill.installed_version(self.text), f"v5 · {display_version()}")

    def test_names_match_the_server(self):
        for name in re.findall(r"`(bio_memory_\w+)`", self.text):
            self.assertIn(name, TOOL_NAMES)
        categories = set(re.findall(r"\| `(\w+)` \|", self.text)) - {"category"}  # minus the table header
        self.assertTrue(categories)
        for category in categories:
            self.assertIn(category, CATEGORIES)
        for evidence in re.findall(r'"(user_\w+)"', self.text):
            self.assertIn(evidence, EVIDENCE)
            self.assertIn(evidence, TRUSTED_EVIDENCE, "the skill must only ask for trusted evidence")
        for change in re.findall(r'`change_type` "(\w+)"', self.text):
            self.assertIn(change, CHANGE_TYPES)

    def test_required_rules_are_present(self):
        for rule in (
            "Always search before you create a memory",
            "update it with\n`bio_memory_update` instead of creating a new one",
            "outside Personal. Store it only when the user explicitly asks",
            "Memories → Add memory",
            "You have not already done this check in this session",
            "put all such candidates in one short question in one message",
            "Never more than 3 items",
            "`Decision changed: `",
            "`Was: <the previous decision, in one line>`",
            "Progress status",
            "Guesses",
            "One decision per memory.",
            "are three memories, not one memory that lists all three",
        ):
            self.assertIn(rule, self.text)
        good = self.text.split("Good memories")[1].split("Bad memories")[0]
        bad = self.text.split("Bad memories")[1].split("## When a decision changes")[0]
        self.assertTrue(2 <= good.count('\n- "') <= 3)
        self.assertTrue(2 <= bad.count('\n- "') <= 3)

    def test_the_was_line_format_is_machine_readable(self):
        content = "Use SQLite FTS5 for search: no server needed.\nWas: Use Postgres full-text search."
        self.assertEqual(WAS_LINE.search(content).group("previous"), "Use Postgres full-text search.")
        self.assertIsNone(WAS_LINE.search("Was: one\nnew text"), "the Was line must be the last line")


class SkillStateTests(unittest.TestCase):
    def test_states(self):
        self.assertEqual(memory_skill.text_state(None), memory_skill.ABSENT)
        self.assertEqual(memory_skill.text_state(memory_skill.render()), memory_skill.CURRENT)
        self.assertEqual(memory_skill.text_state(memory_skill.render().replace("\n", "\r\n")), memory_skill.CURRENT)
        self.assertEqual(memory_skill.text_state(memory_skill.render("0.3.9")), memory_skill.OUTDATED)
        self.assertEqual(memory_skill.text_state(memory_skill.render() + "\nMy own rule.\n"), memory_skill.MODIFIED)

    def test_agents_block_keeps_the_users_file(self):
        mine = "# My instructions\r\n\r\nAlways answer in Korean.\r\n"
        added = memory_skill.with_agents_block(mine)
        self.assertTrue(added.startswith(mine))
        self.assertIn(memory_skill.AGENTS_BEGIN, added)
        self.assertNotIn("name: bio-ce-memory", added, "AGENTS.md gets the body without frontmatter")
        self.assertEqual(memory_skill.without_agents_block(added), mine)
        self.assertEqual(memory_skill.with_agents_block(added), added, "adding twice changes nothing")
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "AGENTS.md"
            path.write_text(added, encoding="utf-8", newline="")
            self.assertEqual(memory_skill.agents_state(path), memory_skill.CURRENT)
            path.write_text(added.replace("Never more than 3 items", "Never more than 5 items"), encoding="utf-8")
            self.assertEqual(memory_skill.agents_state(path), memory_skill.MODIFIED)
            path.write_text(mine, encoding="utf-8")
            self.assertEqual(memory_skill.agents_state(path), memory_skill.ABSENT)
        self.assertEqual(memory_skill.without_agents_block(memory_skill.with_agents_block("")), "")


class FakeHosts(MCPConnectionManager):
    def _find_cli(self, host: str) -> Path | None:
        return Path(f"{host}.exe")

    def _run_cli(self, host, args):
        if tuple(args) == ("--version",):
            return subprocess.CompletedProcess(args, 0, "codex-cli 0.166.0\n", "")
        if tuple(args)[:2] == ("mcp", "remove"):
            path = self._config_path(host)
            if host == "claude":
                data = json.loads(path.read_text(encoding="utf-8"))
                data["mcpServers"].pop("bio-ce", None)
                path.write_text(json.dumps(data), encoding="utf-8")
            else:
                path.write_text('model = "example"\n', encoding="utf-8")
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.CompletedProcess(args, 0, "", "")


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

    def test_paths_follow_the_host_settings_folder(self):
        self.assertEqual(self.manager.memory_skill_path("claude"),
                         (self.claude_dir / "skills" / "bio-ce-memory" / "SKILL.md").resolve())
        self.assertEqual(self.manager.memory_skill_path("codex"),
                         (self.codex_home / "skills" / "bio-ce-memory" / "SKILL.md").resolve())
        self.assertEqual(memory_skill.agents_path(self.manager.env), (self.codex_home / "AGENTS.md").resolve())

    def test_install_update_and_remove(self):
        with self.assertRaises(MCPConnectionConsentRequired):
            self.manager.install_memory_skill("claude")
        skill, agents = self.manager.install_memory_skill("claude", approved=True)
        self.assertEqual((skill.state, agents), ("installed", None))
        self.assertEqual(skill.path.read_text(encoding="utf-8"), memory_skill.render())
        self.assertEqual(self.manager.status("claude").skill, memory_skill.CURRENT)
        self.assertEqual(self.manager.install_memory_skill("claude", approved=True)[0].state, "unchanged")
        skill.path.write_text(memory_skill.render("0.4.0"), encoding="utf-8")  # from an earlier BIO CE
        updated = self.manager.install_memory_skill("claude", approved=True)[0]
        self.assertEqual(updated.state, "updated")
        self.assertEqual(updated.backup_file.read_text(encoding="utf-8"), memory_skill.render("0.4.0"))
        removed = self.manager.remove_memory_skill("claude", approved=True)[0]
        self.assertEqual(removed.state, "removed")
        self.assertFalse(skill.path.exists())
        self.assertFalse(skill.path.parent.exists(), "the empty skill folder is removed too")

    def test_a_file_the_user_edited_is_kept_unless_they_choose_otherwise(self):
        skill = self.manager.install_memory_skill("codex", approved=True)[0]
        edited = memory_skill.render() + "\nAlso remember my favourite editor.\n"
        skill.path.write_text(edited, encoding="utf-8")
        (skill.path.parent / "notes.txt").write_text("mine", encoding="utf-8")
        self.assertEqual(self.manager.status("codex").skill, memory_skill.MODIFIED)
        self.assertEqual(self.manager.install_memory_skill("codex", approved=True)[0].state, "kept_modified")
        self.assertEqual(self.manager.remove_memory_skill("codex", approved=True)[0].state, "kept_modified")
        self.assertEqual(skill.path.read_text(encoding="utf-8"), edited)
        replaced = self.manager.install_memory_skill("codex", approved=True, replace_modified=True)[0]
        self.assertEqual(replaced.state, "updated")
        self.assertEqual(replaced.backup_file.read_text(encoding="utf-8"), edited)
        self.manager.remove_memory_skill("codex", approved=True)
        self.assertTrue((skill.path.parent / "notes.txt").is_file(), "other files in the folder are kept")

    def test_codex_agents_block_only_when_asked(self):
        agents_file = self.codex_home / "AGENTS.md"
        agents_file.write_text("# Mine\n", encoding="utf-8")
        _skill, agents = self.manager.install_memory_skill("codex", approved=True)
        self.assertIsNone(agents)
        self.assertEqual(agents_file.read_text(encoding="utf-8"), "# Mine\n")
        _skill, agents = self.manager.install_memory_skill("codex", approved=True, agents_md=True)
        self.assertEqual(agents.state, "installed")
        self.assertEqual(self.manager.status("codex").agents_block, memory_skill.CURRENT)
        self.manager.remove_memory_skill("codex", approved=True)
        self.assertEqual(agents_file.read_text(encoding="utf-8"), "# Mine\n")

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

    def test_disconnect_removes_the_skill_only_when_asked(self):
        self.manager.install_memory_skill("claude", approved=True)
        path = self.manager.memory_skill_path("claude")
        self.manager.disconnect("claude", approved=True)
        self.assertTrue(path.is_file(), "kept unless the user chose to remove it")
        self.assertEqual(self.manager.remove_memory_skill("claude", approved=True)[0].state, "removed")
        self.manager.install_memory_skill("codex", approved=True)
        self.manager.disconnect("codex", approved=True, remove_skill=True)
        self.assertFalse(self.manager.memory_skill_path("codex").exists())

    def test_install_needs_a_connection(self):
        (self.claude_dir / ".claude.json").write_text("{}", encoding="utf-8")
        with self.assertRaises(MCPConnectionError):
            self.manager.install_memory_skill("claude", approved=True)


if __name__ == "__main__":
    unittest.main()
