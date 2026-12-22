"""Read pictures in a note on this Mac, so image-only notes can still get a folder and a title.

Pictures go from the note's HTML (inline data: URLs) to Apple's Vision framework or a local
Ollama model, in memory: never written to disk. What is read goes through
the same secret check as typed text before it is used anywhere.
"""

from __future__ import annotations

import base64
import binascii
import re
from dataclasses import dataclass

from . import secrets
from .ollama import Ollama, OllamaError
from .redact import redact
from .text import html_to_text

MAX_IMAGES = 3
MAX_BYTES = 15 * 1024 * 1024  # per picture; bigger ones are skipped
MIN_TEXT = 25  # notes with less typed text than this are "mostly pictures"

_DATA_IMG = re.compile(r"""<img\b[^>]*?\bsrc\s*=\s*["']data:image/(png|jpe?g|gif|heic|tiff|webp);base64,"""
                       r"""([A-Za-z0-9+/=\s]+)["']""", re.I)

READ_PROMPT = """Look at the picture(s) from a personal note. Copy the main readable text (up to about 60 words)
and say in one short sentence what the picture shows. Answer with JSON only."""

READ_SCHEMA = {"type": "object", "properties": {"text": {"type": "string"}, "shows": {"type": "string"}},
               "required": ["text", "shows"]}


@dataclass
class PictureReading:
    text: str = ""  # safe to use for a title: secret-checked and redacted
    has_secret: bool = False
    pictures: int = 0  # pictures that could be read from the note


def picture_reader(cfg):
    """What reads pictures, from [titles] vision_model: "" or "apple" = Apple's built-in Vision (if the
    `vision` extra is installed), "off" = nothing, anything else = that Ollama vision model."""
    model = (cfg.vision_model or "").strip()
    if model == "off":
        return None
    if model and model != "apple":
        return Ollama(model, keep_alive=cfg.keep_alive)
    from . import apple_vision

    return apple_vision.AppleVisionReader() if apple_vision.available() else None


def readable_images(body: str) -> list[str]:
    """Base64 strings of pictures embedded in the note's HTML (the only form a script can get in memory)."""
    out = []
    for m in _DATA_IMG.finditer(body or ""):
        b64 = re.sub(r"\s+", "", m.group(2))
        if len(b64) * 3 // 4 > MAX_BYTES:
            continue
        try:
            base64.b64decode(b64[:64] + "=" * (-len(b64[:64]) % 4), validate=True)
        except (binascii.Error, ValueError):
            continue
        out.append(b64)
        if len(out) >= MAX_IMAGES:
            break
    return out


def mostly_pictures(body: str) -> bool:
    return len(re.sub(r"\s+", "", html_to_text(body or ""))) < MIN_TEXT


def read_pictures(body: str, vision: Ollama, llm: Ollama | None, model_check: str = "likely") -> PictureReading:
    imgs = readable_images(body)
    if not imgs:
        return PictureReading()
    try:
        res = vision.json(READ_PROMPT, READ_SCHEMA, images=imgs)
    except OllamaError:
        return PictureReading(pictures=len(imgs))
    raw = (str(res.get("text", "")).strip() + "\n" + str(res.get("shows", "")).strip()).strip()
    del res
    # Text read from a picture loses its line breaks; split sentences so "Label: value" checks still work.
    raw = re.sub(r"([.;|])\s+", r"\1\n", raw)
    det = secrets.detect(raw, llm, model_check)
    # Stricter than for typed text: anything the redaction patterns would hide counts as a secret too.
    if det.has_secret or redact(raw) != raw:
        return PictureReading(has_secret=True, pictures=len(imgs))
    return PictureReading(text=raw[:1000], pictures=len(imgs))
