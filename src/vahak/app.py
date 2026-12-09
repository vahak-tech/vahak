"""The app factory."""

import asyncio
import contextlib
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from vahak import __version__, commercial, setup
from vahak.api import admin, auth, device, errors
from vahak.api.middleware import EdgeMiddleware
from vahak.config import Config
from vahak.state import AppState
from vahak.tasks import reaper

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


def create_app(config: Config) -> FastAPI:
    state = AppState.open(config)

    @contextlib.asynccontextmanager
    async def lifespan(_app: FastAPI):
        await setup.check_ready(config, state.db)
        reaper_task = asyncio.create_task(reaper.run_forever(state))
        sched_task = asyncio.create_task(commercial.schedules.run_forever(state))
        try:
            yield
        finally:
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
    app.include_router(device.router)

    @app.get("/healthz")
    async def health():
        return {"status": "ok"}

    if DASHBOARD.is_dir():
        # Mounted last, so it never shadows the API.
        app.mount("/", Dashboard(directory=DASHBOARD, html=True), name="dashboard")
    return app
