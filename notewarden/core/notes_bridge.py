"""The ONLY code that talks to Apple Notes.

Uses JavaScript for Automation through `osascript -l JavaScript -`. The script is sent on stdin
with its arguments embedded as a JSON literal, so note text never appears in argv (visible to
other processes via `ps`) and never touches the disk.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterable, Iterator
from datetime import datetime

from .models import Attachment, Folder, Note, NoteMeta, NotesError, NotesNotAllowed
from .redact import redact

RECENTLY_DELETED = "Recently Deleted"

_PRELUDE = r"""
const Notes = Application("Notes");
function iso(d) { try { return d.toISOString(); } catch (e) { return null; } }
function safe(fn, dflt) { try { return fn(); } catch (e) { return dflt; } }

// Walk every folder of every account, with full "Parent/Child" paths. A folder Notes can't get (error
// -1728) is left out and counted in `unreadable`, so one bad folder doesn't stop everything.
let unreadable = 0;
function allFolders() {
  const out = [];
  unreadable = 0;
  Notes.accounts().forEach(acc => {
    const an = acc.name();
    const all = acc.folders();
    const childIds = new Set();
    all.forEach(f => safe(() => f.folders.id(), []).forEach(id => childIds.add(id)));
    const walk = (f, prefix) => {
      let name, id;
      try { name = f.name(); id = f.id(); } catch (e) { unreadable++; return; }
      const path = prefix ? prefix + "/" + name : name;
      out.push({ref: f, id: id, name: name, path: path, account: an});
      safe(() => f.folders(), []).forEach(s => walk(s, path));
    };
    all.forEach(f => { if (!childIds.has(safe(() => f.id(), null))) walk(f, ""); });
  });
  return out;
}

function folderByPath(path, account) {
  const m = allFolders().filter(f => f.path === path && (!account || f.account === account));
  return m.length ? m[0] : null;
}

function noteMeta(n, folder) {
  return {
    id: n.id(), title: n.name(), folder: folder.path, account: folder.account,
    created: iso(n.creationDate()), modified: iso(n.modificationDate()),
    locked: safe(() => n.passwordProtected(), false), shared: safe(() => n.shared(), false),
  };
}

function noteById(id) {
  const n = Notes.notes.byId(id);
  const cid = safe(() => n.container().id(), null);
  if (!cid) throw new Error("note not found");
  const f = allFolders().find(x => x.id === cid);
  if (!f) throw new Error("note's folder not found");
  return {note: n, folder: f};
}
"""


_EMIT = r"""
ObjC.import("Foundation");
function __emit(s) {
  if (typeof s !== "string") s = JSON.stringify(s === undefined ? null : s);
  $.NSFileHandle.fileHandleWithStandardOutput.writeData($(s).dataUsingEncoding($.NSUTF8StringEncoding));
}
"""

BODY_CHUNK = 25  # notes per osascript call when reading bodies


def _dt(s: str | None) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00")) if s else datetime.fromtimestamp(0).astimezone()


def _meta(d: dict) -> NoteMeta:
    return NoteMeta(
        id=d["id"], title=d["title"] or "", folder=d["folder"], account=d["account"],
        created=_dt(d["created"]), modified=_dt(d["modified"]),
        locked=bool(d["locked"]), shared=bool(d["shared"]),
    )


def _kind(name: str) -> str:
    n = name.lower()
    if n.endswith((".png", ".jpg", ".jpeg", ".heic", ".gif", ".tiff", ".webp")):
        return "image"
    if n.endswith(".pdf"):
        return "pdf"
    if "scan" in n:
        return "scan"
    if "drawing" in n or "sketch" in n:
        return "drawing"
    if n.endswith((".m4a", ".mp3", ".wav", ".caf")):
        return "audio"
    return "other"


_BODY_CHUNK_JS = """
const f = folderByPath(ARGS.path, ARGS.account);
if (!f) throw new Error("folder not found");
const ns = f.ref.notes;
const only = ARGS.only ? new Set(ARGS.only) : null;  // read just these bodies (photo notes are large)
const out = [];
for (let i = ARGS.start; i < Math.min(ARGS.end, ns.length); i++) {
  const n = ns[i];
  const id = safe(() => n.id(), null);
  if (only && !only.has(id)) continue;
  out.push({id: id, body: safe(() => n.body(), "") || ""});
}
JSON.stringify(out);"""


class AppleNotes:
    """Real Notes backend. Implements models.NotesBackend."""

    def __init__(self, timeout: int = 600):
        self.timeout = timeout
        # Folders iter_notes couldn't read at all ("path: reason"); the CLI reports them.
        self.skipped: list[str] = []
        # Folders missing from the last folders() or list_notes() because Notes couldn't open them.
        self.unreadable_folders = 0

    def _run(self, body: str, args: dict | None = None):
        # The body's last expression is its result. It is written straight to stdout through
        # NSFileHandle: osascript silently returns nothing for very large results (~300 MB).
        script = (f"const ARGS = {json.dumps(args or {})};\n{_PRELUDE}\n{_EMIT}\n"
                  f"__emit(eval({json.dumps(body)}));\n\"\";")
        try:
            r = subprocess.run(
                ["osascript", "-l", "JavaScript", "-"],
                input=script, capture_output=True, text=True, timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as e:
            raise NotesError("Notes did not answer in time. Is a dialog open in Notes?") from e
        if r.returncode != 0:
            err = redact(r.stderr.strip())[:300]
            # Errors arrive as "…execution error: Error: Error: <message> (-NNNN)". Keep the code
            # (it says what went wrong), except -2700, which only means "the script threw".
            if "execution error:" in err:
                err = err.split("execution error:", 1)[1].removesuffix("(-2700)").strip()
                while err.startswith("Error:"):
                    err = err[len("Error:"):].strip()
            if "-1743" in err or "Not authorized" in err:
                raise NotesNotAllowed(
                    "This app is not allowed to control Notes, so nothing was changed. Open System Settings → "
                    "Privacy & Security → Automation and allow Notes for the app you ran NoteWarden from "
                    "(your terminal), or use the NoteWarden menu in the menu bar.")
            raise NotesError(err)
        out = r.stdout.strip()
        if not out:
            raise NotesError("Notes returned no data.")
        return json.loads(out)

    # ---- reading -------------------------------------------------------------

    def accounts(self) -> list[str]:
        return self._run("JSON.stringify(Notes.accounts.name())")

    def folders(self) -> list[Folder]:
        data = self._run("""
const fs = allFolders();
JSON.stringify({unreadable: unreadable, folders: fs.map(f => ({
  id: f.id, name: f.name, path: f.path, account: f.account,
  count: safe(() => f.ref.notes.length, 0), shared: safe(() => f.ref.shared(), false),
}))});""")
        self.unreadable_folders = data["unreadable"]
        return [Folder(**d) for d in data["folders"]]

    def list_notes(self, since: datetime | None = None) -> list[NoteMeta]:
        data = self._run("""
const since = ARGS.since ? new Date(ARGS.since) : null;
const out = [];
allFolders().forEach(f => {
  if (f.name === "Recently Deleted") return;
  const ns = f.ref.notes;
  const ids = safe(() => ns.id(), []);
  if (!ids.length) return;
  let rows;
  try {
    const names = ns.name(), cr = ns.creationDate(), mo = ns.modificationDate();
    const lk = safe(() => ns.passwordProtected(), ids.map(() => false));
    const sh = safe(() => ns.shared(), ids.map(() => false));
    rows = ids.map((id, i) => ({id: id, title: names[i], folder: f.path, account: f.account,
                                created: iso(cr[i]), modified: iso(mo[i]), locked: lk[i], shared: sh[i]}));
  } catch (e) {  // one note Notes can't get fails the bulk read: go note by note, leave that one out
    rows = ids.map(id => safe(() => noteMeta(Notes.notes.byId(id), f), null)).filter(m => m);
  }
  rows.forEach(m => { if (!since || new Date(m.modified) > since) out.push(m); });
});
JSON.stringify({unreadable: unreadable, notes: out});""", {"since": since.isoformat() if since else None})
        self.unreadable_folders = data["unreadable"]
        return [_meta(d) for d in data["notes"]]

    def get_note(self, note_id: str) -> Note:
        d = self._run("""
const r = noteById(ARGS.id);
const m = noteMeta(r.note, r.folder);
m.body = safe(() => r.note.body(), "") || "";
if (m.body) m.locked = false;
JSON.stringify(m);""", {"id": note_id})
        body = d.pop("body")
        return Note(**vars(_meta(d)), body=body)

    def iter_notes(self, ids: Iterable[str] | None = None) -> Iterator[Note]:
        wanted = set(ids) if ids is not None else None
        self.skipped = []
        folders = self.folders()
        self.skipped += ["(name unknown): Notes couldn't open it"] * self.unreadable_folders
        for folder in folders:
            if folder.name == RECENTLY_DELETED or folder.count == 0:
                continue
            args = {"path": folder.path, "account": folder.account}
            try:
                metas = self._folder_metas(args)
            except NotesError as e:
                self.skipped.append(f"{folder.path}: {e}")
                continue
            # Bodies in small chunks: a folder of photo-heavy notes can be hundreds of MB.
            for start in range(0, len(metas), BODY_CHUNK):
                chunk = metas[start: start + BODY_CHUNK]
                if wanted is not None and not any(m["id"] in wanted for m in chunk):
                    continue
                only = None if wanted is None else [m["id"] for m in chunk if m["id"] in wanted]
                try:
                    got = self._run(_BODY_CHUNK_JS, {**args, "start": start, "end": start + len(chunk), "only": only})
                except NotesError:
                    got = []  # fall back to one note at a time below
                bodies = {g["id"]: g["body"] for g in got if g["id"]}
                for d in chunk:
                    if wanted is not None and d["id"] not in wanted:
                        continue
                    if d["id"] in bodies:
                        body = bodies[d["id"]]
                    else:  # notes were reordered between calls, or the chunk failed: fetch this one
                        try:
                            body = self.get_note(d["id"]).body
                        except NotesError:
                            continue
                    meta = _meta(d)
                    # A locked note is readable only while unlocked in Notes.
                    meta.locked = meta.locked and not body
                    yield Note(**vars(meta), body=body)

    def _folder_metas(self, args: dict) -> list[dict]:
        """Every note's metadata in a folder: all at once, or note by note if Notes chokes on that."""
        try:
            return self._run("""
const f = folderByPath(ARGS.path, ARGS.account);
if (!f) throw new Error("folder not found");
const ns = f.ref.notes;
const ids = safe(() => ns.id(), []);
const names = ns.name(), cr = ns.creationDate(), mo = ns.modificationDate();
const lk = safe(() => ns.passwordProtected(), ids.map(() => false));
const sh = safe(() => ns.shared(), ids.map(() => false));
JSON.stringify(ids.map((id, i) => ({
  id: id, title: names[i], folder: f.path, account: f.account, created: iso(cr[i]),
  modified: iso(mo[i]), locked: lk[i], shared: sh[i],
})));""", args)
        except NotesError:
            # One note Notes can't get (mid-sync, just deleted…) fails the whole bulk read: go note by
            # note and leave out only the notes that fail.
            return self._run("""
const f = folderByPath(ARGS.path, ARGS.account);
if (!f) throw new Error("folder not found");
const ids = f.ref.notes.id();
JSON.stringify(ids.map(id => safe(() => noteMeta(Notes.notes.byId(id), f), null)).filter(m => m));""", args)

    def attachments(self, note_id: str) -> list[Attachment]:
        data = self._run("""
const r = noteById(ARGS.id);
JSON.stringify(r.note.attachments().map(a => ({
  id: safe(() => a.id(), ""), name: safe(() => a.name(), "") || ""
})));""", {"id": note_id})
        return [Attachment(id=d["id"], name=d["name"], kind=_kind(d["name"])) for d in data]

    # ---- writing (only called after the user approved a proposal) -----------

    def ensure_folder(self, path: str, account: str | None = None) -> Folder:
        d = self._run("""
let acc = ARGS.account ? Notes.accounts.byName(ARGS.account) : Notes.defaultAccount();
const an = acc.name();
const parts = ARGS.path.split("/").filter(p => p);
let cur = "";
for (const p of parts) {
  const next = cur ? cur + "/" + p : p;
  if (!folderByPath(next, an)) {
    // The missing folder may be the one Notes can't open: creating it could make a duplicate.
    if (unreadable) throw new Error("Notes can't open one of its folders, so no new folder was created");
    const nf = Notes.Folder({name: p});
    if (cur) folderByPath(cur, an).ref.folders.push(nf); else acc.folders.push(nf);
  }
  cur = next;
}
const f = folderByPath(cur, an);
JSON.stringify({id: f.id, name: f.name, path: f.path, account: f.account});""",
                      {"path": path, "account": account})
        return Folder(**d)

    def move_note(self, note_id: str, folder_path: str) -> NoteMeta:
        d = self._run("""
const r = noteById(ARGS.id);
if (safe(() => r.note.shared(), false)) throw new Error("refusing to move a shared note");
const target = folderByPath(ARGS.path, r.folder.account);
if (!target) throw new Error("target folder does not exist");
Notes.move(r.note, {to: target.ref});
const r2 = noteById(ARGS.id);
JSON.stringify(noteMeta(r2.note, r2.folder));""", {"id": note_id, "path": folder_path})
        return _meta(d)

    def move_notes(self, moves: list[tuple[str, str]]) -> list[NoteMeta | str]:
        """Move several notes in one call: [(note id, folder path)] -> a NoteMeta, or an error, for each.

        Much faster than move_note one by one: Notes' folder list is read once for the whole group
        instead of three times per note.
        """
        got = self._run("""
const fs = allFolders();
const byId = new Map(fs.map(f => [f.id, f]));
JSON.stringify(ARGS.moves.map(m => {
  try {
    const n = Notes.notes.byId(m.id);
    const f = byId.get(safe(() => n.container().id(), null));
    if (!f) throw new Error("note not found");
    if (safe(() => n.shared(), false)) throw new Error("refusing to move a shared note");
    const t = fs.find(x => x.path === m.path && x.account === f.account);
    if (!t) throw new Error("target folder does not exist");
    if (t.id !== f.id) Notes.move(n, {to: t.ref});
    const n2 = Notes.notes.byId(m.id);
    const f2 = byId.get(safe(() => n2.container().id(), null));
    if (!f2 || f2.id !== t.id) throw new Error("the note didn't arrive in the folder");
    return noteMeta(n2, f2);
  } catch (e) {
    return {id: m.id, error: String((e && e.message) || e)};
  }
}));""", {"moves": [{"id": i, "path": p} for i, p in moves]})
        return [redact(d["error"])[:200] if "error" in d else _meta(d) for d in got]

    def set_body(self, note_id: str, html: str) -> NoteMeta:
        d = self._run("""
const r = noteById(ARGS.id);
if (safe(() => r.note.shared(), false)) throw new Error("refusing to change a shared note");
if (safe(() => r.note.passwordProtected(), false)) throw new Error("refusing to change a locked note");
r.note.body = ARGS.html;
const r2 = noteById(ARGS.id);
JSON.stringify(noteMeta(r2.note, r2.folder));""", {"id": note_id, "html": html})
        return _meta(d)

    def create_note(self, folder_path: str, html: str, account: str | None = None) -> NoteMeta:
        d = self._run("""
const an = ARGS.account || Notes.defaultAccount().name();
const f = folderByPath(ARGS.path, an);
if (!f) throw new Error("folder does not exist");
const before = new Set(safe(() => f.ref.notes.id(), []));
f.ref.notes.push(Notes.Note({body: ARGS.html}));
const ids = f.ref.notes.id();
const nid = ids.filter(i => !before.has(i))[0];
const n = f.ref.notes[ids.indexOf(nid)];
JSON.stringify(noteMeta(n, f));""", {"path": folder_path, "html": html, "account": account})
        return _meta(d)

    def show_note(self, note_id: str) -> None:
        """Open the note in the Notes app (for 'Open in Notes' buttons)."""
        self._run('Notes.activate(); Notes.notes.byId(ARGS.id).show(); "true";', {"id": note_id})

    def trash_note(self, note_id: str) -> None:
        self._run("""
const r = noteById(ARGS.id);
// Deleting from Recently Deleted would be permanent: never do that.
if (r.folder.name === "Recently Deleted") throw new Error("note is already in Recently Deleted");
if (safe(() => r.note.shared(), false)) throw new Error("refusing to delete a shared note");
Notes.delete(r.note);
"true";""", {"id": note_id})
