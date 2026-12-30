"""`notewarden setup`: the guided, resumable one-time cleanup."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ..core import config, organize
from . import commands as c
from . import ui


@dataclass
class Step:
    key: str
    name: str
    why: str
    run: Callable[[c.Ctx], bool | None]
    writes: bool = False  # changes notes -> needs a verified backup
    optional: bool = False


def _step_doctor(ctx: c.Ctx) -> bool:
    config.write_default_config()
    c.pick_model(ctx)
    return c.cmd_doctor(ctx)


def _step_secrets(ctx: c.Ctx) -> bool:
    if not ctx.props.pending("secret"):
        ui.ok("No notes with secrets to move.")
        return True
    choice = ui.choose(
        "After a secret is safely in KeePassXC, what should happen to the note?\n"
        "  [r] replace its text with “🔐 Moved to KeePassXC: <entry>” (recommended, keeps it findable)\n"
        "  [d] move it to Recently Deleted (Notes empties that after 30 days)\n", ["r", "d"], default="r")
    config.set_value("secrets", "after_move", "replace" if choice == "r" else "delete")
    ctx.reload()
    c.cmd_review(ctx, "secrets")
    return not ctx.props.pending("secret") or ui.ask("Some are still waiting. Continue setup anyway?")


def _step_structure(ctx: c.Ctx) -> bool:
    s = organize.load_structure()
    if not s.folders or ui.ask("You already have a folder plan. Make a new one?", default=False):
        c.cmd_organize_plan(ctx)
    ui.wait(f"Open {config.folders_path()} in any editor, adjust it, save, then press Enter")
    return c.cmd_organize_accept(ctx)


def _step_file(ctx: c.Ctx) -> bool:
    c.cmd_organize_propose(ctx)
    c.cmd_review(ctx, "organize")
    return True


def _step_titles(ctx: c.Ctx) -> bool:
    c.cmd_titles(ctx)
    c.cmd_review(ctx, "titles")
    return True


def _step_watch(ctx: c.Ctx) -> bool:
    from ..watch import launchagent

    ui.explain("Watch mode runs in the background (shield icon in the menu bar). Every few minutes it checks\n"
               "new or changed notes with your local model and suggests fixes. Nothing changes until you approve.")
    if ui.ask("Turn on Watch mode now?"):
        try:
            import rumps  # noqa: F401
        except ImportError:
            ui.warn("The menu-bar app isn't installed, so Watch mode will only send notifications.\n"
                    "  For the menu bar: uv tool install '.[menubar,vision]' --force  (inside the NotesWarden folder)")
        p = launchagent.install()
        ui.ok(f"Watch mode is on (starts at login). Settings: {p}")
        ui.explain("macOS may ask once to let it control Notes. Click OK.")
    return True


STEPS = [
    Step("doctor", "Check your Mac", "Makes sure Ollama, Gitleaks and permissions are ready.", _step_doctor),
    Step("backup", "Back up your notes", "An encrypted copy, so nothing can be lost.", c.cmd_backup),
    Step("scan", "Find secrets", "Finds passwords, keys and codes. Only reads.", lambda ctx: c.cmd_scan(ctx) or True),
    Step("secrets", "Move secrets to KeePassXC", "You approve each note.", _step_secrets, writes=True),
    Step("attachments", "Attachment safety test", "Checks that adding titles can't damage notes.",
         lambda ctx: c.cmd_test_attachments(ctx) or True, writes=True),
    Step("structure", "Design your folder structure", "The model proposes, you edit.", _step_structure),
    Step("file", "File notes into folders", "Approve moves in batches; every batch can be undone.",
         _step_file, writes=True),
    Step("titles", "Title untitled notes", "Adds a first line to notes without a real title.", _step_titles,
         writes=True, optional=True),
    Step("watch", "Turn on Watch mode", "Keeps new notes tidy from now on.", _step_watch, optional=True),
]


def show_progress(ctx: c.Ctx, current: str | None = None) -> None:
    rows = []
    for i, s in enumerate(STEPS, 1):
        st = ctx.state.data["setup"].get(s.key)
        icon = "[green]✔[/]" if st == "done" else "[dim]–[/]" if st == "skipped" else (
            "[cyan]▶[/]" if s.key == current else " ")
        rows.append([icon, f"{i}", s.name + (" [dim](optional)[/]" if s.optional else ""), f"[dim]{s.why}[/]"])
    ui.table(["", "#", "Step", ""], rows)


def run(ctx: c.Ctx, status_only: bool = False) -> None:
    ui.title("NoteWarden setup", "A one-time cleanup of Apple Notes. You can stop anytime and run this again.")
    show_progress(ctx)
    if status_only:
        return
    for i, step in enumerate(STEPS, 1):
        st = ctx.state.data["setup"].get(step.key)
        if st in ("done", "skipped"):
            continue
        ui.title(f"Step {i} of {len(STEPS)}: {step.name}", step.why)
        if step.writes and not c.require_backup(ctx):
            ui.console.print("Run `notewarden setup` again after backing up.")
            return
        ans = ui.choose("Run this step now? [y]es / [s]kip / [q]uit setup", ["y", "s", "q"], default="y")
        if ans == "q":
            ui.console.print("Stopped. Run [bold]notewarden setup[/] to continue where you left off.")
            return
        if ans == "s":
            ctx.state.mark_step(step.key, "skipped")
            ctx.state.save()
            continue
        try:
            ok = step.run(ctx)
        except KeyboardInterrupt:
            ui.console.print("\nStopped. Run [bold]notewarden setup[/] to continue.")
            return
        except Exception as e:
            from ..core.redact import redact

            ui.fail(redact(str(e))[:300])
            ok = False
        ctx.state = type(ctx.state)()  # reload: commands save their own changes
        ctx.props = type(ctx.props)()
        if ok is False:
            ui.console.print("This step didn't finish. Fix the problem and run [bold]notewarden setup[/] again.")
            return
        ctx.state.mark_step(step.key)
        ctx.state.save()
    ui.title("Setup complete 🎉")
    show_progress(ctx)
    ui.console.print("\nUseful commands: [bold]notewarden status[/] · [bold]notewarden review[/] · "
                     "[bold]notewarden undo[/]")
