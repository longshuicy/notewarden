"""In-memory stand-in for Apple Notes, loaded from tests/fixtures/notes.json."""

from __future__ import annotations

import copy
import itertools
import json
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

from notewarden.core.models import Attachment, Folder, Note, NoteMeta, NotesError
from notewarden.core.notes_bridge import RECENTLY_DELETED, _kind
from notewarden.core.text import first_line

FIXTURES = Path(__file__).parent / "fixtures" / "notes.json"


class FakeNotes:
    def __init__(self, data: dict):
        self.accounts_ = list(data["accounts"])
        self.folder_paths = list(data["folders"])
        self.notes: dict[str, dict] = {}
        for n in data["notes"]:
            n = copy.deepcopy(n)
            n.setdefault("account", self.accounts_[0])
            n.setdefault("locked", False)
            n.setdefault("shared", False)
            n.setdefault("attachments", [])
            n.setdefault("created", n["modified"])
            self.notes[n["id"]] = n
        self._ids = itertools.count(1000)
        self.clock = datetime(2026, 12, 1, tzinfo=UTC)
        self.writes: list[tuple] = []  # (op, note_id, ...) for assertions

    @classmethod
    def from_fixtures(cls) -> FakeNotes:
        return cls(json.loads(FIXTURES.read_text()))

    def _tick(self) -> datetime:
        self.clock += timedelta(minutes=1)
        return self.clock

    def _meta(self, n: dict) -> NoteMeta:
        return NoteMeta(
            id=n["id"], title=first_line(n["body"]), folder=n["folder"], account=n["account"],
            created=datetime.fromisoformat(n["created"]) if isinstance(n["created"], str) else n["created"],
            modified=datetime.fromisoformat(n["modified"]) if isinstance(n["modified"], str) else n["modified"],
            locked=n["locked"], shared=n["shared"],
        )

    def _note(self, n: dict) -> Note:
        return Note(**vars(self._meta(n)), body="" if n["locked"] else n["body"])

    def _get(self, note_id: str) -> dict:
        if note_id not in self.notes:
            raise NotesError("note not found")
        return self.notes[note_id]

    # reading
    def accounts(self) -> list[str]:
        return list(self.accounts_)

    def folders(self) -> list[Folder]:
        return [
            Folder(id=f"f:{p}", name=p.split("/")[-1], path=p, account=self.accounts_[0],
                   count=sum(1 for n in self.notes.values() if n["folder"] == p))
            for p in self.folder_paths
        ]

    def list_notes(self, since: datetime | None = None) -> list[NoteMeta]:
        out = []
        for n in self.notes.values():
            if n["folder"] == RECENTLY_DELETED:
                continue
            m = self._meta(n)
            if since and m.modified <= since:
                continue
            out.append(m)
        return out

    def get_note(self, note_id: str) -> Note:
        return self._note(self._get(note_id))

    def iter_notes(self, ids: Iterable[str] | None = None) -> Iterator[Note]:
        wanted = set(ids) if ids is not None else None
        for n in list(self.notes.values()):
            if n["folder"] == RECENTLY_DELETED:
                continue
            if wanted is None or n["id"] in wanted:
                yield self._note(n)

    def attachments(self, note_id: str) -> list[Attachment]:
        return [Attachment(id=a["id"], name=a["name"], kind=_kind(a["name"]))
                for a in self._get(note_id)["attachments"]]

    # writing
    def ensure_folder(self, path: str, account: str | None = None) -> Folder:
        parts = path.split("/")
        for i in range(1, len(parts) + 1):
            p = "/".join(parts[:i])
            if p not in self.folder_paths:
                self.folder_paths.append(p)
                self.writes.append(("ensure_folder", p))
        return next(f for f in self.folders() if f.path == path)

    def move_note(self, note_id: str, folder_path: str) -> NoteMeta:
        n = self._get(note_id)
        if n["shared"]:
            raise NotesError("refusing to move a shared note")
        if folder_path not in self.folder_paths:
            raise NotesError("target folder does not exist")
        n["folder"] = folder_path
        n["modified"] = self._tick()
        self.writes.append(("move", note_id, folder_path))
        return self._meta(n)

    def move_notes(self, moves: list[tuple[str, str]]) -> list[NoteMeta | str]:
        self.calls = getattr(self, "calls", 0) + 1
        out: list[NoteMeta | str] = []
        for nid, path in moves:
            try:
                out.append(self.move_note(nid, path))
            except NotesError as e:
                out.append(str(e))
        return out

    def set_body(self, note_id: str, html: str) -> NoteMeta:
        n = self._get(note_id)
        if n["shared"] or n["locked"]:
            raise NotesError("refusing to change a shared or locked note")
        n["body"] = html
        n["modified"] = self._tick()
        self.writes.append(("set_body", note_id))
        return self._meta(n)

    def create_note(self, folder_path: str, html: str, account: str | None = None) -> NoteMeta:
        nid = f"n{next(self._ids)}"
        now = self._tick()
        self.notes[nid] = {"id": nid, "folder": folder_path, "body": html, "modified": now, "created": now,
                           "account": account or self.accounts_[0], "locked": False, "shared": False,
                           "attachments": []}
        self.writes.append(("create", nid, folder_path))
        return self._meta(self.notes[nid])

    def trash_note(self, note_id: str) -> None:
        n = self._get(note_id)
        if n["folder"] == RECENTLY_DELETED:
            raise NotesError("note is already in Recently Deleted")
        n["folder"] = RECENTLY_DELETED
        self.writes.append(("trash", note_id))

    # test helper: simulate the user editing a note
    def user_edit(self, note_id: str, html: str, when: datetime) -> None:
        n = self._get(note_id)
        n["body"], n["modified"] = html, when
