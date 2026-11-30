"""Exercise the wire protocol against real fibers and remote services."""

import asyncio
import unittest

from pykardia import Context, JsonValue
from pykardia.bridge import Bridge, BridgeError, BridgeExt, BridgeOptions, RemoteService


class BridgeTests(unittest.IsolatedAsyncioTestCase):
    """Drive both sides of a bounded connection through the public API."""

    async def asyncSetUp(self) -> None:
        """Open a client with a host-assigned owner."""
        self.ctx = Context()
        self.hub = Bridge(BridgeOptions(0.15, 1))
        self.plugin = self.ctx.plugin_def(self.hub.plugin())
        await self.plugin.settled()
        self.messages = asyncio.Queue()

        def send(message: dict) -> bool:
            """Deliver the host frame to the client."""
            self.messages.put_nowait(message)
            return True

        self.send = send
        self.open = {"type": "open", "client": "claimed", "protocol": 1}
        info = await self.hub.handle_with(self.open, "real", "group", self.send)
        assert isinstance(info, dict)
        self.info = info
        self.session = self.info["session"]

    async def asyncTearDown(self) -> None:
        """Dispose the app and every connection."""
        await self.ctx.fiber().dispose()

    async def test_exposures_and_scoped_events(self) -> None:
        """Snapshots, identity, duplicate registrations and targeted events survive changes."""
        self.assertEqual((self.info["client"], self.info["owner"]), ("real", "group"))
        ext = BridgeExt(self.ctx.get(Bridge))
        handle = ext.expose("info", {"a": 2})
        services = (await self.messages.get())["services"]
        self.assertEqual(services, [{"name": "info", "id": 1, "value": {"a": 2}}])
        with self.assertRaisesRegex(ValueError, "already exposed"):
            ext.expose("info", None)
        self.hub.emit_scoped("skip", None, lambda view: view.owner == "other")
        self.hub.emit_scoped("go", {"v": 1}, lambda view: view.owner == "group")
        self.assertEqual((await self.messages.get())["name"], "go")
        await handle.dispose()
        self.assertEqual((await self.messages.get())["services"], [])
        await self.hub.handle_as(self.open, "real", self.send)
        self.assertEqual(await self.messages.get(), {"type": "closed", "reason": "replaced"})

    async def test_bidirectional_calls_and_cleanup(self) -> None:
        """Resolve, reject, time out, close and unregister one client-owned service."""
        await self.hub.handle(
            {"type": "provide", "session": self.session, "service": "prompt", "value": 9}
        )
        remote = self.ctx.get_as("prompt", RemoteService).arc()
        self.assertEqual(remote.value, 9)
        for kind in ("resolve", "reject"):
            task = asyncio.create_task(remote.call("ask", 7))
            frame = await self.messages.get()
            self.assertEqual((frame["method"], frame["args"]), ("ask", 7))
            await self.hub.handle(
                {
                    "type": kind,
                    "session": self.session,
                    "id": frame["id"],
                    "value": 8,
                    "error": {"type": "failed", "message": "no"},
                }
            )
            if kind == "resolve":
                self.assertEqual(await task, 8)
            else:
                with self.assertRaisesRegex(BridgeError, "no"):
                    await task
        with self.assertRaisesRegex(BridgeError, "did not answer"):
            await remote.call("late")
        await self.messages.get()
        running = asyncio.create_task(remote.call("one"))
        await self.messages.get()
        waiting = asyncio.create_task(remote.call("two"))
        await asyncio.sleep(0)
        self.assertTrue(self.messages.empty())
        self.hub.close_client("real")
        for result in await asyncio.gather(running, waiting, return_exceptions=True):
            self.assertIsInstance(result, BridgeError)
        self.assertIsNone(self.ctx.live_as("prompt", RemoteService))

    async def test_endpoint_deadline_and_plugin_stop(self) -> None:
        """The host cancels timed-out endpoints and reports plugin shutdown."""
        cleaned = asyncio.Event()

        async def stall(method: str, args: JsonValue) -> JsonValue:
            """Signal when the endpoint future is dropped."""
            try:
                await asyncio.Event().wait()
            finally:
                cleaned.set()
            return None

        BridgeExt(self.ctx.get(Bridge)).expose_within("slow", stall, 0.02)
        await self.messages.get()
        with self.assertRaises(BridgeError) as failed:
            await self.hub.handle(
                {"type": "call", "session": self.session, "service": "slow", "method": "wait"}
            )
        self.assertEqual(failed.exception.kind, "timeout")
        self.assertTrue(cleaned.is_set())
        await self.plugin.dispose()
        self.assertEqual(await self.messages.get(), {"type": "closed", "reason": "stopped"})
        with self.assertRaisesRegex(BridgeError, "not running"):
            await self.hub.handle(self.open, self.send)
