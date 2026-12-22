"""Write note contents into a KeePassXC (.kdbx) database and verify them.

The master password is passed in by the caller (read from a prompt), used once, and dropped.
Nothing here prints or returns entry contents.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from pykeepass import PyKeePass
from pykeepass.entry import Entry
from pykeepass.exceptions import CredentialsError


class KeePassError(Exception):
    pass


@dataclass
class EntrySpec:
    title: str
    notes: str
    group: list[str]  # e.g. ["Imported from Apple Notes", "Random"]
    username: str = ""
    password: str = ""
    url: str = ""


# Characters XML 1.0 (and so .kdbx) cannot store. Notes text sometimes has them (e.g. \x0b line breaks).
_XML_BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


def xml_safe(s: str | None) -> str:
    """Vertical tab / form feed become newlines; other unstorable characters are dropped."""
    s = (s or "").replace("\x0b", "\n").replace("\x0c", "\n")
    return _XML_BAD.sub("", s)


def _sha(s: str | None) -> str:
    return hashlib.sha256((s or "").encode()).hexdigest()


def keepassxc_running() -> bool:
    """If the KeePassXC app has the database open, it will need to reload/merge our change."""
    import subprocess

    return subprocess.run(["pgrep", "-x", "KeePassXC"], capture_output=True).returncode == 0


def open_db(db: Path, password: str, keyfile: str | None = None) -> PyKeePass:
    if not db.exists():
        raise KeePassError(f"KeePassXC database not found: {db}")
    try:
        return PyKeePass(str(db), password=password, keyfile=keyfile or None)
    except CredentialsError:
        raise KeePassError("Wrong master password (or key file).") from None


def check_password(db: Path, password: str, keyfile: str | None = None) -> None:
    open_db(db, password, keyfile)


def _group(kp: PyKeePass, path: list[str]):
    g = kp.root_group
    for name in path:
        nxt = next((c for c in g.subgroups if c.name == name), None)
        g = nxt or kp.add_group(g, name)
    return g


def _unique_title(group, title: str) -> str:
    existing = {e.title for e in group.entries}
    if title not in existing:
        return title
    i = 2
    while f"{title} ({i})" in existing:
        i += 1
    return f"{title} ({i})"


def add_entries(db: Path, password: str, specs: list[EntrySpec], keyfile: str | None = None) -> list[str]:
    """Add entries, save, re-open and verify every one. Returns entry paths ("Group/Sub/Title").

    Raises KeePassError if anything fails verification; in that case the caller must not touch
    the original notes.
    """
    kp = open_db(db, password, keyfile)
    added = []
    for s in specs:
        s = EntrySpec(title=xml_safe(s.title), notes=xml_safe(s.notes), group=[xml_safe(x) for x in s.group],
                      username=xml_safe(s.username), password=xml_safe(s.password), url=xml_safe(s.url))
        g = _group(kp, s.group)
        title = _unique_title(g, s.title or "Untitled note")
        # Not kp.add_entry(): its duplicate check builds an XPath from the title and crashes on titles
        # with both ' and " in them. _unique_title already avoids duplicates.
        e = Entry(title=title, username=s.username or "", password=s.password or "", url=s.url or None,
                  notes=s.notes, kp=kp)
        g.append(e)
        added.append((s.group, title, _sha(s.notes), _sha(s.password), e.uuid))
    kp.save()
    del kp

    kp2 = open_db(db, password, keyfile)
    paths = []
    for group, title, notes_h, pw_h, uid in added:
        e = kp2.find_entries(uuid=uid, first=True)
        if e is None or _sha(e.notes) != notes_h or _sha(e.password) != pw_h:
            raise KeePassError(f"Verification failed for entry '{'/'.join(group + [title])}'.")
        paths.append("/".join(group + [title]))
    del kp2
    return paths
