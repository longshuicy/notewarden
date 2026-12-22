"""Mode 2: check new and changed notes and turn findings into suggestions.

Never changes a note. It only adds proposals, which the user approves in the menu bar or CLI.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from ..core import guard, organize, titles
from ..core import vision as pictures
from ..core.config import Config
from ..core.models import Note, NotesBackend, NotesError
from ..core.ollama import Ollama
from ..core.proposals import Proposal, Proposals
from ..core.state import State, now
from ..core.text import html_to_text

NEW_FOLDER_AFTER = 10  # unfiled notes before suggesting a new folder

NEW_FOLDER_PROMPT = """These notes don't fit any existing folder. Suggest ONE short folder name that
would fit most of them, and where it belongs (a top-level name, or "Parent/Child" using an existing
top-level folder). Answer with JSON only.

EXISTING FOLDERS:
{folders}

NOTE TITLES:
{titles}
"""

NEW_FOLDER_SCHEMA = {"type": "object", "properties": {"folder": {"type": "string"},
                                                      "confidence": {"type": "string",
                                                                     "enum": ["low", "medium", "high"]}},
                     "required": ["folder", "confidence"]}


RETRY_UNREADABLE = timedelta(hours=1)  # keep retrying a changed note that can't be read for this long


@dataclass
class CheckResult:
    changed: int = 0
    checked: int = 0
    new_secrets: list[str] = field(default_factory=list)  # redacted titles
    new_suggestions: int = 0
    skipped_settling: int = 0
    new_manual_titles: int = 0  # notes that need a title you add yourself
    picture_secrets: list[str] = field(default_factory=list)  # redacted titles of notes whose picture shows a secret


def check_once(backend: NotesBackend, llm: Ollama, cfg: Config, state: State, props: Proposals,
               at: datetime | None = None, vision: Ollama | None = None,
               on_note: Callable[[CheckResult], None] | None = None) -> CheckResult:
    """`on_note` gets the result so far after each note (already saved)."""
    at = at or now()
    res = CheckResult()
    since = state.last_check
    if since is None:
        # First run after setup: start from now. Setup already handled existing notes.
        state.last_check = at
        state.save()
        return res

    structure = organize.load_structure()
    cutoff = at - timedelta(minutes=cfg.watch_settle_minutes)
    next_check = at
    before = {p.id for p in props.pending()}
    if vision is None:
        vision = pictures.picture_reader(cfg)

    changed = backend.list_notes(since=since)
    if n := getattr(backend, "unreadable_folders", 0):
        print(f"{n} folder(s) skipped: Notes couldn't open them.", flush=True)
    # Newest first: a note you just added doesn't wait behind a backlog.
    changed.sort(key=lambda m: m.modified, reverse=True)
    todo = []
    for meta in changed:
        res.changed += 1
        if state.is_own_edit(meta.id, meta.modified) or state.is_watched(meta.id, meta.modified):
            continue
        if meta.modified > cutoff:  # still being edited; look again next time
            res.skipped_settling += 1
            next_check = min(next_check, meta.modified - timedelta(seconds=1))
            continue
        if meta.locked or any(meta.folder == f or meta.folder.startswith(f + "/") for f in cfg.exclude_folders):
            continue
        todo.append(meta)
    if todo:
        print(f"{at:%Y-%m-%d %H:%M} UTC: checking {len(todo)} new or changed note(s).", flush=True)

    ctx = _Check(backend, llm, vision, cfg, state, props, res, structure)
    for meta in todo:
        try:
            note = backend.get_note(meta.id)
        except NotesError:  # deleted or moved since the list was read, or Notes can't open it right now
            if at - meta.modified < RETRY_UNREADABLE:
                next_check = min(next_check, meta.modified - timedelta(seconds=1))
            continue
        if state.is_own_edit(note.id, note.modified):  # you approved a change to it during this check
            continue
        if ctx.check(note):
            state.watched(note.id, note.modified)
        # Save after every note: suggestions show up right away, and a check that stops part way
        # carries on where it was.
        state.save()
        props.save()
        res.new_suggestions = len({p.id for p in props.pending()} - before)
        if on_note:
            on_note(res)

    state.last_check = next_check
    state.save()
    props.save()
    res.new_suggestions = len({p.id for p in props.pending()} - before)
    return res


@dataclass
class _Check:
    """What one check needs to look at a note."""

    backend: NotesBackend
    llm: Ollama
    vision: Ollama | None
    cfg: Config
    state: State
    props: Proposals
    res: CheckResult
    structure: organize.Structure
    examples: dict | None = None  # titles already filed per folder; loaded once, only if needed

    def check(self, note: Note) -> bool:
        """Look at one note and add suggestions. False if the model gave no usable answer."""
        llm, cfg, state, props, res = self.llm, self.cfg, self.state, self.props, self.res
        if not titles.needs_title(note):
            for p in props.pending("manual_title"):
                if p.note_id == note.id:
                    p.status = "applied"  # you added the title
        has_pictures = self.vision is not None and bool(pictures.readable_images(note.body))
        if not html_to_text(note.body).strip() and not has_pictures:
            return True
        res.checked += 1

        was_flagged = note.id in state.flagged()
        det = guard.scan_note(note, llm, cfg.model_check)
        if det.source == "unchecked":
            return False  # no suggestions for this note this round
        if guard.record(note, det, state, props):
            if not was_flagged:
                res.new_secrets.append(note.title)
            return True  # no filing/title suggestions for a note that still holds a secret
        state.seen(note.id, note.modified)
        if note.shared:
            return True

        # A note that is mostly pictures: read them once, for both the folder and the title.
        extra = ""
        if has_pictures and pictures.mostly_pictures(note.body):
            reading = pictures.read_pictures(note.body, self.vision, llm, cfg.model_check)
            if reading.has_secret:
                res.picture_secrets.append(note.title)
                return True  # never build anything from a picture that may show a secret
            extra = reading.text

        structure = self.structure
        if structure.accepted and structure.folders and not structure.is_kept(note.folder):
            if self.examples is None:
                self.examples = organize.folder_examples(self.backend.list_notes(), structure)
            folder, _ = organize.suggest_move(note, structure, llm, cfg, state, props, examples=self.examples,
                                              extra_text=extra)
            if folder is None:
                _track_unfiled(note.id, note.title, structure, llm, state, props)
        if titles.needs_title(note) and not any(p.note_id == note.id for p in props.pending("manual_title")):
            _suggest_title(note, self.backend, llm, extra, cfg, state, props, res)
        return True


def _suggest_title(note, backend: NotesBackend, llm: Ollama, extra: str, cfg: Config, state: State,
                   props: Proposals, res: CheckResult) -> None:
    """`extra`: what was read from the note's pictures (already secret-checked), or ""."""
    unsafe = titles.unsafe_types(note, backend, state)
    if unsafe:
        if titles.propose_manual_title(note, unsafe, llm, state, props, extra):
            res.new_manual_titles += 1
    else:
        titles.propose_one(note, llm, state, props, extra)


def _track_unfiled(note_id: str, title: str, structure, llm: Ollama, state: State, props: Proposals) -> None:
    unfiled = state.data.setdefault("unfiled", {})
    unfiled[note_id] = title
    if len(unfiled) < NEW_FOLDER_AFTER:
        return
    from ..core.redact import redact_title

    res = llm.json(NEW_FOLDER_PROMPT.format(
        folders="\n".join(f"- {f}" for f in structure.folders),
        titles="\n".join(f"- {redact_title(t, 60)}" for t in list(unfiled.values())[:40])), NEW_FOLDER_SCHEMA)
    name = str(res.get("folder", "")).strip(" /")
    if name and name not in structure.folders and res.get("confidence") != "low" and name.count("/") <= 1:
        p = Proposal(kind="new_folder", note_id="-", title=f"New folder: {name}", folder="",
                     confidence=res.get("confidence", "medium"),
                     detail={"to": name, "notes": list(unfiled.keys())})
        if not state.is_dismissed(p.key):
            props.add(p)
    state.data["unfiled"] = {}
