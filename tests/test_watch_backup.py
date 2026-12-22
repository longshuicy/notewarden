"""Mode 2 (watcher) and the backup export."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from notewarden.core import backup, organize, titles
from notewarden.core.apply import apply, reject
from notewarden.core.config import Config
from notewarden.core.models import NotesError, NotesNotAllowed
from notewarden.core.proposals import Proposal, Proposals
from notewarden.core.state import State
from notewarden.core.storage import merge_changes
from notewarden.watch import launchagent
from notewarden.watch.runner import Teller, summary_message
from notewarden.watch.watcher import CheckResult, check_once
from tests.test_safety import assert_no_secrets_in

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


def setup_watch(fake_notes, fake_llm):
    folders, _ = organize.plan(fake_notes.iter_notes(), fake_llm, [])
    organize.save_structure(folders, [], None)
    organize.accept_structure()
    state = State()
    state.last_check = T0
    state.save()


def check(fake_notes, fake_llm, at, cfg=None):
    return check_once(fake_notes, fake_llm, cfg or Config(), State(), Proposals(), at=at)


def test_first_run_only_sets_start_time(fake_notes, fake_llm):
    r = check(fake_notes, fake_llm, T0)
    assert r.changed == 0 and State().last_check == T0


def test_new_secret_is_flagged_and_notified(fake_notes, fake_llm, nw_home):
    setup_watch(fake_notes, fake_llm)
    fake_notes.user_edit("n1", "<div>Gym</div><div>locker PIN = 4821</div>", T0 + timedelta(minutes=1))
    r = check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    assert r.checked == 1 and len(r.new_secrets) == 1
    assert "n1" in State().flagged()
    assert not Proposals().pending("move")  # no filing while a secret is in it
    msg = summary_message(r, 1)
    assert "secret" in msg and "4821" not in msg and "Gym" not in msg
    assert_no_secrets_in(nw_home)


def test_new_note_gets_folder_suggestion(fake_notes, fake_llm):
    setup_watch(fake_notes, fake_llm)
    fake_notes.user_edit("n7", fake_notes.notes["n7"]["body"] + "<div>Day 3: Gion</div>", T0 + timedelta(minutes=1))
    r = check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    assert r.new_suggestions == 1
    assert Proposals().pending("move")[0].detail["to"] == "Travel"


def test_notes_being_edited_wait_until_settled(fake_notes, fake_llm):
    setup_watch(fake_notes, fake_llm)
    edit_at = T0 + timedelta(minutes=9)
    fake_notes.user_edit("n7", fake_notes.notes["n7"]["body"], edit_at)
    r = check(fake_notes, fake_llm, T0 + timedelta(minutes=10))  # edited 1 min ago
    assert r.skipped_settling == 1 and r.checked == 0
    r = check(fake_notes, fake_llm, T0 + timedelta(minutes=15))
    assert r.checked == 1


def test_own_edits_are_ignored(fake_notes, fake_llm):
    setup_watch(fake_notes, fake_llm)
    meta = fake_notes.set_body("n1", fake_notes.notes["n1"]["body"])
    fake_notes.notes["n1"]["modified"] = T0 + timedelta(minutes=1)
    s = State()
    s.record_own_edit("n1", T0 + timedelta(minutes=1))
    s.save()
    r = check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    assert r.changed == 1 and r.checked == 0
    assert meta


def test_backup_export_and_verify(fake_notes, tmp_path):
    dest = tmp_path / "vol"
    res = backup.export_notes(fake_notes, dest, result=backup.BackupResult(image=dest))
    backup.verify(fake_notes, dest, res)
    backup.write_restore_guide(dest, res)
    assert res.verified, res.problems
    assert res.notes == 11 and res.locked == 1  # Recently Deleted is not exported
    files = list((dest / "export").rglob("*.html"))
    assert len(files) == 11
    assert (dest / "RESTORE.md").exists() and (dest / "manifest.json").exists()
    locked = [f for f in files if "Locked note" in f.name]
    assert locked and "scripts cannot read it" in locked[0].read_text()


def test_launchagent_plist():
    p = launchagent.build_plist()
    assert p["Label"] == launchagent.LABEL and p["RunAtLoad"]
    assert p["ProgramArguments"][-2:] == ["watch", "--run"] or p["ProgramArguments"][-1] == "--run"
    assert "PASSWORD" not in str(p).upper()


def test_backup_password_goes_on_stdin_not_argv(tmp_path, monkeypatch):
    import plistlib as pl

    calls = []

    class R:
        def __init__(self, cmd):
            self.returncode, self.stderr = 0, b""
            self.stdout = pl.dumps({"system-entities": [{"mount-point": str(tmp_path / "mnt")}]})

    def fake_run(cmd, input=None, **kw):
        calls.append((cmd, input))
        return R(cmd)

    monkeypatch.setattr(backup.subprocess, "run", fake_run)
    image, mount = backup.create_encrypted_image(tmp_path, 1, "s3cret-backup-pw")
    assert [c[0][1] for c in calls] == ["create", "attach"]
    for cmd, inp in calls:
        assert "s3cret-backup-pw" not in " ".join(cmd)
        assert inp == b"s3cret-backup-pw\0"
    assert mount == tmp_path / "mnt"


def test_max_age_zero_means_one_backup_is_enough():
    from notewarden.cli import commands as c
    from notewarden.core import config

    ctx = c.Ctx(backend=None)
    old = (datetime.now(UTC) - timedelta(days=90)).isoformat()
    ctx.state.backup = {"verified": True, "notes": 1, "date": old}
    assert not c.require_backup(ctx)  # default 7 days: too old
    config.set_value("backup", "max_age_days", "0")
    ctx.cfg = config.load()
    assert ctx.cfg.backup_max_age_days == 0
    assert c.require_backup(ctx)  # 0 = never expires
    ctx.state.backup = None
    assert not c.require_backup(ctx)  # still need one backup


def test_one_unreadable_note_does_not_stop_the_check(fake_notes, fake_llm, monkeypatch):
    setup_watch(fake_notes, fake_llm)
    for nid in ("n1", "n7"):
        fake_notes.user_edit(nid, fake_notes.notes[nid]["body"], T0 + timedelta(minutes=1))
    real = fake_notes.get_note

    def get_note(nid):
        if nid == "n1":
            raise NotesError("Can't get object. (-1728)")
        return real(nid)

    monkeypatch.setattr(fake_notes, "get_note", get_note)
    assert check(fake_notes, fake_llm, T0 + timedelta(minutes=10)).checked == 1
    monkeypatch.setattr(fake_notes, "get_note", real)
    assert check(fake_notes, fake_llm, T0 + timedelta(minutes=15)).checked == 1  # only n1 is retried
    assert State().last_check == T0 + timedelta(minutes=15)


def test_backup_with_a_skipped_folder_is_not_verified(fake_notes, tmp_path):
    res = backup.export_notes(fake_notes, tmp_path)
    backup.verify(fake_notes, tmp_path, res)
    assert res.verified
    fake_notes.skipped = ["(name unknown): Notes couldn't open it"]
    backup.verify(fake_notes, tmp_path, res)
    assert not res.verified


def test_folder_walk_skips_and_counts_a_folder_notes_cant_get():
    """Runs the real folder-walking script against a made-up Notes object (never the Notes app)."""
    import json
    import subprocess

    from notewarden.core.notes_bridge import _PRELUDE

    fake = """({accounts: () => [{name: () => "iCloud", folders: () => [
      folder("Good", [folder("Child", [])]), {name: bad, id: bad, folders: Object.assign(bad, {id: bad})},
      folder("Last", [])]}]})"""
    helpers = """
function bad() { throw new Error("Can't get object."); }
function folder(name, kids) {
  return {name: () => name, id: () => name, folders: Object.assign(() => kids, {id: () => kids.map(k => k.id())})};
}
"""
    assert _PRELUDE.count('Application("Notes")') == 1
    script = helpers + _PRELUDE.replace('Application("Notes")', fake) + (
        "const got = allFolders().map(f => f.path); JSON.stringify([got, unreadable]);")
    r = subprocess.run(["osascript", "-l", "JavaScript", "-"], input=script, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [["Good", "Good/Child", "Last"], 1]


def edit_two(fake_notes):
    """n1 is the older edit, n7 the newer one."""
    fake_notes.user_edit("n1", fake_notes.notes["n1"]["body"], T0 + timedelta(minutes=1))
    fake_notes.user_edit("n7", fake_notes.notes["n7"]["body"] + "<div>Day 3: Gion</div>", T0 + timedelta(minutes=2))


def test_newest_first_and_a_stopped_check_keeps_its_progress(fake_notes, fake_llm, monkeypatch):
    setup_watch(fake_notes, fake_llm)
    edit_two(fake_notes)
    real, read = fake_notes.get_note, []

    def get_note(nid):
        read.append(nid)
        if nid == "n1":
            raise RuntimeError("stopped")
        return real(nid)

    monkeypatch.setattr(fake_notes, "get_note", get_note)
    with pytest.raises(RuntimeError):
        check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    assert read == ["n7", "n1"]
    assert [p.note_id for p in Proposals().pending("move")] == ["n7"]  # already saved
    assert State().last_check == T0

    monkeypatch.setattr(fake_notes, "get_note", real)
    assert check(fake_notes, fake_llm, T0 + timedelta(minutes=15)).checked == 1  # only n1 is left
    fake_notes.user_edit("n7", fake_notes.notes["n7"]["body"], T0 + timedelta(minutes=16))
    assert check(fake_notes, fake_llm, T0 + timedelta(minutes=20)).checked == 1  # edited again: checked again


def test_answers_given_during_a_check_are_kept(fake_notes, fake_llm, monkeypatch):
    setup_watch(fake_notes, fake_llm)
    edit_two(fake_notes)
    real = fake_notes.get_note

    def get_note(nid):
        if nid == "n1":  # n7 was just checked: you dismiss its suggestion from another process
            props = Proposals()
            reject(props.pending("move"), State(), props)
        return real(nid)

    monkeypatch.setattr(fake_notes, "get_note", get_note)
    check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    assert [p.status for p in Proposals().items if p.note_id == "n7"] == ["rejected"]
    assert any(k.startswith("move:n7:") for k in State().data["dismissed"])


def test_a_review_left_open_keeps_what_the_watcher_saves():
    first = Proposals()
    first.add(Proposal(kind="move", note_id="a", title="A", folder="X", detail={"to": "Y"}))
    first.save()
    review_state, review = State(), Proposals()  # opened before the watcher saves
    mine = review.pending()[0]

    state, props = State(), Proposals()
    state.watched("b", T0)
    props.add(Proposal(kind="move", note_id="b", title="B", folder="X", detail={"to": "Y"}))
    props.add(Proposal(kind="move", note_id="a", title="A", folder="X", detail={"to": "Z"}))  # replaces mine
    reject([mine], review_state, review)
    state.save()
    props.save()

    assert {(p.note_id, p.status) for p in Proposals().items} == {("a", "rejected"), ("b", "pending")}
    assert State().is_watched("b", T0) and State().is_dismissed(mine.key)


def test_merge_changes():
    base = {"a": 1, "b": {"x": 1, "y": 1}, "l": [1, 2], "gone": 1}
    mine = {"a": 1, "b": {"x": 2, "y": 1}, "l": [1, 2, 3]}
    disk = {"a": 5, "b": {"x": 1, "y": 1, "z": 9}, "l": [2, 4], "gone": 1}
    assert merge_changes(base, mine, disk) == {"a": 5, "b": {"x": 2, "y": 1, "z": 9}, "l": [2, 4, 3]}


def waiting(fake_notes, fake_llm):
    """One filing suggestion and one title reminder, both waiting."""
    setup_watch(fake_notes, fake_llm)
    edit_two(fake_notes)
    check(fake_notes, fake_llm, T0 + timedelta(minutes=10))
    props = Proposals()
    props.add(Proposal(kind="manual_title", note_id="n11", title="", folder="Notes", detail={"title": "Sink"}))
    props.save()
    return props


def test_no_permission_for_notes_keeps_every_suggestion(fake_notes, fake_llm, monkeypatch):
    props = waiting(fake_notes, fake_llm)

    def refuse(*a, **kw):
        raise NotesNotAllowed("not allowed")

    for name in ("get_note", "ensure_folder", "move_note", "move_notes"):
        monkeypatch.setattr(fake_notes, name, refuse)
    with pytest.raises(NotesNotAllowed):
        apply(props.pending("move"), fake_notes, Config(), State(), props)
    with pytest.raises(NotesNotAllowed):
        titles.settle_manual_titles(fake_notes, props)
    props.save()
    assert {p.kind for p in Proposals().pending()} == {"move", "manual_title"}


def test_reminder_goes_only_when_the_note_is_really_gone(fake_notes, fake_llm, monkeypatch):
    props = waiting(fake_notes, fake_llm)
    for message, left in (("Notes did not answer in time.", 1), ("note not found", 0)):
        def fail(nid, message=message):
            raise NotesError(message)

        monkeypatch.setattr(fake_notes, "get_note", fail)
        titles.settle_manual_titles(fake_notes, props)
        assert len(props.pending("manual_title")) == left


def test_reopening_a_finished_suggestion_is_saved(fake_notes, fake_llm):
    props = waiting(fake_notes, fake_llm)
    p = props.pending("move")[0]
    p.status = "failed"
    props.save()
    p.status = "pending"
    props.save()
    assert p.id in {q.id for q in Proposals().pending()}


def test_notifies_on_the_first_find_then_only_now_and_then():
    told, now = [], [0.0]
    t = Teller(told.append, clock=lambda: now[0])
    r = CheckResult()
    t(r, 0)
    assert not told
    r.new_suggestions = 1
    t(r, 1)
    assert len(told) == 1
    r.new_suggestions = 2
    t(r, 2)
    assert len(told) == 1  # too soon
    now[0] = 601
    t(r, 2)
    t(r, 2)
    assert len(told) == 2
    t(r, 2, done=True)
    assert len(told) == 2  # nothing new at the end
    r.new_manual_titles = 1
    t(r, 3, done=True)
    assert len(told) == 3 and "title you add yourself" in told[-1]
