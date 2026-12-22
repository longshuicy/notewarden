"""Settings and file locations.

Config lives in ~/.config/notewarden/, state in ~/Library/Application Support/NoteWarden/.
Set NOTEWARDEN_HOME to put both under one folder (tests do this).
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_CONFIG = """\
# NoteWarden settings. Edit freely; comments explain each option.

[ollama]
# Local model used for finding secrets, choosing folders and writing titles.
# `notewarden doctor` lists the models you have installed.
model = "{model}"
# How long Ollama keeps the model in memory after a request.
keep_alive = "5m"

[keepass]
# Path to your KeePassXC database. Keep it OUTSIDE iCloud Drive, e.g. ~/Vaults/
database = ""
# Optional key file used together with the master password.
keyfile = ""
# Group that imported notes go into (the note's folder is added below it).
group = "Imported from Apple Notes"

[secrets]
# What happens to a note after its secret is safely in KeePassXC:
#   "replace"  -> body becomes "Moved to KeePassXC: <entry>" (keeps the note findable)
#   "delete"   -> note goes to Recently Deleted (Notes empties it after 30 days)
after_move = "replace"
# Which notes the local model reads (Gitleaks + patterns always check every note):
#   "likely" -> only notes with a hint (words like password/pin/code, mixed letter+digit strings,
#               long numbers). Much faster.
#   "all"    -> every note. Slowest, catches the oddest cases.
model_check = "likely"

[backup]
# Where encrypted backups are stored.
folder = "~/NoteWarden Backups"
# Changes to notes need a verified backup at most this many days old.
# 0 = one backup is enough (it never expires; rely on Time Machine afterwards).
max_age_days = 7

[organize]
# Notes the model is unsure about: "none" = no suggestion, "review" = suggest the Review folder.
low_confidence = "none"

[titles]
# What reads pictures in notes that are mostly pictures, so they still get a folder and a title.
#   ""  or "apple": Apple's built-in Vision (text in pictures + photo labels), no download.
#                   Needs: uv tool install --editable '.[menubar,vision]' --force   (in the NotesWarden folder)
#   "off":          don't read pictures
#   an Ollama model, e.g. "qwen2.5vl:7b" (`ollama pull` it first): describes photos without text better
# Pictures stay in memory; text read from them gets a stricter secret check than typed text.
vision_model = ""

[watch]
# Minutes between checks for new or changed notes.
interval_minutes = 5
# Skip notes edited more recently than this (you are probably still typing).
settle_minutes = 2

[exclude]
# Folders NoteWarden never reads or changes.
folders = []
"""


def _home() -> Path | None:
    h = os.environ.get("NOTEWARDEN_HOME")
    return Path(h).expanduser() if h else None


def config_dir() -> Path:
    h = _home()
    return h / "config" if h else Path.home() / ".config" / "notewarden"


def state_dir() -> Path:
    h = _home()
    return h / "state" if h else Path.home() / "Library" / "Application Support" / "NoteWarden"


def config_path() -> Path:
    return config_dir() / "config.toml"


def folders_path() -> Path:
    return config_dir() / "folders.yaml"


def ensure_dirs() -> None:
    for d in (config_dir(), state_dir()):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)


@dataclass
class Config:
    model: str = "gpt-oss:20b"
    keep_alive: str = "5m"
    keepass_db: str = ""
    keepass_keyfile: str = ""
    keepass_group: str = "Imported from Apple Notes"
    after_move: str = "replace"
    model_check: str = "likely"
    backup_folder: str = "~/NoteWarden Backups"
    backup_max_age_days: int = 7
    low_confidence: str = "none"
    vision_model: str = ""
    watch_interval_minutes: int = 5
    watch_settle_minutes: int = 2
    exclude_folders: list[str] = field(default_factory=list)


def write_default_config(model: str = "gpt-oss:20b") -> Path:
    ensure_dirs()
    p = config_path()
    if not p.exists():
        p.write_text(DEFAULT_CONFIG.format(model=model))
        os.chmod(p, 0o600)
    return p


def load() -> Config:
    p = config_path()
    if not p.exists():
        return Config()
    d = tomllib.loads(p.read_text())
    o, k, s, b = d.get("ollama", {}), d.get("keepass", {}), d.get("secrets", {}), d.get("backup", {})
    org, w, ex = d.get("organize", {}), d.get("watch", {}), d.get("exclude", {})
    t = d.get("titles", {})
    c = Config()
    c.model = o.get("model", c.model)
    c.keep_alive = o.get("keep_alive", c.keep_alive)
    c.keepass_db = k.get("database", "")
    c.keepass_keyfile = k.get("keyfile", "")
    c.keepass_group = k.get("group", c.keepass_group)
    c.after_move = s.get("after_move", c.after_move)
    if c.after_move not in ("replace", "delete"):
        raise ValueError('secrets.after_move must be "replace" or "delete"')
    c.model_check = s.get("model_check", c.model_check)
    if c.model_check not in ("likely", "all"):
        raise ValueError('secrets.model_check must be "likely" or "all"')
    c.backup_folder = b.get("folder", c.backup_folder)
    c.backup_max_age_days = int(b.get("max_age_days", c.backup_max_age_days))
    c.low_confidence = org.get("low_confidence", c.low_confidence)
    c.vision_model = str(t.get("vision_model", "")).strip()
    c.watch_interval_minutes = int(w.get("interval_minutes", c.watch_interval_minutes))
    c.watch_settle_minutes = int(w.get("settle_minutes", c.watch_settle_minutes))
    c.exclude_folders = list(ex.get("folders", []))
    return c


def set_value(section: str, key: str, value: str) -> None:
    """Rewrite one `key = "value"` line in a section, keeping comments."""
    p = write_default_config()
    lines = p.read_text().splitlines()
    cur, done = None, False
    for i, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            cur = s[1:-1]
        elif cur == section and s.split("=")[0].strip() == key:
            lines[i] = f'{key} = "{value}"'
            done = True
            break
    if not done:
        raise KeyError(f"{section}.{key} not found in config")
    p.write_text("\n".join(lines) + "\n")
