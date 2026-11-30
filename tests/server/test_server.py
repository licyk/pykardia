"""End-to-end serving, request negotiation, forms and route ownership."""

import asyncio
import unittest

import aiohttp

from pykardia import Context
from pykardia.server import (
    Accept,
    Blob,
    FormData,
    FormEntry,
    Next,
    Request,
    Response,
    Server,
    ServerConfig,
    ServerExt,
    ServerPlugin,
)


class ServerTests(unittest.IsolatedAsyncioTestCase):
    """Run all handlers over a real ephemeral TCP listener."""

    async def asyncSetUp(self) -> None:
        """Create a live server and a scoped route registrar."""
        self.ctx = Context()
        await self.ctx.plugin(ServerPlugin, ServerConfig(0)).settled()
        self.server = ServerExt(self.ctx.intercept(Server.NAME, {"path": "/api"}).get(Server))
        self.client = aiohttp.ClientSession()
        self.base = self.server.public_url()

    async def asyncTearDown(self) -> None:
        """Close clients, routes and listeners."""
        await self.client.close()
        await self.ctx.fiber().dispose()

    async def test_form_options_params_and_failure_isolation(self) -> None:
        """Use duplicate fields, binary form parts, named paths, Allow and failure isolation."""

        async def handle(req: Request, res: Response, next_: Next) -> None:
            """Read and return real multipart data."""
            self.assertEqual(req.params, {"id": "你好"})
            self.assertEqual(req.accepts(["text/plain", "application/json"]), "application/json")
            form = await req.form_data()
            self.assertTrue(req.body_used())
            self.assertEqual(form[1].value, Blob(b"\0\x01", "application/octet-stream"))
            res.set_json([e.name for e in form])

        async def bad(req: Request, res: Response, next_: Next) -> None:
            """Fail one route without damaging the remaining registrations."""
            raise ValueError("broken handler")

        route = self.server.post("/:id", handle)
        self.server.get("/error", bad)
        form = FormData([FormEntry("item", "one"), FormEntry("item", Blob(b"\0\x01"), "data")])
        mime, body = form.encode()
        async with self.client.post(
            self.base + "/你好",
            data=body,
            headers={"Content-Type": mime, "Accept": "text/plain;q=0.1, application/json"},
        ) as reply:
            self.assertEqual(await reply.json(), ["item", "item"])
        async with self.client.options(self.base + "/x") as reply:
            self.assertEqual((reply.status, reply.headers["Allow"]), (204, "post"))
        async with self.client.get(self.base + "/error") as reply:
            self.assertEqual(reply.status, 500)
        await route.dispose()
        async with self.client.post(self.base + "/x") as reply:
            self.assertEqual(reply.status, 404)

    async def test_websocket_cleanup(self) -> None:
        """A route accepts a real socket and disconnects it on removal."""
        closed = asyncio.Event()

        async def echo(req: Request, accept: Accept) -> None:
            """Echo frames until the route is released."""
            socket = await accept.accept()
            try:
                while (msg := await socket.recv()) is not None:
                    await socket.send(msg)
            finally:
                closed.set()

        route = self.server.ws("/socket", echo)
        async with self.client.ws_connect(self.base + "/socket") as client:
            await client.send_str("hello")
            self.assertEqual((await client.receive()).data, "hello")
            self.assertEqual(route.client_count(), 1)
            await asyncio.gather(route.dispose(), client.receive())
            self.assertTrue(closed.is_set())
            self.assertEqual(route.client_count(), 0)
