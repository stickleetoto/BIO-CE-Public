# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0
"""One desktop request, including counts, owner history and external output."""

from bio_ce.core.models import SnapshotChangedError, utc_now
from bio_ce.project_state import Evidence
from bio_ce.storage.project_schema import ensure_schema
from bio_ce.storage.replacement_store import ReplacementStore
from bio_ce.supersession import Rights


class DesktopView:
    """Keep management data addressable without recommending it as current."""

    def __init__(self, store, control, spaces):
        self._store, self._control = store, control
        self._stamp = control.access_stamp()
        self._now, self._boundary = utc_now(), None
        self._epoch = self._version()
        ensure_schema(store)
        self.flagged = {row["memory_id"] for row in control.open_flags()}
        self._spaces = {space.curated: space for space in spaces()}
        self._rows = {}
        self._status = {}
        self._destinations = {}
        self.validate()

    def _version(self):
        return self._store._connection, self._store._connection.total_changes, self._store.data_version()

    def validate(self):
        now = utc_now()
        if (self._stamp != self._control.access_stamp() or self._epoch != self._version()
                or now < self._now or (self._boundary and now >= self._boundary)):
            raise SnapshotChangedError()

    def _load(self, scope):
        self.validate()
        if scope in self._rows:
            return
        space = self._spaces[scope]
        rows = {}
        offset = 0
        while True:
            page = self._store.list_current(scope, limit=500, offset=offset)
            for row in page:
                rows[row.memory_id] = row
            if len(page) < 500:
                break
            offset += len(page)
        refs = {key: Evidence(space.space_id, key, row.revision_id) for key, row in rows.items()}
        # This local owner may inspect marked revisions. Never route a
        # search hit through one or promote it to current output.
        rights = Rights(0, frozenset(refs.values()), frozenset())
        links = ReplacementStore(self._store, lambda: rights, scope_of={space.space_id: scope}.__getitem__)
        with links._read_view() as view:
            for key, ref in refs.items():
                if key in self.flagged and view.eligible(ref) and view.edge(key) is None:
                    self._status[key] = "flagged"
                    continue
                target = view.terminal(ref, exclude=self.flagged)
                if target is None:
                    self._status[key] = "suspended"
                else:
                    self._destinations[key] = target.memory_id
                    self._status[key] = "current" if ref == target else "superseded"
            if view.boundary and (not self._boundary or view.boundary < self._boundary):
                self._boundary = view.boundary
        self.validate()
        self._rows[scope] = rows

    def status(self, scope, key):
        self._load(scope)
        return self._status[key]

    def matching(self, scope, words, *, management, flagged_only):
        self._load(scope)
        rows = self._rows[scope]
        seen = set()
        for key, rev in rows.items():
            if flagged_only and key not in self.flagged:
                continue
            if words and not all(word in f"{rev.title}\n{rev.content or ''}".casefold() for word in words):
                continue
            direct = management or flagged_only or self._status[key] == "flagged"
            target = key if direct else self._destinations.get(key)
            if target is not None and target not in seen:
                seen.add(target)
                yield rows[target], self._status[target]

    def listed_count(self, scope):
        self._load(scope)
        return sum(self._status[key] in ("current", "flagged") for key in self._rows[scope])

    def current(self, scope):
        self._load(scope)
        return tuple(row for key, row in self._rows[scope].items() if self._status[key] == "current")

    def list_current(self, scope, *, limit, offset):
        return self.current(scope)[offset:offset + limit]

    def created_dates(self, scope):
        self._load(scope)
        return self._store.created_dates(scope)
