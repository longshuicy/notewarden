# NoteWarden

Clean up Apple Notes and keep it tidy, using an AI model that runs **on your Mac**.

NoteWarden finds passwords and keys in your notes and moves them into KeePassXC, files notes into
folders you choose, and gives untitled notes a title. Your notes never leave your computer, and
nothing changes in Notes until you approve it.

It has two modes:

- **Setup** (once): a guided cleanup of the notes you already have.
- **Watch** (always on): checks new and changed notes in the background and suggests fixes.

## Requirements

- A Mac with Python 3.11 or newer and [uv](https://docs.astral.sh/uv/)
- [Ollama](https://ollama.com), with a text model
- [Gitleaks](https://github.com/gitleaks/gitleaks), and [KeePassXC](https://keepassxc.org) for storing secrets
- 16 GB of memory or more. The default model, `gpt-oss:20b`, is comfortable with 32 GB; pick a smaller
  one such as `qwen2.5:7b` if you have less.

## Install

```bash
brew install ollama gitleaks
brew install --cask keepassxc
ollama pull gpt-oss:20b
```

Then, inside this folder:

```bash
uv tool install '.[menubar,vision]'
```

Both extras are optional: `menubar` adds the menu-bar icon for Watch mode, and `vision` reads
pictures with Apple's built-in Vision framework.

## Get started

```bash
notewarden setup
```

Setup explains each step and asks before running it. You can stop at any time and run it again to
continue. The steps are:

1. Check your Mac
2. Back up your notes to an encrypted disk image
3. Find secrets
4. Move secrets to KeePassXC
5. Test that rewriting a note keeps its attachments
6. Design your folder structure
7. File notes into folders
8. Title untitled notes
9. Turn on Watch mode

Reading a large library takes hours with a local model. Long steps show progress.

## Commands

| Command | What it does |
|---|---|
| `notewarden status` | Backup age, what's waiting for review, Watch mode on or off |
| `notewarden review` | Review all suggestions (or just `secrets`, `organize` or `titles`) |
| `notewarden undo` | List recent batches; add a batch id to undo one |
| `notewarden scan` | Look for secrets again |
| `notewarden move-secrets` | Move every flagged note to KeePassXC at once |
| `notewarden trash-moved` | Send "🔐 Moved to KeePassXC" notes to Recently Deleted |
| `notewarden organize propose` | Suggest folders for your notes |
| `notewarden titles` | Suggest titles for untitled notes |
| `notewarden pictures` | Suggest folders and titles for untitled notes that are mostly pictures |
| `notewarden backup` | Make a new encrypted backup |
| `notewarden watch --install` | Turn on Watch mode (`--uninstall` turns it off) |
| `notewarden doctor` | Check that everything is set up correctly |

## Folders

Your folder plan is in `~/.config/notewarden/folders.yaml`. Edit it by hand whenever you like:

```yaml
folders:
  Projects:
    - Apollo: client Acme, rocket telemetry, Jane
    - Website Redesign
  Home:
    - Recipes
  Misc: []
hints:
  Misc: anything that doesn't fit elsewhere
keep_as_is:
  - Journal
```

- The text after a folder name is a hint for the model. Names of people, tools and topics help most.
- Folders go at most two levels deep.
- Notes in `keep_as_is` folders are never moved.

Run `notewarden organize accept` after the first plan. Later edits apply on the next run or check.

## Settings

Settings are in `~/.config/notewarden/config.toml`, with a comment on each one. The ones you're most
likely to change:

| Setting | Meaning |
|---|---|
| `[ollama] model` | The local text model |
| `[secrets] after_move` | `"replace"` leaves a pointer in the note; `"delete"` sends the note to Recently Deleted |
| `[titles] vision_model` | `""` uses Apple Vision, `"off"` skips pictures, or name an Ollama vision model |
| `[watch] interval_minutes` | Minutes between checks |
| `[exclude] folders` | Folders NoteWarden never reads |

## Safety and privacy

- The only network connection NoteWarden makes is to Ollama on `127.0.0.1`.
- Changes made from the command line need a recent, verified backup. Approvals in the menu bar don't
  check for one. You choose the backup's password, and NoteWarden never sees it.
- A secret is removed from a note only after its KeePassXC entry is saved and verified.
- Your KeePassXC master password is asked for when needed and never stored.
- NoteWarden never deletes a note permanently; the most it does is move one to Recently Deleted.
  Shared and locked notes are never changed.
- NoteWarden's own files hold note ids, redacted titles and settings, not note text.
- Moves and titles can be undone. Moving a secret can't be undone with `notewarden undo`.

No scanner finds everything. Treat a clean scan as a good sign, not proof.

It also helps to keep your `.kdbx` file outside iCloud Drive, for example in `~/Vaults/`.

### Permissions macOS asks for

- **Automation → Notes** (required): lets NoteWarden read notes and make the changes you approve. macOS
  grants it per app, so allow it for each terminal you run `notewarden` from. Without it nothing changes and
  your suggestions stay waiting. It covers everything run from that app, not just NoteWarden.
- **Notifications → Script Editor**: Watch mode's notifications come under that name.
- **Full Disk Access** (optional): only for the exact copy of the Notes database in the backup.

## Known limits

- Scripts can't safely rewrite every kind of note. If a note has content that might be damaged,
  NoteWarden suggests a title for you to paste in yourself.
- Scans, PDFs and drawings inside notes can't be read.
- On a Mac with a notch, a crowded menu bar can hide the icon. Hide an icon you don't need (System Settings →
  Control Center), then hold ⌘ and drag the shield icon to the right. `notewarden review` shows the same suggestions.
- Watch mode checks new *and edited* notes, newest first, and saves suggestions after each note. After a long
  gap the first check can take a while; `watch.log` says how many notes it has to go through.
- If Notes can't open a folder, NoteWarden skips it and carries on. Notes in it aren't checked, and a backup
  that had to skip a folder doesn't count as verified.

## Development

```bash
uv sync --all-extras
uv run pytest
uv run ruff check .
```

Tests use fake notes and a fake model, and never touch your real Notes. Every key and password under
`tests/` is made up, so secret scanners will flag them. [DESIGN.md](DESIGN.md) explains how it all works.

## License

[MIT](LICENSE)
