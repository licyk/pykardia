"""Client-owned services and pending calls on one Bridge connection."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from itertools import count
from typing import Any

from pykardia.core import EffectHandle, Fiber, JsonValue


class BridgeError(Exception):
    """A bridge error with the protocol's machine-readable category."""

    def __init__(self, kind: str, message: str) -> None:
        """Keep the error category intact across both ends of the bridge."""
        super().__init__(message)
        self.kind = kind

    def to_wire(self) -> dict[str, str]:
        """Serialize the error for the client transport."""
        return {"type": self.kind, "message": str(self)}


@dataclass(frozen=True)
class SessionView:
    """Host-assigned identity available to event filters."""

    id: int
    client: str
    owner: str | None


Outbox = Callable[[dict[str, Any]], bool]


class Session:
    """Own a connection's provisions, concurrency slots and unanswered requests."""

    def __init__(
        self, view: SessionView, fiber: Fiber, send: Outbox, timeout: float, limit: int | None
    ) -> None:
        """Create the call budget and the service lifetime for this connection."""
        self.view = view
        self.fiber = fiber
        self.send = send
        self.timeout = timeout
        self.slots = asyncio.Semaphore(limit) if limit else None
        self.pending: dict[int, asyncio.Future[JsonValue]] = {}
        self.provided: dict[str, EffectHandle] = {}
        self.ids = count(1)
        self.closed = False

    async def request(self, service: str, method: str, args: JsonValue) -> JsonValue:
        """Acquire a slot, send the call, and release it on every exit path."""
        if self.closed:
            raise BridgeError("unavailable", f"the client of {service} is gone")
        if self.slots:
            try:
                await asyncio.wait_for(self.slots.acquire(), self.timeout)
            except asyncio.TimeoutError as exc:
                raise BridgeError("timeout", f"{service}.{method} did not start in time") from exc
        identity = next(self.ids)
        future = asyncio.get_running_loop().create_future()
        self.pending[identity] = future
        try:
            if self.closed or not self.send(
                {
                    "type": "request",
                    "id": identity,
                    "service": service,
                    "method": method,
                    "args": args,
                }
            ):
                raise BridgeError("unavailable", f"the client of {service} is gone")
            return await asyncio.wait_for(future, self.timeout)
        except asyncio.TimeoutError as exc:
            raise BridgeError("timeout", f"{service}.{method} did not answer in time") from exc
        finally:
            self.pending.pop(identity, None)
            if self.slots:
                self.slots.release()

    def provide(self, name: str, value: JsonValue) -> None:
        """Bind the remote service and expose its supplied JSON view to guests."""
        if name in self.provided:
            raise BridgeError("invalid", f"service {name} is already provided by this client")
        service = RemoteService(name, value, self)
        try:
            self.provided[name] = self.fiber.context().provide_serialized_as(
                name, service, lambda remote: remote.value
            )
        except Exception as exc:
            raise BridgeError("invalid", str(exc)) from exc

    def close(self, reason: str | None) -> None:
        """Fail pending replies and dispose every provision made by the client."""
        self.closed = True
        try:
            if reason:
                self.send({"type": "closed", "reason": reason})
        finally:
            for reply in self.pending.values():
                if not reply.done():
                    reply.set_exception(BridgeError("unavailable", "the session closed"))
            self.provided.clear()
            self.fiber.dispose()


@dataclass
class RemoteService:
    """The value and methods a connected client provides to the host."""

    name: str
    value: JsonValue
    _session: Session

    async def call(self, method: str, args: JsonValue = None) -> JsonValue:
        """Invoke a client method and await its reply."""
        return await self._session.request(self.name, method, args)
