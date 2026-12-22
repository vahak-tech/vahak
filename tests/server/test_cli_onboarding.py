"""Tests for vahak CLI onboarding, status, pairing, and bundle push flows."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from vahak import __version__
from vahak.cli import app as cli_app


def test_version_and_uninitialized_status(tmp_path: Path) -> None:
    runner = CliRunner()
    ver = runner.invoke(cli_app, ["--version"])
    assert ver.exit_code == 0
    assert f"vahak {__version__}" in ver.output

    st = runner.invoke(cli_app, ["--data-dir", str(tmp_path), "status"])
    assert st.exit_code == 0
    assert "Initialized:    no" in st.output
    assert str(tmp_path) in st.output


def test_migrate_interactive_password_rule_and_generate_key(monkeypatch, tmp_path: Path) -> None:
    runner = CliRunner()
    monkeypatch.delenv("VAHAK_ADMIN_EMAIL", raising=False)
    monkeypatch.delenv("VAHAK_ADMIN_PASSWORD", raising=False)

    # First password attempt is too weak ("weak"), second meets RULE.
    user_input = "admin@example.com\nweak\nweak\nStrong-Pass-123!\nStrong-Pass-123!\n"
    res = runner.invoke(
        cli_app,
        ["--data-dir", str(tmp_path), "migrate", "--generate-key"],
        input=user_input,
    )
    assert res.exit_code == 0, res.output
    assert "Password does not meet requirements" in res.output
    assert "Created the admin account admin@example.com." in res.output
    assert "Pilot key:" in res.output
    assert (tmp_path / "pilot.key").is_file()


def test_status_pairing_devices_and_bundle_push(monkeypatch, tmp_path: Path) -> None:
    runner = CliRunner()
    monkeypatch.setenv("VAHAK_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("VAHAK_ADMIN_EMAIL", "admin@example.com")
    monkeypatch.setenv("VAHAK_ADMIN_PASSWORD", "Strong-Pass-123!")

    mig = runner.invoke(cli_app, ["migrate", "--generate-key"])
    assert mig.exit_code == 0, mig.output

    st = runner.invoke(cli_app, ["status"])
    assert st.exit_code == 0, st.output
    assert "1 admin, 0 read-only demo" in st.output
    assert "local private key" in st.output

    pair = runner.invoke(cli_app, ["pairing", "create", "--name", "worker-one"])
    assert pair.exit_code == 0, pair.output
    assert "Pairing code:" in pair.output
    assert "vahan pair http://127.0.0.1:8000 --code" in pair.output
    assert "--expect-fingerprint SHA256:" in pair.output

    devs = runner.invoke(cli_app, ["devices", "list"])
    assert devs.exit_code == 0, devs.output
    assert "worker-one" in devs.output
    assert "pending" in devs.output

    # Typo suggestion on bundle init
    bad_init = runner.invoke(cli_app, ["bundle", "init", "static-htm"])
    assert bad_init.exit_code == 1
    assert "Did you mean: static-html?" in bad_init.output

    bundle_dir = tmp_path / "my-collector"
    init_res = runner.invoke(cli_app, ["bundle", "init", "static-html", "--out", str(bundle_dir)])
    assert init_res.exit_code == 0, init_res.output

    push1 = runner.invoke(cli_app, ["bundle", "push", str(bundle_dir)])
    assert push1.exit_code == 0, push1.output
    assert "Pushed my-collector v1" in push1.output

    # Modify script and push again -> auto-increments to v2
    script_path = bundle_dir / "script.py"
    script_path.write_text(script_path.read_text(encoding="utf-8") + "\n# v2\n", encoding="utf-8")
    push2 = runner.invoke(cli_app, ["bundle", "push", str(bundle_dir)])
    assert push2.exit_code == 0, push2.output
    assert "Pushed my-collector v2" in push2.output

    lst = runner.invoke(cli_app, ["bundle", "list"])
    assert lst.exit_code == 0, lst.output
    assert "my-collector" in lst.output
    assert "v2" in lst.output
