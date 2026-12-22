"""Attachment safety test: does rewriting a note (as titles/descriptions do) keep its content?

Creates its own notes in a "NoteWarden Test" folder, rewrites them the same way NoteWarden would,
and compares before/after. Types a script can't create or can't inspect (checklists, scans,
drawings, PDFs) are added and checked by the user, guided step by step.
"""

from __future__ import annotations

import base64
import platform
import re
from collections.abc import Callable
from dataclasses import dataclass

from .models import NotesBackend
from .state import now
from .text import heading, html_to_text
from .vision import readable_images

TEST_FOLDER = "NoteWarden Test"

# 1x1 PNG, used to create an image attachment.
_PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d49444154789c6360f8cfc0f01f0005000201e2a1d3"
    "a40000000049454e44ae426082")).decode()

AUTO_SAMPLES = {
    "formatting": "<div>Formatting test</div><div><b>bold</b> <i>italic</i> <u>underline</u></div>"
                  "<div><h2>Heading</h2></div><ul><li>bullet one</li><li>bullet two</li></ul>",
    "link": '<div>Link test</div><div><a href="https://example.invalid/">a link</a></div>',
    "table": "<div>Table test</div><table><tr><td>a</td><td>b</td></tr><tr><td>c</td><td>d</td></tr></table>",
    "image": f'<div>Image test</div><div><img src="data:image/png;base64,{_PNG}"></div>',
}

MANUAL = {
    "checklist": "add a checklist with two items and tick the first one",
    "scan": "add a scanned document (camera icon → Scan Documents, from your iPhone or Continuity Camera)",
    "drawing": "add a sketch/drawing (from iPhone/iPad, or paste one)",
    "pdf": "drag any PDF file into the note",
}

VISUAL_CHECK = {
    "checklist": "Is the checklist still a checklist, with the first item still ticked?",
    "scan": "Is the scanned document still there and viewable?",
    "drawing": "Is the drawing still there?",
    "pdf": "Is the PDF still there?",
    "table": "Is the table still a table?",
    "image": "Is the image still there and does it look the same?",
    "formatting": "Are bold/italic/underline, the heading and the bullets still there?",
}


@dataclass
class Snapshot:
    attachments: list[tuple[str, str]]
    body: str


def _norm(html: str) -> str:
    return re.sub(r"\s+", " ", html).strip()


def snapshot(backend: NotesBackend, note_id: str) -> Snapshot:
    n = backend.get_note(note_id)
    atts = sorted((a.kind, a.name) for a in backend.attachments(note_id))
    return Snapshot(atts, _norm(n.body))


def rewrite_like_notewarden(backend: NotesBackend, note_id: str) -> None:
    n = backend.get_note(note_id)
    backend.set_body(note_id, heading("NoteWarden title test") + n.body)


# Tags that carry content: losing one is a real loss, never just Notes rewriting its HTML.
_CONTENT_TAGS = ("table", "tr", "td", "ul", "ol", "li", "a", "img", "object")
# Tags that only style text: Notes may write these differently after a save and the note still looks the same.
_STYLE_TAGS = ("b", "i", "u", "strong", "em", "h1", "h2", "h3", "h4", "h5", "h6", "span", "font")


def _tag_counts(html: str, tags: tuple[str, ...]) -> dict[str, int]:
    return {t: len(re.findall(rf"<{t}\b", html, re.I)) for t in tags}


def _fewer(before: dict[str, int], after: dict[str, int]) -> list[str]:
    return [t for t, n in before.items() if after.get(t, 0) < n]


def compare(before: Snapshot, after: Snapshot) -> tuple[str, str | None]:
    """("ok", None), ("look", why) when only the code changed and the user should look, or ("fail", why)."""
    if before.attachments != after.attachments:
        if len(after.attachments) < len(before.attachments):
            return "fail", f"{len(before.attachments) - len(after.attachments)} attachment(s) disappeared"
        return "look", "the attachment came back under a new name (Notes made a copy)"
    if before.body in after.body:
        return "ok", None
    text_before = _norm(html_to_text(before.body))
    if text_before not in _norm(html_to_text(after.body)):
        return "fail", "some text is missing"
    lost = _fewer(_tag_counts(before.body, _CONTENT_TAGS), _tag_counts(after.body, _CONTENT_TAGS))
    if lost:
        return "fail", "structure lost (" + ", ".join(f"<{t}>" for t in lost) + ")"
    changed = _fewer(_tag_counts(before.body, _STYLE_TAGS), _tag_counts(after.body, _STYLE_TAGS))
    detail = " (" + ", ".join(f"<{t}>" for t in changed) + " written differently)" if changed else ""
    return "look", f"all text is there, but Notes rewrote the formatting code{detail}"


def run(backend: NotesBackend, ask: Callable[[str], bool], wait: Callable[[str], None],
        say: Callable[[str], None], types: list[str] | None = None) -> dict:
    """Interactive test. `ask` returns yes/no, `wait` pauses until the user presses Enter."""
    types = types or list(AUTO_SAMPLES) + list(MANUAL)
    backend.ensure_folder(TEST_FOLDER)
    results: dict[str, str] = {}
    created: dict[str, str] = {}
    must_look: set[str] = set()

    for t in types:
        if t in AUTO_SAMPLES:
            created[t] = backend.create_note(TEST_FOLDER, AUTO_SAMPLES[t]).id
        else:
            created[t] = backend.create_note(TEST_FOLDER, f"<div>{t.title()} test</div><div>add below</div>").id

    manual = [t for t in types if t in MANUAL]
    if manual:
        say(f'Open Notes → folder "{TEST_FOLDER}". In each test note, please:')
        for t in manual:
            say(f"  • {t.title()} test: {MANUAL[t]}")
        wait("Press Enter when done (leave a note empty to skip that type)")

    before = {t: snapshot(backend, nid) for t, nid in created.items()}
    # Can a script get pictures out of a note in memory? Needed for title suggestions from pictures.
    pictures_readable = bool(readable_images(before["image"].body)) if "image" in before else None
    for t, nid in created.items():
        if t in MANUAL and not before[t].attachments and t != "checklist":
            results[t] = "untested"
            continue
        if t == "checklist" and "<ul" not in before[t].body and "<ol" not in before[t].body:
            results[t] = "untested"
            continue
        try:
            rewrite_like_notewarden(backend, nid)
            verdict, why = compare(before[t], snapshot(backend, nid))
        except Exception as e:
            verdict, why = "fail", f"error: {str(e)[:100]}"
        results[t] = "fail" if verdict == "fail" else "pass"
        if why:
            say(f"  {t}: {why}" + (" — please check it by eye below" if verdict == "look" else ""))
        if verdict == "look":
            must_look.add(t)

    visual = [t for t in created if results.get(t) == "pass" and (t in VISUAL_CHECK or t in must_look)]
    if visual:
        say(f'Now look at the test notes in "{TEST_FOLDER}" (they have a new title line).')
        for t in visual:
            if not ask(f"{t.title()} test — {VISUAL_CHECK.get(t, 'Does it look exactly as before?')}"):
                results[t] = "fail"

    for nid in created.values():
        try:
            backend.trash_note(nid)
        except Exception:
            pass
    return {"date": now().isoformat(), "macos": platform.mac_ver()[0], "results": results,
            "pictures_readable": pictures_readable}


def needs_rerun(saved: dict) -> bool:
    return not saved or saved.get("macos") != platform.mac_ver()[0]
