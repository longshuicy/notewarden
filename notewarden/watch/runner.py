"""Runs Watch mode: the menu-bar app if rumps is installed, otherwise a quiet loop with notifications."""

from __future__ import annotations

import subprocess
import time
import traceback

from ..core import config
from ..core.notes_bridge import AppleNotes
from ..core.ollama import Ollama
from ..core.proposals import Proposals
from ..core.redact import redact
from ..core.state import State
from .watcher import CheckResult, check_once


def notify(message: str, title: str = "NoteWarden") -> None:
    """macOS notification. Callers must never pass note content."""
    script = f"display notification {_as_str(message)} with title {_as_str(title)}"
    subprocess.run(["osascript", "-e", script], capture_output=True)


def copy_to_clipboard(text: str) -> None:
    subprocess.run(["pbcopy"], input=text.encode(), check=False)  # via stdin, never argv


def _as_str(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _n(n: int, word: str) -> str:
    return f"{n} {word}{'s' if n != 1 else ''}"


def summary_message(r: CheckResult, pending: int) -> str | None:
    parts = []
    if r.new_secrets:
        parts.append(f"{_n(len(r.new_secrets), 'note')} may contain a secret. They are hidden until you review them.")
    if r.picture_secrets:
        k = len(r.picture_secrets)
        parts.append(f"{_n(k, 'note')} {'has' if k == 1 else 'have'} a picture that may show a password or code. "
                     "Have a look; NoteWarden can't move pictures to KeePassXC.")
    if r.new_manual_titles:
        parts.append(f"{_n(r.new_manual_titles, 'new note')} need{'s' if r.new_manual_titles == 1 else ''} "
                     "a title you add yourself (NoteWarden can't add it safely). There's a suggestion in the menu.")
    if parts:
        return " ".join(parts)
    if r.new_suggestions:
        return f"{_n(pending, 'suggestion')} waiting for review."
    return None


def run_one(backend=None) -> tuple[CheckResult, int]:
    cfg = config.load()
    backend = backend or AppleNotes()
    llm = Ollama(cfg.model, keep_alive=cfg.keep_alive)
    state, props = State(), Proposals()
    r = check_once(backend, llm, cfg, state, props)
    return r, len(props.pending())


def run_headless() -> None:
    while True:
        cfg = config.load()
        if not paused():
            try:
                r, pending = run_one()
                msg = summary_message(r, pending)
                if msg:
                    notify(msg)
            except Exception:  # keep running; log without content
                print(redact(f"check failed: {traceback.format_exc()}"), flush=True)
        time.sleep(cfg.watch_interval_minutes * 60)


def paused() -> bool:
    return (config.state_dir() / "paused").exists()


def set_paused(value: bool) -> None:
    p = config.state_dir() / "paused"
    if value:
        p.touch()
    else:
        p.unlink(missing_ok=True)


def run() -> None:
    try:
        from .menubar import run_menubar
    except ImportError:
        print("rumps not installed: running without a menu bar (notifications only).", flush=True)
        run_headless()
        return
    run_menubar()
