"""A real server on a random port, a real website, and real Vahan workers."""

import asyncio
import socket
from dataclasses import dataclass

import httpx
import pytest
import uvicorn
from e2e_helpers import FakeManager, Pilot, Site, upload_bundle
from server_helpers import ADMIN_EMAIL, ORIGIN, PASSWORD

from vahak import setup, signing
from vahak.app import create_app
from vahak.auth import sessions
from vahak.config import Config
from vahan import config as vahan_config
from vahan import pairing
from vahan.client import Client
from vahan.grant_loop import Worker
from vahan.outbox import Store


@pytest.fixture
def site():
    running = Site()
    yield running
    running.close()


class Server:
    def __init__(self, config: Config) -> None:
        self.config = config
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.app = self._server = self._task = None

    @property
    def state(self):
        return self.app.state.vahak

    async def start(self) -> None:
        self.app = create_app(self.config)
        self._server = uvicorn.Server(
            uvicorn.Config(
                self.app,
                host="127.0.0.1",
                port=self.port,
                log_level="warning",
                proxy_headers=False,
                timeout_graceful_shutdown=1,
            )
        )
        self._task = asyncio.create_task(self._server.serve())
        for _ in range(200):
            if self._server.started:
                return
            if self._task.done():
                self._task.result()
            await asyncio.sleep(0.02)
        raise RuntimeError("the server did not start")

    async def stop(self) -> None:
        if self._task:
            self.state.hub.close_all()
            self._server.should_exit = True
            await self._task
            self._task = None


@pytest.fixture
async def server(tmp_path, monkeypatch):
    monkeypatch.delenv("VAHAK_SECRET_KEY", raising=False)
    config = Config(data_dir=tmp_path / "server", public_url=ORIGIN)
    setup.migrate(config)
    await setup.create_instance(config, ADMIN_EMAIL, PASSWORD)
    running = Server(config)
    running.pilot = Pilot()
    running.org_id = await signing.default_org(config)
    await signing.install(config, running.pilot.public)
    await running.start()
    yield running
    await running.stop()


@pytest.fixture
async def pilot(server):
    """The admin. Signs in over plain http here, so it carries the Secure cookie by hand."""
    async with httpx.AsyncClient(base_url=server.url, headers={"Origin": ORIGIN}) as client:
        response = await client.post(
            "/api/auth/login", json={"email": ADMIN_EMAIL, "password": PASSWORD}
        )
        cookie = response.cookies[sessions.COOKIE]
        client.headers.update(
            {
                "Cookie": f"{sessions.COOKIE}={cookie}",
                "X-CSRF-Token": response.json()["csrf_token"],
            }
        )
        client.bundle_id = await upload_bundle(client, server, SCRIPT)
        yield client


# The default script: load the page, keep the title, and report links it finds.
SCRIPT = """
def handle(ctx, endpoint):
    page = ctx.fetch(endpoint.url)
    ctx.save({"status": page.status, "length": len(page.content)})
"""


@dataclass
class Machine:
    """One owner's computer: its own config folder, store and worker."""

    home: object
    worker: Worker
    device_id: str
    task: asyncio.Task | None = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.worker.run())

    async def kill(self) -> None:
        """As close to pulling the plug as one process allows: no goodbye of any kind."""
        if self.task:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
            self.task = None


@pytest.fixture
async def make_machine(server, pilot, tmp_path):
    machines: list[Machine] = []
    closers = []

    async def make(name: str, *, start: bool = True, manager=None) -> Machine:
        home = tmp_path / name
        # The test website is on this machine, so the owner allows private addresses.
        vahan_config.set_policy(home, refuse_private_network=False)
        code = (await pilot.post("/api/pairing-codes", json={"device_name": name})).json()["code"]
        joining = Client(server.url)
        settings = await pairing.complete(joining, home, server.url, code, name, lambda _: True)
        await joining.close()
        client = Client(server.url, settings.token)
        store = Store(home)
        closers.append((client, store))
        machine = Machine(
            home, Worker(home, client, store, manager or FakeManager()), settings.device_id
        )
        machines.append(machine)
        if start:
            machine.start()
        return machine

    yield make
    for machine in machines:
        await machine.kill()
    for client, store in closers:
        store.close()
        await client.close()


async def eventually(check, timeout: float = 10, every: float = 0.05):
    """Poll until ``check`` returns something true."""
    deadline = asyncio.get_running_loop().time() + timeout
    while True:
        value = await check()
        if value:
            return value
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError("it did not happen in time")
        await asyncio.sleep(every)


@pytest.fixture(name="eventually")
def eventually_fixture():
    return eventually
