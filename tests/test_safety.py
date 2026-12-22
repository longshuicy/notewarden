"""Safety rules: no network, no secrets in NoteWarden's own files, redaction works."""

from __future__ import annotations

import re
import socket
from pathlib import Path

import pytest

from notewarden.core.ollama import Ollama, OllamaError
from notewarden.core.redact import redact, redact_title
from tests.conftest import NetworkBlocked

PKG = Path(__file__).parent.parent / "notewarden"

# Every fake secret in tests/fixtures/notes.json.
FIXTURE_SECRETS = ["ghp_Zq8wE3rT5yU7iO9pA1sD2fG4hJ6kL8zX0cV2", "Tr0ub4dor", "4821", "9910"]


def assert_no_secrets_in(folder: Path) -> None:
    for f in folder.rglob("*"):
        if f.is_file():
            content = f.read_text(errors="ignore")
            for s in FIXTURE_SECRETS:
                assert s not in content, f"secret leaked into {f.name}"


def test_network_is_blocked_except_ollama():
    with pytest.raises(NetworkBlocked):
        socket.create_connection(("example.com", 443), timeout=1)
    with pytest.raises(NetworkBlocked):
        socket.socket().connect(("1.1.1.1", 53))


def test_ollama_client_refuses_remote_hosts():
    for url in ("http://example.com:11434", "http://10.0.0.5:11434", "https://api.openai.com"):
        with pytest.raises(OllamaError):
            Ollama("m", url=url)
    Ollama("m", url="http://127.0.0.1:11434")
    Ollama("m", url="http://localhost:11434")


def test_source_contains_no_remote_urls():
    allowed = ("127.0.0.1", "localhost", "example.invalid")
    for f in PKG.rglob("*.py"):
        for url in re.findall(r"https?://[^\s\"'<>)]+", f.read_text()):
            assert any(a in url for a in allowed), f"{f.name} mentions remote URL {url}"


def test_note_text_never_goes_to_argv():
    """Subprocess calls that carry note text must use stdin (input=...)."""
    bridge = (PKG / "core" / "notes_bridge.py").read_text()
    assert '"osascript", "-l", "JavaScript", "-"' in bridge and "input=script" in bridge
    secrets_src = (PKG / "core" / "secrets.py").read_text()
    assert "input=text" in secrets_src


@pytest.mark.parametrize("text,leak", [
    ("github token: ghp_Zq8wE3rT5yU7iO9pA1sD2fG4hJ6kL8zX0cV2", "ghp_Zq8w"),
    ("Online banking password: Tr0ub4dor&3-fake", "Tr0ub4dor"),
    ("wifi pw hunter2", "hunter2"),
    ("PIN = 4821", "4821"),
    ("aws AKIAZ7QW3RT9YU2KP4MX", "AKIAZ7QW"),
    ("card 4111 1111 1111 1111", "4111 1111"),
    ("https://admin:s3cret@example.invalid/x", "s3cret"),
    ("sk_live_51HqT9xY8wV7uT6sR5qP4oN3m", "sk_live_51"),
])
def test_redact_masks_secrets(text, leak):
    assert leak not in redact(text)


def test_redact_keeps_normal_text():
    s = "Pasta carbonara: 200g spaghetti, 2 eggs. Call Alice on Monday about the roadmap."
    assert redact(s) == s


def test_redact_title():
    assert "hunter2" not in redact_title("wifi pw: hunter2")
    assert redact_title("") == "(untitled)"
    assert len(redact_title("x" * 200)) <= 80
