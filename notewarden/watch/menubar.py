"""Menu-bar app for Watch mode (rumps). Shows suggestions; nothing changes until you approve."""

from __future__ import annotations

import subprocess
import threading
import traceback

import rumps
from AppKit import NSImage

from ..core import config, organize, titles
from ..core.apply import apply, reject
from ..core.notes_bridge import AppleNotes
from ..core.ollama import Ollama
from ..core.proposals import Proposals, batches
from ..core.redact import redact
from ..core.state import State
from . import runner

MAX_PER_SECTION = 15
SECTIONS = [("secret", "🔐 Possible secrets"), ("move", "📁 Filing"), ("title", "🏷 Titles"),
            ("manual_title", "✍️ Add a title yourself"), ("new_folder", "➕ New folders")]


# SF Symbols for the menu bar: normal, and when possible secrets are waiting.
ICON, ICON_SECRET = "shield.lefthalf.filled", "exclamationmark.shield.fill"


def _symbol(name: str):
    """A one-color menu-bar image. As a "template", macOS draws it white or black to match the bar."""
    image = NSImage.imageWithSystemSymbolName_accessibilityDescription_(name, "NoteWarden")
    if image is not None:
        image.setTemplate_(True)
    return image


def _label(p) -> str:
    if p.kind == "secret":
        return f"{p.title}  ({', '.join(p.detail.get('types', []))}, {p.confidence})"
    if p.kind == "move":
        return f"{p.title}  →  {p.detail['to']}"
    if p.kind == "title":
        return f"{p.title or '(untitled)'}  →  “{p.detail['title']}”"
    if p.kind == "manual_title":
        idea = f"“{p.detail['title']}”" if p.detail.get("title") else "(no suggestion)"
        return f"{p.title or '(untitled)'}  →  {idea}  — has {titles.reasons_text(p.detail.get('reasons', []))}"
    return p.title


class NoteWardenApp(rumps.App):
    def __init__(self):
        super().__init__("NoteWarden", quit_button=None)
        self.backend = AppleNotes()
        self._busy = threading.Lock()
        self._dirty = True
        self._shown: list[str] = []  # ids of the suggestions in the menu
        self._saved_at = 0.0
        self._last_error = ""
        cfg = config.load()
        self.check_timer = rumps.Timer(self.on_check_timer, cfg.watch_interval_minutes * 60)
        self.refresh_timer = rumps.Timer(self.on_refresh_timer, 2)
        self.check_timer.start()
        self.refresh_timer.start()
        self.rebuild()
        self.on_check_timer(None)

    # ---- background checks ----------------------------------------------------

    def on_check_timer(self, _):
        if runner.paused() or self._busy.locked():
            return
        threading.Thread(target=self._check, daemon=True).start()

    def _check(self):
        with self._busy:
            try:
                runner.run_one(self.backend, tell=runner.notify)
                self._last_error = ""
            except Exception as e:
                self._last_error = redact(str(e))[:120]
                print(redact(f"check failed: {traceback.format_exc()}"), flush=True)
            self._dirty = True

    def on_refresh_timer(self, _):
        # A check saves after every note: show new suggestions without waiting for it to finish.
        path = config.state_dir() / "proposals.json"
        saved_at = path.stat().st_mtime if path.exists() else 0.0
        if saved_at != self._saved_at:
            self._saved_at = saved_at
            self._dirty = self._dirty or [p.id for p in Proposals().pending()] != self._shown
        if self._dirty:
            self._dirty = False
            self.rebuild()

    # ---- menu -------------------------------------------------------------------

    def rebuild(self):
        props = Proposals()
        pending = props.pending()
        self._shown = [p.id for p in pending]
        n_secret = len(props.pending("secret"))
        self._set_symbol(ICON_SECRET if n_secret else ICON)
        self.title = f" {len(pending)}" if pending else ""

        self.menu.clear()
        if runner.paused():
            self.menu.add(rumps.MenuItem("Paused", callback=None))
        if self._last_error:
            self.menu.add(rumps.MenuItem(f"⚠️ {self._last_error}", callback=None))
        if not pending:
            self.menu.add(rumps.MenuItem("All tidy — nothing to review", callback=None))

        for kind, heading in SECTIONS:
            items = props.pending(kind)
            if not items:
                continue
            self.menu.add(rumps.separator)
            self.menu.add(rumps.MenuItem(f"{heading} ({len(items)})", callback=None))
            for p in items[:MAX_PER_SECTION]:
                item = rumps.MenuItem(_label(p))
                if kind == "manual_title":
                    if p.detail.get("title"):
                        item.add(rumps.MenuItem("Copy title and open the note",
                                                callback=self._cb(self.copy_and_open, p)))
                    else:
                        item.add(rumps.MenuItem("Open in Notes", callback=self._cb(self.open_note, p.note_id)))
                    item.add(rumps.MenuItem("Done — I added a title", callback=self._cb(self.approve, [p.id])))
                    item.add(rumps.MenuItem("Don't remind me", callback=self._cb(self.dismiss, [p.id])))
                    self.menu.add(item)
                    continue
                item.add(rumps.MenuItem("Approve", callback=self._cb(self.approve, [p.id])))
                item.add(rumps.MenuItem("Dismiss", callback=self._cb(self.dismiss, [p.id])))
                if p.note_id != "-":
                    item.add(rumps.MenuItem("Open in Notes", callback=self._cb(self.open_note, p.note_id)))
                self.menu.add(item)
            if len(items) > MAX_PER_SECTION:
                self.menu.add(rumps.MenuItem(f"…and {len(items) - MAX_PER_SECTION} more (notewarden review)",
                                             callback=None))
            if kind in ("move", "title") and len(items) > 1:
                self.menu.add(rumps.MenuItem(f"Approve all {len(items)}",
                                             callback=self._cb(self.approve, [p.id for p in items])))

        self.menu.add(rumps.separator)
        self.menu.add(rumps.MenuItem("Check now", callback=self.on_check_timer))
        self.menu.add(rumps.MenuItem("Resume watching" if runner.paused() else "Pause watching",
                                     callback=self.toggle_pause))
        undoable = [b for b in batches() if not b["undone"] and b["count"] and "secret" not in b["kinds"]]
        if undoable:
            b = undoable[0]
            self.menu.add(rumps.MenuItem(f"Undo last batch ({b['count']} change{'s' if b['count'] != 1 else ''})",
                                         callback=self._cb(self.undo, b["batch"])))
        self.menu.add(rumps.MenuItem("Open log folder", callback=self.open_logs))
        self.menu.add(rumps.MenuItem("Quit NoteWarden", callback=self.quit))

    def _set_symbol(self, name: str):
        # rumps' own `icon` only takes image files, so set the image it hands to the status bar.
        self._icon_nsimage = _symbol(name)
        if hasattr(self, "_nsapp"):  # exists once the app is running
            self._nsapp.setStatusBarIcon()

    def _cb(self, fn, arg):
        # Fine during a background check: saving merges both sides' changes.
        return lambda _: fn(arg)

    # ---- actions ------------------------------------------------------------------

    def ask_password(self) -> str | None:
        w = rumps.Window(message="Enter your KeePassXC master password. It is used once and not stored.",
                         title="NoteWarden — move secrets to KeePassXC", default_text="", ok="Move",
                         cancel="Cancel", dimensions=(260, 24), secure=True)
        r = w.run()
        return r.text if r.clicked else None

    def approve(self, ids: list[str]):
        cfg, state, props = config.load(), State(), Proposals()
        chosen = [p for p in props.pending() if p.id in ids]
        if any(p.kind == "secret" for p in chosen) and not cfg.keepass_db:
            rumps.alert("NoteWarden", "Set your KeePassXC database first: run `notewarden setup` in Terminal.")
            return
        try:
            res = apply(chosen, self.backend, cfg, state, props, self.ask_password, Ollama(cfg.model))
            if res.messages:
                runner.notify(redact(res.messages[0])[:200])
        except Exception as e:
            rumps.alert("NoteWarden", redact(str(e))[:300])
        self._dirty = True

    def dismiss(self, ids: list[str]):
        state, props = State(), Proposals()
        reject([p for p in props.pending() if p.id in ids], state, props)
        self._dirty = True

    def open_note(self, note_id: str):
        try:
            self.backend.show_note(note_id)
        except Exception as e:
            rumps.alert("NoteWarden", redact(str(e))[:200])

    def copy_and_open(self, p):
        runner.copy_to_clipboard(p.detail["title"])
        self.open_note(p.note_id)
        runner.notify("Title copied. Click at the very start of the note, paste, "
                                             "press Return. NoteWarden notices it on the next check.")

    def toggle_pause(self, _):
        runner.set_paused(not runner.paused())
        self._dirty = True

    def undo(self, batch: str):
        if rumps.alert("Undo last batch?", "Notes will be moved back / added titles removed.", ok="Undo",
                       cancel="Cancel") != 1:
            return
        n, problems = organize.undo(batch, self.backend, State())
        runner.notify(f"Undid {n} change(s)." + (f" {len(problems)} skipped." if problems
                                                                        else ""))
        self._dirty = True

    def open_logs(self, _):
        subprocess.run(["open", str(config.state_dir())])

    def quit(self, _):
        rumps.quit_application()


def run_menubar() -> None:
    NoteWardenApp().run()
