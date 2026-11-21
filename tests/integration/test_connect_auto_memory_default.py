# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Design R2 D18 (owner 2026-11-21): a local AI tool connected now starts in Auto memory.

- Claude Code, Codex and the Claude desktop app: a new connection is Auto memory, save mode Curated (what the user
  said or confirmed is saved at once; a guess and every retraction wait for review);
- BIO CE's tools are allowed in the host first, as when the user turns Auto memory on; when that fails the
  connection stays Read only and the result says so;
- a connection made before keeps its mode (the user chose it).

The Claude desktop app's whole connect flow (with its settings file) is in ``test_claude_desktop``."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bio_ce import host_hooks
from bio_ce.connections import DESKTOP, MCPConnectionError, MCPConnectionManager
from bio_ce.control_store import MODE_AUTO_MEMORY, MODE_READ_ONLY
from bio_ce.core.models import MemoryScope, SourceProvenance
from bio_ce.storage.sqlite_store import SQLiteMemoryStore


class ConnectAutoMemoryDefaultTests(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory(prefix="bio-ce-d18-")
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        database = root / "personal.sqlite3"
        store = SQLiteMemoryStore(database)
        store.add(MemoryScope("bio-ce-personal", "default"), title="Synthetic", content="synthetic d18 test",
                  source=SourceProvenance("fixture", "fixture:d18"))
        store.close()
        for name in ("codex", "claude", "home"):
            (root / name).mkdir()
        self.env = dict(os.environ, CODEX_HOME=str(root / "codex"), CLAUDE_CONFIG_DIR=str(root / "claude"),
                        USERPROFILE=str(root / "home"), HOME=str(root / "home"))
        self.manager = MCPConnectionManager(database, root / "appdata", env=self.env)
        self.addCleanup(self.manager.close)

    def new_grant(self, host: str):
        grant, token = self.manager.control.create_grant(host, project="bio-ce-personal", namespace="default")
        self.assertEqual(grant.mode, MODE_READ_ONLY, "a grant on its own still starts Read only")
        if host == "codex":  # Codex keeps the approval under BIO CE's own entry, which connect has just written
            command, args = self.manager._mcp_server_command(grant.connection_id)
            Path(self.env["CODEX_HOME"], "config.toml").write_text(
                f"[mcp_servers.bio-ce]\ncommand = {json.dumps(command)}\nargs = {json.dumps(list(args))}\n\n"
                f'[mcp_servers.bio-ce.env]\nBIO_CE_CONNECTION_TOKEN = "{token}"\n', encoding="utf-8")
        return grant

    def test_a_new_connection_starts_in_auto_memory_with_curated_saving(self):
        for host in ("claude", "codex", DESKTOP):
            with self.subTest(host=host):
                grant = self.new_grant(host)
                self.assertTrue(self.manager._start_with_auto_memory(host, grant.connection_id))
                self.assertEqual(self.manager.control.grant(grant.connection_id).mode, MODE_AUTO_MEMORY)
                self.assertEqual(self.manager.control.connection_settings(grant.connection_id)["save_mode"],
                                 "curated")
                if host != DESKTOP:
                    path = host_hooks.tool_approval_path(host, self.env)
                    self.assertTrue(host_hooks.tool_approval_enabled(host, path),
                                    "BIO CE's own tools run without asking, as with Auto memory turned on")

    def test_when_the_host_approval_cannot_be_written_it_stays_read_only(self):
        grant = self.new_grant("claude")
        with patch.object(self.manager, "_sync_tool_approval",
                          side_effect=MCPConnectionError("settings file locked")):
            self.assertFalse(self.manager._start_with_auto_memory("claude", grant.connection_id))
        self.assertEqual(self.manager.control.grant(grant.connection_id).mode, MODE_READ_ONLY)

    def test_connect_turns_it_on_only_for_a_new_connection(self):
        """An existing connection is reported as already configured and keeps its mode."""
        with patch.object(self.manager, "_find_cli", return_value=Path("claude.exe")), \
                patch.object(self.manager, "_read_entry", return_value={"command": "x"}), \
                patch.object(self.manager, "_grant_for_entry",
                             return_value=self.new_grant("claude")), \
                patch.object(self.manager, "_verify_or_raise"), \
                patch.object(self.manager, "_start_with_auto_memory") as started:
            result = self.manager.connect("claude", approved=True)
        self.assertTrue(result.already_configured)
        self.assertFalse(result.auto_memory)
        started.assert_not_called()


if __name__ == "__main__":
    unittest.main()
