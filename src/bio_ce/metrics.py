# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""The measurements of design R2 §10, by week (Monday to Sunday): numbers only, kept on this PC.

From ``capture_metrics`` (day, key, value):

- **decided**: approved, rejected, expired, already there (by the user, or by the quick check); the approval rate is
  approved ÷ (approved + rejected + expired), R2 §10.1; how many approvals were edited first;
- **waiting**: the last daily snapshot of the week (``pending.count``) and the oldest waiting one's age in days;
- **copy and paste** (R2 §10.4): "Copy my context" and "Pasted conversation" uses;
- **recalls per session** (R2 §10.3, ``bio_ce.recalls``): (``recall.mcp_calls`` + ``recall.hook_items``) ÷
  ``recall.sessions``; none in a week without a session.

Counted but not shown yet: conversations moved between tools by hand (``handoff.detected``, ``repeats.py``).
Nothing reads a hand-kept
log of copy and paste: R2 §10.4's link to one was dropped because its file could not be found (owner 2026-11-21);
the counts above are the app's own.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta


@dataclass(frozen=True, slots=True)
class Week:
    start: str  # Monday, YYYY-MM-DD
    approved: int = 0
    rejected: int = 0
    expired: int = 0
    already_there: int = 0
    edited: int = 0
    waiting: int = 0
    oldest_days: int = 0
    copies: int = 0
    pastes: int = 0
    sessions: int = 0  # recall.sessions
    recalls: int = 0  # recall.mcp_calls + recall.hook_items

    @property
    def approval_rate(self) -> float | None:
        decided = self.approved + self.rejected + self.expired
        return round(self.approved / decided, 3) if decided else None

    @property
    def recalls_per_session(self) -> float | None:
        return round(self.recalls / self.sessions, 1) if self.sessions else None


def weeks(control, *, count: int = 4, today: date | None = None) -> list[Week]:
    """The last ``count`` weeks, the current one last."""
    day = today or date.today()
    monday = day - timedelta(days=day.weekday())
    starts = [monday - timedelta(weeks=index) for index in range(count - 1, -1, -1)]
    rows = control.metrics(starts[0].isoformat())
    totals: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    latest: dict[str, dict[str, tuple[str, int]]] = defaultdict(dict)
    for when, key, value in rows:
        moment = date.fromisoformat(when)
        start = (moment - timedelta(days=moment.weekday())).isoformat()
        if key in ("pending.count", "pending.oldest_days"):
            if key not in latest[start] or latest[start][key][0] <= when:
                latest[start][key] = (when, value)
            continue
        group = key.split(".")
        if group[0] == "decided" and len(group) >= 2:
            totals[start][group[1]] += value
        elif key == "approved.edited":
            totals[start]["edited"] += value
        elif key == "handoff.context_copy":
            totals[start]["copies"] += value
        elif key == "handoff.paste":
            totals[start]["pastes"] += value
        elif key == "recall.sessions":
            totals[start]["sessions"] += value
        elif key in ("recall.mcp_calls", "recall.hook_items"):
            totals[start]["recalls"] += value
    result = []
    for start_day in starts:
        start = start_day.isoformat()
        sums = totals.get(start, {})
        snapshot = latest.get(start, {})
        result.append(Week(start, sums.get("approved", 0), sums.get("rejected", 0), sums.get("expired", 0),
                           sums.get("duplicate", 0), sums.get("edited", 0),
                           snapshot.get("pending.count", ("", 0))[1], snapshot.get("pending.oldest_days", ("", 0))[1],
                           sums.get("copies", 0), sums.get("pastes", 0), sessions=sums.get("sessions", 0),
                           recalls=sums.get("recalls", 0)))
    return result


def as_text(rows: list[Week]) -> str:
    """"Copy measurements" (R2 §10.5): a plain table for the dogfood gate report; numbers only, no path."""
    lines = ["week | approved | rejected | expired | already there | approval rate | edited | waiting | oldest days "
             "| copies | pastes | sessions | recalls per session"]
    for week in rows:
        rate = "-" if week.approval_rate is None else f"{week.approval_rate:.0%}"
        recalls = "-" if week.recalls_per_session is None else f"{week.recalls_per_session:g}"
        lines.append(f"{week.start} | {week.approved} | {week.rejected} | {week.expired} | {week.already_there} | "
                     f"{rate} | {week.edited} | {week.waiting} | {week.oldest_days} | {week.copies} | {week.pastes} "
                     f"| {week.sessions} | {recalls}")
    return "\n".join(lines)


__all__ = ["Week", "as_text", "weeks"]
