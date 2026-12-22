"""The individual `notewarden` commands. The setup wizard calls these in order."""

from __future__ import annotations

from pathlib import Path

from ..core import attachment_test, backup, config, doctor, guard, organize, titles
from ..core.doctor import in_icloud
from ..core.models import NotesBackend
from ..core.ollama import Ollama, OllamaError
from ..core.proposals import Proposals, batches
from ..core.state import State, write_lock
from . import review, ui


class Ctx:
    """What every command needs. Built once in main()."""

    def __init__(self, backend: NotesBackend):
        self.backend = backend
        self.cfg = config.load()
        self.state = State()
        self.props = Proposals()

    @property
    def llm(self) -> Ollama:
        return Ollama(self.cfg.model, keep_alive=self.cfg.keep_alive)

    def reload(self) -> None:
        self.cfg = config.load()


# ---- doctor --------------------------------------------------------------------------


def cmd_doctor(ctx: Ctx) -> bool:
    ui.title("Checking your Mac")
    checks = doctor.run(ctx.cfg, notes_backend=ctx.backend)
    for c in checks:
        ui.console.print(f" {ui.ICON[c.status]} [bold]{c.name}[/]: {c.detail}")
        if c.fix:
            ui.console.print(f"     [dim]→ {c.fix}[/]")
    essential = {"gitleaks", "ollama", "Ollama running", "Ollama local only", "Model", "Notes automation"}
    bad = [c for c in checks if c.status == "fail" and c.name in essential]
    if bad:
        ui.fail("Fix the items marked ✘ above, then run this again.")
    else:
        ui.ok("Ready.")
    return not bad


def pick_model(ctx: Ctx) -> None:
    """If the configured model isn't installed, offer the ones that are."""
    try:
        models = ctx.llm.models()
    except OllamaError:
        return
    if ctx.cfg.model in models or not models:
        return
    ui.warn(f"The configured model {ctx.cfg.model} is not installed.")
    m = ui.choose("Which installed model should NoteWarden use?", models, default=models[0])
    config.set_value("ollama", "model", m)
    ctx.reload()


# ---- backup --------------------------------------------------------------------------


def cmd_backup(ctx: Ctx) -> bool:
    ui.title("Back up your notes", "An encrypted copy, before anything changes")
    ui.explain(
        "NoteWarden creates an encrypted disk image (AES-256) and copies your notes into it:\n"
        "  • export/ — every note as a web page, in your folders (easy to browse)\n"
        "  • raw/    — an exact copy of Notes' data for a full restore (needs Full Disk Access and Notes closed)\n"
        "You'll choose a NEW password for this backup (not an existing one). NoteWarden hands it to\n"
        "macOS's disk tool and never stores it. Save it in KeePassXC: without it the backup can't be opened.")
    folder = Path(ui.text("Save backups in", ctx.cfg.backup_folder)).expanduser()
    if in_icloud(folder):
        ui.warn("That folder may sync to iCloud. The image is encrypted, but a local-only folder is better.")
        if not ui.ask("Use it anyway?", default=False):
            return False
    want_raw = backup.full_disk_access()
    if want_raw and backup.notes_running():
        ui.explain("For the exact copy, Notes must be closed. NoteWarden exports first (Notes open),\n"
                   "then asks you to quit Notes before the exact copy.")
    if not want_raw:
        ui.warn("Full Disk Access is not granted, so only the readable export is included.")
    total = len(ctx.backend.list_notes())
    ui.console.print(f"Backing up {total} notes…")
    # A sparse bundle only uses the space it needs; the size is just its upper limit.
    pw = ask_backup_password()
    if pw is None:
        return False
    try:
        image, mount = backup.create_encrypted_image(folder, size_gb=200, password=pw)
    finally:
        del pw
    res = backup.BackupResult(image=image)
    try:
        with ui.progress("Exporting notes", total) as tick:
            backup.export_notes(ctx.backend, mount, tick, res)
        if want_raw:
            if backup.notes_running():
                ui.wait("Please quit Notes now (⌘Q in Notes), then press Enter")
            backup.copy_raw(mount, res)
        else:
            res.raw_reason = "Full Disk Access not granted"
        backup.verify(ctx.backend, mount, res)
        backup.write_restore_guide(mount, res)
    finally:
        backup.detach(mount)
    if res.verified:
        ctx.state.backup = res.to_state()
        ctx.state.save()
        ui.ok(f"Backup verified: {res.notes} notes ({res.locked} locked, title only)"
              + (", plus exact copy" if res.raw_copied else ""))
        if res.raw_reason:
            ui.warn(f"Exact copy: {res.raw_reason}")
        ui.console.print(f"  Saved to [bold]{res.image}[/] — restore steps are in RESTORE.md inside it.")
        ui.explain("This backup still contains your secrets. Keep it until you're happy, then delete it yourself.\n"
                   "Tip: also turn on Time Machine with encryption; iCloud sync is not a backup.")
        return True
    ui.fail("Backup could not be verified: " + "; ".join(res.problems))
    return False


def ask_backup_password() -> str | None:
    for _ in range(3):
        pw = ui.password("New password for the backup (at least 8 characters)")
        if len(pw) < 8:
            ui.fail("Too short. Use at least 8 characters.")
            continue
        if ui.password("Type it again") != pw:
            ui.fail("The two passwords don't match.")
            continue
        return pw
    ui.fail("No password set; backup not created.")
    return None


def require_backup(ctx: Ctx) -> bool:
    age = ctx.state.backup_age_days()
    if age is None:
        ui.fail("No verified backup yet. Run `notewarden backup` first.")
        return False
    if ctx.cfg.backup_max_age_days > 0 and age > ctx.cfg.backup_max_age_days:
        ui.fail(f"Your last backup is {age:.0f} days old. Run `notewarden backup` again first.")
        return False
    return True


# ---- secrets -------------------------------------------------------------------------


def cmd_scan(ctx: Ctx, locked_only: bool = False, rescan: bool = False) -> None:
    ui.title("Find secrets", "Gitleaks + your local model. Nothing is changed.")
    notes = ctx.backend.list_notes()
    if locked_only:
        ui.explain("Scanning notes that were locked before. Unlock them in Notes first (they stay unlocked\n"
                   "until Notes locks them again).")
        ids = [n.id for n in notes if n.id in ctx.state.data.get("locked_ids", [])] or [n.id for n in notes]
    else:
        ids = [n.id for n in notes]
    ctx.state.data["locked_ids"] = [n.id for n in notes if n.locked]
    modified = {n.id: n.modified for n in notes}
    done = set() if rescan else {i for i in ids if guard.already_scanned(ctx.state, i, modified[i],
                                                                         ctx.cfg.model_check)}
    todo = [i for i in ids if i not in done]
    if done:
        ui.console.print(f"  {len(done)} notes were already scanned and haven't changed; skipping them "
                         f"(`notewarden scan --rescan` to redo all).")
    with ui.progress("Scanning", len(todo)) as tick:
        rep = guard.scan(ctx.backend.iter_notes(todo), ctx.llm, ctx.cfg, ctx.state, ctx.props, tick)
    warn_skipped(ctx)
    ctx.state.mark_step("scan")
    ctx.state.save()
    ui.console.print()
    if rep.unchecked:
        ui.warn(f"{rep.unchecked} notes got no usable answer from the model (Gitleaks still checked them). "
                f"Run `notewarden scan` again to retry just those.")
    flagged = len(ctx.state.flagged())
    if flagged > rep.flagged:
        ui.console.print(f"  {flagged} notes in total are flagged, including earlier scans.")
    if rep.flagged:
        c = rep.by_confidence
        ui.console.print(f"[bold]{rep.flagged} notes look like they contain secrets[/]: "
                         f"{c.get('high', 0)} high · {c.get('medium', 0)} medium · {c.get('low', 0)} low confidence")
        ui.console.print("  Types: " + ", ".join(f"{t} ({n})" for t, n in sorted(rep.by_type.items(),
                                                                               key=lambda kv: -kv[1])))
    else:
        ui.ok("No secrets found.")
    if rep.locked:
        ui.console.print(f"  {rep.locked} locked notes could not be read. Unlock them in Notes and run "
                         f"`notewarden scan --locked` if they may hold secrets.")
    if rep.shared:
        ui.console.print(f"  {rep.shared} shared notes were scanned but will never be changed.")
    if rep.flagged:
        ui.console.print("  Next: [bold]notewarden review secrets[/]")


def setup_keepass(ctx: Ctx) -> bool:
    if ctx.cfg.keepass_db and Path(ctx.cfg.keepass_db).expanduser().exists():
        return True
    ui.explain("Secrets go into a KeePassXC database (.kdbx). If you don't have one yet: open KeePassXC →\n"
               "Database → New Database, save it somewhere that does NOT sync to iCloud, e.g. ~/Vaults/.")
    while True:
        p = ui.text("Path to your KeePassXC database (empty to skip for now)").strip()
        if not p:
            return False
        db = Path(p).expanduser()
        if not db.exists():
            ui.fail("File not found.")
            continue
        if in_icloud(db) and not ui.ask("This may sync to iCloud. Use it anyway?", default=False):
            continue
        config.set_value("keepass", "database", str(db))
        ctx.reload()
        return True


def cmd_review(ctx: Ctx, what: str = "all") -> None:
    if what in ("secrets", "all"):
        ui.title("Review: possible secrets")
        if require_backup(ctx) and setup_keepass(ctx):
            review.review_secrets(ctx.backend, ctx.cfg, ctx.state, ctx.props, ctx.llm)
    if what in ("organize", "all"):
        ui.title("Review: filing suggestions")
        if require_backup(ctx):
            review.review_moves(ctx.backend, ctx.cfg, ctx.state, ctx.props)
            review.review_new_folders(ctx.backend, ctx.cfg, ctx.state, ctx.props)
    if what in ("titles", "all"):
        ui.title("Review: titles")
        if require_backup(ctx):
            review.review_titles(ctx.backend, ctx.cfg, ctx.state, ctx.props)
        ui.title("Titles to add yourself")
        review.review_manual_titles(ctx.backend, ctx.cfg, ctx.state, ctx.props)


def cmd_move_secrets(ctx: Ctx, min_confidence: str = "low", delete: bool = False, fields: bool = False) -> None:
    ui.title("Move all secrets", "Every note flagged by the scan goes to KeePassXC in one go.")
    if require_backup(ctx) and setup_keepass(ctx):
        review.bulk_move_secrets(ctx.backend, ctx.cfg, ctx.state, ctx.props, ctx.llm, min_confidence, delete, fields)


# ---- attachment test -------------------------------------------------------------------


def cmd_test_attachments(ctx: Ctx) -> None:
    ui.title("Attachment safety test", "Does rewriting a note keep everything in it?")
    ui.explain("Adding a title means rewriting a note, which can silently drop things like checklists or\n"
               "drawings. NoteWarden makes its own test notes, rewrites them, and checks what survived.\n"
               "Some types need your help to add (a checklist, a scan, a drawing, a PDF) and to look at.\n"
               "Test notes go to Recently Deleted afterwards.")
    with write_lock():
        result = attachment_test.run(ctx.backend, ask=lambda q: ui.ask(q), wait=ui.wait, say=ui.console.print)
    ctx.state.attachment_test = result
    ctx.state.mark_step("attachments")
    ctx.state.save()
    rows = [[t, {"pass": "[green]PASS[/]", "fail": "[red]FAIL[/]"}.get(r, "[dim]not tested[/]")]
            for t, r in result["results"].items()]
    ui.table(["Content", "Result"], rows)
    ui.explain("NoteWarden only rewrites notes whose content types all passed. For the others, the watcher\n"
               "suggests a title and reminds you to add it yourself.")
    readable = result.get("pictures_readable")
    if readable is True:
        ui.ok("Pictures can be read in memory: image-only notes can get title ideas too.")
    elif readable is False:
        ui.warn("Pictures can't be read by a script on this Mac, so image-only notes won't get title ideas.")


# ---- organize ----------------------------------------------------------------------------


def ask_wanted_folders(existing_hints: dict[str, str] | None = None) -> dict[str, str]:
    """Folders the user already knows they want, each with an optional hint."""
    ui.explain("Folders you already know you want? One per line, up to 2 levels, with an optional hint\n"
               "after a colon about what goes there. For example:\n"
               "    Projects/Apollo: client Acme, rocket telemetry, Jane\n"
               "    Projects/Website Redesign\n"
               "They're kept exactly as written; the model plans the rest around them. Empty line to finish.")
    wanted: dict[str, str] = {}
    while True:
        line = ui.text("Folder", "").strip()
        if not line:
            break
        for path, hint in organize.parse_wanted(line).items():
            wanted[path] = hint or (existing_hints or {}).get(path, "")
    return wanted


def cmd_organize_plan(ctx: Ctx) -> None:
    ui.title("Design your folder structure")
    ui.explain("Your local model reads each note's title and first lines (secrets masked) and proposes\n"
               "a folder structure. You then edit it in a text file. Nothing moves yet.")
    current = organize.load_structure()
    keep = current.keep_as_is or []
    if not keep:
        folders = sorted({f.path for f in ctx.backend.folders() if f.name != "Recently Deleted"})
        ui.console.print("Your folders: " + ", ".join(folders))
        raw = ui.text("Folders to leave exactly as they are (comma separated, empty for none)", "")
        keep = [x.strip() for x in raw.split(",") if x.strip()]
    wanted = ask_wanted_folders(current.hints)
    total = len(ctx.backend.list_notes())
    with ui.progress("Reading notes", total) as tick:
        samples, _ = organize.build_samples(ctx.backend.iter_notes(), keep, progress=tick)
    warn_skipped(ctx)
    with ui.busy(f"Asking {ctx.cfg.model} for a folder plan (a few minutes)"):
        folders, mapping = organize.plan_from_samples(samples, ctx.llm, wanted)
    review_folder = "Review" if ctx.cfg.low_confidence == "review" else None
    hints = {**current.hints, **{p: h for p, h in wanted.items() if h}}
    organize.save_structure(folders, keep, review_folder, mapping, hints=hints)
    ui.ok(f"Proposed {sum(1 + len(s) for s in folders.values())} folders:")
    for top, subs in folders.items():
        ui.console.print(f"   {top}" + (f"  [dim]→ {', '.join(subs)}[/]" if subs else ""))
    ui.console.print(f"\nEdit it here: [bold]{config.folders_path()}[/]")
    ui.console.print("Then run: [bold]notewarden organize accept[/]")


def cmd_organize_accept(ctx: Ctx) -> bool:
    if not config.folders_path().exists():
        ui.fail("No folder plan yet. Run `notewarden organize plan` first.")
        return False
    s = organize.accept_structure()
    if not s.folders:
        ui.fail("The folder file has no folders.")
        return False
    ctx.state.mark_step("structure")
    ctx.state.save()
    ui.ok(f"Folder structure accepted ({len(s.folders)} folders).")
    return True


def warn_skipped(ctx: Ctx) -> None:
    """Say which folders Notes wouldn't let NoteWarden read (their notes were left out)."""
    for line in getattr(ctx.backend, "skipped", []):
        ui.warn(f"Couldn't read folder {line[:200]}. Its notes were left out; try again later.")


def cmd_organize_propose(ctx: Ctx) -> None:
    s = organize.load_structure()
    if not s.accepted:
        ui.fail("Accept a folder structure first: `notewarden organize plan`, then `notewarden organize accept`.")
        return
    metas = ctx.backend.list_notes()
    examples = organize.folder_examples(metas, s)
    with ui.progress("Choosing folders", len(metas)) as tick:
        n = organize.propose_moves(ctx.backend.iter_notes(), s, ctx.llm, ctx.cfg, ctx.state, ctx.props,
                                   progress=tick, examples=examples)
    warn_skipped(ctx)
    ui.ok(f"{n} filing suggestions ready. Next: [bold]notewarden review organize[/]")


def cmd_pictures(ctx: Ctx) -> None:
    """Folder and title suggestions for notes that are mostly pictures, read on this Mac."""
    from ..core import picture_pass
    from ..core import vision as pictures

    ui.title("Notes that are mostly pictures", "Their pictures are read on this Mac; nothing leaves it.")

    vision = pictures.picture_reader(ctx.cfg)
    model = (ctx.cfg.vision_model or "").strip()
    if vision is None:
        if model == "off":
            ui.fail(f'Reading pictures is off (vision_model = "off" in {config.config_path()}).')
        else:
            ui.fail("Apple's built-in Vision isn't installed for NoteWarden. In the NotesWarden folder run:\n"
                    "  uv lock && uv tool install --editable '.[menubar,vision]' --force")
        return
    if isinstance(vision, Ollama) and not any(m == model or m.split(":")[0] == model for m in ctx.llm.models()):
        ui.fail(f"Ollama doesn't have {model} yet. Run: ollama pull {model}")
        return
    ui.console.print("  Reading pictures with " + (model if isinstance(vision, Ollama) else "Apple Vision (built in)"))
    s = organize.load_structure()
    if not s.accepted:
        ui.warn("No accepted folder plan, so only titles are suggested (no folders).")
    metas = ctx.backend.list_notes()
    ids = [m.id for m in metas if picture_pass.worth_reading(m, s, ctx.cfg, ctx.state)]
    ui.console.print(f"  {len(ids)} of {len(metas)} notes have no title or a weak one; the rest are skipped.")
    if not ids:
        ui.ok("Nothing to read.")
        return
    with ui.progress("Reading notes", len(ids)) as tick:
        r = picture_pass.run(ctx.backend.iter_notes(ids), ctx.backend, ctx.llm, vision, s, ctx.cfg, ctx.state,
                             ctx.props, progress=tick)
    warn_skipped(ctx)
    ui.ok(f"Looked at the pictures in {r.looked_at} note(s): {r.moves} folder and {r.titles} title suggestion(s).")
    if r.secrets:
        ui.warn(f"{r.secrets} note(s) skipped: a picture may show a password or code.")
    if r.unreadable:
        ui.console.print(f"  {r.unreadable} note(s) only have scans, PDFs or drawings, which can't be read.")
    if r.moves or r.titles:
        ui.console.print("Next: [bold]notewarden review[/]")


def cmd_titles(ctx: Ctx) -> None:
    if not ctx.state.attachment_test:
        ui.warn("The attachment safety test hasn't run, so only plain-text notes get titles.")
    elif attachment_test.needs_rerun(ctx.state.attachment_test):
        ui.warn("macOS was updated since the attachment test. Run `notewarden test-attachments` again.")
    total = len(ctx.backend.list_notes())
    with ui.progress("Finding untitled notes", total) as tick:
        made, skipped = titles.propose_titles(ctx.backend.iter_notes(), ctx.backend, ctx.llm, ctx.cfg, ctx.state,
                                              ctx.props, tick)
    warn_skipped(ctx)
    ui.ok(f"{made} title suggestions ready. Next: [bold]notewarden review titles[/]")
    if skipped:
        ui.console.print(f"  {skipped} untitled notes skipped: they contain content that might not survive a rewrite.")


# ---- undo / status -------------------------------------------------------------------------


def cmd_undo(ctx: Ctx, batch: str | None) -> None:
    if not batch:
        bs = [b for b in batches() if not b["undone"] and b["count"]]
        if not bs:
            ui.ok("Nothing to undo.")
            return
        rows = [[b["batch"], b["at"][:16].replace("T", " "), str(b["count"]), ", ".join(b["kinds"])]
                for b in bs[:20]]
        ui.table(["Batch", "When", "Changes", "Kinds"], rows)
        ui.explain("Undo one with: notewarden undo <batch>")
        return
    from ..core.proposals import undo_entries

    with write_lock(), ui.progress("Undoing", len(undo_entries(batch)) or None) as tick:
        n, problems = organize.undo(batch, ctx.backend, ctx.state, progress=tick)
    ui.ok(f"Undid {n} change(s).")
    for p in problems:
        ui.warn(p)


def cmd_status(ctx: Ctx) -> None:
    from ..watch import launchagent

    ui.title("NoteWarden status")
    b = ctx.state.backup
    age = ctx.state.backup_age_days()
    ui.console.print("  Backup:      " + (f"{b['notes']} notes, {age:.0f} days old" if b and age is not None
                                         else "[yellow]none yet[/]"))
    ui.console.print(f"  Flagged:     {len(ctx.state.flagged())} note(s) may contain secrets")
    pend = ctx.props.pending()
    kinds = {k: len(ctx.props.pending(k)) for k in ("secret", "move", "title", "new_folder")}
    ui.console.print(f"  Suggestions: {len(pend)} waiting " + str({k: v for k, v in kinds.items() if v} or ""))
    s = organize.load_structure()
    ui.console.print("  Folders:     " + (f"{len(s.folders)} (accepted)" if s.accepted else
                                         "plan not accepted yet" if s.folders else "no plan yet"))
    at = ctx.state.attachment_test.get("results", {})
    ui.console.print("  Attachments: " + (", ".join(f"{k} {v}" for k, v in at.items()) if at else "not tested"))
    ui.console.print("  Watch mode:  " + ("running" if launchagent.is_running() else
                                         "installed, not running" if launchagent.is_installed() else "off"))
    ui.console.print(f"  Config:      {config.config_path()}")


def cmd_trash_moved(ctx: Ctx) -> None:
    ui.title("Trash moved notes", "Notes that only say “🔐 Moved to KeePassXC” (the secret is in KeePassXC).")
    ids = guard.moved_stub_ids()
    if not ids:
        ui.ok("No moved notes left to trash.")
        return
    ui.explain(f"{len(ids)} note(s) go to Recently Deleted (Notes empties it after 30 days; you can recover\n"
               "them from there until then). Notes you edited after the move are kept.")
    if ui.choose("Trash them? [y]es / [n]o", ["y", "n"], default="n") != "y":
        ui.console.print("Nothing changed.")
        return
    with write_lock(), ui.progress("Trashing", len(ids)) as tick:
        res = guard.trash_moved_stubs(ctx.backend, ctx.state, ids, progress=tick)
    ui.ok(f"Moved {len(res.moved)} note(s) to Recently Deleted.")
    for title, why in res.skipped:
        ui.warn(f"{title}: {why}")
    if ctx.cfg.after_move != "delete":
        ui.console.print("  Tip: set [bold]after_move = \"delete\"[/] in the config to do this automatically.")
