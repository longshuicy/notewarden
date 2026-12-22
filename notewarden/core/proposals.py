"""Pending suggestions and the undo log.

Every change NoteWarden makes starts here as a proposal. Stored text (titles, proposed titles)
is redacted; a proposal whose payload would need a secret to be stored is never created.
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import config
from .redact import redact, redact_title
from .state import now
from .storage import append_line, file_lock, read_json, write_json

KINDS = ("secret", "move", "title", "manual_title", "new_folder")


@dataclass
class Proposal:
    kind: str  # secret | move | title | manual_title (you add it yourself) | new_folder
    note_id: str
    title: str  # redacted note title, for display
    folder: str  # current folder
    confidence: str = "medium"
    detail: dict = field(default_factory=dict)  # kind-specific, redacted
    status: str = "pending"  # pending | applied | rejected | failed
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    created: str = field(default_factory=lambda: now().isoformat())
    batch: str = ""
    error: str = ""

    @property
    def key(self) -> str:
        """Identifies 'the same suggestion' so dismissed ones are not suggested again."""
        target = self.detail.get("to") or self.detail.get("title") or ",".join(self.detail.get("types", []))
        return f"{self.kind}:{self.note_id}:{target}"


class Proposals:
    def __init__(self, path: Path | None = None):
        self.path = path or config.state_dir() / "proposals.json"
        self.items = [Proposal(**d) for d in read_json(self.path, [])]
        self._base = {p.id: asdict(p) for p in self.items}  # as loaded

    def save(self) -> None:
        """Write our changes, keeping what other NoteWarden processes saved meanwhile (and pick those up)."""
        with file_lock(self.path):
            self._merge({d["id"]: d for d in read_json(self.path, [])})
            # Keep pending ones plus the last 500 finished ones for the log view.
            done = [p for p in self.items if p.status != "pending"][-500:]
            pending = [p for p in self.items if p.status == "pending"]
            self.items = done + pending
            write_json(self.path, [asdict(p) for p in self.items])
        self._base = {p.id: asdict(p) for p in self.items}

    def _merge(self, disk: dict[str, dict]) -> None:
        """Bring in other processes' changes. An answer (approved, dismissed…) always beats "pending".

        Our Proposal objects are updated in place: callers keep references to them across saves.
        """
        base, ours = self._base, {p.id for p in self.items}
        answered = {(d["kind"], d["note_id"]) for i, d in disk.items()
                    if d["status"] != "pending" and base.get(i, {}).get("status") == "pending"}
        items = []
        for p in self.items:
            was, now_ = base.get(p.id), disk.get(p.id)
            changed = asdict(p) != was
            if was is None:
                if p.status == "pending" and (p.kind, p.note_id) in answered:
                    continue  # you answered the one this would replace
            elif now_ is None:
                if not changed:
                    continue  # removed by the other process
            elif not changed or (p.status == was["status"] == "pending" != now_["status"]):
                vars(p).update(now_)
            items.append(p)
        waiting = {(p.kind, p.note_id) for p in items if p.status == "pending"}
        for i, d in disk.items():
            if i in ours or d == base.get(i):  # already handled, or we removed it
                continue
            if d["status"] != "pending" or (d["kind"], d["note_id"]) not in waiting:
                items.append(Proposal(**d))
        self.items = items

    def add(self, p: Proposal) -> Proposal | None:
        p.title = redact_title(p.title)
        for k in ("title", "to"):
            if k in p.detail and redact(p.detail[k]) != p.detail[k]:
                return None  # would store something that looks like a secret
        # One pending proposal per (kind, note): replace an older one.
        self.items = [q for q in self.items if not (q.status == "pending" and q.kind == p.kind
                                                     and q.note_id == p.note_id)]
        self.items.append(p)
        return p

    def pending(self, kind: str | None = None) -> list[Proposal]:
        return [p for p in self.items if p.status == "pending" and (kind is None or p.kind == kind)]

    def get(self, pid: str) -> Proposal:
        return next(p for p in self.items if p.id == pid)

    def drop_for_note(self, note_id: str, kinds: tuple[str, ...] = KINDS) -> None:
        self.items = [p for p in self.items if not (p.status == "pending" and p.note_id == note_id
                                                     and p.kind in kinds)]


def new_batch_id() -> str:
    return now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]


def text_hash(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def undo_path() -> Path:
    return config.state_dir() / "undo.jsonl"


def log_undo(batch: str, entry: dict) -> None:
    append_line(undo_path(), {"batch": batch, "at": now().isoformat(), **entry})


def undo_entries(batch: str | None = None) -> list[dict]:
    p = undo_path()
    if not p.exists():
        return []
    import json

    rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()]
    return [r for r in rows if batch is None or r["batch"] == batch]


def batches() -> list[dict]:
    """Summary of undoable batches, newest first."""
    out: dict[str, dict] = {}
    for r in undo_entries():
        b = out.setdefault(r["batch"], {"batch": r["batch"], "at": r["at"], "count": 0, "kinds": set(),
                                        "undone": False})
        if r.get("undone"):
            b["undone"] = True
        else:
            b["count"] += 1
            b["kinds"].add(r["kind"])
    res = sorted(out.values(), key=lambda b: b["at"], reverse=True)
    for b in res:
        b["kinds"] = sorted(b["kinds"])
    return res


def mark_undone(batch: str) -> None:
    append_line(undo_path(), {"batch": batch, "at": now().isoformat(), "kind": "-", "undone": True})


def write_json_log(name: str, entry: dict) -> None:
    """Human log: redacted titles and actions only."""
    append_line(config.state_dir() / name, {"at": now().isoformat(), **entry})


__all__ = ["Proposal", "Proposals", "new_batch_id", "text_hash", "log_undo", "undo_entries", "batches",
           "mark_undone", "write_json_log", "write_json"]
