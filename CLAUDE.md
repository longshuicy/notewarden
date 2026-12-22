# NoteWarden — agent context

Read `DESIGN.md` first. MCP server (Mode 3) is **parked**; build Setup (Mode 1) and Watch (Mode 2).

## Hard rules for Claude Code

The user's real notes contain passwords and tokens, and you are a cloud LLM.

1. Never run a command that prints note bodies, secrets, or KeePassXC contents. Output may include
   counts, folder names, secret *types*, and *redacted* titles only.
2. Develop and test against fake fixtures (`tests/fixtures/`, `tests/fake_notes.py`), never the real
   Notes library. Do not run `notewarden` commands against real Notes; the user does that.
3. No network except Ollama on 127.0.0.1:11434. `tests/conftest.py` blocks every other connection.
4. No plaintext secret files on disk. Note text goes to subprocesses via stdin only, never argv.
5. KeePassXC password: memory only; never stored, logged, in argv or env.
6. Keep dependencies few; `uv.lock` pins them.

## Commands

```bash
uv sync --all-extras          # install
uv run pytest                 # tests (fake Notes + fake Ollama)
uv run ruff check .           # lint
```

## Layout

- `notewarden/core/notes_bridge.py` — the ONLY code that talks to Notes (JXA via osascript, script on stdin).
- `notewarden/core/` — redact, secrets, ollama, keepass, backup, proposals, state, config, organize, titles.
- `notewarden/cli/` — `notewarden` command (argparse) + setup wizard + review screens.
- `notewarden/watch/` — watcher loop, LaunchAgent install, optional menu-bar app (rumps).
- All code that needs Notes takes a `NotesBackend` so tests can pass `FakeNotes`.
