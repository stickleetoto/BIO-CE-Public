# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Codex rewrote its config.toml and BIO CE's approval marks went with it (owner's PC, 0.5.0-dev4, 2026-11-30).

Codex saves config.toml again from what it read: the comment BIO CE puts above each tool approval it adds ("# Added
by BIO CE: ...") is dropped and the tables come back sorted by name. BIO CE found its own entries only by that
comment, so the v0.5 update ("approvals are outdated: the space tools are missing") added all nine tables again over
the six that were still there, the result declared a table twice, and BIO CE refused to write it: the Connections card
said "BIO CE could not update Codex's tool approvals in config.toml" and nothing was changed.

Now: an approval table of one of BIO CE's own tools counts whether or not the comment is there. Turning approvals on
adds only the missing tools and changes nothing else; turning them off removes BIO CE's tool tables that hold only
``approval_mode = "approve"`` (marked or not). A table of one of BIO CE's tools with another setting is the user's
choice: BIO CE refuses and leaves the file as it was. Synthetic files only.
"""

from __future__ import annotations

from pathlib import Path
import tempfile
import tomllib
import unittest

from bio_ce import host_hooks

# What the owner's file looked like (structure only; synthetic values): another server's approvals, BIO CE's entry
# with its env table, and the six v0.4 approvals as Codex wrote them back (no comment, sorted).
REWRITTEN = """model = "gpt-test"

[mcp_servers.other]
command = "other.exe"

[mcp_servers.other.tools.read_file]
approval_mode = "approve"

[mcp_servers.bio-ce]
# Added by BIO CE: show BIO CE's tools and instructions in Codex code mode.
command = "C:\\\\BIO-CE\\\\MCP\\\\BIO-CE-MCP.exe"
args = ["mcp-stdio", "--connection", "conn_test"]

[mcp_servers.bio-ce.env]
BIO_CE_CONNECTION_TOKEN = "synthetic-token"

[mcp_servers.bio-ce.tools.bio_memory_create]
approval_mode = "approve"

[mcp_servers.bio-ce.tools.bio_memory_history]
approval_mode = "approve"

[mcp_servers.bio-ce.tools.bio_memory_read]
approval_mode = "approve"

[mcp_servers.bio-ce.tools.bio_memory_retract]
approval_mode = "approve"

[mcp_servers.bio-ce.tools.bio_memory_search]
approval_mode = "approve"

[mcp_servers.bio-ce.tools.bio_memory_update]
approval_mode = "approve"

[profiles.work]
model = "gpt-test-2"
"""


class RewrittenApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory(prefix="bio-ce-codex-approvals-")
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "config.toml"

    def write(self, text: str) -> None:
        self.path.write_bytes(text.encode("utf-8"))

    def tools(self) -> dict:
        return tomllib.loads(self.path.read_text(encoding="utf-8"))["mcp_servers"]["bio-ce"].get("tools") or {}

    def test_it_is_seen_as_on_and_outdated(self):
        self.write(REWRITTEN)
        self.assertTrue(host_hooks.tool_approval_enabled("codex", self.path))
        self.assertTrue(host_hooks.tool_approval_outdated("codex", self.path))

    def test_the_update_adds_only_the_space_tools_and_changes_nothing_else(self):
        self.write(REWRITTEN)
        self.assertTrue(host_hooks.set_tool_approval("codex", self.path, True))
        text = self.path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith(REWRITTEN.rstrip("\n")), "everything that was there stays, in its place")
        self.assertEqual({name: value["approval_mode"] for name, value in self.tools().items()},
                         {tool: "approve" for tool in host_hooks.BIO_TOOLS})
        self.assertFalse(host_hooks.tool_approval_outdated("codex", self.path))
        config = tomllib.loads(text)
        self.assertEqual(config["mcp_servers"]["other"]["tools"]["read_file"]["approval_mode"], "approve")
        self.assertEqual(config["mcp_servers"]["bio-ce"]["env"]["BIO_CE_CONNECTION_TOKEN"], "synthetic-token")
        self.assertEqual(config["profiles"]["work"]["model"], "gpt-test-2")
        self.assertFalse(host_hooks.set_tool_approval("codex", self.path, True), "a second update changes nothing")

    def test_turning_off_removes_bio_ce_approvals_with_or_without_the_comment(self):
        self.write(REWRITTEN)
        host_hooks.set_tool_approval("codex", self.path, True)  # three marked, six unmarked
        self.assertTrue(host_hooks.set_tool_approval("codex", self.path, False))
        self.assertEqual(self.tools(), {})
        self.assertFalse(host_hooks.tool_approval_enabled("codex", self.path))
        config = tomllib.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(config["mcp_servers"]["other"]["tools"]["read_file"]["approval_mode"], "approve",
                         "another server's approval is not BIO CE's to take out")
        self.assertIn("command", config["mcp_servers"]["bio-ce"])

    def test_a_setting_of_the_users_own_is_refused_and_the_file_left_as_it_was(self):
        own = REWRITTEN.replace('[mcp_servers.bio-ce.tools.bio_memory_search]\napproval_mode = "approve"',
                                '[mcp_servers.bio-ce.tools.bio_memory_search]\napproval_mode = "prompt"')
        self.write(own)
        before = self.path.read_bytes()
        with self.assertRaises(ValueError):
            host_hooks.set_tool_approval("codex", self.path, True)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertFalse(host_hooks.set_tool_approval("codex", self.path, False) and
                         self.tools().get("bio_memory_search") is None, "turning off keeps the user's own setting")
        self.assertEqual(self.tools()["bio_memory_search"]["approval_mode"], "prompt")

    def test_crlf_files_work_the_same(self):
        self.write(REWRITTEN.replace("\n", "\r\n"))
        self.assertTrue(host_hooks.set_tool_approval("codex", self.path, True))
        self.assertEqual(set(self.tools()), set(host_hooks.BIO_TOOLS))
        self.assertTrue(host_hooks.set_tool_approval("codex", self.path, False))
        self.assertEqual(self.tools(), {})

    def test_a_fresh_connection_still_gets_every_tool_marked(self):
        self.write(REWRITTEN.split("[mcp_servers.bio-ce.tools.bio_memory_create]")[0].rstrip("\n") + "\n\n"
                   + "[profiles.work]\nmodel = \"gpt-test-2\"\n")
        self.assertTrue(host_hooks.set_tool_approval("codex", self.path, True))
        text = self.path.read_text(encoding="utf-8")
        self.assertEqual(text.count(host_hooks._CODEX_MARKER), len(host_hooks.BIO_TOOLS))
        self.assertEqual(set(self.tools()), set(host_hooks.BIO_TOOLS))


if __name__ == "__main__":
    unittest.main()
