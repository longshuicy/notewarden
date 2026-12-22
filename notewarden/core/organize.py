"""Part 2 logic: folder structure, filing notes into folders, and undo."""

from __future__ import annotations

import html
import random
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

import yaml

from . import config
from .config import Config
from .models import Note, NotesBackend, NotesNotAllowed
from .ollama import Ollama
from .proposals import Proposal, Proposals, log_undo, mark_undone, new_batch_id, text_hash, undo_entries
from .redact import redact, redact_title
from .state import State
from .text import html_to_text

SNIPPET = 500
MAX_SAMPLES = 400

PLAN_PROMPT = """You are helping someone organize their Apple Notes into a clear folder structure.
Below are samples of their notes, grouped by the folder they are in now, as
"title — start of note". Design a NEW folder structure based on what the notes are about:
- at most 2 levels (top folder and optional subfolders)
- about 10 to 20 folders in total
- short, plain names a person would use (e.g. "Recipes", "Work/Meetings")
Also map each CURRENT folder to the best NEW folder.
Answer with JSON only.
{must_have}
{samples}
"""

MUST_HAVE = """
The person already knows they want these folders. Include each one exactly as written
(same name, same place) and design the rest around them:
{folders}
"""

PLAN_SCHEMA = {
    "type": "object",
    "properties": {
        "folders": {"type": "array", "items": {
            "type": "object",
            "properties": {"name": {"type": "string"},
                           "subfolders": {"type": "array", "items": {"type": "string"}},
                           "description": {"type": "string"}},
            "required": ["name", "subfolders", "description"]}},
        "mapping": {"type": "array", "items": {
            "type": "object",
            "properties": {"current": {"type": "string"}, "proposed": {"type": "string"}},
            "required": ["current", "proposed"]}},
    },
    "required": ["folders", "mapping"],
}

CLASSIFY_PROMPT = """Pick the best folder for this note from the list. If none fits well,
answer "none". Confidence: high only if the note clearly belongs there.
Each folder may have a description (after "—", written by the person) and titles of notes
already filed there (after "e.g."). Use them to understand what each folder is for.
Answer with JSON only.

FOLDERS:
{folders}

NOTE (currently in "{current}"):
<<<
{text}
>>>"""

CLASSIFY_SCHEMA = {
    "type": "object",
    "properties": {"folder": {"type": "string"},
                   "confidence": {"type": "string", "enum": ["low", "medium", "high"]}},
    "required": ["folder", "confidence"],
}


# ---- folder structure file ---------------------------------------------------------


@dataclass
class Structure:
    folders: list[str] = field(default_factory=list)  # all paths, e.g. ["Home", "Home/Recipes"]
    keep_as_is: list[str] = field(default_factory=list)
    review: str | None = None  # folder for low-confidence notes, if any
    accepted: bool = False
    hints: dict[str, str] = field(default_factory=dict)  # folder path -> what goes there (the user's words)

    def leafs(self) -> list[str]:
        return [f for f in self.folders if not any(o.startswith(f + "/") for o in self.folders)]

    def is_kept(self, folder: str) -> bool:
        return any(folder == k or folder.startswith(k + "/") for k in self.keep_as_is)


HEADER = """\
# NoteWarden folder structure.
# Edit freely: rename, add, remove folders (at most 2 levels).
#   folders:      top-level folder -> list of subfolders ([] for none)
#                 A subfolder can carry a hint about what goes in it:   - Apollo: client Acme, telemetry, Jane
#   hints:        hints for any folder, top-level too:   Travel: trips, flights, hotels
#                 Hints help the local model file new notes. Write them in your own words.
#   keep_as_is:   folders NoteWarden will never move notes into or out of
#   review:       folder for notes the model is unsure about (delete the line to disable)
# When you are happy, run:  notewarden organize accept
"""


def sub_name(entry) -> str:
    """A subfolder entry is "Name" or {"Name": "hint"}."""
    if isinstance(entry, dict):
        return str(next(iter(entry), "")).strip("/ ")
    return str(entry).strip("/ ")


def save_structure(folders: dict[str, list], keep_as_is: list[str], review: str | None,
                   mapping: dict[str, str] | None = None, accepted: bool = False,
                   hints: dict[str, str] | None = None) -> None:
    """Write folders.yaml. Subfolder hints go inline ("- Apollo: hint"); top-level hints under `hints:`."""
    config.ensure_dirs()
    hints = {k: v for k, v in (hints or {}).items() if v}
    out: dict[str, list] = {}
    for top, subs in folders.items():
        out[top] = []
        for s in subs or []:
            name = sub_name(s)
            h = hints.pop(f"{top}/{name}", None) or (s.get(name) if isinstance(s, dict) else None)
            out[top].append({name: h} if h else name)
    data = {"accepted": accepted, "folders": out, "keep_as_is": keep_as_is}
    if hints:
        data["hints"] = hints
    if review:
        data["review"] = review
    text = HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    if mapping:
        text += "\n# How your current folders map to the new ones (for reference):\n"
        text += "".join(f"#   {k}  →  {v}\n" for k, v in sorted(mapping.items()))
    config.folders_path().write_text(text)


def load_structure() -> Structure:
    p = config.folders_path()
    if not p.exists():
        return Structure()
    d = yaml.safe_load(p.read_text()) or {}
    paths, hints = [], {}
    for top, subs in (d.get("folders") or {}).items():
        top = str(top).strip("/ ")
        paths.append(top)
        for s in subs or []:
            name = sub_name(s)
            if not name:
                continue
            paths.append(f"{top}/{name}")
            if isinstance(s, dict) and s.get(name):
                hints[f"{top}/{name}"] = str(s[name]).strip()
    for k, v in (d.get("hints") or {}).items():
        if v:
            hints[str(k).strip("/ ")] = str(v).strip()
    review = d.get("review")
    if review and review not in paths:
        paths.append(review)
    return Structure(folders=paths, keep_as_is=list(d.get("keep_as_is") or []), review=review,
                     accepted=bool(d.get("accepted")), hints=hints)


def accept_structure() -> Structure:
    p = config.folders_path()
    text = p.read_text()
    if "accepted: false" in text:
        p.write_text(text.replace("accepted: false", "accepted: true", 1))
    return load_structure()


# ---- planning ----------------------------------------------------------------------


def snippet(note: Note) -> str:
    return redact(html_to_text(note.body)[:SNIPPET].replace("\n", " "))


def build_samples(notes: Iterable[Note], keep_as_is: list[str], seed: int = 0,
                  progress=None) -> tuple[str, dict[str, int]]:
    """Sample notes per folder for the plan prompt. `progress(n)` after each note read."""
    by_folder: dict[str, list[Note]] = defaultdict(list)
    for i, n in enumerate(notes, 1):
        if progress:
            progress(i)
        if n.locked or any(n.folder == k or n.folder.startswith(k + "/") for k in keep_as_is):
            continue
        by_folder[n.folder].append(_light(n))
    counts = {f: len(v) for f, v in by_folder.items()}
    per_folder = max(3, MAX_SAMPLES // max(1, len(by_folder)))
    rng = random.Random(seed)
    parts = []
    for folder, ns in sorted(by_folder.items()):
        pick = ns if len(ns) <= per_folder else rng.sample(ns, per_folder)
        lines = [f"- {redact_title(n.title, 60)} — {snippet(n)[:160]}" for n in pick]
        parts.append(f'## "{folder}" ({len(ns)} notes)\n' + "\n".join(lines))
    return "\n\n".join(parts), counts


def _light(n: Note) -> Note:
    """The note with its body cut down to what a sample needs (bodies with pictures can be huge)."""
    from dataclasses import replace

    return replace(n, body="<div>" + html.escape(html_to_text(n.body)[:SNIPPET]) + "</div>")


def parse_wanted(raw: str) -> dict[str, str]:
    """ "Projects/Apollo: client Acme, Travel" -> {"Projects/Apollo": "client Acme", "Travel": ""}.

    Entries are separated by ";" or new lines, or by "," when no entry has a hint.
    """
    seps = ";\n" if ":" in raw else ";\n,"
    for s in seps[1:]:
        raw = raw.replace(s, seps[0])
    out = {}
    for part in raw.split(seps[0]):
        path, _, hint = part.partition(":")
        path = "/".join(x.strip() for x in path.strip(" /").split("/")[:2] if x.strip())
        if path:
            out[path] = hint.strip()
    return out


def plan(notes: Iterable[Note], llm: Ollama, keep_as_is: list[str],
         wanted: dict[str, str] | None = None) -> tuple[dict[str, list[str]], dict[str, str]]:
    """Ask the model for a folder structure. `wanted` folders (path -> hint) are always included."""
    samples, _ = build_samples(notes, keep_as_is)
    return plan_from_samples(samples, llm, wanted)


def plan_from_samples(samples: str, llm: Ollama,
                      wanted: dict[str, str] | None = None) -> tuple[dict[str, list[str]], dict[str, str]]:
    """The model call of plan(), for callers that read the notes themselves (to show progress)."""
    wanted = wanted or {}
    must = MUST_HAVE.format(folders="\n".join(f"- {p}" + (f" — {h}" if h else "") for p, h in wanted.items())
                            ) if wanted else ""
    res = llm.json(PLAN_PROMPT.format(samples=samples, must_have=must), PLAN_SCHEMA)
    folders: dict[str, list[str]] = {}
    for f in res.get("folders", []):
        name = str(f.get("name", "")).strip(" /")
        if not name:
            continue
        subs = [str(s).strip(" /").split("/")[-1] for s in f.get("subfolders", []) if str(s).strip(" /")]
        folders.setdefault(name.split("/")[0], [])
        folders[name.split("/")[0]] += [s for s in subs if s not in folders[name.split("/")[0]]]
    for path in wanted:  # guaranteed, whatever the model said
        top, _, s = path.partition("/")
        subs = folders.setdefault(top, [])
        if s and s not in subs:
            subs.append(s)
    mapping = {str(m["current"]): str(m["proposed"]) for m in res.get("mapping", []) if m.get("current")}
    return folders, mapping


EXAMPLES_PER_FOLDER = 3


def folder_examples(metas: Iterable, structure: Structure, per: int = EXAMPLES_PER_FOLDER) -> dict[str, list]:
    """Redacted titles of the most recently edited notes in each folder: (note id, title) pairs.

    These teach the model what you file where; they follow your own filing as it changes.
    """
    by: dict[str, list] = defaultdict(list)
    wanted = set(structure.folders)
    for m in metas:
        if m.folder in wanted and not m.locked and (m.title or "").strip() and not m.title.startswith("🔐"):
            by[m.folder].append(m)
    out = {}
    for f, ms in by.items():
        ms.sort(key=lambda m: m.modified, reverse=True)
        out[f] = [(m.id, redact_title(m.title, 50)) for m in ms[:per + 1]]
    return out


def folder_lines(structure: Structure, examples: dict[str, list] | None, skip_id: str | None = None) -> str:
    lines = []
    for f in structure.leafs():
        line = f"- {f}"
        hint = structure.hints.get(f) or structure.hints.get(f.split("/")[0])
        if hint:
            line += f" — {hint}"
        ex = [t for nid, t in (examples or {}).get(f, []) if nid != skip_id][:EXAMPLES_PER_FOLDER]
        if ex:
            line += " (e.g. " + ", ".join(f'"{t}"' for t in ex) + ")"
        lines.append(line)
    return "\n".join(lines)


# ---- filing ------------------------------------------------------------------------


def classify(note: Note, structure: Structure, llm: Ollama,
             examples: dict[str, list] | None = None, extra_text: str = "") -> tuple[str | None, str]:
    """`extra_text`: what was read from the note's pictures (already secret-checked)."""
    text = f"{redact_title(note.title)}\n{snippet(note)}"
    if extra_text:
        text += "\nTEXT AND CONTENT OF THE PICTURES IN THIS NOTE:\n" + redact(extra_text)[:SNIPPET]
    res = llm.json(CLASSIFY_PROMPT.format(folders=folder_lines(structure, examples, note.id), current=note.folder,
                                          text=text), CLASSIFY_SCHEMA)
    folder, conf = str(res.get("folder", "")).strip(" /"), res.get("confidence", "low")
    if folder not in structure.folders:
        return None, "low"
    return folder, conf


def suggest_move(note: Note, structure: Structure, llm: Ollama, cfg: Config, state: State,
                 props: Proposals, only_misfiled: bool = False,
                 examples: dict[str, list] | None = None, extra_text: str = "") -> tuple[str | None, bool]:
    """Classify one note and add a move proposal if it belongs elsewhere.

    Returns (classified folder or None if nothing fits, whether a proposal was added).
    """
    if note.locked or note.shared or structure.is_kept(note.folder) or note.id in state.flagged():
        return note.folder, False
    if any(note.folder == f or note.folder.startswith(f + "/") for f in cfg.exclude_folders):
        return note.folder, False
    folder, conf = classify(note, structure, llm, examples, extra_text)
    classified = folder
    if folder is None or conf == "low":
        if cfg.low_confidence == "review" and structure.review and note.folder != structure.review:
            folder, conf = structure.review, "low"
        else:
            return classified, False
    if folder == note.folder or (only_misfiled and conf != "high"):
        return classified, False
    p = Proposal(kind="move", note_id=note.id, title=note.title, folder=note.folder, confidence=conf,
                 detail={"to": folder})
    if state.is_dismissed(p.key):
        return classified, False
    return classified, props.add(p) is not None


def propose_moves(notes: Iterable[Note], structure: Structure, llm: Ollama, cfg: Config, state: State,
                  props: Proposals, only_misfiled: bool = False, progress=None,
                  examples: dict[str, list] | None = None) -> int:
    """One move proposal per note that should be elsewhere. Returns number of proposals.

    Saves every SAVE_EVERY notes, and skips notes that already have a pending move, so a long run
    that stops part way can simply be run again.
    """
    n_props = 0
    done = {p.note_id for p in props.pending("move")}
    for i, note in enumerate(notes, 1):
        if progress:
            progress(i)
        if note.id in done:
            continue
        n_props += suggest_move(note, structure, llm, cfg, state, props, only_misfiled, examples)[1]
        if i % SAVE_EVERY == 0:
            props.save()
    props.save()
    return n_props


SAVE_EVERY = 25


MOVE_CHUNK = 25  # notes per call to Notes when moving; progress is saved after each group


def apply_moves(proposals: list[Proposal], backend: NotesBackend, state: State, props: Proposals,
                progress=None) -> tuple[str, int]:
    """Move approved notes, a group at a time. Saves after every group, so a stop keeps what's done."""
    batch, done = new_batch_id(), 0
    made: set[str] = set()
    for start in range(0, len(proposals), MOVE_CHUNK):
        group = []
        for p in proposals[start: start + MOVE_CHUNK]:
            to = p.detail["to"]
            if to not in made:
                try:
                    backend.ensure_folder(to)
                    made.add(to)
                except NotesNotAllowed:
                    raise  # stop: every suggestion stays waiting
                except Exception as e:
                    p.status, p.error = "failed", str(e)[:200]
                    continue
            group.append(p)
        try:
            results = backend.move_notes([(p.note_id, p.detail["to"]) for p in group])
        except NotesNotAllowed:
            raise
        except Exception:  # the whole call failed (timeout…): one note at a time for this group
            results = []
            for p in group:
                try:
                    results.append(backend.move_note(p.note_id, p.detail["to"]))
                except Exception as e:
                    results.append(str(e)[:200])
        for p, r in zip(group, results, strict=False):  # a missing answer leaves that note pending
            if isinstance(r, str):
                p.status, p.error = "failed", r
                continue
            state.record_own_edit(p.note_id, r.modified)
            log_undo(batch, {"kind": "move", "note_id": p.note_id, "from": p.folder, "to": p.detail["to"],
                             "title": p.title})
            p.status, p.batch = "applied", batch
            done += 1
        state.save()
        props.save()
        if progress:
            progress(min(start + MOVE_CHUNK, len(proposals)))
    state.save()
    props.save()
    return batch, done


# ---- undo --------------------------------------------------------------------------


def undo(batch: str, backend: NotesBackend, state: State, progress=None) -> tuple[int, list[str]]:
    """Reverse a batch. Moves go back (in groups); added title lines are removed if unchanged since.

    `progress(n)`: n of the batch's changes are handled.
    """
    from .titles import remove_title_line

    rows = undo_entries(batch)
    if not rows:
        return 0, [f"No batch named {batch}."]
    if any(e.get("undone") for e in rows):
        return 0, ["This batch was already undone."]
    entries = list(reversed(rows))
    done, problems, handled = 0, [], 0
    made: set[str] = set()

    def tick(n: int = 1):
        nonlocal handled
        handled += n
        if progress:
            progress(handled)

    def move_back(group: list[dict]):
        nonlocal done
        for e in group:
            if e["from"] not in made:
                try:
                    backend.ensure_folder(e["from"])
                except Exception as ex:
                    problems.append(f"{e.get('title', e['note_id'])}: {str(ex)[:120]}")
                made.add(e["from"])
        try:
            results = backend.move_notes([(e["note_id"], e["from"]) for e in group])
        except Exception:  # the whole call failed: one at a time
            results = []
            for e in group:
                try:
                    results.append(backend.move_note(e["note_id"], e["from"]))
                except Exception as ex:
                    results.append(str(ex)[:120])
        for e, r in zip(group, results, strict=False):
            if isinstance(r, str):
                problems.append(f"{e.get('title', e['note_id'])}: {r[:120]}")
            else:
                state.record_own_edit(e["note_id"], r.modified)
                done += 1
        state.save()
        tick(len(group))

    moves = [e for e in entries if e["kind"] == "move"]
    for start in range(0, len(moves), MOVE_CHUNK):
        move_back(moves[start: start + MOVE_CHUNK])
    for e in entries:
        if e["kind"] == "move":
            continue
        tick()
        try:
            if e["kind"] in ("title", "describe"):
                meta = remove_title_line(backend, e["note_id"], e["line_hash"])
                if meta is None:
                    problems.append(f"{e.get('title', e['note_id'])}: first line changed since; left as is")
                    continue
            elif e["kind"] == "secret":
                problems.append(f"{e.get('entry')}: restore from Recently Deleted or KeePassXC by hand")
                continue
            else:
                continue
            state.record_own_edit(e["note_id"], meta.modified)
            done += 1
        except Exception as ex:
            problems.append(f"{e.get('title', e['note_id'])}: {str(ex)[:120]}")
    mark_undone(batch)
    state.save()
    return done, problems


__all__ = ["Structure", "save_structure", "load_structure", "accept_structure", "plan", "classify", "parse_wanted",
           "folder_examples", "folder_lines", "sub_name",
           "propose_moves", "apply_moves", "undo", "text_hash"]
