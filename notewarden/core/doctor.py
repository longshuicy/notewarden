"""`notewarden doctor`: check the Mac is ready, and say how to fix what isn't."""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .backup import full_disk_access
from .config import Config
from .ollama import Ollama, OllamaError


@dataclass
class Check:
    name: str
    status: str  # ok | warn | fail | info
    detail: str
    fix: str = ""


def _ram_gb() -> float:
    try:
        return int(subprocess.check_output(["sysctl", "-n", "hw.memsize"])) / 2**30
    except Exception:
        return 0


def _ollama_listen_addrs() -> list[str]:
    try:
        out = subprocess.run(["lsof", "-nP", "-iTCP:11434", "-sTCP:LISTEN"], capture_output=True,
                             text=True, timeout=5).stdout
    except Exception:
        return []
    return [line.split()[8] for line in out.splitlines()[1:] if len(line.split()) > 8]


def in_icloud(path: Path) -> bool:
    p = str(path.expanduser().resolve())
    home = str(Path.home())
    return "Mobile Documents" in p or "CloudStorage" in p or p.startswith((home + "/Desktop", home + "/Documents"))


def run(cfg: Config, check_notes: bool = True, notes_backend=None) -> list[Check]:
    out: list[Check] = []

    # Tools
    for tool, fix in (("gitleaks", "brew install gitleaks"), ("ollama", "brew install ollama")):
        path = shutil.which(tool)
        out.append(Check(tool, "ok" if path else "fail", path or "not installed", "" if path else fix))
    kp_app = Path("/Applications/KeePassXC.app").exists()
    out.append(Check("KeePassXC", "ok" if kp_app else "warn", "installed" if kp_app else "not installed",
                     "" if kp_app else "brew install --cask keepassxc (needed to move secrets)"))

    # Ollama
    host = os.environ.get("OLLAMA_HOST", "")
    llm = Ollama(cfg.model)
    try:
        ver = llm.version()
        models = llm.models()
        out.append(Check("Ollama running", "ok", f"version {ver}"))
        addrs = _ollama_listen_addrs()
        exposed = [a for a in addrs if not a.startswith(("127.0.0.1", "[::1]", "localhost"))]
        if exposed or host.startswith("0.0.0.0"):
            out.append(Check("Ollama local only", "fail", f"listening on {', '.join(exposed) or host}",
                             "Unset OLLAMA_HOST (or set it to 127.0.0.1) and restart Ollama"))
        else:
            out.append(Check("Ollama local only", "ok", "listening on localhost only"))
        if cfg.model in models or f"{cfg.model}:latest" in models:
            out.append(Check("Model", "ok", cfg.model))
        elif models:
            out.append(Check("Model", "fail", f"{cfg.model} not installed (you have: {', '.join(models)})",
                             f"ollama pull {cfg.model}   — or set ollama.model in the config"))
        else:
            out.append(Check("Model", "fail", "no models installed", "ollama pull qwen2.5:7b"))
    except OllamaError:
        out.append(Check("Ollama running", "fail", "not responding on 127.0.0.1:11434",
                         "Open the Ollama app, or run: ollama serve"))

    # KeePassXC database
    if cfg.keepass_db:
        db = Path(cfg.keepass_db).expanduser()
        if not db.exists():
            out.append(Check("KeePassXC database", "fail", f"{db} not found", "Fix keepass.database in config"))
        elif in_icloud(db):
            out.append(Check("KeePassXC database", "warn", f"{db} may sync to iCloud",
                             "Move it to a non-synced folder such as ~/Vaults/"))
        else:
            out.append(Check("KeePassXC database", "ok", str(db)))
    else:
        out.append(Check("KeePassXC database", "info", "not set yet (setup asks for it)"))

    # Notes permissions
    if check_notes and notes_backend is not None:
        try:
            n = len(notes_backend.accounts())
            out.append(Check("Notes automation", "ok", f"allowed ({n} account{'s' if n != 1 else ''})"))
        except Exception as e:
            out.append(Check("Notes automation", "fail", str(e)[:120],
                             "System Settings → Privacy & Security → Automation → allow Notes"))
    fda = full_disk_access()
    out.append(Check("Full Disk Access", "ok" if fda else "info",
                     "granted" if fda else "not granted (only needed for the exact backup copy)",
                     "" if fda else "System Settings → Privacy & Security → Full Disk Access → add your terminal"))

    # Machine
    free = shutil.disk_usage(Path.home()).free / 1e9
    out.append(Check("Disk space", "ok" if free > 10 else "warn", f"{free:.0f} GB free",
                     "" if free > 10 else "Free some space before backing up"))
    ram = _ram_gb()
    out.append(Check("Memory", "ok" if ram >= 16 else "warn", f"{ram:.0f} GB RAM",
                     "" if ram >= 16 else "Use a small text model; photo descriptions will be very slow"))
    return out
