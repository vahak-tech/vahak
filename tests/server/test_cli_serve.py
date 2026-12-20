"""CLI tests for `vahak serve` port-bind handling."""

from __future__ import annotations

import errno
import socket

import uvicorn
from typer.testing import CliRunner

import vahak.app as vahak_app
from vahak.cli import app as cli_app


def test_serve_exits_cleanly_when_port_is_already_in_use(monkeypatch):
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    occupied_port = blocker.getsockname()[1]

    called = False

    def fail_if_called(*_args, **_kwargs):
        nonlocal called
        called = True
        return object()

    monkeypatch.setattr(vahak_app, "create_app", fail_if_called)
    monkeypatch.setattr(uvicorn, "run", fail_if_called)

    try:
        res = CliRunner().invoke(
            cli_app,
            ["serve", "--host", "127.0.0.1", "--port", str(occupied_port)],
        )
    finally:
        blocker.close()

    assert res.exit_code == 1
    assert not called
    assert f"Port {occupied_port} on 127.0.0.1 is already in use" in res.output
    assert "Stop the conflicting process or pass --port" in res.output
    assert "vahak serve --host 127.0.0.1 --port 8080" in res.output


def test_serve_catches_uvicorn_eaddrinuse_oserror(monkeypatch, tmp_path):
    monkeypatch.setenv("VAHAK_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(vahak_app, "create_app", lambda _cfg: object())

    def raise_in_use(*_args, **_kwargs):
        raise OSError(errno.EADDRINUSE, "Address already in use")

    monkeypatch.setattr(uvicorn, "run", raise_in_use)

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        free_port = probe.getsockname()[1]

    res = CliRunner().invoke(
        cli_app,
        ["serve", "--host", "127.0.0.1", "--port", str(free_port)],
    )
    assert res.exit_code == 1
    assert f"Port {free_port} on 127.0.0.1 is already in use" in res.output
    assert "--port" in res.output
