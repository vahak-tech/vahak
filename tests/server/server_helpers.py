"""Helpers that act as the admin and as a Vahan speaking the wire contract."""

from dataclasses import dataclass

import httpx

from vahak_protocol.version import PROTOCOL_HEADER, PROTOCOL_VERSION

ADMIN_EMAIL = "pilot@example.test"
PASSWORD = "Correct-Horse-9"
ORIGIN = "https://vahak.test"
V1 = {PROTOCOL_HEADER: PROTOCOL_VERSION}


def client_for(app, ip: str = "203.0.113.10", **kwargs) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=app, client=(ip, 50000))
    return httpx.AsyncClient(transport=transport, base_url=ORIGIN, **kwargs)


async def sign_in(client: httpx.AsyncClient, email=ADMIN_EMAIL, password=PASSWORD):
    """Returns the response; on success the client then sends Origin and the CSRF token."""
    response = await client.post(
        "/api/auth/login", headers={"Origin": ORIGIN}, json={"email": email, "password": password}
    )
    if response.status_code == 200:
        client.headers.update({"Origin": ORIGIN, "X-CSRF-Token": response.json()["csrf_token"]})
    return response


def identity(name: str) -> dict:
    return {
        "protocol_version": PROTOCOL_VERSION,
        "device_name": name,
        "vahan_version": "0.1.0",
        "platform": "linux",
    }


@dataclass
class FakeVahan:
    """Speaks the wire contract directly, with no Vahan code involved."""

    client: httpx.AsyncClient
    device_id: str
    token: str
    # Most tests are about scheduling, so a fake device reports a working sandbox before its
    # first request. A test about the sandbox gate sets this to False.
    ready: bool = True
    _beaten: bool = False

    async def next(self, **body) -> httpx.Response:
        if self.ready and not self._beaten:
            self._beaten = True
            await self.heartbeat(sandbox="ok")
        return await self.client.post("/v1/attempts/next", json=body)

    async def result(self, attempt_id: str, status="succeeded", **body) -> httpx.Response:
        return await self.client.post(
            f"/v1/attempts/{attempt_id}/result", json={"status": status, **body}
        )

    async def heartbeat(self, sandbox: str | None = None, **body) -> httpx.Response:
        payload = {"at": "2026-11-28T10:00:00+00:00", "cpu_percent": 3, "ram_percent": 40, **body}
        if sandbox:
            payload["sandbox"] = {"status": sandbox}
        return await self.client.post("/v1/heartbeat", json=payload)
