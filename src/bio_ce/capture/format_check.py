# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Format check of the AI tools' conversation files (design R2 stage C0, §3.7). Counts only, never text.

    python -m bio_ce.capture.format_check [--claude-dir DIR] [--codex-home DIR] [--json out.json]

For Claude Code (``<CLAUDE_CONFIG_DIR or ~/.claude>/projects/*/*.jsonl``; ``subagents`` folders are counted apart
and never read) and Codex (``<CODEX_HOME or ~/.codex>/sessions/**/rollout-*.jsonl``) it reports: files, record
kinds and how many of each, Codex ``thread_source`` values, how many records hold text a person typed and AI text
(``records.py``, R2 §3.4-§3.5), lines over 8 MB (skipped, §3.3), lines that are not JSON, files of more than 200
records without any person's text (they would be ``unknown_format``, §3.7), and the host versions seen.

What it prints and writes is numbers, record kind names, and version strings: no conversation text, no file or
folder name, no session ID (tested with marker sentences).
"""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import sys
from typing import Iterator

from bio_ce.capture.records import (
    CLAUDE,
    CODEX,
    claude_ai_text,
    claude_person_text,
    codex_ai_text,
    codex_person_text,
    codex_thread_source,
    worth_parsing,
)

BIG_LINE = 8 * 1024 * 1024  # §3.3: longer lines are skipped, counted only
UNKNOWN_AFTER = 200  # §3.7: a file with more records and no person's text is "unknown_format"
_TYPE = re.compile(rb'"type"\s*:\s*"([A-Za-z0-9_.:-]{1,64})"')
_SUBTYPE = re.compile(rb'"subtype"\s*:\s*"([A-Za-z0-9_.:-]{1,64})"')
_VERSION = re.compile(r"^[0-9][0-9A-Za-z.+-]{0,40}$")


def claude_files(claude_dir: Path) -> tuple[list[Path], int]:
    """(conversation files, how many sub-agent files were left out)."""
    projects = claude_dir / "projects"
    files = sorted(projects.glob("*/*.jsonl")) if projects.is_dir() else []
    subagents = len(list(projects.glob("*/*/subagents/*.jsonl"))) if projects.is_dir() else 0
    return files, subagents


def codex_files(codex_home: Path) -> list[Path]:
    sessions = codex_home / "sessions"
    return sorted(sessions.rglob("rollout-*.jsonl")) if sessions.is_dir() else []


def _lines(path: Path) -> Iterator[bytes]:
    try:
        with path.open("rb") as handle:
            yield from handle
    except OSError:
        return


def _new_report() -> dict:
    return {"files": 0, "records": Counter(), "person_texts": 0, "ai_texts": 0, "big_lines": 0, "bad_lines": 0,
            "unknown_format_files": 0, "versions": set()}


def _kind(line: bytes) -> str:
    head = line[:400]
    found = _TYPE.search(head)
    kind = found.group(1).decode("ascii") if found else "?"
    sub = _SUBTYPE.search(head)
    return f"{kind}:{sub.group(1).decode('ascii')}" if sub else kind


def _version(value) -> str | None:
    text = str(value or "")
    return text if _VERSION.match(text) else None


def check_claude(claude_dir: Path) -> dict:
    report = _new_report()
    files, subagents = claude_files(claude_dir)
    report["subagent_files_left_out"] = subagents
    for path in files:
        report["files"] += 1
        records = people = 0
        for line in _lines(path):
            records += 1
            if len(line) > BIG_LINE:
                report["big_lines"] += 1
                continue
            report["records"][_kind(line)] += 1
            if not worth_parsing(CLAUDE, line):
                continue
            try:
                record = json.loads(line)
            except ValueError:
                report["bad_lines"] += 1
                continue
            if not isinstance(record, dict):
                continue
            version = _version(record.get("version"))
            if version:
                report["versions"].add(version)
            if claude_person_text(record):
                people += 1
            elif claude_ai_text(record):
                report["ai_texts"] += 1
        report["person_texts"] += people
        if records > UNKNOWN_AFTER and not people:
            report["unknown_format_files"] += 1
    return report


def check_codex(codex_home: Path) -> dict:
    report = _new_report()
    report["thread_sources"] = Counter()
    for path in codex_files(codex_home):
        report["files"] += 1
        records = people = 0
        source = None
        for line in _lines(path):
            records += 1
            if len(line) > BIG_LINE:
                report["big_lines"] += 1
                continue
            try:
                record = json.loads(line)
            except ValueError:
                report["bad_lines"] += 1
                continue
            if not isinstance(record, dict):
                continue
            payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
            kind = str(record.get("type") or "?")
            inner = payload.get("type")
            report["records"][f"{kind}:{inner}" if isinstance(inner, str) and len(inner) <= 64 else kind] += 1
            meta = codex_thread_source(record)
            if meta is not None:
                if source is None:
                    source = meta or "?"
                    report["thread_sources"][source if len(source) <= 40 else "?"] += 1
                version = _version(payload.get("cli_version"))
                if version:
                    report["versions"].add(version)
                continue
            if source != "user":
                continue
            if codex_person_text(record):
                people += 1
            elif codex_ai_text(record):
                report["ai_texts"] += 1
        report["person_texts"] += people
        if source == "user" and records > UNKNOWN_AFTER and not people:
            report["unknown_format_files"] += 1
    return report


def check(claude_dir: Path, codex_home: Path) -> dict:
    result = {}
    for host, report in ((CLAUDE, check_claude(claude_dir)), (CODEX, check_codex(codex_home))):
        report["records"] = dict(report["records"].most_common())
        if "thread_sources" in report:
            report["thread_sources"] = dict(report["thread_sources"])
        report["versions"] = sorted(report["versions"])
        result[host] = report
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    parser.add_argument("--claude-dir", type=Path, default=Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude"))
    parser.add_argument("--codex-home", type=Path, default=Path(os.environ.get("CODEX_HOME") or home / ".codex"))
    parser.add_argument("--json", type=Path)
    args = parser.parse_args(argv)
    result = check(args.claude_dir, args.codex_home)
    text = json.dumps(result, indent=2, sort_keys=True)
    print(text)
    if args.json:
        args.json.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
