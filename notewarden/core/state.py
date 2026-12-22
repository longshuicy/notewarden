"""NoteWarden's memory between runs. Metadata only: note ids, dates, flags. Never note text."""

from __future__ import annotations

import copy
import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import config
from .models import Detection
from .storage import file_lock, merge_changes, read_json, write_json


def now() -> datetime:
    return datetime.now(UTC)


class State:
    def __init__(self, path: Path | None = None):
        self.path = path or config.state_dir() / "state.json"
        self.data = read_json(self.path, {})
        self._base = copy.deepcopy(self.data)  # as loaded, to tell our changes from another process's
        for k, v in (("notes", {}), ("setup", {}), ("dismissed", [])):
            self.data.setdefault(k, v)

    def save(self) -> None:
        """Write our changes, keeping what other NoteWarden processes saved meanwhile (and pick those up)."""
        with file_lock(self.path):
            self.data = merge_changes(self._base, self.data, read_json(self.path, {}))
            write_json(self.path, self.data)
        self._base = copy.deepcopy(self.data)

    # ---- per-note metadata --------------------------------------------------

    def note(self, note_id: str) -> dict:
        return self.data["notes"].setdefault(note_id, {})

    def flag(self, note_id: str, det: Detection) -> None:
        self.note(note_id)["flag"] = {"types": det.types, "confidence": det.confidence, "source": det.source}

    def unflag(self, note_id: str) -> None:
        self.note(note_id).pop("flag", None)

    def flagged(self) -> dict[str, dict]:
        return {nid: d["flag"] for nid, d in self.data["notes"].items() if d.get("flag")}

    def mark_not_secret(self, note_id: str, modified: datetime) -> None:
        n = self.note(note_id)
        n.pop("flag", None)
        n["not_secret_at"] = modified.isoformat()

    def is_marked_not_secret(self, note_id: str, modified: datetime) -> bool:
        """'Not a secret' holds until the note is edited again."""
        v = self.data["notes"].get(note_id, {}).get("not_secret_at")
        return bool(v) and datetime.fromisoformat(v) >= modified

    def record_own_edit(self, note_id: str, modified: datetime) -> None:
        self.note(note_id)["own_edit"] = modified.isoformat()

    def is_own_edit(self, note_id: str, modified: datetime) -> bool:
        v = self.data["notes"].get(note_id, {}).get("own_edit")
        return bool(v) and datetime.fromisoformat(v) >= modified

    def seen(self, note_id: str, modified: datetime) -> None:
        self.note(note_id)["seen"] = modified.isoformat()

    def watched(self, note_id: str, modified: datetime) -> None:
        """The watcher finished this note as it was at `modified`; don't check it again until it changes."""
        self.note(note_id)["watched"] = modified.isoformat()

    def is_watched(self, note_id: str, modified: datetime) -> bool:
        v = self.data["notes"].get(note_id, {}).get("watched")
        return bool(v) and datetime.fromisoformat(v) >= modified

    # ---- suggestions the user dismissed ------------------------------------

    def dismiss(self, key: str) -> None:
        if key not in self.data["dismissed"]:
            self.data["dismissed"].append(key)

    def is_dismissed(self, key: str) -> bool:
        return key in self.data["dismissed"]

    # ---- watch / setup / backup / attachment test --------------------------

    @property
    def last_check(self) -> datetime | None:
        v = self.data.get("last_check")
        return datetime.fromisoformat(v) if v else None

    @last_check.setter
    def last_check(self, value: datetime) -> None:
        self.data["last_check"] = value.isoformat()

    def mark_step(self, step: str, status: str = "done") -> None:
        self.data["setup"][step] = status

    @property
    def backup(self) -> dict | None:
        return self.data.get("backup")

    @backup.setter
    def backup(self, value: dict) -> None:
        self.data["backup"] = value

    def backup_age_days(self) -> float | None:
        b = self.backup
        if not b or not b.get("verified"):
            return None
        return (now() - datetime.fromisoformat(b["date"])).total_seconds() / 86400

    @property
    def attachment_test(self) -> dict:
        return self.data.get("attachment_test", {})

    @attachment_test.setter
    def attachment_test(self, value: dict) -> None:
        self.data["attachment_test"] = value


@contextmanager
def write_lock(timeout_msg: str = "Another NoteWarden process is changing notes. Try again shortly.") -> Iterator[None]:
    """Only one process (CLI or watcher) may write to Notes at a time."""
    config.ensure_dirs()
    p = config.state_dir() / "write.lock"
    fd = os.open(p, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(timeout_msg) from None
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)
