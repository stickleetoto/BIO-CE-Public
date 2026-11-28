# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""An import batch exactly as BIO CE before v0.5 V4c wrote it: entries in the destination space's inbox, with the
batch row in control.sqlite3 (ImportService.commit of v0.4.5). From V4c an import makes memories at once, but such
batches stay in users' data folders: their undo, the kept originals and the migration still have to work on them.
Synthetic data only."""

from __future__ import annotations

from datetime import datetime, timezone
import secrets
from types import SimpleNamespace

from bio_ce.authorship import AUTHOR, import_author
from bio_ce.core.models import SourceProvenance
from bio_ce.importer import SOURCE_TYPE, make_title
from tests import legacy_v04


def v04_import(store, control, space, contents, *, source: str = "chatgpt",
               extra: dict[int, dict] | None = None) -> SimpleNamespace:
    """``extra``: more source metadata for some lines (1-based), such as the claimed date that version kept."""
    batch_id = "imp_" + secrets.token_hex(8)
    created = datetime.now(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    control.create_import_batch(batch_id, source=source, default_space_id=space.space_id, created_at=created)
    rows = []
    for line, content in enumerate(contents, start=1):
        rows.append((space.inbox, make_title(content), content, SourceProvenance(SOURCE_TYPE, f"import:{source}", {
            "import_source": source, "batch_id": batch_id, "imported_at": created, "stage": "inbox",
            "line_no": line, AUTHOR: import_author(), **((extra or {}).get(line) or {})})))
    revisions = store.add_many(rows)
    legacy_v04.inbox_seen_many(control, [revision.memory_id for revision in revisions], first_seen=created)
    control.update_import_batch(batch_id, memory_ids=[(line, revision.memory_id)
                                                      for line, revision in enumerate(revisions, start=1)])
    control.update_import_batch(batch_id, status="complete", counts={"inbox": len(revisions), "review": 0,
                                                                     "by_space": {space.display_name: len(revisions)}})
    return SimpleNamespace(batch_id=batch_id, memory_ids=[revision.memory_id for revision in revisions])
