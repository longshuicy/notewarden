#!/usr/bin/env python3
"""
Scan Apple Notes for secrets using regex + a local Ollama model.
Everything stays on your Mac. The report lists ONLY note titles, folders and
the kind of secret found -- never the secret itself.

Usage:
  python3 scan_notes_for_secrets.py                # scan + report only
  python3 scan_notes_for_secrets.py --move         # also move flagged notes to a review folder
  python3 scan_notes_for_secrets.py --model qwen2.5:7b

Requires: macOS, Ollama running (ollama serve), a pulled model (e.g. `ollama pull llama3.1:8b`).
First run: macOS will ask to let Terminal control Notes -> click OK.
"""
import argparse
import csv
import html
import json
import os
import re
import subprocess
import sys
import urllib.request

REVIEW_FOLDER = "Secrets to review"
OLLAMA_URL = "http://localhost:11434/api/generate"
MAX_CHARS = 6000  # chars of each note sent to the local model

# ---------- 1. Read notes via JavaScript for Automation ----------
JXA = r'''
const Notes = Application("Notes");
const out = [];
Notes.notes().forEach(n => {
  try {
    const folder = n.container().name();
    if (folder === "Recently Deleted") return;
    let locked = false; try { locked = n.passwordProtected(); } catch (e) {}
    let body = "";
    if (!locked) { try { body = n.body(); } catch (e) {} }
    out.push({id: n.id(), name: n.name(), folder: folder, locked: locked, body: body});
  } catch (e) {}
});
JSON.stringify(out);
'''

def read_notes():
    r = subprocess.run(["osascript", "-l", "JavaScript", "-e", JXA],
                       capture_output=True, text=True)
    if r.returncode != 0:
        sys.exit("Could not read Notes (check Automation permission):\n" + r.stderr)
    return json.loads(r.stdout)

def html_to_text(s):
    s = re.sub(r"<br\s*/?>|</div>|</p>|</li>", "\n", s, flags=re.I)
    s = re.sub(r"<[^>]+>", "", s)
    return html.unescape(s).strip()

# ---------- 2. Fast regex pass (catches well-known key formats) ----------
PATTERNS = {
    "Private key":        r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    "AWS key":            r"\bAKIA[0-9A-Z]{16}\b",
    "GitHub token":       r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{30,}",
    "OpenAI/Anthropic key": r"\bsk-(ant-)?[A-Za-z0-9_\-]{20,}",
    "Stripe key":         r"\b(sk|rk)_live_[A-Za-z0-9]{16,}",
    "Slack token":        r"\bxox[baprs]-[A-Za-z0-9\-]{10,}",
    "Google API key":     r"\bAIza[0-9A-Za-z_\-]{35}\b",
    "JWT":                r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}",
    "Password/secret label": r"(?i)\b(password|passwd|pwd|passcode|pin|token|secret|api[ _-]?key|recovery code|seed phrase)\b\s*[:=]",
}

def regex_hits(text):
    return [name for name, pat in PATTERNS.items() if re.search(pat, text)]

# ---------- 3. Local LLM pass (catches the fuzzy stuff) ----------
PROMPT = """You are a security scanner. Decide whether the NOTE below contains any secret:
passwords, PINs, API keys, tokens, private keys, recovery codes, seed phrases,
credit card / bank numbers, or login credentials.
Do NOT repeat any secret. Reply ONLY with JSON:
{{"has_secret": true|false, "types": ["short labels"], "confidence": "low|medium|high"}}

NOTE:
<<<
{text}
>>>"""

def llm_check(text, model):
    data = json.dumps({"model": model, "prompt": PROMPT.format(text=text[:MAX_CHARS]),
                       "stream": False, "format": "json",
                       "options": {"temperature": 0}}).encode()
    req = urllib.request.Request(OLLAMA_URL, data=data,
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as resp:
        raw = json.loads(resp.read())["response"]
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return {"has_secret": False, "types": ["(model reply unreadable)"], "confidence": "low"}

# ---------- 4. Optionally move flagged notes ----------
def move_note(note_id):
    script = f'''
    tell application "Notes"
      if not (exists folder "{REVIEW_FOLDER}") then make new folder with properties {{name:"{REVIEW_FOLDER}"}}
      move note id "{note_id}" to folder "{REVIEW_FOLDER}"
    end tell'''
    return subprocess.run(["osascript", "-e", script], capture_output=True).returncode == 0

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="llama3.1:8b")
    ap.add_argument("--move", action="store_true", help=f'move flagged notes to "{REVIEW_FOLDER}"')
    ap.add_argument("--out", default=os.path.expanduser("~/Desktop/notes_secret_scan.csv"))
    args = ap.parse_args()

    notes = read_notes()
    print(f"Found {len(notes)} notes. Scanning with regex + {args.model} ...")
    flagged, skipped_locked, image_only = [], 0, 0

    for i, n in enumerate(notes, 1):
        if n["locked"]:
            skipped_locked += 1; continue
        text = html_to_text(n["body"])
        if not text:
            image_only += 1; continue
        reasons, conf, source = regex_hits(text), "high", "regex"
        if not reasons:
            res = llm_check(text, args.model)
            if res.get("has_secret"):
                reasons, conf, source = res.get("types") or ["secret"], res.get("confidence", "medium"), "llm"
        if reasons:
            flagged.append({"title": n["name"], "folder": n["folder"], "found": "; ".join(reasons),
                            "confidence": conf, "by": source, "id": n["id"]})
        print(f"\r  {i}/{len(notes)}  flagged: {len(flagged)}", end="", flush=True)
    print()

    with open(args.out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["title", "folder", "found", "confidence", "by", "id"])
        w.writeheader(); w.writerows(flagged)

    if args.move:
        moved = sum(move_note(x["id"]) for x in flagged)
        print(f'Moved {moved} notes to the "{REVIEW_FOLDER}" folder.')

    print(f"\nFlagged {len(flagged)} notes  |  already locked: {skipped_locked}  |  image-only/empty: {image_only}")
    print(f"Report (titles only, no secrets): {args.out}")

if __name__ == "__main__":
    main()
