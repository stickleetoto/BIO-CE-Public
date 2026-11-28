# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""Named test bundles (owner test rules, 2026-11-17), as pytest markers set at collection.

``data_safety``: the tests that guard against data loss and overwriting. They run before every commit together with
the tests of the changed modules, and they are never skipped before a candidate or a release::

    python -m pytest -m data_safety

- the invariant test (no action removes a row unless it is a delete),
- byte-search tests (deleted or refused text is not in the database, its log, the control file, or a backup),
- backup and restore tests,
- undo tests that must never overwrite a memory changed meanwhile,
- the test sandbox tests (no test reaches the user's real data or host settings).

A module listed with ``None`` is in the bundle whole; otherwise only its tests whose name contains one of the
words. ``tests/unit/test_test_bundles.py`` checks that every entry still matches a test, so a rename can't empty
the bundle quietly.
"""

from __future__ import annotations

from pathlib import Path
import re

import pytest

DATA_SAFETY: dict[str, tuple[str, ...] | None] = {
    # Invariant
    "tests/integration/test_no_silent_deletes.py": None,
    # Byte search
    "tests/integration/test_forget_completely.py": None,
    "tests/integration/test_removed_v05_forget_completely.py": None,  # V5 split: moved, deleted in V5
    "tests/integration/test_backup_pair_and_discard.py": None,
    "tests/integration/test_removed_v05_backup_pair_and_discard.py": None,  # V5 split: moved, deleted in V5
    "tests/integration/test_kept_originals_erase.py": None,
    "tests/integration/test_kept_still_referenced.py": None,  # rc4: forget never takes another memory's kept item
    "tests/integration/test_forget_kept_ui.py": None,  # rc4: the same through the app (Ctrl+Z, a covered Undo)
    "tests/integration/test_moved_memory_kept.py": None,  # v0.4.5 V4: a moved memory's kept items go with it
    "tests/integration/test_forget_retracted_kept_count.py": None,  # v0.4.5 V5: the count is what forget erases
    # v0.4.5 C4 capture candidates: approved once (twice, side by side, after a crash), text gone, backups clean
    "tests/integration/test_capture_candidates.py": None,
    # v0.4.5 collection pass: nothing read before consent, no stray text kept, memories never written by a pass
    "tests/integration/test_capture_collector.py": None,
    "tests/integration/test_capture_paste.py": ("kept_nowhere",),  # a pasted conversation leaves no text behind
    "tests/integration/test_capture_upkeep.py": ("expires",),  # a candidate's text goes after 14 days, capture off too
    "tests/integration/test_capture_repeats.py": ("backup", "only_a_signature"),  # no text kept; backups hold none
    "tests/integration/test_capture_excluded.py": None,  # an excluded folder's conversations are never used
    # dev7 (owner 2026-11-21): an excluded folder's name stays in its setting row: not in measurements, the
    # preview, an export, a backup's other rows, or MCP answers
    "tests/integration/test_capture_excluded_label.py": None,
    # dev7 R2 §10.3: the hooks' count lines hold no prompt text or session ID (byte search)
    "tests/integration/test_recalls.py": ("no_prompt_text",),
    # Owner 2026-11-21: a candidate said again is kept unless the later one says all of it; a restore and reading
    # the files again make no candidate twice
    "tests/integration/test_capture_restated_kept.py": None,
    "tests/integration/test_capture_restore_reread.py": None,
    "tests/integration/test_import.py": ("never_stored",),
    # Work A (owner 2026-11-21): authors are added only: earlier revisions and their old source fields are never
    # rewritten, and a rollback to rc4 and back keeps every revision byte for byte
    "tests/integration/test_revision_authors.py": ("rows_stay", "never_rewritten"),
    "tests/integration/test_removed_v05_revision_authors.py": ("rows_stay", "never_rewritten"),  # V5 split, same words
    "tests/integration/test_authors_rc4_roundtrip.py": None,
    # D-114 c (owner 2026-11-22): leftover -wal/-shm beside a live database
    "tests/integration/test_stale_sidecars.py": None,
    # D-127 fix (owner 2026-11-22): a -wal BIO CE did not write for the file is never applied (app, MCP, hooks)
    "tests/integration/test_foreign_sidecars.py": None,
    # D-152 (owner 2026-11-28): an ended process (its handle still held, or exit code 259), one that can't be checked,
    # and a reused process ID are never taken for a running writer
    "tests/integration/test_process_liveness.py": None,
    # A full drive (owner 2026-11-24 item 6): clear errors, nothing lost, works again once there is room
    "tests/integration/test_disk_full.py": None,
    "tests/integration/test_removed_v05_disk_full.py": None,  # V5 split: moved, deleted in V5
    # BIO CE checkpoints itself (owner 2026-11-24): the -wal stays bounded; rc4 and other programs on the same file
    "tests/integration/test_wal_bounds.py": None,
    # v0.5 V1 (owner 2026-11-24): the inbox expiry is off; nothing leaves the inbox before the migration question
    "tests/integration/test_inbox_expiry_off.py": None,
    # v0.5 V1: an AI retraction is restorable; the retract and edit brakes refuse and only a person releases them
    "tests/integration/test_v1_brakes_and_retract.py": None,
    # v0.5 V2: moves keep text and history, are recorded and undoable, never out of Personal by an AI tool; a
    # backup carries the spaces' parts and a restore keeps the current file's values
    "tests/integration/test_v2_memory_move.py": None,
    "tests/integration/test_v2_spaces_backup.py": None,
    # v0.5 V3: the migration exports and backs up first, drops nothing silently, never touches kept items, and can
    # be undone; its backup is never pruned
    "tests/integration/test_v3_migration.py": None,
    # D-114 (owner 2026-11-25): a failure at any step of the inbox move, or at an item of the migration, loses
    # nothing, is recorded with its step, and is never called done.
    "tests/integration/test_inbox_move_failures.py": None,
    "tests/integration/test_v3_migration_failed_item.py": None,
    # v0.5 V4 (owner 2026-11-24, Q4② "no wrong already-there"): a digit, case or symbol difference is never taken
    # for the same memory (create, update, import), and an exported file read back stores no heading
    "tests/integration/test_v4_same_text.py": None,
    # v0.5 V4b/V4c: refusals write nothing, nothing goes to a queue; import undo can be undone, old batches too.
    "tests/integration/test_v4_write_model.py": None,
    "tests/integration/test_v4_import.py": None,
    # Owner 2026-11-25: a server killed right after it starts, again and again, leaves no record, no -wal, and the
    # memories as they were.
    "tests/integration/test_mcp_start_kill.py": None,
    # Backup and restore
    "tests/integration/test_auto_backup_keep.py": None,
    # Owner 2026-11-24 item 4: "wrong" marks and their waiting questions survive a restore; a marked memory is not
    # recalled again after it (also in a new data folder)
    "tests/integration/test_restore_keeps_marks.py": None,
    "tests/integration/test_stabilization_paths_and_reviews.py": ("backup_and_restore",),
    "tests/unit/test_desktop.py": ("backup", "restore"),
    "tests/integration/test_mcp_server_lifetime.py": ("restore",),
    # Undo never overwrites a memory that changed meanwhile
    "tests/integration/test_inbox_move_undo.py": None,
    # Nothing is saved twice and nothing is lost when an import or an approval is done again (owner, 2026-11-19;
    # performance tests stay out)
    "tests/integration/test_day_rerun_after_crash.py": ("saves_every_entry_once",),  # B: importing again
    "tests/integration/test_day_review_rerun.py": ("again_after_a_crash",),  # approving again
    "tests/integration/test_day_import_fuzz.py": None,  # E: broken files: no loss, explicit errors
    "tests/integration/test_import_control_chars.py": None,  # E: control characters kept visible and counted
    "tests/unit/test_unicode_forms.py": None,  # F: NFC/NFD/full-width give one search and duplicate answer
    # Tests can't reach real user data (the sandbox and its guard)
    "tests/unit/test_test_sandbox.py": None,
}

MARKERS = {
    "data_safety": "invariant, byte-search, and backup/restore tests (never skipped before a candidate or release)",
    "ui": "tests that open Tk windows; run them one at a time (slow and unstable side by side)",
}

# ``ui``: a test module that opens Tk windows, found from its source so a new UI test is never missed. Side by side
# (pytest-xdist) these ran about five times slower each, so a full run is split (owner test rules, 2026-11-17):
#     python -m pytest -m "not ui" --numprocesses=8 --dist=load
#     python -m pytest -m ui
_UI_SOURCE = re.compile(r"^\s*(?:import tkinter|from tkinter|from tests\.tk_support|from tests\.integration\.\S+ import .*"
                        r"\bnew_root\b)|BIOCEDesktop\(", re.MULTILINE)
_ui_modules: dict[Path, bool] = {}


def opens_windows(path: str | Path) -> bool:
    path = Path(path)
    if path not in _ui_modules:
        try:
            _ui_modules[path] = bool(_UI_SOURCE.search(path.read_text(encoding="utf-8")))
        except OSError:
            _ui_modules[path] = False
    return _ui_modules[path]

_ROOT = Path(__file__).resolve().parent.parent


def _relative(path: str | Path) -> str:
    try:
        return Path(path).resolve().relative_to(_ROOT).as_posix()
    except ValueError:
        return Path(path).as_posix()


def in_data_safety(path: str | Path, test_name: str) -> bool:
    key = _relative(path)
    if key not in DATA_SAFETY:
        return False
    words = DATA_SAFETY[key]
    return words is None or any(word in test_name for word in words)


def pytest_configure(config: pytest.Config) -> None:
    for name, text in MARKERS.items():
        config.addinivalue_line("markers", f"{name}: {text}")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    for item in items:
        if in_data_safety(item.path, item.name):
            item.add_marker(pytest.mark.data_safety)
        if opens_windows(item.path):
            item.add_marker(pytest.mark.ui)
