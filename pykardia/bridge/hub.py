"""Bridge protocol v1 dispatch and lifecycle-owned endpoint exposure."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from itertools import count
from typing import Any, Protocol, cast

from pykardia.bridge.session import BridgeError, Outbox, Session, SessionView
from pykardia.core import Context, EffectHandle, EffectScope, JsonValue, PluginDef, Service, Svc

PROTOCOL = 1


class Endpoint(Protocol):
    """A callable host service with a JSON snapshot read at exposure time."""

    def value(self) -> JsonValue:
        """Return the service's initial metadata."""
        ...

    async def call(self, method: str, args: JsonValue) -> JsonValue:
        """Dispatch a client method call."""
        ...


Method = Callable[[str, JsonValue], Awaitable[JsonValue]]


@dataclass(frozen=True)
class BridgeOptions:
    """Per-session outgoing call deadline in seconds and optional concurrency limit."""

    timeout: float = 30
    max_in_flight: int | None = None


@dataclass
class Exposure:
    """An active endpoint's stable snapshot, identity and deadline."""

    id: int
    value: JsonValue
    call: Method | None
    timeout: float | None


async def _session_plugin(ctx: Context, config: JsonValue) -> None:
    """Own the client's dynamic service bindings until disconnection."""


class Bridge(Service):
    """Host of a transport-independent, bidirectional v1 bridge."""

    NAME = "bridge"

    def __init__(
        self, options: BridgeOptions = BridgeOptions(), endpoint_timeout: float | None = None
    ) -> None:
        """Configure outgoing client calls and the default deadline for incoming calls."""
        self.options = options
        self.endpoint_timeout = endpoint_timeout
        self._host: Context | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._sessions: dict[int, Session] = {}
        self._exposures: dict[str, Exposure] = {}
        self._session_ids = count(1)
        self._exposure_ids = count(1)

    def plugin(self) -> PluginDef:
        """Provide this hub while running and tear down its sessions on disposal."""

        async def start(ctx: Context, config: JsonValue) -> None:
            """Bind the hub to its owning runtime."""
            if self._host is not None:
                raise ValueError("this bridge is already running")
            self._host = ctx
            self._loop = asyncio.get_running_loop()
            ctx.on_dispose(self._stop)
            ctx.provide(self)

        return PluginDef.new(start).name(self.NAME).provides([self.NAME])

    def _stop(self) -> None:
        """Detach the hub before shutting down all connected clients."""
        self._host = self._loop = None
        for identity in list(self._sessions):
            self._sessions.pop(identity).close("stopped")

    def _services(self) -> list[dict[str, Any]]:
        """Take a wire snapshot in registration order."""
        return [
            {"name": name, "id": e.id, "value": deepcopy(e.value)}
            for name, e in self._exposures.items()
        ]

    def _broadcast(
        self, message: dict[str, Any], scope: Callable[[SessionView], bool] | None = None
    ) -> None:
        """Send selected clients a message and release disconnected sessions."""
        for identity, session in list(self._sessions.items()):
            if (scope is None or scope(session.view)) and not session.send(message):
                self._sessions.pop(identity).close(None)

    def emit(self, name: str, payload: JsonValue = None) -> None:
        """Send an event to every connected client."""
        self._broadcast({"type": "event", "name": name, "payload": payload})

    def emit_scoped(
        self, name: str, payload: JsonValue, scope: Callable[[SessionView], bool]
    ) -> None:
        """Send an event to the sessions selected by their host-assigned identity."""
        self._broadcast({"type": "event", "name": name, "payload": payload}, scope)

    def close_client(self, client: str) -> None:
        """Withdraw all sessions with this client identity."""
        for identity, session in list(self._sessions.items()):
            if session.view.client == client:
                self._sessions.pop(identity).close(None)

    async def handle(self, request: dict[str, Any], outbox: Outbox | None = None) -> JsonValue:
        """Handle a request using the client-supplied open identity."""
        return await self.handle_with(request, None, None, outbox)

    async def handle_as(
        self, request: dict[str, Any], client: str, outbox: Outbox | None = None
    ) -> JsonValue:
        """Handle an open with a host-assigned client identity."""
        return await self.handle_with(request, client, None, outbox)

    async def handle_with(
        self,
        request: dict[str, Any],
        client: str | None,
        owner: str | None,
        outbox: Outbox | None = None,
    ) -> JsonValue:
        """Dispatch on the plugin event loop with the host's optional identity and owner."""
        loop = self._loop
        if loop is None:
            raise BridgeError("unavailable", "the bridge is not running")
        work = self._dispatch(request, client, owner, outbox)
        if asyncio.get_running_loop() is loop:
            return await work
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(work, loop))

    async def _dispatch(
        self, request: dict[str, Any], client: str | None, owner: str | None, outbox: Outbox | None
    ) -> JsonValue:
        """Decode and dispatch one request at the transport boundary."""
        kind = request.get("type") if isinstance(request, dict) else None
        required = {
            "open": {"protocol": int, "client": str},
            "call": {"session": int, "service": str, "method": str},
            "close": {"session": int},
            "resolve": {"session": int, "id": int},
            "reject": {"session": int, "id": int, "error": dict},
            "provide": {"session": int, "service": str},
            "withdraw": {"session": int, "service": str},
        }
        if (
            not isinstance(kind, str)
            or kind not in required
            or any(type(request.get(k)) is not t for k, t in required[kind].items())
        ):
            raise BridgeError("invalid", "invalid bridge request")
        if kind == "open":
            if request["protocol"] != PROTOCOL or outbox is None:
                raise BridgeError("invalid", "open requires protocol 1 and a message stream")
            name = request["client"] if client is None else client
            for identity, previous in list(self._sessions.items()):
                if previous.view.client == name:
                    self._sessions.pop(identity).close("replaced")
            assert self._host is not None
            fiber = self._host.plugin_def(
                PluginDef.new(_session_plugin).name(f"bridge-session:{name}")
            )
            identity = next(self._session_ids)
            self._sessions[identity] = Session(
                SessionView(identity, name, owner),
                fiber,
                outbox,
                self.options.timeout,
                self.options.max_in_flight,
            )
            return {
                "session": identity,
                "client": name,
                "owner": owner,
                "protocol": PROTOCOL,
                "services": cast(JsonValue, self._services()),
            }
        identity = request["session"]
        session = self._sessions.get(identity)
        if kind == "close":
            if session:
                self._sessions.pop(identity).close(None)
            return None
        if session is None:
            raise BridgeError("unavailable", f"session {identity} is closed")
        if kind == "call":
            service, method = request["service"], request["method"]
            exposure = self._exposures.get(service)
            if exposure is None:
                raise BridgeError("unavailable", f"service {service} is not available")
            if exposure.call is None:
                raise BridgeError("invalid", f"unknown method {method}")
            try:
                return await asyncio.wait_for(
                    exposure.call(method, request.get("args")), exposure.timeout
                )
            except asyncio.TimeoutError as exc:
                raise BridgeError("timeout", f"{service}.{method} did not answer in time") from exc
            except BridgeError:
                raise
            except Exception as exc:
                raise BridgeError("failed", str(exc)) from exc
        if kind == "provide":
            session.provide(request["service"], request.get("value"))
        elif kind == "withdraw":
            handle = session.provided.pop(request["service"], None)
            if handle:
                handle.dispose()
        else:
            error = request.get("error") if kind == "reject" else None
            if error is not None and (
                error.get("type") not in ("invalid", "failed", "timeout", "unavailable")
                or not isinstance(error.get("message"), str)
            ):
                raise BridgeError("invalid", "invalid bridge error")
            future = session.pending.get(request["id"])
            if future is not None and not future.done():
                if error is None:
                    future.set_result(request.get("value"))
                else:
                    future.set_exception(BridgeError(error["type"], error["message"]))
        return None


class BridgeExt:
    """Expose host endpoints for the lifetime of the caller of a bridge service."""

    def __init__(self, service: Svc[Bridge]) -> None:
        """Retain the scope that owns the registrations."""
        self.service = service

    def expose(self, name: str, endpoint: Endpoint | Method | JsonValue) -> EffectHandle:
        """Expose a value, method dispatcher or endpoint using the default deadline."""
        return self.expose_within(name, endpoint, self.service.arc().endpoint_timeout)

    def expose_within(
        self, name: str, endpoint: Endpoint | Method | JsonValue, timeout: float | None
    ) -> EffectHandle:
        """Expose a service with its own incoming call deadline."""
        hub = self.service.arc()

        def register(scope: EffectScope) -> None:
            """Publish one identity until its registration is disposed."""
            if name in hub._exposures:
                raise ValueError(f"service {name} is already exposed")
            if hasattr(endpoint, "call"):
                obj = cast(Endpoint, endpoint)
                value, method = obj.value(), obj.call
            elif callable(endpoint):
                value, method = None, cast(Method, endpoint)
            else:
                value, method = cast(JsonValue, endpoint), None
            hub._exposures[name] = Exposure(
                next(hub._exposure_ids), deepcopy(value), method, timeout
            )

            def remove() -> None:
                """Notify clients when this service disappears."""
                del hub._exposures[name]
                hub._broadcast({"type": "services", "services": hub._services()})

            scope.defer_fn(remove)
            hub._broadcast({"type": "services", "services": hub._services()})

        return self.service.caller().effect_sync(f"bridge.expose({name!r})", register)
