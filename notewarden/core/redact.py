"""Mask secrets in any text NoteWarden shows, logs or stores.

This is a safety net, not the detector (that's secrets.py). It is deliberately aggressive:
masking a harmless word is fine, leaking a password is not.
"""

from __future__ import annotations

import re

MASK = "••••"

# (type, pattern). A pattern with a named group "v" masks only that group.
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)")),
    ("AWS key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("GitHub token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("API key", re.compile(r"\bsk-(?:ant-|proj-)?[A-Za-z0-9_\-]{16,}")),
    ("Stripe key", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{12,}")),
    ("Slack token", re.compile(r"\bxox[abposr]-[A-Za-z0-9\-]{10,}")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("JWT", re.compile(r"\beyJ[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}\.[A-Za-z0-9_\-]{8,}")),
    ("URL credentials", re.compile(r"(?<=://)(?P<v>[^/\s:@]+:[^/\s@]+)(?=@)")),
    ("card number", re.compile(r"\b(?:\d[ -]?){13,19}\b")),
    # "password: hunter2", "PIN = 4821", "wifi pw hunter2" -> mask the value after the label.
    ("labelled secret", re.compile(
        r"(?i)\b(?:password|passwd|passcode|pass|pwd|pw|pin|token|secret|api[ _-]?key|access[ _-]?key|"
        r"recovery(?:[ _-]?(?:code|key|phrase))?|seed(?:[ _-]?phrase)?|security answer|cvv|cvc|otp|"
        r"license key|serial)\b\s*(?:[:=\-–]|is)?\s*(?P<v>\S+)")),
    # Long random-looking tokens (mixed letters and digits, 24+ chars).
    ("token", re.compile(r"\b(?=[A-Za-z0-9_\-+/]*\d)(?=[A-Za-z0-9_\-+/]*[A-Za-z])[A-Za-z0-9_\-+/]{24,}={0,2}")),
]


def redact(text: str) -> str:
    if not text:
        return text
    for kind, pat in PATTERNS:
        def sub(m: re.Match, kind=kind) -> str:
            if "v" in m.groupdict() and m.group("v") is not None:
                s, e = m.span("v")
                s, e = s - m.start(), e - m.start()
                return m.group(0)[:s] + f"{MASK}[{kind}]" + m.group(0)[e:]
            return f"{MASK}[{kind}]"
        text = pat.sub(sub, text)
    return text


def redact_title(title: str, limit: int = 80) -> str:
    t = redact(title or "").strip() or "(untitled)"
    return t if len(t) <= limit else t[: limit - 1] + "…"
