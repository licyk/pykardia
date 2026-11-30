"""Real network, incremental body and ownership tests for the HTTP service."""

import asyncio
import gzip
import unittest
import zlib
from collections.abc import AsyncIterator

from aiohttp import web

from pykardia import Context
from pykardia.http import (
    Http,
    HttpConfig,
    HttpError,
    HttpExt,
    HttpPlugin,
    RequestConfig,
    parse_event_stream,
)


class HttpTests(unittest.IsolatedAsyncioTestCase):
    """Run a local HTTP and WebSocket origin for each client."""

    async def asyncSetUp(self) -> None:
        """Start a real origin and attach the client service."""
        self.release = asyncio.Event()
        self.waiting = asyncio.Event()

        async def response(req: web.Request) -> web.StreamResponse:
            """Serve redirects, stacked compression, a blocked handshake and WebSocket echo."""
            if req.path == "/redirect":
                raise web.HTTPFound("/compressed")
            if req.path == "/compressed":
                return web.Response(
                    body=zlib.compress(gzip.compress(b"hello")),
                    headers={"Content-Encoding": "gzip, deflate"},
                )
            if req.path == "/delay":
                self.waiting.set()
                await self.release.wait()
            if req.path == "/ws":
                socket = web.WebSocketResponse()
                await socket.prepare(req)
                async for msg in socket:
                    await socket.send_str(msg.data)
                return socket
            return web.Response(text=req.headers.get("X-Scoped", ""))

        app = web.Application()
        app.router.add_route("*", "/{tail:.*}", response)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        await web.TCPSite(self.runner, "127.0.0.1", 0).start()
        base = f"http://127.0.0.1:{self.runner.addresses[0][1]}"
        self.root = Context()
        await self.root.plugin(
            HttpPlugin,
            HttpConfig(base_url=base, proxy_agent="http://127.0.0.1:1", no_proxy=["127.0.0.1"]),
        ).settled()
        self.client = HttpExt(
            self.root.intercept(Http.NAME, {"headers": {"X-Scoped": "test"}}).get(Http)
        )

    async def asyncTearDown(self) -> None:
        """Stop stalled requests, client operations and the origin."""
        self.release.set()
        await self.root.fiber().dispose()
        await self.runner.cleanup()

    async def test_http_data_redirect_proxy_and_websocket(self) -> None:
        """Exercise normal requests, per-scope settings, decoding and a real socket."""
        self.assertEqual(await (await self.client.request("/")).body.text(), "test")
        self.assertEqual(await (await self.client.request("/redirect")).body.bytes(), b"hello")
        self.assertEqual(
            await (await self.client.request("data:text/plain;base64,YQ==")).body.bytes(), b"a"
        )
        with self.assertRaisesRegex(HttpError, "TIMEOUT"):
            await self.client.request("/delay", RequestConfig(timeout=20))
        socket = await self.client.ws("/ws")
        await socket.send("你好")
        self.assertEqual(await socket.recv(), "你好")
        await self.root.fiber().dispose()
        self.assertTrue(socket.socket.closed)
        self.assertEqual(self.client.arc().active_operations(), 0)

    async def test_dispose_pending_request(self) -> None:
        """Stopping the owner cancels a pending response head."""
        request = asyncio.create_task(self.client.request("/delay"))
        await asyncio.wait_for(self.waiting.wait(), 3)
        await self.root.fiber().dispose()
        with self.assertRaises(asyncio.CancelledError):
            await request

    async def test_sse_single_byte_chunks(self) -> None:
        """UTF-8, folded data fields and CRLF survive one-byte chunks."""

        async def chunks() -> AsyncIterator[bytes]:
            """Split every UTF-8 character and CRLF on the wire."""
            for byte in "id: 1\r\nretry: 8\ndata: 你\rdata: 好\r\n\r\ndata: incomplete".encode():
                yield bytes([byte])

        events = [event async for event in parse_event_stream(chunks())]
        self.assertEqual(
            [(v.event, v.data, v.id, v.retry) for v in events], [("message", "你\n好", "1", 8)]
        )
