"""Plain data types shared by the Notes bridge, the fake used in tests, and everything else."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


@dataclass
class Folder:
    id: str
    name: str
    path: str  # "Parent/Child", without the account name
    account: str
    count: int = 0
    shared: bool = False


@dataclass
class NoteMeta:
    id: str
    title: str
    folder: str  # folder path
    account: str
    created: datetime
    modified: datetime
    locked: bool = False
    shared: bool = False


@dataclass
class Note(NoteMeta):
    body: str = ""  # HTML as Notes returns it


@dataclass
class Attachment:
    id: str
    name: str
    kind: str = "other"  # image | pdf | scan | drawing | audio | other


@dataclass
class NotesError(Exception):
    message: str

    def __str__(self) -> str:
        return self.message


class NotesNotAllowed(NotesError):
    """macOS doesn't let this program control Notes. Says nothing about any note, so nothing may be concluded."""


class NotesBackend(Protocol):
    """Everything NoteWarden is allowed to do with Notes. Implemented by
    notes_bridge.AppleNotes (real) and tests.fake_notes.FakeNotes."""

    def accounts(self) -> list[str]: ...

    def folders(self) -> list[Folder]: ...

    def list_notes(self, since: datetime | None = None) -> list[NoteMeta]: ...

    def get_note(self, note_id: str) -> Note: ...

    def iter_notes(self, ids: Iterable[str] | None = None) -> Iterator[Note]:
        """Notes with bodies. Locked notes are yielded with an empty body."""
        ...

    def attachments(self, note_id: str) -> list[Attachment]: ...

    def ensure_folder(self, path: str, account: str | None = None) -> Folder: ...

    def move_note(self, note_id: str, folder_path: str) -> NoteMeta: ...

    def move_notes(self, moves: list[tuple[str, str]]) -> list[NoteMeta | str]:
        """Move several notes at once: [(note id, folder path)] -> a NoteMeta, or an error message, each."""
        ...

    def set_body(self, note_id: str, html: str) -> NoteMeta: ...

    def create_note(self, folder_path: str, html: str, account: str | None = None) -> NoteMeta: ...

    def trash_note(self, note_id: str) -> None:
        """Move to Recently Deleted. Never deletes permanently."""
        ...


@dataclass
class Detection:
    """Result of a secret scan. Never contains the secret itself."""

    has_secret: bool
    types: list[str] = field(default_factory=list)
    confidence: str = "low"  # low | medium | high
    source: str = ""  # gitleaks | llm | gitleaks+llm
