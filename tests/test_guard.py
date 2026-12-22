"""Part 1: finding secrets and moving them to KeePassXC."""

from __future__ import annotations

from datetime import timedelta

import pytest
from pykeepass import PyKeePass, create_database

from notewarden.core import guard, keepass
from notewarden.core.config import Config
from notewarden.core.proposals import Proposals
from notewarden.core.secrets import detect, gitleaks_available, label_types
from notewarden.core.state import State
from tests.test_safety import assert_no_secrets_in

needs_gitleaks = pytest.mark.skipif(not gitleaks_available(), reason="gitleaks not installed")
FAKE_PW = "correct horse battery staple (fake)"


@needs_gitleaks
def test_gitleaks_finds_token_via_stdin():
    d = detect("github token: ghp_Zq8wE3rT5yU7iO9pA1sD2fG4hJ6kL8zX0cV2", llm=None)
    assert d.has_secret and d.confidence == "high" and d.source == "gitleaks"


def test_label_detection():
    assert label_types("Online banking password: hunter2") == ["password"]
    assert label_types("I need to pass the exam") == []


def test_detection_never_contains_secret(fake_llm):
    d = detect("Online banking password: Tr0ub4dor&3-fake", fake_llm)
    assert "Tr0ub4dor" not in repr(d)


def scan_all(fake_notes, fake_llm, cfg=None):
    state, props = State(), Proposals()
    rep = guard.scan(fake_notes.iter_notes(), fake_llm, cfg or Config(), state, props)
    return rep, State(), Proposals()


def test_scan_flags_expected_notes(fake_notes, fake_llm, nw_home):
    rep, state, props = scan_all(fake_notes, fake_llm)
    flagged = set(state.flagged())
    assert {"n3", "n4"} <= flagged
    if gitleaks_available():
        assert "n2" in flagged
    assert not flagged & {"n1", "n5", "n6", "n7", "n10"}
    assert rep.locked == 1
    assert {p.note_id for p in props.pending("secret")} == flagged
    assert_no_secrets_in(nw_home)


def test_excluded_folders_are_not_scanned(fake_notes, fake_llm):
    cfg = Config(exclude_folders=["Random"])
    rep, state, _ = scan_all(fake_notes, fake_llm, cfg)
    assert "n4" not in state.flagged()
    assert rep.excluded == 4


@pytest.fixture
def kdbx(tmp_path):
    db = tmp_path / "vault.kdbx"
    create_database(str(db), password=FAKE_PW)
    return db


def test_move_to_keepass_replaces_body(fake_notes, fake_llm, kdbx, nw_home):
    _, state, props = scan_all(fake_notes, fake_llm)
    p = next(p for p in props.pending("secret") if p.note_id == "n3")
    res = guard.move_to_keepass([p], fake_notes, Config(), state, props, FAKE_PW, db=kdbx)
    assert len(res.moved) == 1
    entry_path = res.moved[0][1]
    assert entry_path == "Imported from Apple Notes/Notes/Bank stuff"
    assert "Moved to KeePassXC" in fake_notes.notes["n3"]["body"]
    assert "Tr0ub4dor" not in fake_notes.notes["n3"]["body"]
    kp = PyKeePass(str(kdbx), password=FAKE_PW)
    e = kp.find_entries(title="Bank stuff", first=True)
    assert e is not None and "Tr0ub4dor" in e.notes
    assert "n3" not in State().flagged()
    assert_no_secrets_in(nw_home)


def test_move_to_keepass_delete_mode(fake_notes, fake_llm, kdbx):
    _, state, props = scan_all(fake_notes, fake_llm)
    p = next(p for p in props.pending("secret") if p.note_id == "n4")
    guard.move_to_keepass([p], fake_notes, Config(after_move="delete"), state, props, FAKE_PW, db=kdbx)
    assert fake_notes.notes["n4"]["folder"] == "Recently Deleted"


def test_wrong_password_changes_nothing(fake_notes, fake_llm, kdbx):
    _, state, props = scan_all(fake_notes, fake_llm)
    p = next(p for p in props.pending("secret") if p.note_id == "n3")
    before = fake_notes.notes["n3"]["body"]
    with pytest.raises(keepass.KeePassError):
        guard.move_to_keepass([p], fake_notes, Config(), state, props, "wrong", db=kdbx)
    assert fake_notes.notes["n3"]["body"] == before
    assert fake_notes.writes == []


def test_duplicate_titles_get_unique_entries(kdbx):
    specs = [keepass.EntrySpec("Same", "a", ["G"]), keepass.EntrySpec("Same", "b", ["G"])]
    paths = keepass.add_entries(kdbx, FAKE_PW, specs)
    assert paths == ["G/Same", "G/Same (2)"]


def test_shared_notes_are_never_changed(fake_notes, fake_llm, kdbx):
    from notewarden.core.proposals import Proposal

    state, props = State(), Proposals()
    p = Proposal(kind="secret", note_id="n9", title="Team wiki links", folder="Work")
    res = guard.move_to_keepass([p], fake_notes, Config(), state, props, FAKE_PW, db=kdbx)
    assert not res.moved and res.skipped
    assert fake_notes.writes == []


# ---- resumable, tolerant scanning -----------------------------------------------


class BadLLM:
    """Model that never gives a usable answer."""

    def json(self, prompt, schema=None, images=None):
        from notewarden.core.ollama import OllamaBadAnswer

        raise OllamaBadAnswer("The model's answer was not valid JSON.")


def test_might_hold_secret_prefilter():
    from notewarden.core.secrets import might_hold_secret

    assert not might_hold_secret("Groceries\nmilk\neggs\nbread for 2024")
    assert might_hold_secret("gate pin 4821")
    assert might_hold_secret("tr0ub4dor3 for the router")
    assert might_hold_secret("call 5551234")


def test_bad_model_answer_skips_note_not_whole_scan(fake_notes):
    state, props = State(), Proposals()
    rep = guard.scan(fake_notes.iter_notes(), BadLLM(), Config(model_check="all"), state, props)
    assert rep.unchecked > 0
    assert rep.scanned > rep.unchecked  # gitleaks/pattern notes still finished
    unchecked = [n for n in fake_notes.iter_notes()
                 if not n.locked and not guard.already_scanned(State(), n.id, n.modified, "all")]
    assert unchecked  # left for a retry


def test_unchecked_answer_keeps_existing_flag(fake_notes, fake_llm):
    state, props = State(), Proposals()
    guard.scan(fake_notes.iter_notes(), fake_llm, Config(model_check="all"), state, props)
    before = set(State().flagged())
    llm_flagged = [nid for nid, f in State().flagged().items() if f["source"] == "llm"]
    assert llm_flagged
    state, props = State(), Proposals()
    guard.scan(fake_notes.iter_notes(llm_flagged), BadLLM(), Config(model_check="all"), state, props)
    assert set(State().flagged()) == before


def test_interrupted_scan_saves_progress_and_resumes(fake_notes, fake_llm):
    state, props = State(), Proposals()

    def stop_after_three():
        for i, n in enumerate(fake_notes.iter_notes()):
            if i == 3:
                raise KeyboardInterrupt
            yield n

    with pytest.raises(KeyboardInterrupt):
        guard.scan(stop_after_three(), fake_llm, Config(), state, props)
    saved = State()
    done = [n for n in fake_notes.iter_notes() if guard.already_scanned(saved, n.id, n.modified, "likely")]
    assert 1 <= len(done) <= 3
    # an edit makes the note due again
    n = done[0]
    later = n.modified + timedelta(minutes=5)
    fake_notes.user_edit(n.id, "<div>changed</div>", later)
    assert not guard.already_scanned(State(), n.id, fake_notes.get_note(n.id).modified, "likely")
    # a "likely" scan doesn't count as done when you switch to model_check = "all"
    assert not guard.already_scanned(saved, done[-1].id, done[-1].modified, "all")


def test_ollama_retries_bad_json(monkeypatch):
    from notewarden.core.ollama import Ollama, OllamaBadAnswer

    sent, replies = [], ['{"has_secret": tr', '{"has_secret": false, "types": [], "confidence": "high"}']
    o = Ollama("gpt-oss:20b")
    monkeypatch.setattr(o, "_post", lambda path, payload: (sent.append(dict(payload)),
                                                           {"response": replies.pop(0)})[1])
    assert o.json("x")["has_secret"] is False
    assert len(sent) == 2 and sent[1]["options"]["temperature"] > 0
    replies[:] = ["nope", "still nope"]
    with pytest.raises(OllamaBadAnswer):
        o.json("x")


def test_trash_moved_stubs_only_trashes_untouched_stubs(fake_notes, fake_llm, kdbx, nw_home):
    _, state, props = scan_all(fake_notes, fake_llm)
    ps = [p for p in props.pending("secret") if p.note_id in ("n3", "n4")]
    guard.move_to_keepass(ps, fake_notes, Config(), state, props, FAKE_PW, db=kdbx)
    assert set(guard.moved_stub_ids()) == {"n3", "n4"}
    stub = fake_notes.notes["n4"]["body"]
    fake_notes.user_edit("n4", stub + "<div>my new text</div>", fake_notes.get_note("n4").modified + timedelta(1))

    res = guard.trash_moved_stubs(fake_notes, State())
    assert fake_notes.notes["n3"]["folder"] == "Recently Deleted"
    assert fake_notes.notes["n4"]["folder"] != "Recently Deleted"
    assert len(res.moved) == 1 and len(res.skipped) == 1
    assert guard.moved_stub_ids() == ["n4"]  # n3 is not offered again
    assert_no_secrets_in(nw_home)


def test_bulk_move_secrets_moves_all_in_batches(fake_notes, fake_llm, kdbx, nw_home, monkeypatch):
    from notewarden.cli import review, ui

    _, state, props = scan_all(fake_notes, fake_llm)
    pending = [p.note_id for p in props.pending("secret")]
    assert len(pending) >= 2
    monkeypatch.setattr(review, "BULK_BATCH", 1)  # force several batches
    monkeypatch.setattr(ui, "choose", lambda *a, **k: "y")
    monkeypatch.setattr(ui, "password", lambda *a, **k: FAKE_PW)
    monkeypatch.setattr(keepass, "keepassxc_running", lambda: False)
    review.bulk_move_secrets(fake_notes, Config(keepass_db=str(kdbx)), state, props, fake_llm)
    movable = [n for n in pending if not fake_notes.notes[n]["shared"]]
    for nid in movable:
        assert "Moved to KeePassXC" in fake_notes.notes[nid]["body"]  # stub kept, not trashed
    assert not Proposals().pending("secret") or all(fake_notes.notes[p.note_id]["shared"]
                                                    for p in Proposals().pending("secret"))
    assert set(guard.moved_stub_ids()) == set(movable)
    assert not any(c.startswith("From this note, extract") for c in fake_llm.calls)
    assert_no_secrets_in(nw_home)


def test_keepass_handles_titles_with_both_quote_kinds(kdbx):
    title = """Mom's "new" router"""
    specs = [keepass.EntrySpec(title=title, notes="fake note", group=["Imported", """Dad's "stuff\""""]),
             keepass.EntrySpec(title=title, notes="fake note 2", group=["Imported", """Dad's "stuff\""""])]
    paths = keepass.add_entries(kdbx, FAKE_PW, specs)
    assert paths[0].endswith(title) and paths[1].endswith(title + " (2)")
    kp = PyKeePass(str(kdbx), password=FAKE_PW)
    assert sorted(e.title for e in kp.entries) == [title, title + " (2)"]


def test_keepass_strips_control_characters(kdbx):
    specs = [keepass.EntrySpec(title="Router\x00", notes="line one\x0bline two\x01", group=["Imported"])]
    paths = keepass.add_entries(kdbx, FAKE_PW, specs)
    assert paths == ["Imported/Router"]
    e = PyKeePass(str(kdbx), password=FAKE_PW).find_entries(title="Router", first=True)
    assert e.notes == "line one\nline two"


def test_bulk_move_skips_one_bad_note_and_moves_the_rest(fake_notes, fake_llm, kdbx, monkeypatch):
    from notewarden.cli import review, ui

    _, state, props = scan_all(fake_notes, fake_llm)
    pending = [p for p in props.pending("secret") if not fake_notes.notes[p.note_id]["shared"]]
    bad = pending[0].note_id
    real = keepass.add_entries

    def flaky(db, pw, specs, keyfile=None):
        if any(s.notes == "BOOM" for s in specs):
            raise ValueError("All strings must be XML compatible")
        return real(db, pw, specs, keyfile)

    fake_notes.notes[bad]["body"] = "<div>BOOM</div>"
    monkeypatch.setattr(keepass, "add_entries", flaky)
    monkeypatch.setattr(ui, "choose", lambda *a, **k: "y")
    monkeypatch.setattr(ui, "password", lambda *a, **k: FAKE_PW)
    monkeypatch.setattr(keepass, "keepassxc_running", lambda: False)
    review.bulk_move_secrets(fake_notes, Config(keepass_db=str(kdbx)), state, props, fake_llm)
    assert fake_notes.notes[bad]["body"] == "<div>BOOM</div>"  # untouched
    assert all("Moved to KeePassXC" in fake_notes.notes[p.note_id]["body"] for p in pending[1:])
