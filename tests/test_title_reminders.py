"""Titles NoteWarden can't add safely (you add them), and title ideas from pictures via a local vision model."""

from __future__ import annotations

from datetime import timedelta

from notewarden.core import attachment_test, vision
from notewarden.core.apply import apply, reject
from notewarden.core.config import Config
from notewarden.core.proposals import Proposals
from notewarden.core.state import State
from notewarden.watch.runner import summary_message
from notewarden.watch.watcher import check_once
from tests.test_safety import assert_no_secrets_in
from tests.test_watch_backup import T0, setup_watch

PICTURE = f'<div><img src="data:image/png;base64,{attachment_test._PNG}"></div>'


class FakeVision:
    def __init__(self, text: str):
        self.text, self.calls = text, []

    def json(self, prompt, schema=None, images=None):
        self.calls.append(images or [])
        return {"text": self.text, "shows": "a photo"}


def check(fake_notes, fake_llm, at, vision_model=None):
    state, props = State(), Proposals()
    r = check_once(fake_notes, fake_llm, Config(), state, props, at=at, vision=vision_model)
    return r, Proposals()


def writes_to(fake_notes, nid):
    return [w for w in fake_notes.writes if w[0] == "set_body" and w[1] == nid]


def test_note_with_unsafe_content_gets_a_reminder_not_a_rewrite(fake_notes, fake_llm):
    setup_watch(fake_notes, fake_llm)
    fake_notes.user_edit("n11", '<div><img src="x-coredata://fake/image1"></div><div>the plumber came today</div>',
                         T0 + timedelta(minutes=1))
    r, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    [p] = props.pending("manual_title")
    assert p.detail["title"] == "Kitchen sink leak" and "image" in p.detail["reasons"]
    assert not props.pending("title") and not writes_to(fake_notes, "n11")
    assert r.new_manual_titles == 1
    assert "title you add yourself" in summary_message(r, len(props.pending()))

    # Checked again without changes: no second reminder.
    fake_notes.user_edit("n11", fake_notes.notes["n11"]["body"], T0 + timedelta(minutes=11))
    r, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=20))
    assert r.new_manual_titles == 0 and len(props.pending("manual_title")) == 1


def test_reminder_clears_when_you_add_the_title(fake_notes, fake_llm):
    setup_watch(fake_notes, fake_llm)
    body = '<div><img src="x-coredata://fake/image1"></div><div>the plumber came today</div>'
    fake_notes.user_edit("n11", body, T0 + timedelta(minutes=1))
    check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    fake_notes.user_edit("n11", "<div>Kitchen sink leak</div>" + body, T0 + timedelta(minutes=11))
    _, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=20))
    assert not props.pending("manual_title")
    assert [p.status for p in props.items if p.kind == "manual_title"] == ["applied"]


def test_dont_remind_me_sticks_and_done_writes_nothing(fake_notes, fake_llm):
    setup_watch(fake_notes, fake_llm)
    body = '<div><img src="x-coredata://fake/image1"></div><div>the plumber came today</div>'
    fake_notes.user_edit("n11", body, T0 + timedelta(minutes=1))
    _, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    state = State()
    reject(props.pending("manual_title"), state, props)
    fake_notes.user_edit("n11", body + "<div>more</div>", T0 + timedelta(minutes=11))
    r, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=20))
    assert r.new_manual_titles == 0 and not props.pending("manual_title")

    # "Done" on a reminder only closes it; the note is never rewritten.
    fake_notes.user_edit("n7", PICTURE + "<div>kyoto trip notes for the plumber</div>", T0 + timedelta(minutes=21))
    _, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=30))
    before = len(fake_notes.writes)
    res = apply(props.pending("manual_title"), fake_notes, Config(), State(), props)
    assert res.done == 1 and len(fake_notes.writes) == before


def test_picture_only_note_gets_title_from_vision_model(fake_notes, fake_llm, nw_home):
    setup_watch(fake_notes, fake_llm)
    fake_notes.user_edit("n11", PICTURE, T0 + timedelta(minutes=1))
    eyes = FakeVision("Invoice from the plumber, kitchen sink repair")
    r, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=10), eyes)
    assert eyes.calls and eyes.calls[0] == [attachment_test._PNG]  # sent in memory
    [p] = props.pending("manual_title")
    assert p.detail["title"] == "Kitchen sink leak" and p.detail["from_pictures"]
    assert "PICTURES" in fake_llm.calls[-1]
    assert not writes_to(fake_notes, "n11")
    assert_no_secrets_in(nw_home)


def test_picture_showing_a_secret_gets_no_title(fake_notes, fake_llm, nw_home):
    setup_watch(fake_notes, fake_llm)
    fake_notes.user_edit("n11", PICTURE, T0 + timedelta(minutes=1))
    eyes = FakeVision("Router label. WiFi password: Tr0ub4dor&3")
    r, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=10), eyes)
    assert r.picture_secrets and not props.pending("manual_title") and not props.pending("title")
    assert not any("Tr0ub4dor" in c for c in fake_llm.calls if c.startswith("Write a short"))
    assert "picture" in summary_message(r, 0)
    assert_no_secrets_in(nw_home)


def test_no_vision_model_means_no_picture_reading(fake_notes, fake_llm):
    setup_watch(fake_notes, fake_llm)
    fake_notes.user_edit("n11", PICTURE, T0 + timedelta(minutes=1))
    r, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    assert not props.pending("title") and not props.pending("manual_title")  # nothing to go on


def test_readable_images():
    assert vision.readable_images(PICTURE) == [attachment_test._PNG]
    assert vision.readable_images('<img src="x-coredata://fake/1">') == []
    assert vision.mostly_pictures(PICTURE) and not vision.mostly_pictures("<div>" + "words " * 10 + "</div>")


def test_attachment_test_reports_if_pictures_are_readable(fake_notes):
    out = attachment_test.run(fake_notes, ask=lambda q: True, wait=lambda q: None, say=lambda s: None,
                              types=["image"])
    assert out["pictures_readable"] is True


def test_bridge_cleans_thrown_error_text(monkeypatch):
    import subprocess

    import pytest

    from notewarden.core.models import NotesError
    from notewarden.core.notes_bridge import AppleNotes

    def fake_run(argv, input=None, **kw):
        err = "execution error: Error: Error: refusing to delete a shared note (-2700)"
        return subprocess.CompletedProcess(argv, 1, "", err)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(NotesError) as ei:
        AppleNotes().trash_note("x-coredata://n1")
    assert str(ei.value) == "refusing to delete a shared note"


def test_reading_survives_notes_it_cant_get(monkeypatch):
    """Notes error -1728 ("Can't get object") on one note or folder must not stop reading the rest."""
    from notewarden.core.models import Folder, Note, NotesError
    from notewarden.core.notes_bridge import AppleNotes, _meta

    def meta(nid, folder):
        return {"id": nid, "title": nid, "folder": folder, "account": "iCloud", "created": None,
                "modified": None, "locked": False, "shared": False}

    def fake_run(body, args=None):
        path = (args or {}).get("path")
        if "ns.name()" in body:  # bulk metadata read
            if path in ("Glitchy", "Broken"):
                raise NotesError("Can't get object. (-1728)")
            return [meta("a1", path)]
        if "Notes.notes.byId(id)" in body:  # note-by-note metadata read
            if path == "Broken":
                raise NotesError("Can't get object. (-1728)")
            return [meta("g1", path)]  # g2 couldn't be read and was left out
        if "ARGS.start" in body:  # body chunk
            if path == "Glitchy":
                raise NotesError("Can't get object. (-1728)")
            return [{"id": "a1", "body": "<div>a</div>"}]
        raise AssertionError(body[:80])

    nb = AppleNotes()
    monkeypatch.setattr(nb, "_run", fake_run)
    monkeypatch.setattr(nb, "folders", lambda: [Folder(id=p, name=p, path=p, account="iCloud", count=2)
                                                for p in ("Fine", "Glitchy", "Broken")])
    monkeypatch.setattr(nb, "get_note", lambda nid: Note(**vars(_meta(meta(nid, "Glitchy"))), body="<div>g</div>"))
    got = [(n.folder, n.id) for n in nb.iter_notes()]
    assert got == [("Fine", "a1"), ("Glitchy", "g1")]
    assert len(nb.skipped) == 1 and nb.skipped[0].startswith("Broken: ")


def test_picture_pass_suggests_folder_and_title_from_pictures(fake_notes, fake_llm, nw_home):
    from notewarden.core import picture_pass
    from tests.test_organize import make_structure

    s = make_structure(fake_notes, fake_llm)
    fake_notes.user_edit("n11", PICTURE, T0 + timedelta(minutes=1))
    eyes = FakeVision("Invoice from the plumber, kitchen sink repair")
    state, props, seen = State(), Proposals(), []
    r = picture_pass.run(fake_notes.iter_notes(), fake_notes, fake_llm, eyes, s, Config(), state, props,
                         progress=seen.append)
    assert eyes.calls == [[attachment_test._PNG]]  # only the picture note, sent in memory
    assert r.looked_at == 1 and r.moves == 1 and r.titles == 1 and not r.secrets
    [m] = [p for p in props.pending("move") if p.note_id == "n11"]
    assert m.detail["to"] == "Home/House"  # filed from what the picture shows
    assert [p for p in props.pending() if p.kind in ("title", "manual_title") and p.note_id == "n11"]
    assert seen and seen[-1] == len(fake_notes.notes) - sum(  # counts every note read
        1 for n in fake_notes.notes.values() if n["folder"] == "Recently Deleted")
    assert not writes_to(fake_notes, "n11")
    assert_no_secrets_in(nw_home)


def test_picture_pass_skips_pictures_showing_secrets(fake_notes, fake_llm, nw_home):
    from notewarden.core import picture_pass
    from tests.test_organize import make_structure

    s = make_structure(fake_notes, fake_llm)
    fake_notes.user_edit("n11", PICTURE, T0 + timedelta(minutes=1))
    eyes = FakeVision("Router label. WiFi password: Tr0ub4dor&3")
    props = Proposals()
    r = picture_pass.run(fake_notes.iter_notes(), fake_notes, fake_llm, eyes, s, Config(), State(), props)
    assert r.secrets == 1 and not [p for p in props.pending() if p.note_id == "n11"]
    assert not any("Tr0ub4dor" in c for c in fake_llm.calls)
    assert_no_secrets_in(nw_home)


def test_apple_vision_reader_turns_text_and_labels_into_a_reading(monkeypatch):
    from notewarden.core import apple_vision

    seen = []

    def fake_read(b64):
        seen.append(b64)
        return ["Kitchen sink repair", "Invoice #2231"], ["document", "receipt"]

    monkeypatch.setattr(apple_vision, "read_image", fake_read)
    out = apple_vision.AppleVisionReader().json("prompt", images=[attachment_test._PNG])
    assert seen == [attachment_test._PNG]  # the picture went to Vision in memory
    assert out == {"text": "Kitchen sink repair Invoice #2231", "shows": "A picture of: document, receipt."}


def test_apple_vision_failure_is_treated_like_a_model_failure(monkeypatch, fake_llm):
    from notewarden.core import apple_vision

    def broken(b64):
        raise apple_vision.AppleVisionError("Vision couldn't read the picture (-1)")

    monkeypatch.setattr(apple_vision, "read_image", broken)
    r = vision.read_pictures(PICTURE, apple_vision.AppleVisionReader(), fake_llm)
    assert r.pictures == 1 and not r.text and not r.has_secret


def test_picture_reader_follows_the_config(monkeypatch):
    from notewarden.core import apple_vision
    from notewarden.core.ollama import Ollama

    assert vision.picture_reader(Config(vision_model="")) is None  # Apple Vision not installed (tests)
    monkeypatch.setattr(apple_vision, "available", lambda: True)
    assert isinstance(vision.picture_reader(Config(vision_model="")), apple_vision.AppleVisionReader)
    assert isinstance(vision.picture_reader(Config(vision_model="apple")), apple_vision.AppleVisionReader)
    assert vision.picture_reader(Config(vision_model="off")) is None
    assert isinstance(vision.picture_reader(Config(vision_model="qwen2.5vl:7b")), Ollama)


def test_watcher_files_a_new_picture_note_from_what_it_shows(fake_notes, fake_llm, nw_home):
    from tests.test_organize import make_structure

    make_structure(fake_notes, fake_llm)
    setup_watch(fake_notes, fake_llm)
    fake_notes.user_edit("n11", PICTURE, T0 + timedelta(minutes=1))
    eyes = FakeVision("Invoice from the plumber, kitchen sink repair")
    _, props = check(fake_notes, fake_llm, T0 + timedelta(minutes=10), eyes)
    assert len(eyes.calls) == 1  # pictures read once, used for both folder and title
    assert [p.detail["to"] for p in props.pending("move") if p.note_id == "n11"] == ["Home/House"]
    assert [p for p in props.pending("manual_title") if p.note_id == "n11"]
    assert_no_secrets_in(nw_home)


def test_picture_pass_reads_only_notes_without_a_real_title(fake_notes, fake_llm, nw_home):
    from notewarden.core import picture_pass
    from notewarden.core.models import NoteMeta
    from tests.test_organize import make_structure

    s = make_structure(fake_notes, fake_llm)

    def m(title, **kw):
        return NoteMeta(id="x", title=title, folder="Inbox", account="iCloud", created=T0, modified=T0, **kw)

    assert picture_pass.worth_reading(m(""), s, Config(), State())
    assert picture_pass.worth_reading(m("New Note"), s, Config(), State())
    assert picture_pass.worth_reading(m("12/5"), s, Config(), State())
    assert not picture_pass.worth_reading(m("Kitchen sink invoice"), s, Config(), State())
    assert not picture_pass.worth_reading(m("", locked=True), s, Config(), State())
    assert not picture_pass.worth_reading(m(""), s, Config(exclude_folders=["Inbox"]), State())
