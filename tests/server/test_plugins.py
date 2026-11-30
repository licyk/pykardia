"""Mounted echo, ACL, static and proxy plugins over real HTTP and WebSocket connections."""

import unittest

import aiohttp

from pykardia import Context
from pykardia.fs import FsConfig, FsPlugin, MemoryFsConfig, MemoryFsPlugin
from pykardia.http import HttpConfig, HttpPlugin
from pykardia.server import Server, ServerConfig, ServerExt, ServerPlugin
from pykardia.server_acl import AclConfig, AclPlugin
from pykardia.server_echo import EchoPlugin
from pykardia.server_proxy import ProxyConfig, ProxyPlugin
from pykardia.server_static import StaticConfig, StaticPlugin


class ServerPluginTests(unittest.IsolatedAsyncioTestCase):
    """Serve virtual files, an echo endpoint and a proxy in one application."""

    async def test_files_acl_and_proxy(self) -> None:
        """Check ranges, redirection, host checks, header remapping and both proxy transports."""
        root = Context()
        try:
            await root.plugin(FsPlugin, FsConfig()).settled()
            await root.plugin(
                MemoryFsPlugin, MemoryFsConfig(files={"docs/index.html": "abcdef"})
            ).settled()
            await root.plugin(HttpPlugin, HttpConfig()).settled()
            await root.plugin(ServerPlugin, ServerConfig(0)).settled()
            server = ServerExt(root.get(Server))
            base = server.public_url()
            await root.plugin(AclPlugin, AclConfig(False)).settled()
            await root.intercept(Server.NAME, {"path": "/echo"}).plugin(EchoPlugin, None).settled()
            await (
                root.intercept(Server.NAME, {"path": "/files"})
                .plugin(StaticPlugin, StaticConfig("mem://local/"))
                .settled()
            )
            proxy = root.intercept(Server.NAME, {"path": "/proxy"}).plugin(
                ProxyPlugin, ProxyConfig(base + "/", True, {"content-type": "x-mime"})
            )
            await proxy.settled()
            async with aiohttp.ClientSession() as client:
                async with client.get(base + "/files/docs", allow_redirects=False) as reply:
                    self.assertEqual(
                        (reply.status, reply.headers["Location"]), (301, "/files/docs/")
                    )
                async with client.get(
                    base + "/files/docs/", headers={"Range": "bytes=1-3"}
                ) as reply:
                    self.assertEqual((reply.status, await reply.text()), (206, "bcd"))
                    self.assertEqual(reply.headers["Content-Type"], "text/html")
                async with client.post(
                    base + "/echo", headers={"Host": "unlisted.example"}
                ) as reply:
                    self.assertEqual(reply.status, 404)
                async with client.post(
                    base + "/proxy/echo", data=b"echo", headers={"X-Mime": "text/plain"}
                ) as reply:
                    self.assertEqual((reply.status, await reply.read()), (200, b"echo"))
                    self.assertEqual(reply.headers["Content-Type"], "text/plain")
                    self.assertEqual(reply.headers["Content-Security-Policy"], "sandbox")
                async with client.ws_connect(base + "/proxy/echo") as socket:
                    await socket.send_bytes(b"ping")
                    self.assertEqual((await socket.receive()).data, b"ping")
                await proxy.dispose()
                async with client.get(base + "/proxy/echo") as reply:
                    self.assertEqual(reply.status, 404)
        finally:
            await root.fiber().dispose()
