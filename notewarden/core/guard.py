"""Part 1 logic: scan notes for secrets, and move approved ones into KeePassXC.

Shared by the setup wizard, the review screen, the watcher and the menu bar.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from . import keepass
from .config import Config
from .models import Detection, Note, NotesBackend
from .ollama import Ollama
from .proposals import Proposal, Proposals, log_undo, new_batch_id, undo_entries, write_json_log
from .redact import redact_title
from .secrets import detect, extract_fields
from .state import State
from .text import html_to_text, para


@dataclass
class ScanReport:
    scanned: int = 0
    flagged: int = 0
    locked: int = 0
    shared: int = 0
    empty: int = 0
    excluded: int = 0
    unchecked: int = 0  # model gave no usable answer; retried on the next scan
    already: int = 0  # scanned in an earlier run and unchanged since
    by_confidence: dict = field(default_factory=lambda: {"high": 0, "medium": 0, "low": 0})
    by_type: dict = field(default_factory=dict)


def skip_reason(note: Note, cfg: Config) -> str | None:
    if note.locked:
        return "locked"
    if any(note.folder == f or note.folder.startswith(f + "/") for f in cfg.exclude_folders):
        return "excluded"
    return None


def scan_note(note: Note, llm: Ollama | None, model_check: str = "likely") -> Detection:
    text = f"{note.title}\n{html_to_text(note.body)}"
    return detect(text, llm, model_check)


SAVE_EVERY = 25


def already_scanned(state: State, note_id: str, modified, model_check: str) -> bool:
    """True if an earlier scan finished this note at this modification date (with at least this coverage)."""
    s = state.data["notes"].get(note_id, {}).get("scanned")
    return bool(s) and s.get("at") == modified.isoformat() and (s.get("mode") == "all" or model_check == "likely")


def mark_scanned(state: State, note: Note, model_check: str) -> None:
    state.note(note.id)["scanned"] = {"at": note.modified.isoformat(), "mode": model_check}


def record(note: Note, det: Detection, state: State, props: Proposals) -> bool:
    """Store a detection: flag in state + a pending 'secret' proposal. Returns True if flagged."""
    if det.source == "unchecked":  # no answer: keep whatever we knew before
        return note.id in state.flagged()
    if not det.has_secret or state.is_marked_not_secret(note.id, note.modified):
        state.unflag(note.id)
        props.drop_for_note(note.id, ("secret",))
        return False
    state.flag(note.id, det)
    props.add(Proposal(kind="secret", note_id=note.id, title=note.title, folder=note.folder,
                       confidence=det.confidence, detail={"types": det.types, "source": det.source}))
    return True


def scan(notes: Iterable[Note], llm: Ollama | None, cfg: Config, state: State, props: Proposals,
         progress: Callable[[int], None] | None = None) -> ScanReport:
    """Scan notes. Progress is saved every few notes, so an interrupted scan resumes where it stopped."""
    rep = ScanReport()
    try:
        for i, note in enumerate(notes, 1):
            if progress:
                progress(i)
            why = skip_reason(note, cfg)
            if why == "locked":
                rep.locked += 1
                continue
            if why == "excluded":
                rep.excluded += 1
                continue
            if note.shared:
                rep.shared += 1  # still scanned: shared notes can leak too; just never modified
            if not html_to_text(note.body).strip():
                rep.empty += 1
                mark_scanned(state, note, cfg.model_check)
                continue
            rep.scanned += 1
            det = scan_note(note, llm, cfg.model_check)
            if det.source == "unchecked":
                rep.unchecked += 1
            elif record(note, det, state, props):
                mark_scanned(state, note, cfg.model_check)
                rep.flagged += 1
                rep.by_confidence[det.confidence] = rep.by_confidence.get(det.confidence, 0) + 1
                for t in det.types:
                    rep.by_type[t] = rep.by_type.get(t, 0) + 1
            else:
                mark_scanned(state, note, cfg.model_check)
            state.seen(note.id, note.modified)
            if i % SAVE_EVERY == 0:
                state.save()
                props.save()
    finally:
        state.save()
        props.save()
    return rep


# ---- moving to KeePassXC ---------------------------------------------------------


@dataclass
class MoveResult:
    moved: list[tuple[str, str]] = field(default_factory=list)  # (redacted title, entry path)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (redacted title, reason)
    batch: str = ""


def stub_html(entry_path: str) -> str:
    return para(f"🔐 Moved to KeePassXC: {entry_path}")


def move_to_keepass(
    proposals: list[Proposal], backend: NotesBackend, cfg: Config, state: State, props: Proposals,
    password: str, llm: Ollama | None = None, db: Path | None = None,
    after_move: str | None = None, on_note: Callable[[], None] | None = None,
) -> MoveResult:
    """Approved 'secret' proposals -> KeePassXC entries -> verify -> replace or trash originals.

    after_move overrides cfg.after_move; on_note is called once per note read (for progress).
    """
    db = db or Path(cfg.keepass_db).expanduser()
    after_move = after_move or cfg.after_move
    res = MoveResult(batch=new_batch_id())
    specs, notes = [], []
    for p in proposals:
        if on_note:
            on_note()
        try:
            note = backend.get_note(p.note_id)
        except Exception:
            p.status, p.error = "failed", "note not found"
            res.skipped.append(("(note)", "not found in Notes any more"))
            continue
        title = redact_title(note.title)
        if note.locked:
            res.skipped.append((title, "locked"))
            continue
        if note.shared:
            res.skipped.append((title, "shared with others — move it by hand"))
            continue
        # The note's CURRENT full text is moved, even if it was edited after the scan.
        text = html_to_text(note.body)
        fields = extract_fields(text, llm) if llm else {}
        group = [cfg.keepass_group] + [x for x in note.folder.split("/") if x]
        specs.append(keepass.EntrySpec(title=note.title or "Untitled note", notes=text, group=group, **fields))
        notes.append((p, note))
    if not specs:
        return res

    # Raises on wrong password or failed verification -> originals untouched.
    paths = keepass.add_entries(db, password, specs, cfg.keepass_keyfile or None)

    for (p, note), path in zip(notes, paths, strict=True):
        title = redact_title(note.title)
        try:
            if after_move == "delete":
                backend.trash_note(note.id)
                action = "moved to Recently Deleted"
            else:
                meta = backend.set_body(note.id, stub_html(path))
                state.record_own_edit(note.id, meta.modified)
                action = "body replaced"
        except Exception as e:  # entry is safe in KeePassXC; report and continue
            p.status, p.error = "failed", str(e)[:200]
            res.skipped.append((title, f"saved in KeePassXC as {path}, but Notes refused the change: {e}"))
            continue
        state.unflag(note.id)
        p.status, p.batch = "applied", res.batch
        log_undo(res.batch, {"kind": "secret", "note_id": note.id, "entry": path, "action": action})
        write_json_log("notewarden.log", {"action": "secret moved", "title": title, "entry": path,
                                          "note": action})
        res.moved.append((title, path))
    state.save()
    props.save()
    return res


STUB_PREFIX = "🔐 Moved to KeePassXC:"


def moved_stub_ids() -> list[str]:
    """Notes whose body was replaced by a stub and that haven't been trashed since (from the undo log)."""
    replaced, trashed = {}, set()
    for r in undo_entries():
        if r.get("kind") != "secret":
            continue
        if r.get("action") == "body replaced":
            replaced[r["note_id"]] = r.get("entry", "")
        elif r.get("action") == "moved to Recently Deleted":
            trashed.add(r["note_id"])
    return [nid for nid in replaced if nid not in trashed]


def trash_moved_stubs(backend: NotesBackend, state: State, ids: list[str] | None = None,
                      progress=None) -> MoveResult:
    """Send stub notes ("🔐 Moved to KeePassXC: …") to Recently Deleted.

    A note is only trashed if it still holds nothing but the stub: if you added text since, it is kept.
    """
    res = MoveResult(batch=new_batch_id())
    for i, nid in enumerate(ids if ids is not None else moved_stub_ids(), 1):
        if progress:
            progress(i)
        try:
            note = backend.get_note(nid)
        except Exception:
            res.skipped.append(("(note)", "already gone"))
            continue
        title = redact_title(note.title)
        text = html_to_text(note.body).strip()
        if not text.startswith(STUB_PREFIX) or "\n" in text:
            res.skipped.append((title, "edited since the move; kept"))
            continue
        try:
            backend.trash_note(nid)
        except Exception as e:
            res.skipped.append((title, f"Notes refused: {e}"))
            continue
        entry = text[len(STUB_PREFIX):].strip()
        log_undo(res.batch, {"kind": "secret", "note_id": nid, "entry": entry, "action": "moved to Recently Deleted"})
        write_json_log("notewarden.log", {"action": "stub trashed", "title": title, "entry": entry})
        res.moved.append((title, entry))
    state.save()
    return res
