# NoteWarden — Design Doc

> Keep Apple Notes as the **only** place your notes live, and make it safe and tidy enough
> to hand to Claude through a local MCP server.

NoteWarden works in **three modes**, used in this order:

| # | Mode | Command | Runs | What it does |
|---|------|---------|------|--------------|
| 1 | **Setup** | `notewarden setup` | Once, guided, ~1 evening (+ optional overnight) | Back up Notes, move secrets to KeePassXC, design a folder structure, file and title your notes |
| 2 | **Watch** | `notewarden watch --install` | Always, in the background | Checks new/changed notes with local Ollama and suggests fixes in the menu bar |
| 3 | **Serve** *(parked)* | `notewarden serve` | Whenever Claude is open | Read-only, local MCP server so Claude can search and read your notes |

Everything AI-related runs locally (Ollama). Nothing changes in Notes without your approval.

> **Status (2026-12-22):** Modes 1 and 2 are built (v0.1). Mode 3 (MCP) is parked. This is the
> original design, so some parts describe things that are not built: summaries and keywords (step 8),
> writing photo descriptions into notes (step 9), and the daily digest. Picture notes do get folder and
> title suggestions (`notewarden pictures`). Default model: `gpt-oss:20b`. See README.md for current usage.

---

## 0. Principles and hard rules

### For the user (what NoteWarden promises)

1. **Notes is the single source of truth.** No search index, no note database, no caches of note text.
2. **Nothing changes without approval.** Every write starts as a *proposal* you review.
3. **Back up first.** Setup will not make any change until a verified backup exists.
4. **NoteWarden never deletes permanently.** It only ever moves notes to *Recently Deleted*.
   You stay in control: empty it yourself whenever you like (Notes also empties it after
   30 days — your backup covers you after that).
5. **Local only.** The only network connection allowed is `http://127.0.0.1:11434` (Ollama).
6. **Every batch can be undone** (`notewarden undo`), except moves to Recently Deleted, which
   you restore from Notes itself.
7. **Shared notes are never modified** (notes shared with other people are read-only to NoteWarden).
8. **Add, never remove.** NoteWarden never deletes or changes your existing text. It only *adds*
   things that help you find notes: a title for untitled notes, a short summary, keywords, photo
   descriptions. The **only** exception is a secret: once it is safely verified in KeePassXC, the
   note's body is replaced with a pointer to the vault entry.

### For Claude Code (applies while building this project)

Claude Code is a **cloud** LLM and the user's notes contain passwords and tokens.

1. **Never run a command that prints note bodies, secrets, or KeePassXC contents.**
   Output may include counts, folder names, secret *types*, and *redacted* titles only
   (titles can contain secrets too, e.g. `wifi pw: hunter2`).
2. **Develop and test against fake fixtures** (`tests/fixtures/`), never the real Notes library.
   Integration tests that touch Notes.app create and clean up their own `NoteWarden Test` folder,
   and only run when `NOTEWARDEN_LIVE_TESTS=1` is set by the user.
3. **No network except Ollama on localhost.** No telemetry, no cloud APIs. A test fails if any
   other host is contacted (socket-level guard in `conftest.py`).
4. **No plaintext secret files on disk**, temporary or otherwise. Pass note text to subprocesses
   via stdin only.
5. **KeePassXC master password**: asked at approval time, held in memory only; never stored,
   logged, passed as a CLI arg or env var. The database is closed after each operation.
6. **Pin dependencies** (lockfile) and keep them few and popular.

---

## 1. Mode 1 — Setup (one-time, guided)

`notewarden setup` is a resumable wizard. It explains each step in plain language, shows what
it found, and asks before doing anything. You can quit at any point and run it again; it picks
up where you left off (`notewarden setup --status` shows progress).

```
$ notewarden setup

  NoteWarden setup                                       step 3 of 9
  ───────────────────────────────────────────────────────────────────
  ✔ 1  Check your Mac               all tools found
  ✔ 2  Back up your notes           2,314 notes, 611 attachments, verified
  ▶ 3  Find secrets                 scanning… 1,208 / 2,314
    4  Move secrets to KeePassXC
    5  Safety test for attachments
    6  Design your folder structure
    7  File notes into folders
    8  Add titles, summaries, keywords
    9  Describe photos (optional, best overnight)
    →  Then: turn on Watch mode, connect Claude
```

Every step that changes notes runs as **dry-run → review → apply → verify**, and every applied
batch is logged so it can be undone.

### Step 1 — Check your Mac (`notewarden doctor`)

Checks and explains how to fix, one line each:

- Homebrew tools installed: `ollama`, `keepassxc`, `gitleaks` (shows `brew install …` if missing)
- Ollama running and listening on **127.0.0.1 only** (warns if `OLLAMA_HOST` is `0.0.0.0`)
- Models pulled (`ollama pull qwen2.5:7b`, vision model only if step 9 is wanted)
- macOS Automation permission for Notes (triggers the prompt with a harmless read)
- Full Disk Access — only if a step needs it (backup's raw copy, image extraction)
- Free disk space for the backup; RAM (warns that vision models are slow on 16 GB)
- KeePassXC database path is **not** inside iCloud Drive

`doctor` can be run anytime; Watch mode runs it on start and reports problems in the menu bar.

### Step 2 — Back up your notes (`notewarden backup`)

The backup is the one deliberate exception to "no copies of note text", so it is **encrypted
and user-owned**:

- Creates an **encrypted disk image** (`hdiutil`, AES-256) at a location you pick
  (default `~/NoteWarden Backups/notes-YYYY-MM-DD.dmg`). `hdiutil` asks for the image password
  itself on the terminal; NoteWarden never sees it.
- Writes **directly into the mounted encrypted volume**, so no plaintext touches the normal disk.
- Two copies inside:
  1. **Readable export** — every note as HTML + its attachments, in folders mirroring Notes.
     Good for finding one lost note.
  2. **Exact copy** of the Notes data folder (`~/Library/Group Containers/group.com.apple.notes`),
     taken with Notes quit. Good for a full restore. Needs Full Disk Access; skipped (with a
     clear note) if not granted.
- **Verifies**: note count and attachment count in the backup match Notes. Then unmounts.
- Records only metadata in state (date, path, counts) — no content.
- Writes `RESTORE.md` inside the image explaining both restore routes in plain steps.

Reminders shown to the user:
- The backup still contains the secrets you are about to move out. Keep it until you're happy,
  then delete it yourself (or keep it somewhere offline).
- Also turn on Time Machine with encryption. iCloud sync is **not** a backup (deletes sync too).

Setup refuses to run any write step unless a verified backup newer than 7 days exists
(configurable: `backup.max_age_days`; `0` means one backup is enough, e.g. when Time Machine covers the rest).

### Step 3 — Find secrets (`notewarden scan`)

1. **Gitleaks** over each note via stdin (verify the stdin subcommand on the installed version;
   `gitleaks stdin` in v8.19+).
2. **Ollama second pass** for fuzzy secrets Gitleaks misses: "bank PIN 4821", door codes,
   recovery phrases, security answers, ID numbers.
   With `secrets.model_check = "likely"` (default) the model only reads notes with a hint
   (secret-ish words, mixed letter+digit strings, long numbers); `"all"` reads every note.
3. Output, per flagged note: redacted title, folder, secret types, confidence. Never the secret.
4. **Resumable.** Progress is saved every 25 notes (note id + modification date only). A rerun
   skips unchanged notes; `--rescan` redoes all. A bad model answer is retried once, then the
   note is counted as "unchecked" and retried next run, instead of stopping the scan.

```
Found 47 notes that look like they contain secrets:
  31 high confidence  ·  12 medium  ·  4 low
  Types: password (22), API key (9), recovery phrase (3), card number (2), other (11)
Next: review them with `notewarden review secrets`
```

Locked notes can't be read by scripts and are listed by count only. Flagged notes are
immediately hidden from the MCP server (Mode 3) until resolved.

### Step 4 — Move secrets to KeePassXC (`notewarden review secrets`)

Interactive terminal review: one note per screen, showing redacted title, folder, types,
confidence, and the **redacted** body preview (secrets masked as `••••[password]`).

Choices per note: **Move** · **Not a secret** (remember, don't flag again) · **Skip for now**.

On *Move* (batched; the master password is asked once per batch):

1. Ask for the KeePassXC master password (`getpass` in terminal; secure dialog in menu bar).
2. Open the `.kdbx` with `pykeepass`. Warn if the KeePassXC app has it open (close it first or
   KeePassXC will need to merge the change).
3. Create the entry: title = note title, Notes field = full note text,
   group = `Imported from Apple Notes/<folder>`. Fill username/password/URL fields only when the
   model is confident; otherwise everything stays in the Notes field.
4. Save, close, **re-open and verify** (compare hashes, never print).
5. Only after verification, act on the original note (your choice, set once in setup):
   - **Replace body** with `🔐 Moved to KeePassXC: <entry path>` *(default — keeps the note
     findable in Notes and by Claude)*, or
   - **Move to Recently Deleted**.
6. Log: redacted title, entry path, action. No content.

**Locked notes:** unlock them in Notes, then `notewarden scan --locked`. (To verify: whether JXA
can read a locked note's body while it's unlocked in the UI. If not, document the manual route:
copy into KeePassXC by hand, then delete the note.) Scripts can't lock notes, so locking is
never automated — moving the secret out replaces the need for it.

### Step 5 — Safety test for attachments (`notewarden test-attachments`)

Rewriting a note in Notes means setting its HTML body, which can silently drop things.
**Built before any write feature.** The test creates its own notes in a `NoteWarden Test`
folder covering: image, scanned document, PDF, drawing/sketch, checklist, table, link,
formatting (bold, headings, lists). It applies each kind of rewrite NoteWarden uses (prepend a
title line, prepend the search-helper block, and — for secrets only — replace body) and checks
that everything survived.

```
image ............ PASS     checklist ...... FAIL (checked state lost)
scanned doc ...... PASS     table .......... PASS
PDF .............. PASS     drawing ........ FAIL (attachment dropped)
```

Writes are enabled **only for content types that passed**; a note containing any failing type
is never rewritten. Instead the watcher suggests a title and reminds you to add it yourself (see
Mode 2). When only the formatting code changed and all text and content survived, the test asks
you to look at the note rather than failing it; an attachment that disappeared is always a fail.
The test also reports whether a script can read pictures in memory (needed for title ideas from
pictures). Results are saved and
re-checked after macOS updates (Watch mode notices the OS version changed and asks you to rerun).

### Step 6 — Design your folder structure (`notewarden organize plan`)

0. You list folders you **already know you want** (e.g. fixed project names), each with an
   optional hint: `Projects/Apollo: client Acme, telemetry`. They're kept exactly as written,
   and the model plans the rest around them.
1. Read each note's title and first ~500 characters, locally, with secrets redacted.
2. Ollama proposes a structure: at most 2 levels, ~10–20 folders, based on what your notes are
   actually about. Plus a mapping of current folder → proposed folder, and note counts.
3. Writes it to an editable file you open in any editor:

```yaml
# ~/.config/notewarden/folders.yaml — edit freely, then run `notewarden organize accept`
folders:
  Home:
    - Recipes
    - House & Repairs: plumber, utilities, warranties
  Work:
    - Meetings
  Projects:
    - Apollo: client Acme, rocket telemetry, Jane & Raj
    - Website Redesign
hints:              # hints for any folder, incl. top-level ones
  Personal: health, family, documents
  Personal:
    - Travel
    - Health
  Review:           # low-confidence notes land here (optional)
keep_as_is:         # folders NoteWarden will never touch
  - Journal
```

### Step 7 — File notes into folders (`notewarden review organize`)

How the model picks a folder (setup and Watch alike): it sees each folder's name, **your hint**
for it, and the redacted titles of the **3 most recently edited notes already in it**, then the
new note's redacted title and first lines. The examples come from where *you* keep things, so
approving moves or filing by hand teaches it over time. The folder file is re-read on every check,
so renames and new hints apply immediately.

- One proposed move per note into the accepted structure, grouped by destination folder:
  *"Move 84 notes to Home/Recipes"* → approve all / pick / reject / change destination.
- Low confidence → no move (or to `Review`, if enabled). Never guesses silently.
- Folders in `keep_as_is` and shared folders are left alone.
- Applied batches are logged; `notewarden undo <batch>` moves them back.
- Old folders that end up empty are listed; you delete them in Notes yourself.

### Step 8 — Add titles, summaries, keywords (`notewarden review enrich`)

Makes notes easier to find with Notes' own search (and later by Claude). **Add-only:** your
existing text is never removed or edited; NoteWarden only puts a small block at the top.

```
Router setup at parents' house          ← title, only if the note was untitled
🔎 Summary: How the mesh router was configured and which ports are forwarded.
🏷 Keywords: wifi, router, network, parents, eero
────────
(your note, untouched)
```

- **Title:** only for untitled notes (a note's title is its first line, so it is prepended).
- **Summary + keywords:** one or two lines, for notes long or vague enough to benefit; short
  notes with a clear title get nothing.
- The block is NoteWarden's own text: when a note changes a lot, Watch may suggest refreshing
  the summary, which replaces **only that block**, never your text.
- Notes with content types that failed step 5 are skipped (fallback: a separate companion
  note `🔎 <original title>` holding the summary, next to the original).
- Undo removes the block only if it still matches what NoteWarden added (stored as a hash).

### Step 9 — Describe photos (optional, `notewarden describe --overnight`)

Makes photos findable with Notes' own search. Notes' built-in search already finds *text*
inside images (Live Text), so this matters most for photos without text.

- Get images via JXA export if possible; otherwise from Notes' media folder (needs Full Disk
  Access — explained when asked).
- Local vision model describes the image; macOS Vision OCR adds any text.
- Images are read into memory only, never written to disk.
- `--overnight` runs only on AC power, pauses on battery or when you're using the Mac.
- On approval, writes a line at the top of the note: `📷 Photo of router label – Wi-Fi settings`.
- If images failed step 5: creates a separate text note next to it instead
  (`📷 <original title> (description)`) and never touches the original.

### After setup

Setup ends with a summary (counts only) and two prompts:
- **Turn on Watch mode?** → installs the LaunchAgent and menu-bar app.
- **Connect Claude?** → prints the exact config to paste (see Mode 3).

---

## 2. Mode 2 — Watch (background)

A LaunchAgent runs the watcher plus a small menu-bar app. Same core logic and rules as setup;
it just works on *new and changed* notes instead of all of them.

### What it does

Every few minutes (default 5, configurable), it lists notes whose modification date is newer
than the last check, skipping:
- notes edited in the last 2 minutes (you're probably still typing),
- NoteWarden's own edits (it records the modification date it produced),
- locked, shared, and `keep_as_is` notes,
- folders Notes can't open (error -1728): counted in `watch.log`, and the rest is still checked.

Newest notes go first, and progress is saved after each one: suggestions show up while a check is
still running, and a check that stops part way carries on where it was. A changed note that can't be
read is retried for an hour.

For each changed note:

| Check | Suggests |
|-------|----------|
| Secrets (Gitleaks + Ollama) | Move to KeePassXC — **and hides the note from Claude right away** |
| Folder | Best folder from your accepted structure; flags clearly misfiled notes |
| Title / summary / keywords | Adds them at the top (add-only), for untitled or hard-to-find notes |
| Title it can't add safely | A reminder with a suggested title for **you** to add (note has content a rewrite could damage) |
| Pictures (`vision` extra, `[titles] vision_model`) | Image-only notes: Apple Vision or a local Ollama model reads the picture, so a folder and title can still be suggested |
| Photos (optional) | A description, queued for when the Mac is plugged in and idle |
| Structure | If many notes don't fit any folder, proposes a new folder |

Low confidence → no suggestion. Never guesses silently.

Title reminders: the notification says "N new notes need a title you add yourself". In the menu,
**Copy title and open the note** puts the suggestion on the clipboard (via `pbcopy` stdin) and opens
the note; paste it as the first line. The reminder clears itself on the next check once the note
has a title. **Don't remind me** stops reminders for that note.

NoteWarden does not type into Notes. An "Add it for me" option (UI scripting through the
Accessibility API) was built and dropped: it needed Accessibility for Terminal, which lets
anything run there control the Mac, and it couldn't reliably put the line at the top of the note.

Pictures: only pictures embedded in the note's HTML as `data:` URLs can be read; they go to Apple
Vision or Ollama in memory, never to disk. Scans, PDFs and drawings can't be read, so those notes get a reminder
without a suggestion. Text read from a picture gets the secret check (stricter than for typed
text). If it looks like a password or code, no title is made and a notification says a picture may
show a secret.

### Menu bar

- Icon shows a badge: `3` suggestions waiting. A secret uses a distinct icon so it stands out.
- Click → list grouped by type: redacted title, folder, suggestion, confidence.
- Per item: **Approve** · **Edit** · **Dismiss** (don't suggest again) · **Open in Notes**.
- *Approve all filing suggestions* for quick batches.
- Secret moves ask for the KeePassXC master password in a secure dialog (`NSSecureTextField`
  via pyobjc), held only for that operation.
- Optional **daily digest** instead of live badges ("You have 6 suggestions"), and quiet hours.
- Menu also has: Pause watching · Run doctor · Open log · Undo last batch.

Notifications never include note content — only "1 note may contain a secret". The first find notifies
right away, then at most every 10 minutes until the check ends. They go through `osascript` (listed
under Script Editor), because `rumps.notification` only works from an app bundle.

Without Automation permission for Notes, approving stops with an explanation and every suggestion stays
waiting. A title reminder is dropped only when Notes says the note is gone.

### Resource use

- Text model loaded on demand; Ollama unloads it after idle (`keep_alive` set short).
- Vision work only on AC power and when idle.
- A lock file prevents the CLI and the watcher from writing at the same time.
- Saving suggestions and state merges with what other NoteWarden processes saved, so answers you give during
  a check are kept.

---

## 3. Mode 3 — Serve (local MCP server for Claude)

Read-only MCP server over **stdio** (no network listener), using the official Python `mcp` SDK.

### Connect Claude

Claude Desktop (`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "notewarden": { "command": "/Users/<you>/.local/bin/notewarden", "args": ["serve"] }
  }
}
```

Claude Code:

```bash
claude mcp add notewarden -- notewarden serve
```

`notewarden setup` prints these with the correct absolute path filled in. (Other stdio-capable
clients like Cursor work the same way; not a focus.)

### Tools

| Tool | Description |
|------|-------------|
| `search_notes(query, folder?, limit=20)` | Keyword match on title + body. Returns title, folder, dates, snippet. |
| `get_note(id)` | Full note as plain text (attachments listed by name/type, plus any NoteWarden photo description). |
| `list_folders()` | Folder tree with note counts. |
| `list_notes(folder?, limit=50)` | Titles, ids, dates. |
| `recent_notes(days=7, limit=50)` | Recently modified notes. |

- Reads Notes **live through JXA** on every call. No index, no cache. Uses JXA `whose`
  filters for search (much faster than iterating); a few seconds per search on thousands of
  notes is accepted.
- **Never returns:** locked notes, notes currently flagged as containing secrets, shared notes
  (optional), and folders on your exclude list (default: `keep_as_is` + a `Private` folder).
- Every response passes through `redact.py` as a last safety net.
- **No write tools.** All changes go through NoteWarden's approval flow.

> ⚠️ The server is local, but Claude sends what it returns to Anthropic's cloud. That's why
> Setup's secret step comes first and exclusions exist. Serve warns on startup if setup's
> secret step hasn't been completed.

---

## 4. Architecture

```
NotesWarden/                 # repo root
  pyproject.toml, uv.lock, README.md, DESIGN.md, CLAUDE.md
  notewarden/
    core/
      notes_bridge.py   # JXA via osascript — the ONLY code that touches Notes
      secrets.py        # gitleaks (stdin) + Ollama classifier -> {has_secret, types, confidence}
      redact.py         # gitleaks-style patterns; used for logs, previews, proposals
      keepass.py        # pykeepass write + verify
      ollama.py         # localhost-only client
      backup.py         # encrypted disk image + export + verify
      guard.py          # scan + move secrets to KeePassXC
      organize.py       # folder plan, filing, undo
      titles.py         # titles + attachment-safety rules
      attachment_test.py
      proposals.py      # pending proposals, approvals, undo log (metadata only)
      state.py, config.py, apply.py, doctor.py
    cli/                # setup wizard, review screens, commands
    watch/              # watcher loop, LaunchAgent (plist generated in code), menu-bar app
    (mcp_server/        # parked)
  tests/
    fixtures/           # FAKE notes with FAKE secrets only
    conftest.py         # blocks all network except 127.0.0.1:11434
  prototype/            # original scan script, kept for reference
```

All three modes share `core/`, so the watcher and the MCP server use identical secret detection,
redaction, and exclusion rules.

### Files on disk (metadata only)

| Path | Contents |
|------|----------|
| `~/.config/notewarden/config.toml` | Settings, exclude list, KeePassXC path |
| `~/.config/notewarden/folders.yaml` | Accepted folder structure |
| `~/Library/Application Support/NoteWarden/state.json` | Note ids + mod dates, flags, backup metadata, attachment test results |
| `…/proposals.json` | Pending suggestions (proposed titles/descriptions are run through `redact.py`) |
| `…/undo.log`, `…/notewarden.log` | Batch ids, note ids, redacted titles, actions |

All files `chmod 600`. Nothing above contains note bodies or secrets.

### Stack

| Need | Tool |
|------|------|
| Local AI | Ollama — `qwen2.5:7b` or `llama3.1:8b` (text); `qwen2.5vl` or `llama3.2-vision` (images) |
| Secret detection | Gitleaks (stdin) + Ollama second pass |
| Vault | KeePassXC `.kdbx` via `pykeepass` |
| Notes access | JXA via `osascript` |
| OCR | macOS Vision via `pyobjc-framework-Vision` |
| Backup | `hdiutil` encrypted disk image |
| Terminal UI | `rich` (review screens, progress) |
| Menu bar | `rumps` + `pyobjc` |
| MCP | official Python `mcp` SDK, stdio only |
| Background | LaunchAgent |
| Packaging | `uv` with lockfile; installed via `uv tool install` |

---

## 5. Getting started (README outline)

1. `brew install ollama keepassxc gitleaks` and `ollama pull qwen2.5:7b`
2. `uv tool install notewarden`
3. `notewarden setup` — follow the steps
4. Optional hardening (explained in README):
   - **LuLu** firewall: block outbound for Ollama, KeePassXC, and NoteWarden (note: blocking the
     shared Python binary also blocks pip/uv).
   - KeePassXC: turn off update checks and favicon downloads; keep the `.kdbx` outside iCloud
     (e.g. `~/Vaults/`).
   - Time Machine with encryption on.
5. Hardware: 16 GB RAM is fine for text; vision is slow there (32 GB+ comfortable). Run photo
   descriptions overnight while plugged in.

---

## 6. Build order

1. Skeleton, fake fixtures, no-network test, `doctor`
2. `notes_bridge.py` read-only + `backup` (with verify)
3. `scan` (Gitleaks + Ollama) + `redact.py`
4. **Serve** (MCP, read-only, with exclusions) — useful early
5. `test-attachments`
6. Secrets review + KeePassXC migration
7. Organize: plan → review → undo
8. `setup` wizard tying steps 1–7 together
9. **Watch**: LaunchAgent + menu-bar app
10. Titles, then photo descriptions

---

## 7. Open questions to verify early

- `gitleaks` stdin subcommand and exit codes on the installed version.
- Can JXA read a locked note's body while it's unlocked in the UI?
- Can JXA export attachments, or is the media folder (Full Disk Access) required?
- Does setting a note's `body` preserve each attachment type? (answered by step 5)
- How do shared notes and multiple accounts (iCloud + On My Mac) appear in JXA?
- Is `hdiutil create -encryption` + system password prompt usable without passing the password
  through NoteWarden?
