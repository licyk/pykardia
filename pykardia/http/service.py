"""Caller-owned HTTP requests and WebSocket connections."""

from __future__ import annotations

import asyncio
import base64
import ssl
from collections.abc import Awaitable
from dataclasses import dataclass, fields
from typing import TypeVar, cast
from urllib.parse import unquote

import aiohttp
from multidict import CIMultiDict
from yarl import URL

from pykardia.core import Context, Disposer, Plugin, Service, Svc, ValidationError, decode
from pykardia.core.value import JsonValue
from pykardia.http.body import Body
from pykardia.http.config import HttpConfig, Redirect, RequestConfig, bypass_proxy
from pykardia.http.decode import decoded

T = TypeVar("T")


class HttpError(Exception):
    """A transport error raised by the HTTP service."""


@dataclass
class HttpResponse:
    """Final URL, status, response headers and caller-owned body."""

    url: str
    status: int
    status_text: str
    headers: CIMultiDict[str]
    body: Body


class Http(Service):
    """Share the connection pool and track outstanding caller operations."""

    NAME = "std:http"

    def __init__(self, config: HttpConfig) -> None:
        """Build the TLS context and connection pool for this episode."""
        self.config = config
        tls = ssl.create_default_context()
        for pem in config.root_certificates:
            tls.load_verify_locations(cadata=pem)
        self.session = aiohttp.ClientSession(
            connector=aiohttp.TCPConnector(ssl=tls),
            timeout=aiohttp.ClientTimeout(total=None),
            cookie_jar=aiohttp.DummyCookieJar(),
        )
        self.operations: set[Operation] = set()

    def active_operations(self) -> int:
        """Count requests and sockets that await headers, consumption or disposal."""
        return len(self.operations)

    async def close(self) -> None:
        """Cancel active operations and close pooled connections."""
        await asyncio.gather(*(op.handle.dispose() for op in list(self.operations)))
        await self.session.close()


class HttpPlugin(Plugin[HttpConfig]):
    """Provide the standard HTTP client."""

    NAME = "http"
    Config = HttpConfig

    @staticmethod
    def provide() -> list[str]:
        """Declare the service key usable by consumers."""
        return [Http.NAME]

    @staticmethod
    async def apply(ctx: Context, config: HttpConfig) -> None:
        """Install the client and release the pool during teardown."""
        try:
            service = Http(config)
        except (ValueError, ssl.SSLError) as error:
            raise ValidationError.message(str(error)) from error
        ctx.provide(service)
        ctx.defer("http client", Disposer.future(service.close))


class Operation:
    """Own a pending handshake and its resulting response or socket."""

    def __init__(self, http: Http, ctx: Context) -> None:
        """Attach cleanup before starting network I/O."""
        self.http = http
        self.pending: asyncio.Future[object] | None = None
        self.response: aiohttp.ClientResponse | None = None
        self.socket: aiohttp.ClientWebSocketResponse[bool] | None = None
        self.handle = ctx.defer("http operation", Disposer.future(self.close))
        http.operations.add(self)

    async def wait(self, future: Awaitable[T], timeout: int | None) -> T:
        """Apply a millisecond timeout to the handshake, leaving the body unbounded."""
        task = asyncio.ensure_future(future)
        self.pending = cast(asyncio.Future[object], task)
        try:
            return await asyncio.wait_for(task, timeout / 1000 if timeout else None)
        except asyncio.TimeoutError as error:
            raise HttpError("TIMEOUT: request timeout") from error
        finally:
            self.pending = None

    async def close(self) -> None:
        """Interrupt the handshake or release the established resource."""
        self.http.operations.discard(self)
        if self.pending is not None:
            self.pending.cancel()
            await asyncio.gather(self.pending, return_exceptions=True)
        if self.response is not None:
            self.response.close()
        if self.socket is not None:
            await self.socket.close()


class ClientSocket:
    """A caller-owned client WebSocket."""

    def __init__(self, socket: aiohttp.ClientWebSocketResponse[bool], operation: Operation) -> None:
        """Retain the socket and its lifecycle handle."""
        self.socket = socket
        self.operation = operation

    async def send(self, message: str | bytes) -> None:
        """Send a text or binary frame."""
        if isinstance(message, str):
            await self.socket.send_str(message)
        else:
            await self.socket.send_bytes(message)

    async def recv(self) -> str | bytes | None:
        """Read a text or binary message, returning None on close."""
        message = await self.socket.receive()
        if message.type in (aiohttp.WSMsgType.TEXT, aiohttp.WSMsgType.BINARY):
            return message.data
        await self.close()
        if message.type is aiohttp.WSMsgType.ERROR:
            raise HttpError(str(message.data))
        return None

    async def close(self, code: int = 1000, reason: str = "") -> None:
        """Finish the closing handshake and release the operation."""
        await self.socket.close(code=code, message=reason.encode())
        await self.operation.handle.dispose()


@dataclass
class Resolved:
    """Request settings merged at the public entry boundary."""

    url: URL
    headers: CIMultiDict[str]
    proxy: str | None
    no_proxy: list[str]
    timeout: int | None
    keep_alive: bool


class HttpExt(Svc[Http]):
    """Perform network operations owned by the accessing context."""

    def __init__(self, service: Svc[Http]) -> None:
        """Preserve service identity and caller attribution."""
        super().__init__(
            service.arc(), service.caller(), service.key(), service.impl_id(), service._provider
        )

    def _resolve(self, url: str, request: RequestConfig) -> Resolved:
        """Merge plugin defaults, scoped interception and explicit request options."""
        values: dict[str, JsonValue] = {
            f.metadata.get("alias", f.name): getattr(self.arc().config, f.name)
            for f in fields(HttpConfig)
        }
        overlay = self.meta()
        if isinstance(overlay, dict):
            values.update(overlay)
        config = decode(values, HttpConfig)
        base = request.base_url or config.base_url
        location = URL(base).join(URL(url)) if base else URL(url)
        return Resolved(
            location.extend_query(request.params),
            CIMultiDict(request.headers if request.headers is not None else config.headers or {}),
            request.proxy_agent or config.proxy_agent,
            request.no_proxy if request.no_proxy is not None else config.no_proxy,
            request.timeout if request.timeout is not None else config.timeout,
            bool(request.keep_alive if request.keep_alive is not None else config.keep_alive),
        )

    async def request(self, url: str, config: RequestConfig | None = None) -> HttpResponse:
        """Fetch a URL and expose the body after response headers arrive."""
        request = config or RequestConfig()
        opts = self._resolve(url, request)
        if opts.url.scheme == "data":
            return data_response(str(opts.url), request.method.upper())
        op = Operation(self.arc(), self.caller())
        try:
            response = await op.wait(self._fetch(opts, request), opts.timeout)
            op.response = response
            chunks = response.content.iter_any().__aiter__()
            codings = [
                v.strip().lower() for v in response.headers.get("Content-Encoding", "").split(",")
            ]
            if request.method.upper() != "HEAD" and response.status not in (101, 204, 205, 304):
                if all(v in ("gzip", "x-gzip", "deflate", "br", "zstd") for v in codings):
                    for coding in reversed(codings):
                        chunks = decoded(chunks, coding)
            body = Body(chunks, op.handle.dispose)
            return HttpResponse(
                str(response.url),
                response.status,
                response.reason or "",
                CIMultiDict(response.headers),
                body,
            )
        except BaseException:
            await op.handle.dispose()
            raise

    async def _fetch(self, opts: Resolved, config: RequestConfig) -> aiohttp.ClientResponse:
        """Follow fetch redirects while preserving replay and origin boundaries."""
        url, headers = opts.url, opts.headers
        method, body = config.method.upper(), config.body
        if method in ("CONNECT", "TRACE", "TRACK"):
            raise ValueError("method is forbidden by fetch")
        if method in ("GET", "HEAD") and body is not None:
            raise ValueError("GET/HEAD requests cannot have a body")
        if opts.keep_alive and body is not None and not isinstance(body.data, bytes):
            raise ValueError("keepAlive cannot be used with a streaming request body")
        if "Expect" in headers:
            raise ValueError("Expect is unsupported by fetch")
        if body is None:
            headers.popall("Content-Length", None)
        for redirects in range(21):
            if url.scheme not in ("http", "https") or not url.host or url.user or url.password:
                raise ValueError("invalid HTTP request URL")
            send = headers.copy()
            for name, value in (
                ("accept", "*/*"),
                ("accept-language", "*"),
                ("sec-fetch-mode", "cors"),
                ("user-agent", "node"),
                (
                    "accept-encoding",
                    "br, gzip, deflate" if url.scheme == "https" else "gzip, deflate",
                ),
            ):
                send.setdefault(name, value)
            response = await self.arc().session.request(
                method,
                url,
                data=body.data if body else None,
                headers=send,
                proxy=None if bypass_proxy(url, opts.no_proxy) else opts.proxy,
                auto_decompress=False,
                allow_redirects=False,
            )
            status = response.status
            if status not in (301, 302, 303, 307, 308) or config.redirect is Redirect.Manual:
                return response
            location = response.headers.get("location")
            if config.redirect is not Redirect.Error and location is None:
                return response
            response.release()
            if config.redirect is Redirect.Error:
                raise ValueError("redirect is disallowed")
            if redirects == 20:
                raise ValueError("redirect count exceeded")
            assert location is not None
            if body and not isinstance(body.data, bytes) and status != 303:
                raise ValueError("cannot replay a streaming request body after redirect")
            if (status in (301, 302) and method == "POST") or (
                status == 303 and method not in ("GET", "HEAD")
            ):
                method, body = "GET", None
                for name in (
                    "content-encoding",
                    "content-language",
                    "content-location",
                    "content-type",
                    "content-length",
                ):
                    headers.popall(name, None)
            dest = url.join(URL(location))
            if dest.origin() != url.origin():
                for name in ("authorization", "proxy-authorization", "cookie", "host"):
                    headers.popall(name, None)
            url = dest
        raise AssertionError("redirect limit")

    async def ws(self, url: str, config: RequestConfig | None = None) -> ClientSocket:
        """Open a WebSocket under the caller's lifecycle."""
        opts = self._resolve(url, config or RequestConfig())
        op = Operation(self.arc(), self.caller())
        protocols = opts.headers.pop("sec-websocket-protocol", "")
        try:
            socket = await op.wait(
                self.arc().session.ws_connect(
                    opts.url,
                    headers=opts.headers,
                    protocols=[p.strip() for p in protocols.split(",") if p.strip()],
                    proxy=None if bypass_proxy(opts.url, opts.no_proxy) else opts.proxy,
                    max_msg_size=0,
                ),
                opts.timeout,
            )
            op.socket = socket
            return ClientSocket(socket, op)
        except BaseException:
            await op.handle.dispose()
            raise


def data_response(url: str, method: str) -> HttpResponse:
    """Decode a data URL without opening a transport."""
    if method != "GET":
        return HttpResponse(url, 405, "Method Not Allowed", CIMultiDict(), Body())
    meta, comma, data = url[5:].partition(",")
    if not comma:
        raise ValueError("a data URL needs a comma between the media type and the data")
    if meta.endswith(";base64"):
        meta = meta[:-7]
        encoded = "".join(data.split()).rstrip("=")
        raw = base64.b64decode(encoded + "=" * (-len(encoded) % 4), validate=True)
    else:
        raw = unquote(data).encode()
    headers = CIMultiDict(
        {
            "Content-Type": unquote(meta) or "text/plain;charset=US-ASCII",
            "Content-Length": str(len(raw)),
        }
    )
    return HttpResponse(url, 200, "OK", headers, Body(raw))
