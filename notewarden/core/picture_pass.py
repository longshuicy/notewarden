"""One pass over notes that are mostly pictures: Apple Vision (or a local model) reads the pictures, then
NoteWarden suggests a folder and (if the note needs one) a title from what they show.

Pictures stay in memory and on this Mac. What is read from them gets the strict picture
secret check first: if a picture may show a secret, nothing is built from it.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from . import organize, titles
from . import vision as pictures
from .config import Config
from .models import Note, NoteMeta, NotesBackend
from .ollama import Ollama
from .proposals import Proposals
from .state import State


@dataclass
class PictureResult:
    looked_at: int = 0  # notes whose pictures were read
    moves: int = 0  # folder suggestions
    titles: int = 0  # title suggestions (to approve, or to add yourself)
    secrets: int = 0  # notes skipped because a picture may show a secret
    unreadable: int = 0  # mostly-picture notes whose pictures can't be read (scans, PDFs, drawings)


def worth_reading(m: NoteMeta, structure: organize.Structure, cfg: Config, state: State) -> bool:
    """From the note list alone, before any body is read: a picture note is worth reading only if its
    title is missing or weak. A note with a real title already has text and was filed by that."""
    if m.locked or m.shared or m.id in state.flagged() or structure.is_kept(m.folder):
        return False
    if any(m.folder == f or m.folder.startswith(f + "/") for f in cfg.exclude_folders):
        return False
    return titles.weak_title(m.title)


def is_candidate(n: Note, structure: organize.Structure, cfg: Config, state: State) -> bool:
    if n.locked or n.shared or n.id in state.flagged() or structure.is_kept(n.folder):
        return False
    if any(n.folder == f or n.folder.startswith(f + "/") for f in cfg.exclude_folders):
        return False
    return pictures.mostly_pictures(n.body)


def run(notes: Iterable[Note], backend: NotesBackend, llm: Ollama, vision: Ollama, structure: organize.Structure,
        cfg: Config, state: State, props: Proposals, progress=None) -> PictureResult:
    """`progress(n)` after each note read (all notes, not only pictures). Saves every 25 picture notes."""
    res = PictureResult()
    examples = organize.folder_examples(backend.list_notes(), structure)
    i = 0
    for n_read, note in enumerate(notes, 1):
        if progress:
            progress(n_read)
        if not is_candidate(note, structure, cfg, state):
            continue
        i += 1
        if not pictures.readable_images(note.body):
            res.unreadable += 1
            continue
        reading = pictures.read_pictures(note.body, vision, llm, cfg.model_check)
        res.looked_at += 1
        if reading.has_secret:
            res.secrets += 1
            continue
        if not reading.text:
            continue
        if structure.accepted:
            res.moves += organize.suggest_move(note, structure, llm, cfg, state, props,
                                               examples=examples, extra_text=reading.text)[1]
        if titles.needs_title(note):
            unsafe = titles.unsafe_types(note, backend, state)
            if unsafe:
                res.titles += titles.propose_manual_title(note, unsafe, llm, state, props, reading.text) is not None
            else:
                res.titles += titles.propose_one(note, llm, state, props, reading.text)
        if i % 25 == 0:
            props.save()
    props.save()
    return res
