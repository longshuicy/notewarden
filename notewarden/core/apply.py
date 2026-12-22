"""Apply approved proposals of any kind. Used by the CLI review screens and the menu bar."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import yaml

from . import config, guard, organize, titles
from .config import Config
from .models import NotesBackend
from .ollama import Ollama
from .proposals import Proposal, Proposals
from .state import State, now, write_lock


@dataclass
class ApplyResult:
    done: int = 0
    batches: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)


def add_folder_to_structure(path: str) -> None:
    p = config.folders_path()
    text = p.read_text()
    header = "".join(line + "\n" for line in text.splitlines() if line.startswith("#") and "→" not in line)
    d = yaml.safe_load(text) or {}
    folders = d.setdefault("folders", {})
    top, _, sub = path.partition("/")
    subs = folders.setdefault(top, []) or []
    if sub and sub not in [organize.sub_name(s) for s in subs]:
        subs.append(sub)
    folders[top] = subs
    p.write_text(header + yaml.safe_dump(d, sort_keys=False, allow_unicode=True))


def apply(approved: list[Proposal], backend: NotesBackend, cfg: Config, state: State, props: Proposals,
          ask_password: Callable[[], str | None] | None = None, llm: Ollama | None = None,
          progress: Callable[[int], None] | None = None) -> ApplyResult:
    """`progress(n)`: n of the approved items are done (all kinds together), for a progress bar."""
    res = ApplyResult()

    def part(offset: int):  # progress for one kind, counted after the kinds already done
        return (lambda n: progress(offset + n)) if progress else None

    offset = 0
    by_kind: dict[str, list[Proposal]] = {}
    for p in approved:
        by_kind.setdefault(p.kind, []).append(p)

    with write_lock():
        if by_kind.get("secret"):
            pw = ask_password() if ask_password else None
            if not pw:
                res.messages.append("Secrets not moved: no KeePassXC password given.")
            else:
                read = [0]

                def on_note():
                    read[0] += 1
                    if progress:
                        progress(read[0])

                try:
                    r = guard.move_to_keepass(by_kind["secret"], backend, cfg, state, props, pw, llm,
                                              on_note=on_note)
                finally:
                    del pw
                res.done += len(r.moved)
                res.batches.append(r.batch)
                res.messages += [f"Moved “{t}” → {e}" for t, e in r.moved]
                res.messages += [f"Skipped “{t}”: {why}" for t, why in r.skipped]
            offset += len(by_kind["secret"])

        if by_kind.get("move"):
            batch, n = organize.apply_moves(by_kind["move"], backend, state, props, part(offset))
            offset += len(by_kind["move"])
            res.done += n
            res.batches.append(batch)
            res.messages.append(f"Moved {n} note(s) into folders (undo: notewarden undo {batch})")

        if by_kind.get("title"):
            batch, n = titles.apply_titles(by_kind["title"], backend, state, props, part(offset))
            offset += len(by_kind["title"])
            res.done += n
            res.batches.append(batch)
            res.messages.append(f"Added {n} title(s) (undo: notewarden undo {batch})")

        for p in by_kind.get("manual_title", []):  # you added the title yourself: nothing to write
            p.status = "applied"
            res.done += 1
        if by_kind.get("manual_title"):
            res.messages.append(f"Marked {len(by_kind['manual_title'])} title reminder(s) done.")

        for p in by_kind.get("new_folder", []):
            path = p.detail["to"]
            backend.ensure_folder(path)
            add_folder_to_structure(path)
            for nid in p.detail.get("notes", []):
                try:
                    n = backend.get_note(nid)
                except Exception:
                    continue
                props.add(Proposal(kind="move", note_id=nid, title=n.title, folder=n.folder,
                                   confidence="medium", detail={"to": path}))
            p.status = "applied"
            res.done += 1
            res.messages.append(f"Created folder {path}; suggested moving {len(p.detail.get('notes', []))} notes")
    props.save()
    return res


def reject(rejected: list[Proposal], state: State, props: Proposals) -> None:
    for p in rejected:
        p.status = "rejected"
        state.dismiss(p.key)
        if p.kind == "secret":
            state.mark_not_secret(p.note_id, now())
        if p.kind == "manual_title":  # don't remind about this note again, whatever title gets suggested
            state.dismiss(f"manual_title:{p.note_id}:")
    state.save()
    props.save()
