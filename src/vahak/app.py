"""The app factory."""

import asyncio
import contextlib
import logging
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy import func, select
from starlette.exceptions import HTTPException as StarletteHTTPException

from vahak import __version__, commercial, setup
from vahak.api import admin, auth, device, errors
from vahak.api.middleware import EdgeMiddleware
from vahak.commercial.mcp.server import internal_router as mcp_internal_router
from vahak.config import Config, redact_database_url
from vahak.models import Device
from vahak.services import settings
from vahak.state import AppState
from vahak.tasks import reaper
from vahak_protocol.sandbox import key_fingerprint

log = logging.getLogger("vahak")

DASHBOARD = Path(__file__).parent / "dashboard" / "static"

# Addresses that belong to the API or to built files. A miss here is a real 404.
_NOT_A_SCREEN = ("api/", "v1/", "_astro/")


class Dashboard(StaticFiles):
    """The built dashboard, which answers any screen address with its one page.

    The dashboard is a single page with its own router, so /jobs/<id> has no file of its own.
    Opening or sharing that address must still reach the app. A path that names a file, or
    belongs to the API, keeps its honest 404.
    """

    async def get_response(self, path, scope):
        normalized = path.replace("\\", "/").lstrip("/")
        try:
            return await super().get_response(path, scope)
        except StarletteHTTPException as problem:
            last = normalized.rsplit("/", 1)[-1]
            if problem.status_code != 404 or "." in last or normalized.startswith(_NOT_A_SCREEN):
                raise
            return await super().get_response("index.html", scope)


def _write_server_url(config: Config) -> None:
    if not config.listen_url:
        return
    with contextlib.suppress(OSError):
        config.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        config.server_url_path.write_text(config.listen_url + "\n", encoding="utf-8")


def _clear_server_url(config: Config) -> None:
    if not config.listen_url:
        return
    with contextlib.suppress(OSError):
        if config.server_url_path.read_text(encoding="utf-8").strip() == config.listen_url:
            config.server_url_path.unlink()


async def _log_startup_summary(config: Config, state: AppState) -> None:
    try:
        async with state.db.read() as session:
            pilot_key = await settings.get(session, settings.PILOT_PUBLIC_KEY)
            paired_count = int(
                await session.scalar(
                    select(func.count()).select_from(Device).where(Device.status == "paired")
                )
                or 0
            )
    except Exception:
        return
    url = config.public_url or config.listen_url or "http://127.0.0.1:8000"
    db_info = f"{config.database_backend} ({redact_database_url(config.database_url)})"
    key_info = (
        f"pinned ({key_fingerprint(pilot_key)})"
        if pilot_key
        else "NOT SET (run `vahak keys generate` to sign bundles)"
    )
    log.info(
        "Vahak %s ready at %s | data=%s | db=%s | pilot_key=%s | paired_devices=%d",
        __version__,
        url,
        config.data_dir,
        db_info,
        key_info,
        paired_count,
    )


def create_app(config: Config) -> FastAPI:
    state = AppState.open(config)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            await setup.check_ready(config, state.db)
        except setup.SetupError as problem:
            log.error("%s", problem)
            raise
        _write_server_url(config)
        await _log_startup_summary(config, state)
        reaper_task = asyncio.create_task(reaper.run_forever(state))
        sched_task = asyncio.create_task(commercial.schedules.run_forever(state))
        try:
            yield
        finally:
            _clear_server_url(config)
            for bg in (reaper_task, sched_task):
                bg.cancel()
            for bg in (reaper_task, sched_task):
                with contextlib.suppress(asyncio.CancelledError):
                    await bg
            state.hub.close_all()
            await state.db.dispose()

    app = FastAPI(
        title="Vahak",
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.vahak = state
    errors.install(app)
    app.add_middleware(EdgeMiddleware)
    app.include_router(auth.router)
    app.include_router(admin.router)
    app.include_router(commercial.router)
    app.include_router(mcp_internal_router)
    app.include_router(device.router)

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    if DASHBOARD.is_dir():
        # Mounted last, so it never shadows the API.
        app.mount("/", Dashboard(directory=DASHBOARD, html=True), name="dashboard")
    return app
