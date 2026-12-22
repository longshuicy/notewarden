"""`notewarden` command line."""

from __future__ import annotations

import argparse
import sys

from .. import __version__

HELP = """\
NoteWarden keeps Apple Notes tidy and free of secrets, using a local Ollama model.

Start here:
  notewarden setup             guided one-time cleanup (backup → secrets → folders → titles)

Everyday:
  notewarden status            what's waiting, backup age, watch mode
  notewarden review [what]     review suggestions: secrets | organize | titles | all
  notewarden undo [batch]      list or undo applied batches
  notewarden move-secrets      move ALL detected secrets at once (keeps a stub; --delete to trash)
  notewarden trash-moved       send "🔐 Moved to KeePassXC" notes to Recently Deleted

Individual steps (setup runs these for you):
  doctor, backup, scan, test-attachments, organize plan|accept|propose, titles, pictures

Watch mode (background):
  notewarden watch --install   start at login, with a menu-bar icon
  notewarden watch --uninstall
  notewarden watch --once      run one check now
"""


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="notewarden", description=HELP, formatter_class=argparse.RawTextHelpFormatter)
    p.add_argument("--version", action="version", version=f"notewarden {__version__}")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("setup", help="guided one-time cleanup")
    s.add_argument("--status", action="store_true", help="only show progress")
    sub.add_parser("doctor", help="check your Mac is ready")
    sub.add_parser("backup", help="encrypted backup of all notes")
    s = sub.add_parser("scan", help="find notes with secrets (read-only)")
    s.add_argument("--locked", action="store_true", help="rescan notes that were locked (unlock them first)")
    s.add_argument("--rescan", action="store_true", help="scan every note again, even unchanged ones")
    s = sub.add_parser("review", help="review suggestions")
    s.add_argument("what", nargs="?", default="all", choices=["secrets", "organize", "titles", "all"])
    s = sub.add_parser("move-secrets", help="move ALL detected secrets to KeePassXC at once")
    s.add_argument("--min-confidence", choices=["low", "medium", "high"], default="low",
                   help="only notes at or above this confidence (default: all)")
    s.add_argument("--delete", action="store_true", help="send notes to Recently Deleted instead of keeping a stub")
    s.add_argument("--fields", action="store_true",
                   help="ask the local model to fill username/password/url fields (slower)")
    sub.add_parser("test-attachments", help="check that rewriting notes keeps attachments")
    s = sub.add_parser("organize", help="folder structure and filing")
    s.add_argument("action", choices=["plan", "accept", "propose"])
    sub.add_parser("titles", help="suggest titles for untitled notes")
    sub.add_parser("pictures", help="folders and titles for notes that are mostly pictures")
    sub.add_parser("trash-moved", help="send '🔐 Moved to KeePassXC' notes to Recently Deleted")
    s = sub.add_parser("undo", help="list or undo applied batches")
    s.add_argument("batch", nargs="?")
    sub.add_parser("status", help="show status")
    s = sub.add_parser("watch", help="background mode")
    g = s.add_mutually_exclusive_group(required=True)
    g.add_argument("--install", action="store_true")
    g.add_argument("--uninstall", action="store_true")
    g.add_argument("--run", action="store_true", help="run in the foreground (used by the LaunchAgent)")
    g.add_argument("--once", action="store_true", help="run one check and print a summary")
    sub.add_parser("config", help="show where the config file is")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.cmd:
        print(HELP)
        return 0
    if sys.platform != "darwin":
        print("NoteWarden only runs on macOS.")
        return 1

    from ..core import config
    from ..core.models import NotesError
    from ..core.ollama import OllamaError
    from ..core.redact import redact
    from . import ui

    config.ensure_dirs()
    config.write_default_config()

    if args.cmd == "watch":
        from ..watch import launchagent, runner

        if args.install:
            p = launchagent.install()
            ui.ok(f"Watch mode is on and starts at login ({p}).")
        elif args.uninstall:
            ui.ok("Watch mode removed." if launchagent.uninstall() else "Watch mode was not installed.")
        elif args.once:
            r, pending = runner.run_one()
            ui.ok(f"Checked {r.checked} changed note(s); {len(r.new_secrets)} new possible secret(s); "
                  f"{pending} suggestion(s) waiting.")
        else:
            runner.run()
        return 0
    if args.cmd == "config":
        print(config.config_path())
        return 0

    from ..core.notes_bridge import AppleNotes
    from . import commands as c
    from . import setup_wizard

    ctx = c.Ctx(AppleNotes())
    try:
        if args.cmd == "setup":
            setup_wizard.run(ctx, status_only=args.status)
        elif args.cmd == "doctor":
            c.cmd_doctor(ctx)
        elif args.cmd == "backup":
            c.cmd_backup(ctx)
        elif args.cmd == "scan":
            c.cmd_scan(ctx, locked_only=args.locked, rescan=args.rescan)
        elif args.cmd == "review":
            c.cmd_review(ctx, args.what)
        elif args.cmd == "move-secrets":
            c.cmd_move_secrets(ctx, args.min_confidence, args.delete, args.fields)
        elif args.cmd == "test-attachments":
            if c.require_backup(ctx):
                c.cmd_test_attachments(ctx)
        elif args.cmd == "organize":
            {"plan": c.cmd_organize_plan, "accept": c.cmd_organize_accept,
             "propose": c.cmd_organize_propose}[args.action](ctx)
        elif args.cmd == "titles":
            c.cmd_titles(ctx)
        elif args.cmd == "pictures":
            c.cmd_pictures(ctx)
        elif args.cmd == "undo":
            c.cmd_undo(ctx, args.batch)
        elif args.cmd == "trash-moved":
            c.cmd_trash_moved(ctx)
        elif args.cmd == "status":
            c.cmd_status(ctx)
    except KeyboardInterrupt:
        ui.console.print("\nStopped.")
        return 130
    except (NotesError, OllamaError, RuntimeError) as e:
        ui.fail(redact(str(e))[:300])
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
