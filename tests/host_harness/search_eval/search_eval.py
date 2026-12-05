# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Search measurement (owner 2026-12-05): how often an AI tool finds the memory a question needs. MANUAL RUN ONLY
(not collected by pytest: no file here starts with test_; no CI job runs it).

Two numbers per question file:

1. ``top5``: the question as it is, searched once (bio_memory_search, limit 5): is an expected memory among the 5?
2. ``within_3``: what an AI tool is told to do (search → when nothing is found, bio_memory_list → search again with
   other words), at most three calls: is an expected memory found? The list step needs bio_memory_list (v1.1 B);
   on a server without it the step is skipped and the report says so.

It talks to the real MCP server code (``create_mcp_server``) over a COPY of a data folder: ``--data`` is copied into a
scratch folder first and a new connection is made in the copy; the folder given is only read. ``--example`` instead
builds a synthetic data folder from example_memories.jsonl. See README.md for the question file format.

usage:
  python -I search_eval.py --example [--out report.json]
  python -I search_eval.py --data <a copy of BIO-CE\\data> --questions <questions.jsonl> [--out report.json]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

HERE = Path(__file__).resolve().parent


def _sandbox(root: Path) -> None:
    """Every location a BIO CE module might use points into ``root`` (synthetic or copied data only)."""
    for key, sub in (("LOCALAPPDATA", "l"), ("APPDATA", "r"), ("USERPROFILE", "h"), ("HOME", "h"), ("TEMP", "t"),
                     ("TMP", "t"), ("CODEX_HOME", "x"), ("CLAUDE_CONFIG_DIR", "c")):
        (root / sub).mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(root / sub)
    for key in ("CLAUDECODE", "GROK_HOOK_EVENT", "DEVIN_PROJECT_DIR"):
        os.environ.pop(key, None)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    items = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip() and not line.lstrip().startswith("#"):
            try:
                items.append(json.loads(line))
            except ValueError as exc:
                raise SystemExit(f"{path.name} line {number}: not JSON ({exc})") from None
    return items


def build_example(data: Path) -> dict[str, str]:
    """The synthetic data folder of the examples; returns example key -> memory id."""
    from bio_ce.authorship import user_author, with_author
    from bio_ce.control_store import ControlStore, control_database_for
    from bio_ce.core.models import MemoryScope, SourceProvenance
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    database = data / "memories.sqlite3"
    store = SQLiteMemoryStore(database)
    control = ControlStore(control_database_for(database))
    spaces = {space.display_name: space for space in control.spaces()}
    keys = {}
    try:
        for item in _read_jsonl(HERE / "example_memories.jsonl"):
            name = item.get("space", "General")
            if name not in spaces:
                spaces[name] = control.create_space(name)
            scope = spaces[name].curated if name != "General" else MemoryScope("bio-ce-personal", "default")
            made = store.add(scope, title=item["title"], content=item["content"],
                             source=with_author(SourceProvenance("user-entered", "search-eval"), user_author()))
            keys[item["key"]] = made.memory_id
    finally:
        store.close()
        control.close()
    return keys


class _Server:
    def __init__(self, database: Path) -> None:
        from bio_ce.control_store import MODE_READ_ONLY, ControlStore, control_database_for
        from bio_ce.mcp_server import create_mcp_server

        control = ControlStore(control_database_for(database))
        try:
            grant, token = control.create_grant("claude_desktop")
            control.set_mode(grant.connection_id, MODE_READ_ONLY)
        finally:
            control.close()
        self.server, self.close = create_mcp_server(database, connection_id=grant.connection_id, token=token)

    def call(self, tool: str, **arguments) -> dict[str, Any]:
        async def go():
            try:
                result = await self.server.call_tool(tool, arguments)
            except Exception as exc:  # noqa: BLE001 - a refusal is a result too
                return {"error": str(exc)}
            content = getattr(result, "content", None) or (result[0] if isinstance(result, tuple) else result)
            text = " ".join(getattr(item, "text", "") for item in content)
            try:
                return json.loads(text)
            except ValueError:
                return {"error": text}
        return asyncio.run(go())

    def has(self, tool: str) -> bool:
        async def go():
            return [item.name for item in await self.server.list_tools()]
        return tool in asyncio.run(go())


def _ids(answer: dict[str, Any], key: str) -> list[str]:
    return [str(item.get("memory_id")) for item in answer.get(key) or [] if isinstance(item, dict)]


def measure(server: _Server, questions: list[dict[str, Any]], ids: dict[str, str]) -> dict[str, Any]:
    can_list = server.has("bio_memory_list")
    rows = []
    for question in questions:
        expected = {ids.get(value, value) for value in question.get("expected", [])}
        space = question.get("space")
        scope = {"space": space} if space else {}
        first = server.call("bio_memory_search", query=question["question"], limit=5, **scope)
        found_first = _ids(first, "results")
        top5 = bool(expected & set(found_first[:5]))
        steps = [{"tool": "bio_memory_search", "query": question["question"], "hits": len(found_first)}]
        found = top5
        if not found and not found_first and can_list:
            listed = server.call("bio_memory_list", **scope)
            steps.append({"tool": "bio_memory_list", "items": len(_ids(listed, "items"))})
            found = bool(expected & set(_ids(listed, "items")))
        for other in question.get("other_words", [])[:1]:
            if found or len(steps) >= 3:
                break
            again = server.call("bio_memory_search", query=other, limit=5, **scope)
            steps.append({"tool": "bio_memory_search", "query": other, "hits": len(_ids(again, "results"))})
            found = bool(expected & set(_ids(again, "results")[:5]))
        rows.append({"id": question.get("id"), "kind": question.get("kind", ""), "top5": top5, "within_3": found,
                     "steps": steps})
    count = len(rows) or 1
    by_kind: dict[str, dict[str, int]] = {}
    for row in rows:
        bucket = by_kind.setdefault(row["kind"] or "-", {"questions": 0, "top5": 0, "within_3": 0})
        bucket["questions"] += 1
        bucket["top5"] += row["top5"]
        bucket["within_3"] += row["within_3"]
    return {"questions": len(rows), "top5_rate": round(sum(r["top5"] for r in rows) / count, 3),
            "within_3_rate": round(sum(r["within_3"] for r in rows) / count, 3),
            "list_step": "used" if can_list else "skipped: this server has no bio_memory_list",
            "by_kind": by_kind, "rows": rows}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--example", action="store_true", help="synthetic data and the 20 example questions")
    parser.add_argument("--data", type=Path, help="a COPY of a BIO-CE\\data folder (only read; copied again first)")
    parser.add_argument("--questions", type=Path, help="questions.jsonl (see README.md)")
    parser.add_argument("--out", type=Path, help="write the report here (JSON)")
    args = parser.parse_args()
    if args.example == bool(args.data):
        parser.error("give --example, or --data with --questions")
    work = Path(tempfile.mkdtemp(prefix="bio-ce-search-eval-"))
    _sandbox(work / "env")
    data = work / "data"
    try:
        if args.example:
            data.mkdir(parents=True)
            ids = build_example(data)
            questions = _read_jsonl(HERE / "example_questions.jsonl")
        else:
            if args.questions is None:
                parser.error("--questions is needed with --data")
            shutil.copytree(args.data, data)
            ids, questions = {}, _read_jsonl(args.questions)
        server = _Server(data / "memories.sqlite3")
        try:
            report = measure(server, questions, ids)
        finally:
            server.close()
    finally:
        shutil.rmtree(work, ignore_errors=True)
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.out:
        args.out.write_text(text, encoding="utf-8")
    print(json.dumps({key: report[key] for key in ("questions", "top5_rate", "within_3_rate", "list_step",
                                                    "by_kind")}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
