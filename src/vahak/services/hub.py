"""The SSE hub: one stream per device, and any number of dashboard listeners."""

import asyncio
from dataclasses import dataclass, field
from uuid import UUID

QUEUE_SIZE = 200


@dataclass(frozen=True)
class Message:
    event: str
    data: str
    command_id: UUID | None = None


@dataclass(eq=False)
class Stream:
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(QUEUE_SIZE))
    closed: bool = False

    def put(self, message: Message | None) -> None:
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            # A reader that far behind reconnects and gets the current state.
            self.close()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            while not self.queue.empty():
                self.queue.get_nowait()
            self.queue.put_nowait(None)


class Hub:
    def __init__(self) -> None:
        self._devices: dict[UUID, Stream] = {}
        self._dashboards: dict[UUID, set[Stream]] = {}
        self._relays: dict[UUID, asyncio.Future[bytes]] = {}

    def open_device(self, device_id: UUID) -> Stream:
        """A new stream for the same device closes the old one."""
        self.close_device(device_id)
        stream = self._devices[device_id] = Stream()
        return stream

    def drop_device(self, device_id: UUID, stream: Stream) -> None:
        if self._devices.get(device_id) is stream:
            del self._devices[device_id]

    def close_device(self, device_id: UUID) -> None:
        stream = self._devices.pop(device_id, None)
        if stream:
            stream.close()

    def is_connected(self, device_id: UUID) -> bool:
        return device_id in self._devices

    def send_device(self, device_id: UUID, message: Message) -> bool:
        stream = self._devices.get(device_id)
        if stream is None or stream.closed:
            return False
        stream.put(message)
        return True

    def open_dashboard(self, org_id: UUID) -> Stream:
        stream = Stream()
        self._dashboards.setdefault(org_id, set()).add(stream)
        return stream

    def drop_dashboard(self, org_id: UUID, stream: Stream) -> None:
        self._dashboards.get(org_id, set()).discard(stream)

    def publish(self, org_id: UUID, kind: str, object_id: UUID) -> None:
        """Tell the org's dashboards that something changed. They fetch the details."""
        data = f'{{"type":"{kind}","id":"{object_id}"}}'
        for stream in list(self._dashboards.get(org_id, ())):
            stream.put(Message("change", data))

    def open_relay(self, request_id: UUID) -> asyncio.Future[bytes]:
        old = self._relays.pop(request_id, None)
        if old is not None and not old.done():
            old.cancel()
        fut: asyncio.Future[bytes] = asyncio.get_running_loop().create_future()
        self._relays[request_id] = fut
        return fut

    def resolve_relay(self, request_id: UUID, data: bytes) -> bool:
        fut = self._relays.pop(request_id, None)
        if fut is None or fut.done():
            return False
        fut.set_result(data)
        return True

    def fail_relay(self, request_id: UUID, exc: Exception) -> bool:
        fut = self._relays.pop(request_id, None)
        if fut is None or fut.done():
            return False
        fut.set_exception(exc)
        return True

    def drop_relay(self, request_id: UUID) -> None:
        fut = self._relays.pop(request_id, None)
        if fut is not None and not fut.done():
            fut.cancel()

    def close_all(self) -> None:
        for stream in list(self._devices.values()):
            stream.close()
        for streams in self._dashboards.values():
            for stream in streams:
                stream.close()
        for fut in self._relays.values():
            if not fut.done():
                fut.cancel()
        self._devices.clear()
        self._relays.clear()
