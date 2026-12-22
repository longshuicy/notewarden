"""Mode 2 (watcher) and the backup export."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from notewarden.core import backup, organize
from notewarden.core.config import Config
from notewarden.core.proposals import Proposals
from notewarden.core.state import State
from notewarden.watch import launchagent
from notewarden.watch.runner import summary_message
from notewarden.watch.watcher import check_once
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
