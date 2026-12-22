"""Find secrets in note text: Gitleaks first (known formats), then the local model (fuzzy ones).

Results never contain the secret, only its type and a confidence.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

from .models import Detection
from .ollama import Ollama, OllamaBadAnswer

CHUNK = 6000
MAX_CHUNKS = 4

# Strict "label: value" pattern for detection (redact.py's version is looser on purpose).
_LABEL = re.compile(
    r"(?im)^\s*[\w ]{0,30}\b(password|passwd|passcode|pwd|pin|token|secret|api[ _-]?key|recovery code|"
    r"recovery key|seed phrase|security answer|cvv)\b\s*[:=]\s*\S+"
)

_FRIENDLY = {
    "aws": "AWS key", "github": "GitHub token", "gitlab": "GitLab token", "slack": "Slack token",
    "stripe": "Stripe key", "openai": "API key", "anthropic": "API key", "gcp": "Google key",
    "google": "Google key", "private-key": "private key", "jwt": "JWT", "generic-api-key": "API key",
    "password": "password",
}

PROMPT = """You check personal notes for secrets. Secrets are: passwords, PINs, door or alarm codes,
API keys, tokens, private keys, recovery codes, seed phrases, security-question answers,
credit card or bank numbers, government ID numbers, and login credentials.
Not secrets: usernames or emails alone, phone numbers, addresses, wifi network names, ordinary text.
NEVER repeat or quote any secret. Answer with JSON only.

NOTE:
<<<
{text}
>>>"""

SCHEMA = {
    "type": "object",
    "properties": {
        "has_secret": {"type": "boolean"},
        "types": {"type": "array", "items": {"type": "string"}},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["has_secret", "types", "confidence"],
}

FIELDS_PROMPT = """From this note, extract login details for a password manager entry.
Only fill a field if it is clearly present. Leave it empty otherwise. Answer with JSON only.

NOTE:
<<<
{text}
>>>"""

FIELDS_SCHEMA = {
    "type": "object",
    "properties": {
        "username": {"type": "string"},
        "password": {"type": "string"},
        "url": {"type": "string"},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
    },
    "required": ["username", "password", "url", "confidence"],
}


def gitleaks_available() -> bool:
    return shutil.which("gitleaks") is not None


def _friendly(rule_id: str) -> str:
    for key, name in _FRIENDLY.items():
        if key in rule_id:
            return name
    return rule_id.replace("-", " ")


def gitleaks_types(text: str) -> list[str]:
    """Run gitleaks on text via stdin. Report goes to stdout, already redacted."""
    exe = shutil.which("gitleaks")
    if not exe or not text.strip():
        return []
    r = subprocess.run(
        [exe, "stdin", "--no-banner", "--redact", "--exit-code", "0", "--log-level", "error",
         "--report-format", "json", "--report-path", "-"],
        input=text, capture_output=True, text=True, timeout=60,
    )
    if r.returncode != 0:
        raise RuntimeError("gitleaks failed (exit code %d)" % r.returncode)
    try:
        findings = json.loads(r.stdout or "[]") or []
    except json.JSONDecodeError:
        return []
    return sorted({_friendly(f.get("RuleID", "secret")) for f in findings})


def label_types(text: str) -> list[str]:
    found = {m.group(1).lower() for m in _LABEL.finditer(text)}
    return sorted({"password" if f in ("passwd", "pwd", "passcode") else f for f in found})


# Notes without any of these hints skip the (slow) model check when secrets.model_check = "likely".
_HINT_WORDS = re.compile(
    r"(?i)\b(pass\w*|pwd|pin|codes?|keys?|log ?in|sign ?in|user ?(name|id)?|account|acct|ssn|social security|"
    r"card|cvv|cvc|routing|bank|iban|swift|seed|recovery|security|answer|otp|2fa|mfa|totp|wi-?fi|alarm|door|"
    r"gate|combo|combination|lock|secret|token|credentials?|license|serial|passport|id number|tax id)\b"
)
_MIXED = re.compile(r"(?=\S*[A-Za-z])(?=\S*\d)\S{6,}")  # e.g. Tr0ub4dor, sk_9f2…
_DIGITS = re.compile(r"(?<![\d/.-])\d{4,}(?![\d/.-])")


def might_hold_secret(text: str) -> bool:
    """Cheap, generous pre-check: False only when nothing in the note looks secret-ish."""
    if _HINT_WORDS.search(text) or _MIXED.search(text):
        return True
    return any(not (len(m) == 4 and m[:2] in ("19", "20")) for m in _DIGITS.findall(text))  # skip plain years


def llm_check(text: str, llm: Ollama) -> Detection:
    best = Detection(False)
    rank = {"low": 0, "medium": 1, "high": 2}
    for i in range(0, min(len(text), CHUNK * MAX_CHUNKS), CHUNK):
        res = llm.json(PROMPT.format(text=text[i: i + CHUNK]), SCHEMA)
        if res.get("has_secret"):
            conf = res.get("confidence", "medium")
            if conf not in rank:
                conf = "medium"
            types = sorted({str(t).strip().lower()[:40] for t in res.get("types", []) if str(t).strip()}) or [
                "secret"]
            if not best.has_secret or rank[conf] > rank[best.confidence]:
                best = Detection(True, types, conf, "llm")
            else:
                best.types = sorted(set(best.types) | set(types))
    return best


def detect(text: str, llm: Ollama | None, model_check: str = "likely") -> Detection:
    """Gitleaks + labels first; only ask the model when those find nothing.

    source "unchecked" means the model gave no usable answer: not flagged, but retried next scan.
    """
    types = gitleaks_types(text)
    if types:
        return Detection(True, types, "high", "gitleaks")
    types = label_types(text)
    if types:
        return Detection(True, types, "medium", "pattern")
    if llm is None or (model_check == "likely" and not might_hold_secret(text)):
        return Detection(False)
    try:
        return llm_check(text, llm)
    except OllamaBadAnswer:
        return Detection(False, source="unchecked")


def extract_fields(text: str, llm: Ollama) -> dict:
    """Username/password/url, only when the model is confident. Kept in memory only."""
    res = llm.json(FIELDS_PROMPT.format(text=text[:CHUNK]), FIELDS_SCHEMA)
    if res.get("confidence") != "high":
        return {}
    return {k: str(res.get(k, "")).strip() for k in ("username", "password", "url") if str(res.get(k, "")).strip()}
