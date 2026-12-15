# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The daily upkeep, also without the app (D-170, owner 2026-12-15).

The app's daily pass (``webview.app.Maintenance``) expires the text of conversation-capture candidates an earlier
version left (14 days, M8), adds up the recall counts, and retries a waiting "Forget completely" clean-up. Until
D-170 nothing else did, so a person who used BIO CE only through an AI tool kept that candidate text past its 14
days. A managed MCP server now runs the same steps:

- when it starts, in the background (the first request never waits for it), and again when the day changes while
  it runs: :func:`start_background`;
- the clean-up retry when it releases its own files while idle (its own reader would hold the checkpoint back):
  :func:`run` with ``daily=False``.

The day's work is done once a day across every server (:meth:`ControlStore.claim_daily_upkeep`); running it twice
would change nothing anyway (an expired candidate has no text left). Every step is best effort: a failure is noted
in the result and logged by name only, and never reaches a tool call. The app's own pass is unchanged.
"""

from __future__ import annotations

import logging
from pathlib import Path
import threading
import time
from typing import Any

_logger = logging.getLogger("bio_ce.upkeep")
DAY_CHECK_SECONDS = 3600.0  # a running server looks at the date this often


def run(database: str | Path, *, daily: bool, cleanup: bool = True, today: str | None = None) -> dict[str, Any]:
    """One upkeep pass on ``database`` with short-lived connections of its own. ``daily``: the day's work, if no
    other server or the app did it today (``today``: the local date, for tests). ``cleanup``: retry a waiting
    clean-up. Returns what was done; never raises."""
    from bio_ce import dates
    from bio_ce.control_store import CURATION_CLEANUP_PENDING, ControlStore, control_database_for

    path = Path(database)
    result: dict[str, Any] = {"daily": False, "expired": 0, "cleanups": 0, "failed": []}
    try:
        control = ControlStore(control_database_for(path))
    except Exception:  # noqa: BLE001 - a full drive, a foreign -wal, another system: nothing is done
        _logger.warning("BIO CE upkeep could not open the control file")
        result["failed"].append("open")
        return result
    try:
        if daily:
            day = today or dates.today()["date"]
            try:
                result["daily"] = control.claim_daily_upkeep(day)
            except Exception:  # noqa: BLE001
                _logger.warning("BIO CE upkeep could not claim the day")
                result["failed"].append("claim")
            if result["daily"]:
                try:
                    from bio_ce import migration

                    result["expired"] = migration.expire_candidates(control)
                except Exception:  # noqa: BLE001
                    _logger.warning("BIO CE upkeep could not expire old candidates")
                    result["failed"].append("expire")
                try:
                    from bio_ce.recalls import collect

                    collect(path.parent, control)
                except Exception:  # noqa: BLE001
                    _logger.warning("BIO CE upkeep could not add up the recall counts")
                    result["failed"].append("recalls")
        if cleanup:
            try:
                waiting = bool(control.curation_items(statuses=(CURATION_CLEANUP_PENDING,)))
            except Exception:  # noqa: BLE001
                waiting = False
                result["failed"].append("cleanup-check")
            if waiting:
                result["cleanups"] = _finish_cleanups(path, control, result)
    finally:
        control.close()
    return result


def _finish_cleanups(path: Path, control: Any, result: dict[str, Any]) -> int:
    from bio_ce.inbox import finish_pending_cleanups
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    try:
        store = SQLiteMemoryStore(path)
    except Exception:  # noqa: BLE001
        _logger.warning("BIO CE upkeep could not open the memories file")
        result["failed"].append("cleanup-open")
        return 0
    try:
        return finish_pending_cleanups(store, control)
    except Exception:  # noqa: BLE001
        _logger.warning("BIO CE upkeep could not finish a waiting clean-up")
        result["failed"].append("cleanup")
        return 0
    finally:
        store.close()


def start_background(database: str | Path, *, allowed: Any = None) -> threading.Thread:
    """Run the upkeep now and again whenever the local date changes, in a daemon thread; return at once.
    ``allowed`` (optional): called before each pass; a pass is skipped while it returns False (a paused
    connection)."""
    from bio_ce import dates

    def loop() -> None:
        last = None
        while True:
            day = dates.today()["date"]
            if day != last:
                last = day
                try:
                    if allowed is None or allowed():
                        run(database, daily=True)
                except Exception:  # noqa: BLE001 - never reaches the server
                    _logger.warning("BIO CE upkeep failed")
            time.sleep(DAY_CHECK_SECONDS)

    thread = threading.Thread(target=loop, name="bio-ce-upkeep", daemon=True)
    thread.start()
    return thread


class CleanupRetry:
    """The clean-up retry after the server released its own files while idle, at most once per ``interval``
    seconds, in a daemon thread (the release itself never waits for it)."""

    def __init__(self, database: str | Path, *, allowed: Any = None, interval: float = 120.0) -> None:
        self.database = database
        self.allowed = allowed
        self.interval = interval
        self._last = 0.0
        self._lock = threading.Lock()

    def __call__(self) -> None:
        with self._lock:
            now = time.monotonic()
            if self._last and now - self._last < self.interval:
                return
            self._last = now

        def once() -> None:
            try:
                if self.allowed is None or self.allowed():
                    run(self.database, daily=False)
            except Exception:  # noqa: BLE001
                _logger.warning("BIO CE upkeep failed")

        threading.Thread(target=once, name="bio-ce-upkeep-cleanup", daemon=True).start()


__all__ = ["CleanupRetry", "run", "start_background"]
