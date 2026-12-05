# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Going back from v1.1 to 1.0.0 (owner 2026-12-05): what v1.1 wrote, 1.0.0 opens, reads, searches and writes.

v1.1 writes through its own MCP tools into a synthetic data folder: memories in General and a project space, a
change (E-11 keeps the category in ``kind`` and adds ``change_type``), a move, a retraction and a memory the user
marked wrong; it also calls the start and list tools. Then 1.0.0's own code (``git archive`` of the v1.0.0 tag) runs in
another process on the same folder: the files pass integrity_check at the same user_version, every memory reads,
search finds them, and 1.0.0 creates a memory and changes one v1.1 wrote. Last, v1.1 opens the folder again and reads
what 1.0.0 wrote.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest

from bio_ce.control_store import MODE_AUTO_MEMORY, ControlStore, control_database_for
from bio_ce.mcp_server import create_mcp_server

ROOT = Path(__file__).resolve().parents[2]
TAG = "v1.0.0"
CREATE = {"category": "preference", "confidence": "high", "evidence": "user_stated", "reason": "the user said so"}

CHILD = r"""
import asyncio, json, sqlite3, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
args = json.loads(sys.argv[2])
import bio_ce
from bio_ce.mcp_server import create_mcp_server

database = Path(args["database"])
out = {"version": bio_ce.__version__, "module": bio_ce.__file__}
for path in (database, database.with_name("control.sqlite3")):
    connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    out[path.name] = {"user_version": connection.execute("PRAGMA user_version").fetchone()[0],
                      "integrity": connection.execute("PRAGMA integrity_check").fetchone()[0]}
    connection.close()
server, close = create_mcp_server(database, connection_id=args["connection_id"], token=args["token"])

async def call(name, arguments):
    result = await server.call_tool(name, arguments)
    content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
    return json.loads(" ".join(getattr(item, "text", "") for item in content))

async def main():
    out["reads"] = {}
    for memory_id, space in args["memories"]:
        read = await call("bio_memory_read", {"memory_id": memory_id, "space": space})
        history = await call("bio_memory_history", {"memory_id": memory_id, "space": space})
        out["reads"][memory_id] = {"title": read["title"], "content": read["content"],
                                   "revisions": len(history["revisions"])}
    out["search_general"] = [hit["title"] for hit in (await call("bio_memory_search", {"query": "tea"}))["results"]]
    out["search_garden"] = [hit["title"] for hit in
                            (await call("bio_memory_search", {"query": "pot", "space": "Garden"}))["results"]]
    out["spaces"] = sorted(item["name"] for item in (await call("bio_space_list", {}))["spaces"])
    made = await call("bio_memory_create", {"title": "Written by 1.0.0", "content": "The user plays chess on Sundays.",
                                            "category": "preference", "confidence": "high", "evidence": "user_stated",
                                            "reason": "said", "space": "General"})
    out["created"] = made
    changed_id = args["change"]
    current = await call("bio_memory_read", {"memory_id": changed_id})
    out["updated"] = await call("bio_memory_update", {
        "memory_id": changed_id, "expected_revision_id": current["revision_id"], "title": current["title"],
        "content": "The user drinks green tea, and oolong in winter.", "change_type": "refinement",
        "confidence": "high", "evidence": "user_stated", "reason": "said"})

asyncio.run(main())
close()
print(json.dumps(out))
"""


class RollbackTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory(prefix="bio-ce-v11-rollback-")
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.database = self.root / "BIO-CE" / "data" / "memories.sqlite3"
        from bio_ce.storage.sqlite_store import SQLiteMemoryStore

        SQLiteMemoryStore(self.database).close()
        with ControlStore(control_database_for(self.database)) as control:
            self.grant, self.token = control.create_grant("claude_desktop")
            control.set_mode(self.grant.connection_id, MODE_AUTO_MEMORY)

    def export_tag_src(self) -> Path:
        known = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--verify", "--quiet", f"{TAG}^{{commit}}"],
                               capture_output=True, text=True, timeout=30)
        if known.returncode:
            self.skipTest(f"{TAG} is not in this clone")
        archive = self.root / "old.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar", "-o", str(archive), TAG, "src"],
                       check=True, timeout=60)
        with tarfile.open(archive) as bundle:
            bundle.extractall(self.root / "old", filter="data")
        return self.root / "old" / "src"

    def v11(self, steps):
        server, close = create_mcp_server(self.database, connection_id=self.grant.connection_id, token=self.token)
        try:
            async def call(name, arguments):
                result = await server.call_tool(name, arguments)
                return json.loads(" ".join(getattr(item, "text", "") for item in result.content))
            return asyncio.run(steps(call))
        finally:
            close()

    def test_what_v11_wrote_opens_reads_searches_and_writes_in_100(self):
        async def write(call):
            made = {}
            made["garden"] = await call("bio_space_create", {"name": "Garden", "description": "The user's garden."})
            made["tea"] = await call("bio_memory_create", {"title": "Tea", "content": "The user drinks green tea.",
                                                           "space": "General", **CREATE})
            made["roses"] = await call("bio_memory_create", {"title": "Roses", "content": "The user grows red roses.",
                                                             "space": "Garden", **CREATE})
            made["move"] = await call("bio_memory_create", {"title": "Moved tea pot", "space": "General",
                                                            "content": "The user keeps the tea pot in the garden.",
                                                            **CREATE})
            made["flagged"] = await call("bio_memory_create", {"title": "Biscuits", "space": "General",
                                                               "content": "The user eats biscuits with tea.",
                                                               **CREATE})
            made["gone"] = await call("bio_memory_create", {"title": "Gone", "content": "The user dislikes tea bags.",
                                                            "space": "General", **CREATE})
            made["changed"] = await call("bio_memory_update", {
                "memory_id": made["tea"]["memory_id"], "expected_revision_id": made["tea"]["revision_id"],
                "title": "Tea", "content": "The user drinks green tea every morning.", "change_type": "refinement",
                "confidence": "high", "evidence": "user_stated", "reason": "said"})
            made["moved"] = await call("bio_memory_move", {"memory_ids": [made["move"]["memory_id"]],
                                                           "to_space": "Garden"})
            made["retracted"] = await call("bio_memory_retract", {
                "memory_id": made["gone"]["memory_id"], "expected_revision_id": made["gone"]["revision_id"],
                "reason": "the user wants it gone"})
            made["listed"] = await call("bio_memory_list", {})
            made["start"] = await call("bio_memory_start", {})
            return made
        made = self.v11(write)
        for key in ("tea", "roses", "move", "flagged", "gone"):
            self.assertEqual(made[key].get("status"), "created", made[key])
        self.assertEqual(made["changed"].get("status"), "updated", made["changed"])
        from bio_ce.desktop import DesktopMemoryService

        service = DesktopMemoryService(self.database)
        try:
            with ControlStore(control_database_for(self.database)) as control:
                service.flag_wrong(control, made["flagged"]["memory_id"])
        finally:
            service.close()

        old_src = self.export_tag_src()
        memories = [(made["tea"]["memory_id"], "General"), (made["roses"]["memory_id"], "Garden"),
                    (made["move"]["memory_id"], "Garden"), (made["flagged"]["memory_id"], "General")]
        args = {"database": str(self.database), "connection_id": self.grant.connection_id, "token": self.token,
                "memories": memories, "change": made["tea"]["memory_id"]}
        done = subprocess.run([sys.executable, "-c", CHILD, str(old_src), json.dumps(args)], capture_output=True,
                              text=True, encoding="utf-8", timeout=180, cwd=self.root)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        old = json.loads(done.stdout)
        self.assertEqual(old["version"], "1.0.0")
        self.assertTrue(Path(old["module"]).resolve().is_relative_to(old_src.resolve()), old["module"])
        self.assertEqual(old["memories.sqlite3"], {"user_version": 1, "integrity": "ok"})
        self.assertEqual(old["control.sqlite3"], {"user_version": 2, "integrity": "ok"})
        self.assertEqual(old["reads"][made["tea"]["memory_id"]],
                         {"title": "Tea", "content": "The user drinks green tea every morning.", "revisions": 2})
        self.assertEqual(old["reads"][made["move"]["memory_id"]]["title"], "Moved tea pot")
        self.assertEqual(old["reads"][made["roses"]["memory_id"]]["title"], "Roses")
        self.assertEqual(old["reads"][made["flagged"]["memory_id"]]["title"], "Biscuits", "a flagged memory reads")
        self.assertIn("Tea", old["search_general"])
        self.assertNotIn("Gone", old["search_general"], "a retraction v1.1 made stays retracted")
        self.assertIn("Moved tea pot", old["search_garden"])
        self.assertIn("Garden", old["spaces"])
        self.assertEqual(old["created"].get("status"), "created", old["created"])
        self.assertEqual(old["updated"].get("status"), "updated", old["updated"])

        async def again(call):
            return (await call("bio_memory_read", {"memory_id": old["created"]["memory_id"]}),
                    await call("bio_memory_read", {"memory_id": made["tea"]["memory_id"]}),
                    await call("bio_memory_list", {}))
        written, tea, listed = self.v11(again)
        self.assertEqual(written["content"], "The user plays chess on Sundays.")
        self.assertEqual(tea["content"], "The user drinks green tea, and oolong in winter.")
        self.assertIn("Written by 1.0.0", [item["title"] for item in listed["items"]])


if __name__ == "__main__":
    unittest.main()
