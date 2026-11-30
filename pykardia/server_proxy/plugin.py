"""Prefix-controlled HTTP and WebSocket forwarding through the host's HTTP service."""

from __future__ import annotations

import asyncio
import posixpath
import re
from dataclasses import dataclass, field
from urllib.parse import unquote

from multidict import CIMultiDict
from yarl import URL

from pykardia.core import Context, Inject, Plugin, ValidationError
from pykardia.http import Http, HttpExt, RequestConfig
from pykardia.server import Accept, Next, Request, Response, Server, ServerExt

HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "proxy-connection",
    "te",
    "trailer",
    "transfer-encoding",
    "upgrade",
}
REQUEST = HOP | {"host", "expect"}
RESPONSE = HOP | {"content-length", "content-encoding"}
HANDSHAKE = {
    "sec-websocket-key",
    "sec-websocket-version",
    "sec-websocket-extensions",
    "sec-websocket-accept",
    "content-length",
}


@dataclass
class ProxyConfig:
    """Target prefix, origin isolation and upstream-to-incoming header mappings."""

    target: str
    isolate_origin: bool = field(default=False, metadata={"alias": "isolateOrigin"})
    request_headers: dict[str, str] = field(
        default_factory=dict, metadata={"alias": "requestHeaders"}
    )


class Proxy:
    """Forward requests admitted by the configured prefix."""

    def __init__(self, ctx: Context, config: ProxyConfig) -> None:
        """Validate target and mappings before installing routes."""
        self.config = config
        self.http = HttpExt(ctx.get(Http))
        meta = ctx.get(Server).meta()
        self.prefix = str(meta.get("path", "")) if isinstance(meta, dict) else ""
        self.base: URL | None = None
        if config.target and not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.\-]*:", config.target):
            self.base = URL(config.target)
            if (
                self.base.scheme not in ("http", "https")
                or not self.base.host
                or not self.base.path.endswith("/")
                or self.base.query_string
                or self.base.fragment
            ):
                raise ValidationError.message(
                    "target must be an HTTP(S) URL ending with / without query or fragment"
                )

    def destination(self, req: Request) -> URL | None:
        """Retain the request query and keep the normalized target within its mount."""
        relative = req.url.removeprefix(self.prefix).removeprefix("/")
        try:
            url = URL(self.config.target + relative).with_fragment(None)
            if not url.host or url.scheme not in ("http", "https", "ws", "wss"):
                return None
            if self.base is not None:
                normalized = posixpath.normpath(unquote(url.raw_path).replace("\\", "/"))
                if (
                    url.origin() != self.base.origin()
                    or not url.raw_path.startswith(self.base.raw_path)
                    or not (normalized + "/").startswith(self.base.path)
                ):
                    return None
            return url
        except ValueError:
            return None

    def headers(self, incoming: CIMultiDict[str], reserved: set[str]) -> CIMultiDict[str]:
        """Strip connection-nominated fields and apply explicit request header mappings."""
        blocked = reserved | {n.strip().lower() for n in incoming.get("connection", "").split(",")}
        mapping = {k.lower(): v.lower() for k, v in self.config.request_headers.items()}
        if self.config.isolate_origin:
            blocked.add("cookie")
        result = CIMultiDict(
            (n, v)
            for n, v in incoming.items()
            if n.lower() not in blocked
            and n.lower() not in mapping.values()
            and n.lower() not in mapping
        )
        for dest, source in mapping.items():
            if dest not in blocked and source not in blocked:
                for value in incoming.getall(source, []):
                    result.add(dest, value)
        return result

    async def forward(self, req: Request, res: Response, next_: Next) -> Response:
        """Forward method, headers and body, streaming back the decoded response."""
        url = self.destination(req)
        if url is None:
            res.set_status(400)
            return res
        upstream = await self.http.request(
            str(url),
            RequestConfig(
                method=req.method,
                headers=dict(self.headers(req.headers, REQUEST)),
                body=req.take_body() if req.method in ("POST", "PUT", "PATCH") else None,
            ),
        )
        res.set_status(upstream.status)
        res.set_status_text(upstream.status_text)
        skip = RESPONSE | {
            n.strip().lower() for n in upstream.headers.get("connection", "").split(",")
        }
        if self.config.isolate_origin:
            skip |= {"set-cookie", "clear-site-data"}
        for name, value in upstream.headers.items():
            if name.lower() not in skip:
                res.append_header(name, value)
        if self.config.isolate_origin:
            res.set_header("Content-Security-Policy", "sandbox")
            res.set_header("X-Content-Type-Options", "nosniff")
        res.set_body(upstream.body)
        return res

    async def websocket(self, req: Request, accept: Accept) -> None:
        """Pump messages in both directions until either side closes."""
        url = self.destination(req)
        if url is None:
            return
        scheme = {"http": "ws", "https": "wss"}.get(url.scheme, url.scheme)
        upstream = await self.http.ws(
            str(url.with_scheme(scheme)),
            RequestConfig(headers=dict(self.headers(req.headers, REQUEST | HANDSHAKE))),
        )
        try:
            downstream = await accept.accept()

            async def to_origin() -> None:
                """Forward downstream frames without buffering the connection."""
                while (msg := await downstream.recv()) is not None:
                    await upstream.send(msg)

            async def from_origin() -> None:
                """Forward upstream frames without buffering the connection."""
                while (msg := await upstream.recv()) is not None:
                    await downstream.send(msg)

            tasks = [asyncio.create_task(to_origin()), asyncio.create_task(from_origin())]
            try:
                await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        finally:
            await upstream.close()


class ProxyPlugin(Plugin[ProxyConfig]):
    """Mount scoped forwarding handlers."""

    NAME = "server:proxy"
    Config = ProxyConfig

    @staticmethod
    def inject() -> Inject:
        """Require server and HTTP client."""
        return Inject.new().with_(Server.NAME).with_(Http.NAME)

    @staticmethod
    async def apply(ctx: Context, config: ProxyConfig) -> None:
        """Register both transports under the same prefix."""
        proxy = Proxy(ctx, config)
        server = ServerExt(ctx.get(Server))
        server.all("{/*path}", proxy.forward)
        server.ws("{/*path}", proxy.websocket)
