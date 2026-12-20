"""The ``vahak`` command."""

import contextlib
import errno
import logging
import os
import socket
from dataclasses import replace
from pathlib import Path
from uuid import UUID

import typer
from sqlalchemy import select

from vahak import commercial, recipes, setup, signing
from vahak.auth.passwords import RULE
from vahak.commercial import mcp, schedules
from vahak.commercial.keys import LicenseError
from vahak.config import Config, redact_database_url
from vahak.db import Database
from vahak.ids import utcnow
from vahak.models import JobSchedule, ScheduleRun
from vahak.services import settings

app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    help="Vahak: lightweight fleet control for web data pipelines.",
)
admin_app = typer.Typer(no_args_is_help=True, help="Manage dashboard accounts.")
app.add_typer(admin_app, name="admin")
keys_app = typer.Typer(no_args_is_help=True, help="The pilot's signing key.")
app.add_typer(keys_app, name="keys")
bundle_app = typer.Typer(no_args_is_help=True, help="Sign and add script bundles.")
app.add_typer(bundle_app, name="bundle")
license_app = typer.Typer(no_args_is_help=True, help="Manage commercial license keys.")
app.add_typer(license_app, name="license")
schedule_app = typer.Typer(no_args_is_help=True, help="Inspect or trigger Pro job schedules.")
app.add_typer(schedule_app, name="schedule")


def _password(env: str, prompt: str) -> str:
    return os.environ.get(env) or typer.prompt(
        f"{prompt}\n{RULE}\nPassword", hide_input=True, confirmation_prompt=True
    )


def _fail(problem: Exception):
    typer.secho(str(problem), fg="red", err=True)
    raise typer.Exit(1)


@app.command()
def migrate(
    email: str = typer.Option(None, envvar="VAHAK_ADMIN_EMAIL", help="First admin's email."),
    org_name: str = typer.Option("My Vahak", help="Name of the organisation."),
) -> None:
    """Create or upgrade the database. On first run, also create the admin."""
    config = Config.from_env()
    setup.migrate(config)
    if setup.run(setup.has_org(config)):
        typer.echo(f"Database is up to date: {redact_database_url(config.database_url)}")
        return
    typer.echo(f"Database created: {redact_database_url(config.database_url)}")
    email = email or typer.prompt("Admin email")
    try:
        org_id = setup.run(
            setup.create_instance(
                config,
                email,
                _password("VAHAK_ADMIN_PASSWORD", "Choose the admin password."),
                org_name,
            )
        )
    except (ValueError, setup.SetupError) as problem:
        _fail(problem)
    typer.echo(f"Created the admin account {email}.")
    typer.echo(f"Organisation id (you need it to sign bundles): {org_id}")


app.command("init", help="The same as `vahak migrate`.")(migrate)


@admin_app.command("add-demo")
def add_demo(email: str = typer.Option(..., help="Email of the read-only demo login.")) -> None:
    """Add a login that can look at everything and change nothing."""
    try:
        setup.run(
            setup.add_user(
                Config.from_env(),
                email,
                _password("VAHAK_DEMO_PASSWORD", "Choose the demo password."),
                read_only=True,
            )
        )
    except (ValueError, setup.SetupError) as problem:
        _fail(problem)
    typer.echo(f"Added the read-only login {email}.")


@admin_app.command("trusted-proxies")
def trusted_proxies(
    addresses: list[str] = typer.Argument(
        None, help="Addresses or networks of your reverse proxy, like 127.0.0.1. None clears them."
    ),
) -> None:
    """Which proxies may say who the real client is. Needed behind Caddy or nginx."""
    import ipaddress

    config = Config.from_env()
    cleaned = []
    for address in addresses or []:
        try:
            cleaned.append(str(ipaddress.ip_network(address, strict=False)))
        except ValueError:
            _fail(ValueError(f"{address} is not an address or network."))

    async def save() -> None:
        db = Database.from_config(config)
        try:
            async with db.write() as session:
                await settings.put(session, settings.TRUSTED_PROXIES, cleaned)
        finally:
            await db.dispose()

    setup.run(save())
    typer.echo(f"Trusted proxies: {', '.join(cleaned) or 'none'}")


@admin_app.command("reset-password")
def reset_password(email: str = typer.Option(...)) -> None:
    """Set a new password and end that account's sessions."""
    try:
        setup.run(
            setup.reset_password(
                Config.from_env(),
                email,
                _password("VAHAK_ADMIN_PASSWORD", "Choose a new password."),
            )
        )
    except (ValueError, setup.SetupError) as problem:
        _fail(problem)
    typer.echo("Password changed. Every session of that account has ended.")


def _local_server_url(host: str, port: int) -> str:
    cleaned = host.strip()
    if cleaned in ("", "0.0.0.0", "*"):
        connect_host = "127.0.0.1"
    elif cleaned == "::":
        connect_host = "[::1]"
    elif ":" in cleaned and not cleaned.startswith("["):
        connect_host = f"[{cleaned}]"
    else:
        connect_host = cleaned
    return f"http://{connect_host}:{port}"


def _is_addr_in_use(problem: OSError) -> bool:
    return problem.errno == errno.EADDRINUSE or getattr(problem, "winerror", None) == 10048


def _port_in_use_message(host: str, port: int) -> str:
    alt_port = 8080 if port != 8080 else 8081
    return (
        f"Port {port} on {host} is already in use. "
        f"Stop the conflicting process or pass --port "
        f"(e.g. `vahak serve --host {host} --port {alt_port}`)."
    )


def _ensure_port_available(host: str, port: int) -> None:
    """Probe whether the target listen port can be bound before creating the app."""
    if port <= 0:
        return
    try:
        infos = socket.getaddrinfo(
            host or None,
            port,
            socket.AF_UNSPEC,
            socket.SOCK_STREAM,
            0,
            socket.AI_PASSIVE,
        )
    except OSError as problem:
        _fail(OSError(f"Could not resolve {host}:{port}: {problem}"))
        return
    for family, socktype, proto, _, sockaddr in infos:
        sock = socket.socket(family, socktype, proto)
        try:
            if os.name == "posix":
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                with contextlib.suppress(OSError):
                    sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            sock.bind(sockaddr)
        except OSError as problem:
            if _is_addr_in_use(problem):
                _fail(OSError(_port_in_use_message(host, port)))
            _fail(OSError(f"Could not bind {host}:{port}: {problem}"))
        finally:
            sock.close()


@app.command()
def serve(
    host: str = "127.0.0.1",
    port: int = 8000,
    demo: bool | None = typer.Option(
        None,
        "--demo/--no-demo",
        help="Run in public demo mode (blocks unsolicited pairing requests).",
    ),
    lock_pairing: bool | None = typer.Option(
        None,
        "--lock-pairing/--no-lock-pairing",
        help="Disable POST /v1/pairing/complete once demo Vahans are paired.",
    ),
    demo_email: str | None = typer.Option(
        None,
        "--demo-email",
        help="Explicit read-only account email for 1-click demo login.",
    ),
    docs_url: str | None = typer.Option(
        None,
        "--docs-url",
        help="URL for the Get Vahak CTA button in demo mode.",
    ),
) -> None:
    """Run the server. Put TLS in front of it for anything but this machine."""
    import uvicorn

    from vahak.app import create_app

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    concurrency = os.environ.get("WEB_CONCURRENCY", "1").strip()
    if concurrency != "1":
        _fail(RuntimeError("Vahak runs as a single process; unset WEB_CONCURRENCY or set it to 1."))
    config = Config.from_env()
    updates: dict[str, object] = {"listen_url": _local_server_url(host, port)}
    if demo is not None:
        updates["demo_mode"] = demo
    if lock_pairing is not None:
        updates["lock_pairing"] = lock_pairing
    if demo_email is not None:
        cleaned_email = demo_email.strip().lower()
        updates["demo_login_email"] = cleaned_email or None
    if docs_url is not None:
        cleaned_docs = docs_url.strip()
        if cleaned_docs:
            updates["docs_url"] = cleaned_docs
    if updates:
        config = replace(config, **updates)
    _ensure_port_available(host, port)
    try:
        application = create_app(config)
    except RuntimeError as problem:
        _fail(problem)
    # proxy_headers stays off: client addresses come only from trusted_proxies.
    try:
        uvicorn.run(
            application,
            host=host,
            port=port,
            workers=1,
            proxy_headers=False,
            server_header=False,
            timeout_graceful_shutdown=5,
        )
    except OSError as problem:
        if _is_addr_in_use(problem):
            _fail(OSError(_port_in_use_message(host, port)))
        _fail(OSError(f"Could not bind {host}:{port}: {problem}"))


@keys_app.command("generate")
def keys_generate(
    out: Path = typer.Option(None, help="Where to write the private key. Default: the data dir."),
) -> None:
    """Make the signing key. Keep the private file safe: whoever has it can run scripts."""
    config = Config.from_env()
    path = out or signing.default_key_path(config)
    try:
        fingerprint = setup.run(signing.generate(config, path))
    except (signing.SigningError, ValueError) as problem:
        _fail(problem)
    typer.echo(f"Private key: {path} (keep it secret, and back it up)")
    typer.echo(f"Fingerprint: {fingerprint}")
    typer.echo("Each Vahan shows this fingerprint when it pairs. Confirm it matches.")


@keys_app.command("show-public")
def keys_show_public() -> None:
    """The public key and fingerprint devices will pin."""
    found = setup.run(signing.show_public(Config.from_env()))
    if found is None:
        _fail(RuntimeError("No key is installed. Run `vahak keys generate`."))
    typer.echo(f"Public key:  {found[0]}")
    typer.echo(f"Fingerprint: {found[1]}")


@keys_app.command("install")
def keys_install(public_key: str = typer.Argument(..., help="Base64 of the 32-byte public key.")):
    """Use a key made elsewhere. The private half never has to be on this server."""
    try:
        fingerprint = setup.run(signing.install(Config.from_env(), public_key))
    except ValueError as problem:
        _fail(problem)
    typer.echo(f"Installed. Fingerprint: {fingerprint}")


@keys_app.command("rotate")
def keys_rotate(
    old_key: Path = typer.Option(None, "--old-key", help="Current private key to sign the swap."),
    new_public: str | None = typer.Option(
        None, "--new-public", help="Base64 of the replacement 32-byte public key."
    ),
    new_key_out: Path | None = typer.Option(
        None, "--new-key-out", help="Generate and write a replacement private key to this path."
    ),
) -> None:
    """Rotate the pilot key cleanly; connected devices verify the signature and re-pin."""
    config = Config.from_env()
    try:
        fingerprint, queued = setup.run(
            signing.rotate_key(
                config,
                old_key or signing.default_key_path(config),
                new_public_key=new_public,
                new_key_out=new_key_out,
            )
        )
    except (signing.SigningError, ValueError) as problem:
        _fail(problem)
    typer.echo(f"Rotated. New fingerprint: {fingerprint} (queued for {queued} device(s))")


@bundle_app.command("init")
def bundle_init(
    template: str = typer.Argument(
        None,
        help="Starter recipe slug (omit or pass --list to see available templates).",
    ),
    out: Path | None = typer.Option(
        None, "--out", help="Output folder (defaults to ./<template>)."
    ),
    list_templates: bool = typer.Option(
        False, "--list", help="List available starter bundle recipes and exit."
    ),
    force: bool = typer.Option(
        False, "--force", help="Overwrite files if target directory is not empty."
    ),
) -> None:
    """Scaffold a starter bundle (`manifest.json`, `script.py`, `README.md`) from a recipe."""
    if list_templates or template is None:
        for rec in recipes.list_recipes():
            typer.echo(f"{rec.id:<20} [{rec.runtime}]  {rec.title} — {rec.summary}")
        if template is None and not list_templates:
            raise typer.Exit(0)
        return
    target = out or Path(template)
    try:
        created = recipes.init_recipe_dir(template, target, force=force)
    except ValueError as problem:
        _fail(problem)
        return
    typer.echo(f"Initialized '{template}' bundle in {created}")
    typer.echo(f"Next: vahak bundle sign {created}")


@bundle_app.command("sign")
def bundle_sign(
    folder: Path = typer.Argument(..., exists=True, file_okay=False, help="Has manifest.json."),
    version: int = typer.Option(1, min=1),
    days: int = typer.Option(90, min=1, max=365, help="How long the signature stays valid."),
    key: Path = typer.Option(None, help="The private key. Default: the one in the data dir."),
    out: Path = typer.Option(Path("."), file_okay=False, help="Where to write the two files."),
) -> None:
    """Zip the folder and sign it. Writes NAME-vN.zip and NAME-vN.sig.json."""
    config = Config.from_env()
    try:
        data, manifest = signing.pack(folder)
        private = signing.load_private(key or signing.default_key_path(config))
        org_id = setup.run(signing.default_org(config))
        envelope = signing.sign(data, manifest, private, org_id, version, days)
    except (signing.SigningError, ValueError) as problem:
        _fail(problem)
    stem = f"{folder.resolve().name}-v{version}"
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{stem}.zip").write_bytes(data)
    (out / f"{stem}.sig.json").write_text(envelope)
    typer.echo(f"Wrote {out / (stem + '.zip')} and {out / (stem + '.sig.json')}")


@bundle_app.command("add")
def bundle_add(
    archive: Path = typer.Argument(..., exists=True, dir_okay=False),
    signature: Path = typer.Argument(..., exists=True, dir_okay=False),
    name: str = typer.Option("", help="A name for the dashboard."),
) -> None:
    """Put a signed bundle on this server, so a source can use it."""
    try:
        view = setup.run(
            signing.add_bundle(
                Config.from_env(), name or archive.stem, archive.read_bytes(), signature.read_text()
            )
        )
    except Exception as problem:  # the ApiError message says what is wrong
        _fail(problem)
    typer.echo(f"Added {view['name']} v{view['version']} ({view['sha256'][:12]}).")


@app.command("mcp")
def run_mcp(
    org_id: str | None = typer.Option(
        None, "--org-id", help="Workspace UUID (defaults to the instance default org)."
    ),
    server_url: str | None = typer.Option(
        None,
        "--server-url",
        envvar="VAHAK_SERVER_URL",
        help="Running Vahak server URL for instant Vahan wake-up nudges.",
    ),
) -> None:
    """Run the Model Context Protocol (MCP) JSON-RPC server over stdio."""
    from uuid import UUID

    try:
        parsed_org = UUID(org_id) if org_id else None
        config = Config.from_env()
        if server_url is not None:
            config = replace(config, server_url=server_url.strip() or None)
        mcp.serve_stdio(config, org_id=parsed_org)
    except (ValueError, LicenseError) as problem:
        _fail(problem)


@license_app.command("install")
def license_install(
    key_or_path: str = typer.Argument(..., help="Signed `vhk_lic_...` key or path to a file."),
) -> None:
    """Validate and install an offline signed commercial license key."""
    candidate = Path(key_or_path)
    try:
        raw = candidate.read_text(encoding="utf-8") if candidate.is_file() else key_or_path
    except OSError as problem:
        _fail(problem)
        return
    config = Config.from_env()

    async def _run():
        db = Database.from_config(config)
        try:
            async with db.write() as session:
                return await commercial.install_license(session, config, raw)
        finally:
            await db.dispose()

    try:
        ent = setup.run(_run())
    except LicenseError as problem:
        _fail(problem)
        return
    seats_label = "unlimited" if ent.seats is None else str(ent.seats)
    expiry_label = (
        "lifetime" if ent.lifetime else (ent.expires_at.isoformat() if ent.expires_at else "none")
    )
    typer.echo(
        f"Installed {ent.edition} license for {ent.holder} "
        f"(seats: {seats_label}, expires: {expiry_label})."
    )


@license_app.command("status")
def license_status() -> None:
    """Show the active license edition, status, seats, and enabled capabilities."""
    config = Config.from_env()

    async def _run():
        db = Database.from_config(config)
        try:
            async with db.read() as session:
                return await commercial.current_entitlements(session, config)
        finally:
            await db.dispose()

    ent = setup.run(_run())
    seats_label = "unlimited" if ent.seats is None else str(ent.seats)
    typer.echo(f"Edition: {ent.edition} ({ent.status})")
    if ent.holder:
        typer.echo(f"Holder:  {ent.holder} <{ent.email}>")
    typer.echo(f"Seats:   {seats_label}")
    if ent.lifetime:
        typer.echo("Expires: lifetime")
    elif ent.expires_at:
        typer.echo(f"Expires: {ent.expires_at.isoformat()}")
    enabled = [k for k, v in ent.features.model_dump().items() if v]
    typer.echo(f"Features: {', '.join(enabled) if enabled else 'community core'}")


@license_app.command("remove")
def license_remove() -> None:
    """Remove any installed commercial license and revert to Community ($0)."""
    config = Config.from_env()

    async def _run():
        db = Database.from_config(config)
        try:
            async with db.write() as session:
                return await commercial.remove_license(session)
        finally:
            await db.dispose()

    ent = setup.run(_run())
    typer.echo(f"Removed. Active edition: {ent.edition} ({ent.status}).")


@schedule_app.command("list")
def schedule_list() -> None:
    """List recurring commercial job schedules."""
    config = Config.from_env()

    async def _run():
        db = Database.from_config(config)
        try:
            async with db.read() as session:
                ent = await commercial.current_entitlements(session, config)
                if not ent.features.scheduled_jobs:
                    raise LicenseError(
                        "Scheduled jobs require an active Vahak Pro, Team, or Enterprise license."
                    )
                return list(
                    await session.scalars(
                        select(JobSchedule).order_by(JobSchedule.next_run_at, JobSchedule.id)
                    )
                )
        finally:
            await db.dispose()

    try:
        rows = setup.run(_run())
    except LicenseError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    if not rows:
        typer.echo("No schedules configured.")
        return
    for row in rows:
        cadence = row.cron_expr if row.kind == "cron" else f"every {row.interval_seconds}s"
        state_lbl = "enabled" if row.enabled else f"paused ({row.paused_reason or 'manual'})"
        typer.echo(
            f"{row.id} | {row.name} | {cadence} ({row.timezone}) | {state_lbl} | "
            f"next={row.next_run_at.isoformat()} | runs={row.run_count}"
        )


@schedule_app.command("runs")
def schedule_runs(schedule_id: str, limit: int = typer.Option(20, min=1, max=100)) -> None:
    """Show recent execution history for a schedule."""
    config = Config.from_env()
    sid = UUID(schedule_id)

    async def _run():
        db = Database.from_config(config)
        try:
            async with db.read() as session:
                ent = await commercial.current_entitlements(session, config)
                if not ent.features.scheduled_jobs:
                    raise LicenseError(
                        "Scheduled jobs require an active Vahak Pro, Team, or Enterprise license."
                    )
                return list(
                    await session.scalars(
                        select(ScheduleRun)
                        .where(ScheduleRun.schedule_id == sid)
                        .order_by(ScheduleRun.created_at.desc(), ScheduleRun.id.desc())
                        .limit(limit)
                    )
                )
        finally:
            await db.dispose()

    try:
        rows = setup.run(_run())
    except LicenseError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    if not rows:
        typer.echo("No schedule runs recorded.")
        return
    for run in rows:
        detail = f"skip={run.skip_reason}" if run.skip_reason else f"job={run.job_id}"
        typer.echo(
            f"{run.triggered_at.isoformat()} | {run.trigger_kind} | {run.outcome} | "
            f"drift={run.drift_ms}ms | {detail}"
        )


@schedule_app.command("run")
def schedule_trigger(schedule_id: str) -> None:
    """Trigger a commercial job schedule immediately."""
    config = Config.from_env()
    sid = UUID(schedule_id)

    async def _run():
        db = Database.from_config(config)
        try:
            async with db.write() as session:
                ent = await commercial.current_entitlements(session, config)
                if not ent.features.scheduled_jobs:
                    raise LicenseError(
                        "Scheduled jobs require an active Vahak Pro, Team, or Enterprise license."
                    )
                sched = await session.get(JobSchedule, sid)
                if sched is None:
                    raise ValueError(f"Schedule {sid} not found.")
                return await schedules.trigger_schedule(session, sched, utcnow(), force=True)
        finally:
            await db.dispose()

    try:
        job = setup.run(_run())
    except (LicenseError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Triggered schedule {sid} -> job {job.id} ({job.status}).")


if __name__ == "__main__":
    app()
