"""Encrypted backup of Apple Notes.

The one deliberate copy of note text. It is written only inside an AES-256 encrypted disk image
that `hdiutil` creates and mounts. The image password is typed by the user, passed to hdiutil on
stdin, and never stored. Two copies go inside:

1. export/  — every note as an HTML file, in folders mirroring Notes (easy to browse)
2. raw/     — exact copy of Notes' data folder (full restore; needs Full Disk Access)
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import plistlib
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .models import NotesBackend
from .state import now

NOTES_DATA = Path.home() / "Library" / "Group Containers" / "group.com.apple.notes"

RESTORE_MD = """# Restoring from this NoteWarden backup

Created {date}. Contains {notes} notes ({locked} locked notes are listed by title only).

## Find or restore a few notes
Open `export/`. Each folder matches a folder in Notes and each note is an HTML file.
Open a file in Safari, select all, copy, and paste into a new note.

## Restore everything (exact copy)
{raw_text}

1. Quit Notes on this Mac. **Turn off iCloud sync for Notes** first (System Settings → Apple ID
   → iCloud → Notes) or the old copy can sync over your other devices.
2. In Finder, Go → Go to Folder: `~/Library/Group Containers/`
3. Rename `group.com.apple.notes` to `group.com.apple.notes.before-restore`.
4. Copy `raw/group.com.apple.notes` from this backup into that folder.
5. Open Notes and check. Then decide whether to turn iCloud sync back on.

This backup contains any secrets your notes had. Keep it safe and delete it when no longer needed.
"""


class BackupError(Exception):
    pass


@dataclass
class BackupResult:
    image: Path
    notes: int = 0
    locked: int = 0
    folders: int = 0
    raw_copied: bool = False
    raw_reason: str = ""
    verified: bool = False
    problems: list[str] = field(default_factory=list)

    def to_state(self) -> dict:
        return {"date": now().isoformat(), "path": str(self.image), "notes": self.notes,
                "locked": self.locked, "raw_copy": self.raw_copied, "verified": self.verified}


def _safe(name: str, limit: int = 60) -> str:
    s = re.sub(r'[/:\\\x00-\x1f"*?<>|]+', "_", name).strip(" .") or "Untitled"
    return s[:limit]


def full_disk_access() -> bool:
    try:
        os.listdir(NOTES_DATA)
        return True
    except (PermissionError, FileNotFoundError):
        return False


def notes_running() -> bool:
    return subprocess.run(["pgrep", "-x", "Notes"], capture_output=True).returncode == 0


# ---- disk image -------------------------------------------------------------------


def create_encrypted_image(folder: Path, size_gb: int, password: str) -> tuple[Path, Path]:
    """Create an AES-256 encrypted sparse bundle, then mount it.

    The password goes to hdiutil on stdin (never argv or disk) and is not kept.
    """
    if not password:
        raise BackupError("A backup password is required.")
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M")
    image = folder / f"notes-{stamp}.sparsebundle"
    volname = f"NoteWarden-{stamp}"
    secret = password.encode() + b"\0"
    r = subprocess.run(
        ["hdiutil", "create", "-size", f"{size_gb}g", "-type", "SPARSEBUNDLE", "-fs", "APFS",
         "-encryption", "AES-256", "-volname", volname, "-stdinpass", str(image)],
        input=secret, capture_output=True,
    )
    if r.returncode != 0:
        raise BackupError(f"Could not create the encrypted disk image: {r.stderr.decode().strip()[:200]}")
    r = subprocess.run(["hdiutil", "attach", "-stdinpass", "-nobrowse", "-plist", str(image)],
                       input=secret, capture_output=True)
    del secret
    if r.returncode != 0:
        remove_partial(image)
        raise BackupError(f"The disk image was created but could not be opened: {r.stderr.decode().strip()[:200]}")
    mounts = [e["mount-point"] for e in plistlib.loads(r.stdout).get("system-entities", []) if "mount-point" in e]
    if not mounts:
        raise BackupError("The disk image was created but did not mount.")
    return image, Path(mounts[0])


def detach(mount: Path) -> None:
    subprocess.run(["hdiutil", "detach", str(mount)], capture_output=True)


# ---- export + raw copy -------------------------------------------------------------


def export_notes(backend: NotesBackend, dest: Path, progress: Callable[[int], None] | None = None,
                 result: BackupResult | None = None) -> BackupResult:
    """Write every note as HTML under dest/export. dest MUST be inside the encrypted volume."""
    res = result or BackupResult(image=dest)
    root = dest / "export"
    root.mkdir(parents=True, exist_ok=True)
    folders = {f.path for f in backend.folders() if f.name != "Recently Deleted"}
    res.folders = len(folders)
    manifest = []
    for i, note in enumerate(backend.iter_notes(), 1):
        if progress:
            progress(i)
        fdir = root / note.account / Path(*[_safe(p) for p in note.folder.split("/")])
        fdir.mkdir(parents=True, exist_ok=True)
        fname = f"{_safe(note.title)} [{hashlib.sha1(note.id.encode()).hexdigest()[:8]}].html"
        if note.locked:
            res.locked += 1
            body = "<p><i>This note is locked; scripts cannot read it. It is only in raw/.</i></p>"
        else:
            body = note.body
        page = (f"<!doctype html><meta charset='utf-8'><title>{html.escape(note.title)}</title>"
                f"<p style='color:#888;font:12px sans-serif'>Folder: {html.escape(note.folder)} · "
                f"Created {note.created:%Y-%m-%d} · Modified {note.modified:%Y-%m-%d %H:%M}</p>\n{body}")
        (fdir / fname).write_text(page)
        manifest.append({"id": note.id, "file": str((fdir / fname).relative_to(dest))})
        res.notes += 1
    (dest / "manifest.json").write_text(json.dumps({"notes": res.notes, "locked": res.locked,
                                                    "files": manifest}, indent=1))
    return res


def copy_raw(dest: Path, res: BackupResult) -> None:
    if not full_disk_access():
        res.raw_reason = "Full Disk Access not granted (exact copy skipped)"
        return
    if notes_running():
        res.raw_reason = "Notes was open (exact copy skipped; quit Notes and run backup again for it)"
        return
    r = subprocess.run(["ditto", str(NOTES_DATA), str(dest / "raw" / NOTES_DATA.name)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        res.raw_reason = "copy failed: " + r.stderr.strip()[:200]
        return
    res.raw_copied = True


def verify(backend: NotesBackend, dest: Path, res: BackupResult) -> None:
    expected = len(backend.list_notes())
    files = list((dest / "export").rglob("*.html"))
    if len(files) != expected or res.notes != expected:
        res.problems.append(f"expected {expected} notes, backup has {len(files)}")
    if skipped := getattr(backend, "skipped", []):
        res.problems.append(f"{len(skipped)} folder(s) could not be read, so their notes are missing")
    if res.raw_copied and not any((dest / "raw").rglob("NoteStore.sqlite")):
        res.problems.append("exact copy is missing NoteStore.sqlite")
    res.verified = not res.problems


def write_restore_guide(dest: Path, res: BackupResult) -> None:
    raw_text = ("The `raw/` folder holds an exact copy of Notes' data." if res.raw_copied
                else f"Not included in this backup: {res.raw_reason}.")
    (dest / "RESTORE.md").write_text(RESTORE_MD.format(
        date=now().strftime("%Y-%m-%d %H:%M"), notes=res.notes, locked=res.locked, raw_text=raw_text))


def remove_partial(image: Path) -> None:
    if image.exists() and image.suffix == ".sparsebundle":
        shutil.rmtree(image)
