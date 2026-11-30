"""Live HTTP and WebSocket serving with caller-owned routes and hooks."""

from __future__ import annotations

import errno
from collections.abc import Awaitable, Callable
from copy import copy
from dataclasses import dataclass, field
from typing import TypeVar

from aiohttp import WSMsgType, web
from multidict import CIMultiDict

from pykardia.core import Context, Disposer, EffectHandle, JsonValue, Plugin, Service, Svc
from pykardia.http.body import Body
from pykardia.server.message import Request, Response, ValidationError
from pykardia.server.route import RegexPath, Route, RouteInfo, decode_path

Next = Callable[[], Awaitable[Response | None]]
Handler = Callable[[Request, Response, Next], Awaitable[Response | None]]
RouteHook = Callable[[Request, Response, RouteInfo, Next], Awaitable[Response | None]]
RouteCheck = Callable[[Request, RouteInfo], bool]
T = TypeVar("T")


@dataclass
class ServerConfig:
    """Listen address, inclusive port range and optional external URL."""

    port: int
    host: str = "127.0.0.1"
    max_port: int | None = field(default=None, metadata={"alias": "maxPort"})
    public_url: str | None = field(default=None, metadata={"alias": "publicUrl"})


class WebSocket:
    """An accepted server-side WebSocket."""

    def __init__(self, socket: web.WebSocketResponse) -> None:
        """Retain the live connection."""
        self.socket = socket

    async def send(self, message: str | bytes) -> None:
        """Send text or binary data."""
        if isinstance(message, str):
            await self.socket.send_str(message)
        else:
            await self.socket.send_bytes(message)

    async def recv(self) -> str | bytes | None:
        """Read a frame or return None when the connection closes."""
        msg = await self.socket.receive()
        if msg.type in (WSMsgType.TEXT, WSMsgType.BINARY):
            return msg.data
        if msg.type is WSMsgType.ERROR:
            raise ConnectionError(str(msg.data))
        return None

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Finish the closing handshake."""
        await self.socket.close(code=code, message=reason.encode())


class Accept:
    """One handshake offered to a WebSocket handler."""

    def __init__(self, raw: web.Request, route: WsRoute) -> None:
        """Prepare an unaccepted handshake."""
        self.raw, self.route = raw, route
        self.response = web.WebSocketResponse(max_msg_size=100 * 1024 * 1024)
        self.accepted = False

    async def accept(self) -> WebSocket:
        """Send the handshake and bind the connection to its owning route."""
        await self.response.prepare(self.raw)
        self.accepted = True
        self.route.clients.add(self.response)
        return WebSocket(self.response)


WsHandler = Callable[[Request, Accept], Awaitable[None]]
UpgradeHook = Callable[[Request, Response, RouteInfo], Awaitable[None]]


class WsRoute(Route):
    """A WebSocket route with a live connection count."""

    def __init__(
        self, ctx: Context, info: RouteInfo, routes: list[Route], callback: WsHandler | None
    ) -> None:
        """Register the upgrade handler."""
        self.clients: set[web.WebSocketResponse] = set()
        self.callback = callback
        super().__init__(ctx, info, routes)

    def client_count(self) -> int:
        """Count accepted live connections."""
        return len(self.clients)


class HttpRoute(Route):
    """A path and its HTTP handler."""

    def __init__(
        self, ctx: Context, info: RouteInfo, routes: list[Route], handler: Handler
    ) -> None:
        """Register the request handler."""
        self.handler = handler
        super().__init__(ctx, info, routes)


class Server(Service):
    """Listen for requests and dispatch to registrations in order."""

    NAME = "std:server"

    def __init__(self, ctx: Context, config: ServerConfig) -> None:
        """Create an initially empty server."""
        self.ctx, self.config = ctx, config
        self.routes: list[Route] = []
        self.middleware: list[Handler] = []
        self.hooks: list[RouteHook] = []
        self.checks: list[RouteCheck] = []
        self.upgrades: list[UpgradeHook] = []
        self.address: tuple[str, int] = (config.host, config.port)
        app = web.Application()
        app.router.add_route("*", "/{path:.*}", self._serve)
        self.runner = web.AppRunner(app, handler_cancellation=True)

    def route_count(self) -> int:
        """Count live HTTP and WebSocket routes."""
        return len(self.routes)

    def match(self, route: Route, req: Request) -> Request | None:
        """Create a matched view sharing the request body."""
        params = route.params(req)
        if params is None:
            return None
        matched = copy(req)
        matched.params = params
        return None if any(check(matched, route.info) for check in self.checks) else matched

    async def dispatch(self, req: Request) -> Response:
        """Run middleware, matching routes and hooks, isolating handler failures."""
        response = Response()
        try:
            decode_path(req.path)
        except ValueError:
            response.set_status(400)
            return response
        routes = [r for r in self.routes if isinstance(r, HttpRoute)]
        middleware, hooks = list(self.middleware), list(self.hooks)

        async def route_at(index: int) -> Response | None:
            """Dispatch to the next matching route and its interception hooks."""
            for i in range(index, len(routes)):
                route = routes[i]
                if route.info.method not in ("all", req.method.lower()):
                    continue
                matched = self.match(route, req)
                if matched is None:
                    continue
                route.own_call()

                return await run_hook(route, matched, i + 1, 0)
            return None

        async def run_hook(
            route: HttpRoute, matched: Request, following: int, at: int
        ) -> Response | None:
            """Continue the matched route's interceptor chain."""
            if at == len(hooks):
                return await route.handler(matched, response, lambda: route_at(following))
            return await hooks[at](
                matched, response, route.info, lambda: run_hook(route, matched, following, at + 1)
            )

        async def run(index: int) -> Response | None:
            """Offer each middleware an explicit continuation."""
            if index < len(middleware):
                return await middleware[index](req, response, lambda: run(index + 1))
            return await route_at(0)

        try:
            result = await run(0)
            if result is not None:
                response = result
            if not response.claimed:
                methods = list(
                    dict.fromkeys(r.info.method for r in routes if self.match(r, req) is not None)
                )
                response.set_status((204 if req.method == "OPTIONS" else 405) if methods else 404)
                if methods:
                    response.set_header("Allow", "*" if "all" in methods else ", ".join(methods))
        except Exception as error:
            self.ctx.logger().log_error(error)
            if not response.claimed:
                if isinstance(error, ValidationError):
                    response.set_status(422)
                    response.set_json({"issues": error.issues})
                else:
                    response.set_status(500)
        return response

    async def _serve(self, raw: web.Request) -> web.StreamResponse:
        """Adapt the transport without buffering request or response streams."""
        req = Request(
            raw.method, raw.raw_path, CIMultiDict(raw.headers), Body(raw.content.iter_any())
        )
        if raw.headers.get("upgrade", "").lower() == "websocket":
            for entry in self.routes:
                if isinstance(entry, WsRoute) and (matched := self.match(entry, req)) is not None:
                    return await self._upgrade(raw, matched, entry)
        response = await self.dispatch(req)
        body = response.take_body()
        outgoing = web.StreamResponse(
            status=response.status, reason=response.status_text, headers=response.headers
        )
        if isinstance(body.data, bytes):
            return web.Response(
                status=response.status,
                reason=response.status_text,
                headers=response.headers,
                body=body.data,
            )
        await outgoing.prepare(raw)
        try:
            async for chunk in body.into_stream():
                await outgoing.write(chunk)
            await outgoing.write_eof()
        finally:
            body.close()
        return outgoing

    async def _upgrade(self, raw: web.Request, req: Request, route: WsRoute) -> web.StreamResponse:
        """Run upgrade hooks before offering the handshake to the route."""
        response = Response()
        response.set_status(101)
        token = Accept(raw, route)
        route.own_call()
        try:
            for hook in self.upgrades:
                await hook(req, response, route.info)
            if response.status != 101:
                return web.Response(
                    status=response.status, headers=response.headers, body=await response.bytes()
                )
            token.response.headers.update(response.headers)
            if route.callback is None:
                socket = await token.accept()
                while await socket.recv() is not None:
                    pass
            else:
                await route.callback(req, token)
            if not token.accepted:
                return web.Response(status=400)
            return token.response
        finally:
            if token.accepted:
                route.clients.discard(token.response)
                await token.response.close()


class ServerPlugin(Plugin[ServerConfig]):
    """Install a live HTTP listener."""

    NAME = "server"
    Config = ServerConfig

    @staticmethod
    def provide() -> list[str]:
        """Declare the standard server service."""
        return [Server.NAME]

    @staticmethod
    async def apply(ctx: Context, config: ServerConfig) -> None:
        """Bind the first available port and tear down the listener on disposal."""
        server = Server(ctx, config)
        await server.runner.setup()
        ctx.defer("server listener", Disposer.future(server.runner.cleanup))
        for port in range(config.port, max(config.port, config.max_port or config.port) + 1):
            try:
                await web.TCPSite(server.runner, config.host, port).start()
                break
            except OSError as error:
                if error.errno != errno.EADDRINUSE or port == (config.max_port or config.port):
                    raise
        server.address = (config.host, server.runner.addresses[0][1])
        ctx.provide(server)


class ServerExt(Svc[Server]):
    """Register scoped HTTP and WebSocket handlers."""

    def __init__(self, service: Svc[Server]) -> None:
        """Preserve the caller that owns all registrations."""
        super().__init__(
            service.arc(), service.caller(), service.key(), service.impl_id(), service._provider
        )

    def _meta(self) -> dict[str, JsonValue]:
        """Read server interception settings for this caller."""
        meta = self.meta()
        return meta if isinstance(meta, dict) else {}

    def public_url(self) -> str:
        """Return the external origin and this caller's path prefix."""
        host, port = self.arc().address
        if host in ("::", "0.0.0.0"):
            host = "127.0.0.1"
        if ":" in host:
            host = f"[{host}]"
        base = self.arc().config.public_url or f"http://{host}" + (f":{port}" if port != 80 else "")
        return base.rstrip("/") + str(self._meta().get("path", ""))

    def _info(
        self, method: str, path: str | RegexPath, options: dict[str, JsonValue] | None
    ) -> RouteInfo:
        """Combine route options with the caller's scoped overrides."""
        meta = self._meta()
        merged = dict(options or {})
        routes = meta.get("routes")
        if isinstance(routes, dict) and isinstance(path, str):
            overrides = routes.get(f"{method.upper()} {path}")
            if isinstance(overrides, dict):
                merged.update(overrides)
        return RouteInfo(
            method.lower(), path, merged, str(meta.get("path", "")), self.caller().fiber()
        )

    def route(
        self,
        method: str,
        path: str | RegexPath,
        handler: Handler,
        options: dict[str, JsonValue] | None = None,
    ) -> Route:
        """Register a route for the specified method."""
        return HttpRoute(
            self.caller(), self._info(method, path, options), self.arc().routes, handler
        )

    def get(self, path: str | RegexPath, handler: Handler) -> Route:
        """Register a GET handler."""
        return self.route("GET", path, handler)

    def post(self, path: str | RegexPath, handler: Handler) -> Route:
        """Register a POST handler."""
        return self.route("POST", path, handler)

    def all(self, path: str | RegexPath, handler: Handler) -> Route:
        """Register a handler for every method."""
        return self.route("all", path, handler)

    def _register(self, values: list[T], callback: T) -> EffectHandle:
        """Keep a hook installed until its owner unloads."""
        values.append(callback)
        return self.caller().defer("server hook", Disposer.new(lambda: values.remove(callback)))

    def use_middleware(self, handler: Handler) -> EffectHandle:
        """Install middleware around the route dispatcher."""
        return self._register(self.arc().middleware, handler)

    def on_route_request(self, hook: RouteHook) -> EffectHandle:
        """Intercept each matched HTTP route."""
        return self._register(self.arc().hooks, hook)

    def on_route_check(self, check: RouteCheck) -> EffectHandle:
        """Filter routes for incoming requests."""
        return self._register(self.arc().checks, check)

    def ws(
        self,
        path: str | RegexPath,
        callback: WsHandler | None = None,
        options: dict[str, JsonValue] | None = None,
    ) -> WsRoute:
        """Register an upgrade endpoint."""
        return WsRoute(self.caller(), self._info("ws", path, options), self.arc().routes, callback)

    def on_upgrade(self, hook: UpgradeHook) -> EffectHandle:
        """Inspect or reject WebSocket handshakes."""
        return self._register(self.arc().upgrades, hook)
