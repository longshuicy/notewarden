"""Install / remove the LaunchAgent that runs Watch mode at login."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

from ..core import config

LABEL = "dev.notewarden.watch"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def program() -> list[str]:
    exe = shutil.which("notewarden")
    return [exe, "watch", "--run"] if exe else [sys.executable, "-m", "notewarden.cli.main", "watch", "--run"]


def build_plist() -> dict:
    log = config.state_dir() / "watch.log"
    return {
        "Label": LABEL,
        "ProgramArguments": program(),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},  # restart after a crash, not after "Quit"
        "ProcessType": "Interactive",  # menu-bar app
        "StandardOutPath": str(log),
        "StandardErrorPath": str(log),
        "EnvironmentVariables": {"PATH": "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"},
    }


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install() -> Path:
    config.ensure_dirs()
    p = plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        uninstall()
    with open(p, "wb") as f:
        plistlib.dump(build_plist(), f)
    subprocess.run(["launchctl", "bootstrap", _domain(), str(p)], check=True, capture_output=True)
    return p


def uninstall() -> bool:
    p = plist_path()
    if not p.exists():
        return False
    subprocess.run(["launchctl", "bootout", _domain(), str(p)], capture_output=True)
    p.unlink()
    return True


def is_installed() -> bool:
    return plist_path().exists()


def is_running() -> bool:
    r = subprocess.run(["launchctl", "print", f"{_domain()}/{LABEL}"], capture_output=True, text=True)
    return r.returncode == 0 and "state = running" in r.stdout
