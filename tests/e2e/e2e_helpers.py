"""End-to-end test helpers: local HTTP site, signed bundle upload, and sandbox stand-in."""

import base64
import hashlib
import io
import os
import socketserver
import subprocess
import threading
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from vahak_protocol.sandbox import (
    BundleLimits,
    BundleManifest,
    BundleSignature,
    BundleSignatureClaims,
    SandboxState,
    SandboxStatus,
    key_fingerprint,
    signing_payload,
)
from vahan import __version__ as vahan_version
from vahan.sandbox import podman
from vahan.sandbox.manager import RunReport
from vahan.sandbox.proxy import Stats

DEFAULT_TEST_IMAGE = "localhost/vahak-runtime:test"
INSTALLED_IMAGE = f"localhost/vahak-runtime:{vahan_version}"
ORG = uuid4()


def resolve_test_image() -> str:
    explicit = os.environ.get("VAHAN_TEST_IMAGE")
    if explicit:
        return explicit
    binary = podman.find_binary()
    if binary:
        for candidate in (DEFAULT_TEST_IMAGE, INSTALLED_IMAGE):
            try:
                done = subprocess.run(
                    [binary, "image", "inspect", candidate],
                    capture_output=True,
                    check=False,
                    timeout=5,
                )
            except subprocess.TimeoutExpired:
                break
            if done.returncode == 0:
                return candidate
    return DEFAULT_TEST_IMAGE


TEST_IMAGE = resolve_test_image()


def podman_ready() -> bool:
    binary = podman.find_binary()
    if not binary:
        return False
    try:
        done = subprocess.run(
            [binary, "image", "inspect", TEST_IMAGE],
            capture_output=True,
            check=False,
            timeout=5,
        )
    except subprocess.TimeoutExpired:
        return False
    return done.returncode == 0


needs_podman = pytest.mark.skipif(
    not podman_ready(), reason="Podman and the runtime image are needed (see CI)"
)


class Pilot:
    def __init__(self) -> None:
        self.private = Ed25519PrivateKey.generate()
        raw = self.private.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw
        )
        self.public = base64.b64encode(raw).decode()
        self.fingerprint = key_fingerprint(self.public)

    def sign(
        self, data: bytes, manifest: BundleManifest, *, org=ORG, version=1, expires=None
    ):
        claims = BundleSignatureClaims(
            sha256=hashlib.sha256(data).hexdigest(),
            manifest=manifest,
            version=version,
            org_id=org,
            expires_at=expires or datetime.now(timezone.utc) + timedelta(days=30),
        )
        signature = base64.b64encode(
            self.private.sign(signing_payload(claims))
        ).decode()
        return BundleSignature(
            claims=claims, signature=signature, key_fingerprint=self.fingerprint
        ).model_dump_json()


def manifest(**changes) -> BundleManifest:
    base = dict(
        entrypoint="script.py",
        python_version="3.12",
        limits=BundleLimits(
            memory_mb=256, cpus=1, pids=64, timeout_s=60, output_bytes=1_000_000
        ),
    )
    return BundleManifest(**{**base, **changes})


def bundle(files: dict[str, str | bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


@dataclass
class Reply:
    status: int = 200
    body: bytes = b"<html><body>ok</body></html>"
    headers: dict = field(default_factory=dict)
    delay: float = 0


class _FastHTTPServer(ThreadingHTTPServer):
    """Skip socket.getfqdn() in server_bind, which stalls on macOS Python 3.13 runners."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        host, port = self.server_address[:2]
        self.server_name = host
        self.server_port = port


class Site:
    def __init__(self) -> None:
        self.routes: dict[str, Reply] = {}
        self.requests: list[tuple[str, float, dict]] = []
        site = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                site.requests.append((self.path, time.monotonic(), dict(self.headers)))
                default = Reply(404) if self.path == "/robots.txt" else Reply()
                reply = site.routes.get(self.path, default)
                time.sleep(reply.delay)
                try:
                    self.send_response(reply.status)
                    for name, value in reply.headers.items():
                        self.send_header(name, value)
                    self.send_header("Content-Length", str(len(reply.body)))
                    self.end_headers()
                    self.wfile.write(reply.body)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            def log_message(self, *args):
                pass

        self.server = _FastHTTPServer(("0.0.0.0", 0), Handler)
        self.server.daemon_threads = True
        self.server.block_on_close = False
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(
            target=self.server.serve_forever,
            kwargs={"poll_interval": 0.05},
            daemon=True,
        )
        self.thread.start()

    def url(self, path: str = "/", host: str = "127.0.0.1") -> str:
        return f"http://{host}:{self.port}{path}"

    def paths(self) -> list[str]:
        return [path for path, _, _ in self.requests]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


class FakeManager:
    """Stands in for the Podman sandbox. It fetches the endpoint the way a script would."""

    def __init__(self) -> None:
        self.status = SandboxStatus(status=SandboxState.ok)
        self.reason = "fake"
        self.calls: list[dict] = []
        self.behave = self.fetch

    async def start(self) -> None: ...
    async def stop(self) -> None: ...

    async def check(self, **_) -> SandboxStatus:
        return self.status

    async def run(self, **kwargs) -> RunReport:
        self.calls.append(kwargs)
        return await self.behave(**kwargs)

    async def fetch(self, *, endpoint, **_) -> RunReport:
        async with httpx.AsyncClient(follow_redirects=True) as client:
            reply = await client.get(endpoint)
        header = reply.headers.get("Retry-After", "")
        return RunReport(
            navigations=1,
            nav={
                "status": reply.status_code,
                "final_url": str(reply.url),
                "bytes": len(reply.content),
                "retry_after": int(header) if header.isdigit() else None,
                "challenge": False,
            },
            outputs={"result.json": reply.content},
            stats=Stats(bytes_in=len(reply.content)),
            exit_code=0,
        )


async def upload_bundle(pilot, server, script: str) -> str:
    """Sign a one-file bundle as the pilot and put it on the server, as the dashboard does."""
    data = bundle({"script.py": script})
    envelope = server.pilot.sign(data, manifest(), org=server.org_id)
    made = await pilot.post(
        "/api/bundles",
        content=data,
        headers={
            "X-Vahak-Signature": base64.b64encode(envelope.encode()).decode(),
            "X-Vahak-Bundle-Name": "test script",
            "Content-Type": "application/zip",
        },
    )
    assert made.status_code == 201, made.text
    return made.json()["id"]
