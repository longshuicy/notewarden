"""Titles for untitled notes, and the attachment-safety rules for rewriting a note."""

from __future__ import annotations

import re
from collections.abc import Iterable

from .config import Config
from .models import Note, NoteMeta, NotesBackend, NotesError, NotesNotAllowed
from .ollama import Ollama, OllamaError
from .proposals import Proposal, Proposals, log_undo, new_batch_id, text_hash
from .redact import redact
from .state import State
from .text import first_line, heading, html_to_text

GENERIC = {"new note", "untitled", "note", "notes", "todo", "to do", "misc", "stuff", "temp", "test"}

TITLE_PROMPT = """Write a short, specific title (2 to 6 words) for this note, in the note's language.
No quotes, no emoji, no trailing period. Never include passwords, codes, or numbers that look secret.
Answer with JSON only.

NOTE:
<<<
{text}
>>>"""

TITLE_SCHEMA = {"type": "object", "properties": {"title": {"type": "string"},
                                                 "confidence": {"type": "string",
                                                                "enum": ["low", "medium", "high"]}},
                "required": ["title", "confidence"]}

# Content types the attachment test checks, and how to spot them in a note.
CONTENT_TYPES = ("formatting", "link", "table", "image", "checklist", "scan", "drawing", "pdf")


def weak_title(title: str | None) -> bool:
    """The title alone says the note needs a better one (no body needed)."""
    t = (title or "").strip()
    if not t or t.lower() in GENERIC:
        return True
    if len(t) <= 2 or re.fullmatch(r"[\d\s/.:\-]+", t):  # "12/5", "3"
        return True
    return bool(re.fullmatch(r"https?://\S+", t))


def needs_title(note: Note) -> bool:
    if weak_title(note.title):
        return True
    # Note starts with an attachment: Notes uses the next text line (or nothing) as the title.
    return bool(re.match(r"\s*(<div>)?\s*<(img|object)", note.body or "", re.I))


def content_types(note: Note, attachment_kinds: Iterable[str]) -> set[str]:
    body = note.body or ""
    found = {k if k in CONTENT_TYPES else "other" for k in attachment_kinds}
    if re.search(r"<(b|i|u|h[1-6])\b", body, re.I):
        found.add("formatting")
    if "<a " in body.lower():
        found.add("link")
    if "<table" in body.lower():
        found.add("table")
    if "<img" in body.lower() or "<object" in body.lower():
        found.add("image")
    # Scripts cannot tell a checklist from a bullet list, so any list counts as a possible checklist.
    if re.search(r"<(ul|ol)\b", body, re.I):
        found.add("checklist")
    return found


def unsafe_types(note: Note, backend: NotesBackend, state: State) -> set[str]:
    """Content types in this note that did NOT pass the attachment test (or weren't tested)."""
    results = state.attachment_test.get("results", {})
    kinds = [a.kind for a in backend.attachments(note.id)] if "<" in (note.body or "") else []
    return {t for t in content_types(note, kinds) if results.get(t) != "pass"}


def propose_title(note: Note, llm: Ollama, extra_text: str = "") -> tuple[str, str] | None:
    """`extra_text`: what was read from the note's pictures (already secret-checked)."""
    text = html_to_text(note.body)
    if extra_text:
        text = (text + "\n\nTEXT AND CONTENT OF THE PICTURES IN THIS NOTE:\n" + extra_text).strip()
    text = redact(text)[:3000]
    if not text.strip():
        return None
    res = llm.json(TITLE_PROMPT.format(text=text), TITLE_SCHEMA)
    title = re.sub(r"\s+", " ", str(res.get("title", ""))).strip(" .\"'")
    if not title or len(title) > 80 or redact(title) != title:
        return None
    return title, res.get("confidence", "medium")


def propose_titles(notes: Iterable[Note], backend: NotesBackend, llm: Ollama, cfg: Config, state: State,
                   props: Proposals, progress=None) -> tuple[int, int]:
    """Returns (proposals made, notes skipped for attachment safety)."""
    made = skipped = 0
    for i, note in enumerate(notes, 1):
        if progress:
            progress(i)
        if note.locked or note.shared or note.id in state.flagged() or not needs_title(note):
            continue
        if any(note.folder == f or note.folder.startswith(f + "/") for f in cfg.exclude_folders):
            continue
        if unsafe_types(note, backend, state):
            skipped += 1
            continue
        if propose_one(note, llm, state, props):
            made += 1
    props.save()
    return made, skipped


def propose_one(note: Note, llm: Ollama, state: State, props: Proposals, extra_text: str = "") -> bool:
    r = propose_title(note, llm, extra_text)
    if not r:
        return False
    p = Proposal(kind="title", note_id=note.id, title=note.title, folder=note.folder, confidence=r[1],
                 detail={"title": r[0], "from_pictures": bool(extra_text)})
    return not state.is_dismissed(p.key) and props.add(p) is not None


REASON_WORDS = {"formatting": "formatting", "link": "links", "table": "a table", "image": "an image",
                "checklist": "a list or checklist", "scan": "a scan", "drawing": "a drawing", "pdf": "a PDF",
                "other": "an attachment"}


def reasons_text(types: Iterable[str]) -> str:
    words = [REASON_WORDS.get(t, t) for t in sorted(types)]
    return ", ".join(words[:-1]) + (" and " if len(words) > 1 else "") + words[-1] if words else ""


def propose_manual_title(note: Note, unsafe: set[str], llm: Ollama, state: State, props: Proposals,
                         extra_text: str = "") -> Proposal | None:
    """A title NoteWarden can't add safely (the note has content a rewrite could damage): you add it yourself.

    Made even when no title could be suggested, so you still get the reminder.
    """
    try:
        r = propose_title(note, llm, extra_text)
    except OllamaError:
        r = None
    p = Proposal(kind="manual_title", note_id=note.id, title=note.title, folder=note.folder,
                 confidence=r[1] if r else "low",
                 detail={"title": r[0] if r else "", "reasons": sorted(unsafe), "from_pictures": bool(extra_text)})
    if state.is_dismissed(f"manual_title:{note.id}:") or state.is_dismissed(p.key):
        return None
    return props.add(p)


def settle_manual_titles(backend: NotesBackend, props: Proposals) -> int:
    """Mark reminders done when the note now has a title (you added one) or is gone."""
    done = 0
    for p in props.pending("manual_title"):
        try:
            note = backend.get_note(p.note_id)
        except NotesNotAllowed:
            raise
        except NotesError as e:
            if str(e) == "note not found":
                p.status, p.error = "rejected", "note no longer exists"
            continue  # anything else (Notes busy, folder unreadable…): keep the reminder
        if not needs_title(note):
            p.status = "applied"
            done += 1
    return done


def prepend_line(backend: NotesBackend, note_id: str, line_html: str) -> NoteMeta:
    note = backend.get_note(note_id)
    return backend.set_body(note_id, line_html + (note.body or ""))


def remove_title_line(backend: NotesBackend, note_id: str, line_hash: str) -> NoteMeta | None:
    """Remove the first line only if it is still exactly what NoteWarden added."""
    note = backend.get_note(note_id)
    if text_hash(first_line(note.body)) != line_hash:
        return None
    body = note.body
    m = re.match(r"\s*<div>.*?</div>", body, re.S)
    if not m:
        return None
    return backend.set_body(note_id, body[m.end():])


def apply_titles(proposals: list[Proposal], backend: NotesBackend, state: State, props: Proposals,
                 progress=None) -> tuple[str, int]:
    """Add approved titles. `progress(n)` after each note; saves every 25 so a stop keeps what's done."""
    batch, done = new_batch_id(), 0
    for i, p in enumerate(proposals, 1):
        if progress:
            progress(i)
        if i % 25 == 0:
            state.save()
            props.save()
        try:
            note = backend.get_note(p.note_id)
            if unsafe_types(note, backend, state):
                raise RuntimeError("note now has content that could be damaged by a rewrite")
            title = p.detail["title"]
            meta = prepend_line(backend, p.note_id, heading(title))
        except NotesNotAllowed:
            raise  # stop: every suggestion stays waiting
        except Exception as e:
            p.status, p.error = "failed", str(e)[:200]
            continue
        state.record_own_edit(p.note_id, meta.modified)
        log_undo(batch, {"kind": "title", "note_id": p.note_id, "line_hash": text_hash(title), "title": title})
        p.status, p.batch = "applied", batch
        done += 1
    state.save()
    props.save()
    return batch, done
