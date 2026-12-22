"""Test setup: block all network except local Ollama, and isolate NoteWarden's files."""

from __future__ import annotations

import socket

import pytest

ALLOWED = {("127.0.0.1", 11434), ("::1", 11434), ("localhost", 11434)}
_real_connect = socket.socket.connect
_real_create = socket.create_connection


class NetworkBlocked(RuntimeError):
    pass


def _check(address) -> None:
    if isinstance(address, (str, bytes)):  # AF_UNIX sockets are local
        return
    host, port = address[0], address[1]
    if (host, port) not in ALLOWED:
        raise NetworkBlocked(f"Network access to {host}:{port} is not allowed")


def _guarded_connect(self, address):
    _check(address)
    return _real_connect(self, address)


def _guarded_create(address, *a, **kw):
    _check(address)
    return _real_create(address, *a, **kw)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket.socket, "connect", _guarded_connect)
    monkeypatch.setattr(socket, "create_connection", _guarded_create)


@pytest.fixture(autouse=True)
def no_apple_vision(monkeypatch):
    """Tests use fake picture readers, whether or not Apple's Vision is installed on this Mac."""
    from notewarden.core import apple_vision

    monkeypatch.setattr(apple_vision, "available", lambda: False)


@pytest.fixture(autouse=True)
def nw_home(tmp_path, monkeypatch):
    monkeypatch.setenv("NOTEWARDEN_HOME", str(tmp_path / "nw"))
    return tmp_path / "nw"


@pytest.fixture
def fake_notes():
    from tests.fake_notes import FakeNotes

    return FakeNotes.from_fixtures()


@pytest.fixture
def fake_llm():
    from tests.fake_llm import FakeLLM

    return FakeLLM()
