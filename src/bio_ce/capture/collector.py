# Copyright 2026 stickleetoto
# SPDX-License-Identifier: Apache-2.0

"""One collection pass over an AI tool's conversation files (design R2 §3.1-§3.3): read → clean → rules → keep.

Runs only for a host whose collection the user turned on and agreed to (``capture.enabled.<host>`` = "1" and a
``capture.consent.<host>`` record; R2 §9.2), and not while collection is paused (``capture.paused_until``). One
collector at a time: ``runtime/capture.lock`` holds the PID of the one running; a lock whose process is gone is taken
over (R2 §3.2).

For each file (``sources.find``): its remembered position (``capture_files``), or for a file seen for the first
time: from its start when it was made after collection was turned on; for an older one from its end ("only from
now on", the default) or, with "include the last 30 days", from its start with what was said before that cut off
(R2 §3.3, D5). Then for every text a person typed: ``sanitize.clean_person`` → ``extract.extract_person`` (R7 only
with a related memory, topic overlap 0.45 or more), and for a short reply with the AI's text just before it
``extract.extract_reply`` (R9a; R9b only with ``capture.r9b`` = "1"), and the whole message typed again elsewhere
(R8, ``repeats.note``) → ``CaptureService.submit`` into the space of
the conversation's folder (``spaces.resolve_folder``; never Personal). The new position is kept after the file's
candidates are kept, so a pass cut short reads the rest next time (and a repeat is only counted, by its signature).

What a pass finds waits ``held`` (R2 §7.1): the session may still be going. ``upkeep`` (end of every pass, and the
app's daily maintenance, which also runs while capture is off) expires candidates past their 14 days and brings
held ones up once their session's file has not been written for 15 minutes (``capture_files.last_growth_at`` is
when the host last wrote it), in the §7.2 order within the daily limit.

Limits a pass (R2 §3.2): 64 MB of new bytes and 2 seconds. Nothing is read before consent, and the memories file is
never written here (only an approval writes a memory).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path, PureWindowsPath
import time

from bio_ce.capture.extract import extract_person, extract_reply
from bio_ce.capture.judge import RELATED, similar_memories
from bio_ce.capture.repeats import note as note_repeat, prune as prune_repeats
from bio_ce.capture.sanitize import clean_person
from bio_ce.capture.service import CaptureService, _stamp
from bio_ce.control_store import MODE_PAUSED
from bio_ce.capture.sources import BUDGET, FileState, _line_end_before, file_key, find, new_state, read_new
from bio_ce.server_lifetime import process_alive
from bio_ce.spaces import folder_chain, folder_key, normalize_folder, resolve_folder

SECONDS = 2.0  # §3.2: time a pass
GRANT_HOSTS = {"claude-code": "claude", "codex": "codex"}  # capture's host name -> its connection's
BACKFILL_DAYS = 30


@dataclass
class Collected:
    files: int = 0
    said: int = 0
    candidates: int = 0
    repeats: int = 0
    excluded: int = 0  # texts from a conversation under an excluded folder (R2 §3.3), not used
    skipped: str = ""  # why nothing ran: "off", "no consent", "paused", "busy"
    dropped: Counter = field(default_factory=Counter)  # kinds of sentences cleaned away, counts only
    near_miss: Counter = field(default_factory=Counter)


def _time(value) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


class _Lock:
    """``runtime/capture.lock``: the PID of the collector that runs (R2 §3.2)."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / "runtime" / "capture.lock"
        self.held = False

    def __enter__(self) -> "_Lock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            other = int(self.path.read_text(encoding="ascii").strip() or "0")
        except (OSError, ValueError):
            other = 0
        if other and other != os.getpid() and process_alive(other):
            return self
        try:
            self.path.write_text(str(os.getpid()), encoding="ascii")
            self.held = True
        except OSError:
            pass
        return self

    def __exit__(self, *_exc) -> None:
        if self.held:
            try:
                if self.path.read_text(encoding="ascii").strip() == str(os.getpid()):
                    self.path.unlink()
            except (OSError, ValueError):
                pass


def _state_row(state: FileState) -> dict:
    return asdict(state)


def _state(row: dict) -> FileState:
    fields = {name: row[name] for name in FileState.__dataclass_fields__ if name in row}
    return FileState(**fields)


def collect_once(service: CaptureService, *, host: str, root: Path, data_folder: Path, now: datetime | None = None,
                 profile: str | None = None, budget: int = BUDGET, seconds: float = SECONDS) -> Collected:
    """One pass for one host (``"claude-code"`` or ``"codex"``); returns counts only."""
    control = service.control
    result = Collected()
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if control.capture_setting(f"capture.enabled.{host}") != "1":
        result.skipped = "off"
        return result
    try:
        consent = json.loads(control.capture_setting(f"capture.consent.{host}") or "")
        agreed = _time(consent["at"])
        backfill = int(consent.get("backfill_days") or 0)
    except (ValueError, KeyError, TypeError):
        agreed = None
    if agreed is None:
        result.skipped = "no consent"
        return result
    # R2 §9.2: capture follows the tool's connection. Read only is enough (D14); a paused connection (or "Pause
    # all") pauses it, and a disconnected tool is not read.
    grants = [grant for grant in control.grants() if grant.host == GRANT_HOSTS.get(host, host)]
    if not grants:
        result.skipped = "disconnected"
        return result
    if all(grant.mode == MODE_PAUSED for grant in grants):
        result.skipped = "connection paused"
        return result
    paused = _time(control.capture_setting("capture.paused_until"))
    if paused is not None and paused > moment:
        result.skipped = "paused"
        return result
    with _Lock(data_folder) as lock:
        if not lock.held:
            result.skipped = "busy"
            return result
        key = control.capture_key()
        spaces = [space for space in control.spaces() if not space.is_personal]
        links = [(space_id, folder) for space_id, folder, _label in control.folder_links()]
        r9b = control.capture_setting("capture.r9b") == "1"
        excluded = {key for key, _label in excluded_folders(control)}
        cutoff = agreed - timedelta(days=BACKFILL_DAYS) if backfill else None
        started, used = time.monotonic(), 0
        for path in find(host, root):
            if used >= budget or time.monotonic() - started >= seconds:
                break  # the rest next pass
            rel = path.relative_to(root).as_posix()
            row = control.capture_file(file_key(key, host, rel))
            if row is not None:
                state, since = _state(row), cutoff
            else:
                made = datetime.fromtimestamp(path.stat().st_ctime, timezone.utc)
                changed = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                if made >= agreed:
                    state, since = new_state(key, host, root, path, from_now=False), None
                elif cutoff is not None and changed >= cutoff:
                    state, since = new_state(key, host, root, path, from_now=False), cutoff
                else:
                    state, since = new_state(key, host, root, path, from_now=True), None
            if state.state != "active":
                continue
            written = _stamp(datetime.fromtimestamp(path.stat().st_mtime, timezone.utc))  # the host's last write
            before = state.read_offset
            passed = read_new(state, root, with_ai=True, since=since, budget=budget - used)
            used += max(0, passed.state.read_offset - before)
            result.files += 1
            for said in passed.said:
                result.said += 1
                if _is_excluded(excluded, said.cwd):
                    result.excluded += 1
                    continue
                space = resolve_folder(spaces, links, said.cwd or None).space
                kept = []
                cleaned = clean_person(said.text, profile=profile)
                result.dropped.update(cleaned.dropped)
                repeat = note_repeat(service, host=host, session_id=said.session_id,
                                     said_at=_time(said.said_at) or moment, sentences=cleaned.sentences)
                if repeat.found is not None:
                    kept.append(repeat.found)
                if repeat.handed_off:
                    control.bump_metric("handoff.detected")
                found = extract_person(cleaned.sentences, related=lambda text, s=space: _related(service, s, text))
                kept += found.found
                result.near_miss.update(found.near_miss)
                if said.ai_before:
                    reply = extract_reply(said.text, said.ai_before, profile=profile, r9b=r9b)
                    kept += reply.found
                    result.near_miss.update(reply.near_miss)
                for candidate in kept:
                    saved = service.submit(space, title=candidate.title, content=candidate.content,
                                          rule_id=candidate.rule_id, host=host, category=candidate.category,
                                          evidence=candidate.evidence, quote=candidate.quote,
                                          session_id=said.session_id, record_ref=said.record_ref,
                                          said_at=said.said_at, flags=tuple(candidate.flags), now=moment, hold=True)
                    if saved is None:
                        result.repeats += 1
                    else:
                        result.candidates += 1
            control.save_capture_file({**_state_row(passed.state), "last_growth_at": written,
                                       "updated_at": _stamp(moment)})
        upkeep(service, moment)
        _measure(control, result, moment)
    return result


def upkeep(service: CaptureService, now: datetime | None = None) -> tuple[int, int]:
    """Expire what is past its 14 days, then bring held ones up (§7.1-§7.2); returns (expired, came up)."""
    moment = now or datetime.now(timezone.utc)
    prune_repeats(service.control, moment)  # R2 §10.4: signatures are kept 14 days
    return service.expire(moment), service.promote(moment)


def _measure(control, result: Collected, moment: datetime) -> None:
    """R2 §10: counts of what was dropped and nearly matched, and today's waiting candidates (numbers only)."""
    for kind, count in result.dropped.items():
        control.bump_metric(f"secret_dropped.{kind}", count)
    for kind, count in result.near_miss.items():
        control.bump_metric(f"near_miss.{kind}", count)
    waiting = control.capture_candidates(status="pending", limit=500)
    control.set_metric("pending.count", len(waiting))
    oldest = min((_time(candidate.created_at) for candidate in waiting), default=None)
    control.set_metric("pending.oldest_days", (moment - oldest).days if oldest else 0)


def run_pass(database: Path, roots: dict[str, Path], hosts: list[str], *, profile: str | None = None,
             counts: dict | None = None) -> int:
    """A pass for ``hosts`` with connections of its own (the app runs it on a worker thread); new candidates.
    ``counts`` (when given) gets how many expired and came up, so the app can refresh for those too."""
    from bio_ce.control_store import ControlStore, control_database_for
    from bio_ce.storage.sqlite_store import SQLiteMemoryStore

    store = SQLiteMemoryStore(database)
    control = ControlStore(control_database_for(database))
    try:
        service = CaptureService(store, control, control.spaces(), profile=profile)
        found = 0
        for host in hosts:
            result = collect_once(service, host=host, root=roots[host], data_folder=database.parent, profile=profile)
            record_run(control, host, result)
            found += result.candidates
        expired, came_up = upkeep(service)  # also when every host was off or skipped: the 14 days still run
        if counts is not None:
            counts.update(expired=expired, came_up=came_up)
        return found
    finally:
        store.close()
        control.close()


CONSENT_VERSION = 1  # raised when what is read grows; the user is asked again (R2 §9.2)


def turn_on(control, host: str, root: Path, *, backfill_days: int, now: datetime | None = None) -> None:
    """After the consent dialog (R2 §9.2): record the consent and turn the host's collection on. Files read before
    (collection was on, then off) continue from their current end: what was said while it was off is skipped."""
    moment = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if backfill_days not in (0, BACKFILL_DAYS):
        raise ValueError("backfill_days must be 0 or 30")
    _skip_to_end(control, host, root)
    control.set_capture_setting(f"capture.consent.{host}", json.dumps(
        {"version": CONSENT_VERSION, "at": moment.isoformat(), "backfill_days": backfill_days}))
    control.set_capture_setting(f"capture.enabled.{host}", "1")


def turn_off(control, host: str) -> None:
    """Stop reading; candidates and positions stay (R2 §9.3)."""
    control.set_capture_setting(f"capture.enabled.{host}", "0")


def turn_off_and_clear(control, host: str) -> tuple[int, int]:
    """Stop reading and remove the host's waiting candidates and file positions (R2 §9.3). The consent goes too,
    so turning on again asks again. Returns (candidates, files) removed."""
    turn_off(control, host)
    control.set_capture_setting(f"capture.consent.{host}", None)
    return control.clear_capture(host)


EXCLUDED_KEY = "capture.excluded_folders"  # app_settings (R2 §11.1): [{"key": folder_key, "label": last name}]


def excluded_folders(control) -> list[tuple[str, str]]:
    """(folder_key, label) of every folder the user excluded (R2 §3.3); only a hash and the folder's last name are
    kept, like a space's linked folders."""
    try:
        rows = json.loads(control.capture_setting(EXCLUDED_KEY) or "[]")
    except ValueError:
        return []
    return [(str(row["key"]), str(row.get("label") or "")) for row in rows
            if isinstance(row, dict) and isinstance(row.get("key"), str)]


def exclude_folder(control, folder: str | Path) -> str:
    """Never use conversations whose working folder is ``folder`` or under it; returns its key."""
    key = folder_key(folder)
    label = _folder_label(folder)
    kept = [(k, name) for k, name in excluded_folders(control) if k != key] + [(key, label)]
    control.set_capture_setting(EXCLUDED_KEY, json.dumps([{"key": k, "label": name} for k, name in kept],
                                                         ensure_ascii=False))
    return key


def _folder_label(folder: str | Path) -> str:
    """The folder's last name as written ("MyProject"); for a drive or share root its drive ("D:") or share name
    ("TeamShare"), never the server or the rest of the path (review 2026-11-21)."""
    text = str(os.fspath(folder)).strip().replace("/", "\\").rstrip("\\")
    pure = PureWindowsPath(text or "\\")
    if pure.name:
        return pure.name[:120]
    drive = pure.drive.rstrip("\\")
    return drive.split("\\")[-1][:120] if drive else ""


def include_folder(control, key: str) -> None:
    kept = [(k, name) for k, name in excluded_folders(control) if k != key]
    control.set_capture_setting(EXCLUDED_KEY, json.dumps([{"key": k, "label": name} for k, name in kept],
                                                         ensure_ascii=False) if kept else None)


def _is_excluded(keys: set[str], cwd: str) -> bool:
    if not keys or not cwd:
        return False
    try:
        chain = folder_chain(cwd)
    except (TypeError, ValueError):
        return False
    return any(hashlib.sha256(folder.encode("utf-8")).hexdigest() in keys for folder in chain)


def pause(control, until: datetime) -> None:
    """Pause every host until ``until`` (1 hour, today, or far away for "until I turn it on", R2 §9.3)."""
    control.set_capture_setting("capture.paused_until", until.astimezone(timezone.utc).isoformat())


def resume(control, roots: dict[str, Path]) -> None:
    """End a pause: what was said during it is never read (D13), so every known file continues from its end."""
    for host, root in roots.items():
        _skip_to_end(control, host, root)
    control.set_capture_setting("capture.paused_until", None)


def _skip_to_end(control, host: str, root: Path) -> None:
    for row in control.capture_files_of(host):
        if row.get("state") != "active":
            continue
        path = root / row["rel_path"]
        try:
            size = path.stat().st_size
        except OSError:
            continue
        control.save_capture_file({**row, "read_offset": _line_end_before(path, size), "last_assistant_offset": None,
                                   "size_seen": size})


def record_run(control, host: str, result: Collected) -> None:
    """The activity log gets counts only, no title (R2 §9.3)."""
    if result.skipped:
        return
    control.record(host="bio-ce-capture", connection_id=None, action="capture-run", outcome="ok",
                   detail={"host": host, "files": result.files, "said": result.said,
                           "candidates": result.candidates, "repeats": result.repeats, "excluded": result.excluded,
                           "dropped": sum(result.dropped.values())})


def _related(service: CaptureService, space, text: str) -> bool:
    """R7 needs a memory the correction is about: topic overlap 0.45 or more (R2 §5.4)."""
    try:
        similar = similar_memories(service.store, space, "", text, limit=1)
    except Exception:  # noqa: BLE001 - no related memory then
        return False
    return bool(similar) and similar[0].overlap >= RELATED


__all__ = ["BACKFILL_DAYS", "CONSENT_VERSION", "Collected", "EXCLUDED_KEY", "SECONDS", "collect_once", "exclude_folder",
           "excluded_folders", "include_folder", "pause", "record_run", "run_pass", "resume", "turn_off",
           "turn_off_and_clear", "turn_on", "upkeep"]
