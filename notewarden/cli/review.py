"""Interactive review screens for pending suggestions."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path

from rich.panel import Panel

from ..core import keepass, titles
from ..core.apply import apply, reject
from ..core.config import Config
from ..core.models import NotesBackend
from ..core.ollama import Ollama
from ..core.proposals import Proposal, Proposals
from ..core.redact import redact
from ..core.state import State
from ..core.text import html_to_text
from . import ui


def _password_prompt(cfg: Config):
    def ask() -> str | None:
        db = Path(cfg.keepass_db).expanduser()
        if keepass.keepassxc_running():
            ui.warn("KeePassXC is open. If it has this database unlocked, lock it or quit it first,\n"
                    "  otherwise KeePassXC will ask to merge the changes NoteWarden makes.")
        for _ in range(3):
            pw = ui.password()
            if not pw:
                return None
            try:
                keepass.check_password(db, pw, cfg.keepass_keyfile or None)
                return pw
            except keepass.KeePassError as e:
                ui.fail(str(e))
        return None
    return ask


def review_secrets(backend: NotesBackend, cfg: Config, state: State, props: Proposals, llm: Ollama | None) -> None:
    items = props.pending("secret")
    if not items:
        ui.ok("No notes with secrets waiting for review.")
        return
    if not cfg.keepass_db:
        ui.fail("Set your KeePassXC database first (notewarden setup, or keepass.database in the config).")
        return
    after = ("its text will be replaced with “🔐 Moved to KeePassXC: <entry>”" if cfg.after_move == "replace"
             else "it will go to Recently Deleted")
    ui.explain(f"For each note: [m]ove to KeePassXC, [n]ot a secret, [s]kip for now, [q]uit.\n"
               f"After a note is safely in KeePassXC, {after}.")
    approve, notsecret = [], []
    for i, p in enumerate(items, 1):
        try:
            note = backend.get_note(p.note_id)
        except Exception:
            p.status = "failed"
            continue
        preview = redact(html_to_text(note.body))[:600]
        ui.console.print(Panel(
            f"[dim]Folder:[/] {p.folder}   [dim]Found:[/] {', '.join(p.detail.get('types', []))}   "
            f"[dim]Confidence:[/] {p.confidence}\n\n{preview}",
            title=f"[{i}/{len(items)}] {p.title}", title_align="left", border_style="yellow"))
        c = ui.choose("Move / Not a secret / Skip / Quit", ["m", "n", "s", "q"], default="m")
        if c == "q":
            break
        if c == "m":
            approve.append(p)
        elif c == "n":
            notsecret.append(p)
    reject(notsecret, state, props)
    if approve:
        ui.console.print(f"\nMoving {len(approve)} note(s) to KeePassXC…")
        pw = _password_prompt(cfg)()  # asked before the progress bar starts, so the two don't mix
        if not pw:
            ui.warn("No KeePassXC password given. Nothing in Notes was changed.")
            return
        try:
            with ui.progress("Moving to KeePassXC", len(approve)) as tick:
                res = apply(approve, backend, cfg, state, props, lambda: pw, llm, progress=tick)
        except keepass.KeePassError as e:
            ui.fail(f"{e} Nothing in Notes was changed.")
            return
        finally:
            del pw
        for m in res.messages:
            ui.console.print("  " + redact(m))
    props.save()


def review_moves(backend: NotesBackend, cfg: Config, state: State, props: Proposals) -> None:
    items = props.pending("move")
    if not items:
        ui.ok("No filing suggestions waiting.")
        return
    groups: dict[str, list[Proposal]] = defaultdict(list)
    for p in items:
        groups[p.detail["to"]].append(p)
    ui.explain("Suggestions are grouped by destination. For each group: [a]pprove all, [p]ick one by one,\n"
               "[r]eject all, [l]ater, or [q]uit. Every applied batch can be undone.")
    approved, rejected = [], []
    for dest, ps in sorted(groups.items(), key=lambda kv: -len(kv[1])):
        ui.console.print(f"\n[bold]Move {len(ps)} note(s) → {dest}[/]")
        for p in ps[:12]:
            ui.console.print(f"   • {p.title}  [dim](from {p.folder}, {p.confidence})[/]")
        if len(ps) > 12:
            ui.console.print(f"   [dim]…and {len(ps) - 12} more[/]")
        c = ui.choose("Approve all / Pick / Reject / Later / Quit", ["a", "p", "r", "l", "q"], default="a")
        if c == "q":
            break
        if c == "a":
            approved += ps
        elif c == "r":
            rejected += ps
        elif c == "p":
            for p in ps:
                if ui.ask(f"  {p.title} → {dest}?", default=True):
                    approved.append(p)
                else:
                    rejected.append(p)
    reject(rejected, state, props)
    if approved:
        with ui.progress("Moving notes", len(approved)) as tick:
            res = apply(approved, backend, cfg, state, props, progress=tick)
        _show_result(res.messages, approved)


def _show_result(messages: list[str], approved: list[Proposal]) -> None:
    failed = [p for p in approved if p.status == "failed"]
    if len(failed) < len(approved):
        for m in messages:
            ui.ok(m)
    for p in failed:
        ui.warn(f"{p.title or '(untitled)'}: not changed ({redact(p.error)[:150]})")


def review_titles(backend: NotesBackend, cfg: Config, state: State, props: Proposals) -> None:
    items = props.pending("title")
    if not items:
        ui.ok("No title suggestions waiting.")
        return
    for p in items:
        ui.console.print(f"   • {p.title or '(untitled)'}  →  [bold]{p.detail['title']}[/]  [dim]({p.folder})[/]")
    ui.explain("The title is added as a new first line of the note.")
    c = ui.choose("Approve all / Pick / Reject all / Later", ["a", "p", "r", "l"], default="p")
    approved, rejected = [], []
    if c == "a":
        approved = items
    elif c == "r":
        rejected = items
    elif c == "p":
        for p in items:
            ans = ui.choose(f"  “{p.detail['title']}” for {p.title or '(untitled)'}? yes / no / edit",
                            ["y", "n", "e"], default="y")
            if ans == "e":
                new = ui.text("  New title", p.detail["title"]).strip()
                if new and redact(new) == new:
                    p.detail["title"] = new
                    approved.append(p)
            elif ans == "y":
                approved.append(p)
            else:
                rejected.append(p)
    reject(rejected, state, props)
    if approved:
        with ui.progress("Adding titles", len(approved)) as tick:
            res = apply(approved, backend, cfg, state, props, progress=tick)
        _show_result(res.messages, approved)


def review_manual_titles(backend: NotesBackend, cfg: Config, state: State, props: Proposals) -> None:
    done = titles.settle_manual_titles(backend, props)
    props.save()
    if done:
        ui.ok(f"{done} reminder(s) cleared: those notes have a title now.")
    items = props.pending("manual_title")
    if not items:
        ui.ok("No notes waiting for a title from you.")
        return
    ui.explain("These notes need a title, but rewriting them could damage their content.\n"
               "[c] copies the suggestion and opens the note: click at the very start, paste, press Return.")
    from ..watch.runner import copy_to_clipboard

    finished, dismissed = [], []
    for p in items:
        idea = f"“{p.detail['title']}”" if p.detail.get("title") else "(no suggestion)"
        ui.console.print(f"   • {p.title or '(untitled)'}  →  [bold]{idea}[/]  "
                         f"[dim]({p.folder}; has {titles.reasons_text(p.detail.get('reasons', []))})[/]")
        ans = ui.choose("  copy & open / done / don't remind / later / quit",
                        ["c", "d", "x", "l", "q"], default="c" if p.detail.get("title") else "l")
        if ans == "q":
            break
        if ans == "c":
            if p.detail.get("title"):
                copy_to_clipboard(p.detail["title"])
            try:
                backend.show_note(p.note_id)
            except Exception as e:
                ui.warn(f"Couldn't open it: {redact(str(e))[:100]}")
            if ui.ask("  Added the title?", default=True):
                finished.append(p)
        elif ans == "d":
            finished.append(p)
        elif ans == "x":
            dismissed.append(p)
    reject(dismissed, state, props)
    if finished:
        apply(finished, backend, cfg, state, props)
        ui.ok(f"{len(finished)} done.")


def review_new_folders(backend: NotesBackend, cfg: Config, state: State, props: Proposals) -> None:
    items = props.pending("new_folder")
    approved, rejected = [], []
    for p in items:
        if ui.ask(f"Create folder “{p.detail['to']}” for {len(p.detail.get('notes', []))} notes that fit nowhere?"):
            approved.append(p)
        else:
            rejected.append(p)
    reject(rejected, state, props)
    if approved:
        for m in apply(approved, backend, cfg, state, props).messages:
            ui.ok(m)


RANK = {"low": 0, "medium": 1, "high": 2}
BULK_BATCH = 25


def bulk_move_secrets(backend: NotesBackend, cfg: Config, state: State, props: Proposals, llm: Ollama | None,
                      min_confidence: str = "low", delete: bool = False, fields: bool = False) -> None:
    """Move every pending secret note to KeePassXC in one go, in saved batches."""
    from ..core import guard
    from ..core.state import write_lock

    items = [p for p in props.pending("secret") if RANK.get(p.confidence, 0) >= RANK[min_confidence]]
    if not items:
        ui.ok("No notes with secrets waiting.")
        return
    if not cfg.keepass_db:
        ui.fail("Set your KeePassXC database first (notewarden setup, or keepass.database in the config).")
        return
    by = {k: sum(p.confidence == k for p in items) for k in ("high", "medium", "low")}
    ui.console.print(f"[bold]{len(items)} notes[/] will move to KeePassXC: "
                     f"{by['high']} high · {by['medium']} medium · {by['low']} low confidence.")
    if delete:
        ui.explain("Each note goes to Recently Deleted once its entry is saved and checked.")
    else:
        ui.explain("Each note is kept, with its text replaced by “🔐 Moved to KeePassXC: <entry>”, so you can\n"
                   "clean up later. When you're happy, `notewarden trash-moved` sends those to Recently Deleted.\n"
                   "Wrongly moved one? Copy its text back from the KeePassXC entry.")
    if ui.choose("Move them all? [y]es / [n]o", ["y", "n"], default="n") != "y":
        ui.console.print("Nothing changed.")
        return
    pw = _password_prompt(cfg)()
    if not pw:
        ui.fail("No password. Nothing changed.")
        return
    moved, skipped = 0, []
    try:
        with write_lock(), ui.progress("Moving", len(items)) as tick:
            done = [0]

            def step() -> None:
                done[0] += 1
                tick(done[0])

            for i in range(0, len(items), BULK_BATCH):
                batch = items[i: i + BULK_BATCH]
                start = done[0]

                def run(ps):
                    return guard.move_to_keepass(ps, backend, cfg, state, props, pw, llm if fields else None,
                                                 after_move="delete" if delete else "replace", on_note=step)
                try:
                    results = [run(batch)]
                except keepass.KeePassError as e:
                    ui.fail(f"{e} This batch was not changed in Notes; stopping.")
                    break
                except Exception:
                    # One odd note shouldn't block the rest: redo this batch one note at a time.
                    done[0] = start
                    results = []
                    for p in batch:
                        try:
                            results.append(run([p]))
                        except Exception as e:
                            skipped.append((p.title, f"couldn't be saved to KeePassXC ({type(e).__name__}); "
                                                     "note left unchanged"))
                for res in results:
                    moved += len(res.moved)
                    skipped += res.skipped
    finally:
        pw = None
        props.save()
        state.save()
    ui.ok(f"Moved {moved} note(s) to KeePassXC.")
    for title, why in skipped:
        ui.warn(f"{title}: {why}")
    left = len(props.pending("secret"))
    if left:
        ui.console.print(f"  {left} still waiting. Run this again to retry, or `notewarden review secrets`.")
