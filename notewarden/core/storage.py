"""Atomic, owner-only JSON files for metadata (never note content)."""

from __future__ import annotations

import fcntl
import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


def read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2, sort_keys=True, default=str)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@contextmanager
def file_lock(path: Path) -> Iterator[None]:
    """Hold while reading, merging and rewriting `path`, so two processes can't interleave."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path.with_name(path.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # also releases the lock


_MISSING = object()


def merge_changes(base: Any, mine: Any, disk: Any) -> Any:
    """`disk` plus whatever changed from `base` (as loaded) to `mine`. If both changed a value, mine wins."""
    if mine == base:
        return disk
    if disk == base:
        return mine
    if isinstance(mine, dict) and isinstance(disk, dict):
        old = base if isinstance(base, dict) else {}
        out = {}
        for k in [*disk, *(k for k in mine if k not in disk)]:
            v = merge_changes(old.get(k, _MISSING), mine.get(k, _MISSING), disk.get(k, _MISSING))
            if v is not _MISSING:
                out[k] = v
        return out
    if isinstance(mine, list) and isinstance(disk, list):
        old = base if isinstance(base, list) else []
        return [x for x in disk if x in mine or x not in old] + [x for x in mine if x not in old and x not in disk]
    return mine


def append_line(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    new = not path.exists()
    with open(path, "a") as f:
        f.write(json.dumps(data, default=str) + "\n")
    if new:
        os.chmod(path, 0o600)
