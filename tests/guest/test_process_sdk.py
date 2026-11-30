"""Run the Python SDK in actual subprocesses through the production process host."""

import asyncio
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import ClassVar

import async_timeout

from pykardia import Context, JsonValue
from pykardia.guest import Meta
from pykardia.guest.export import export_process
from pykardia.hmr import Exports, GuestService, ModuleCode, ModuleGraph, ModuleSource, ProcessSource
from pykardia.hmr.action import HostAction, register_action


class WithData(ModuleSource):
    """Export a real dependency value while delegating guest modules to their actual backend."""

    def __init__(self, source: ModuleSource) -> None:
        """Retain the production backend for executable guest modules."""
        self.source = source

    def load(self, id: str) -> ModuleCode:
        """Supply the declared fixture value or load an actual guest artifact."""
        if Path(id).name == "data":
            return ModuleCode.new([], lambda _: Exports.value({"text": "依赖"}))
        return self.source.load(id)


class ProcessSdkTests(unittest.IsolatedAsyncioTestCase):
    """Verify typed SDK configuration, host callbacks and per-instance state over real pipes."""

    kind: ClassVar[str] = "process"

    async def asyncSetUp(self) -> None:
        """Create an executable Python guest and separate roots for independent instances."""
        self.temp = tempfile.TemporaryDirectory()
        self.path = Path(self.temp.name) / "counter"
        self.build_guest("Counter", self.path)
        self.graph = ModuleGraph(WithData(ProcessSource()))
        self.root = Context()
        self.second = Context()

    def build_guest(self, guest: str, output: Path) -> None:
        """Export the selected fixture class through the production process builder."""
        export_process(Path(__file__).with_name("counter.py"), guest, output)

    async def asyncTearDown(self) -> None:
        """Dispose both roots and reap their actual SDK processes."""
        async with async_timeout.timeout(8):
            await self.root.fiber().dispose()
            await self.second.fiber().dispose()
        self.temp.cleanup()

    async def start(self, root: Context, config: JsonValue) -> GuestService:
        """Load a real SDK process as a plugin and return its provided service."""
        definition = self.graph.import_(str(self.path)).plugin_def
        assert definition is not None
        await root.plugin_def(definition, config).settled()
        return root.get_as("counter", GuestService).arc()

    async def test_typed_config_independent_instances_and_host_callbacks(self) -> None:
        """One module creates independent processes with typed configs and real callback access."""
        first = await self.start(self.root, {"initial": 10, "unknown": "ignored"})
        second = await self.start(self.second, {"initial": 100})
        self.assertEqual(first.call("increment", 2), 12)
        self.assertEqual(first.call("increment", 3), 15)
        self.assertEqual(second.call("increment", 1), 101)
        self.assertEqual(first.call("view", "counter"), {"initial": 10, "imports": {}})
        self.assertIn("Python guest applied 你好", [log.text for log in self.root.log_buffer()])
        with self.assertRaisesRegex(ValueError, "re-entrant"):
            first.call("invoke", {"key": "counter", "method": "increment", "args": 1})
        with self.assertRaisesRegex(ValueError, "missing"):
            first.call("view", "missing")

    async def test_reconfigure_or_restart(self) -> None:
        """Keep state on acceptance and construct a fresh instance after refusal."""
        definition = self.graph.import_(str(self.path)).plugin_def
        assert definition is not None
        fiber = self.root.plugin_def(definition, {"initial": 2})
        await fiber.settled()
        service = self.root.get_as("counter", GuestService).arc()
        self.assertEqual(service.call("increment", 5), 7)
        await fiber.update({"initial": 10})
        self.assertIs(self.root.get_as("counter", GuestService).arc(), service)
        self.assertEqual(service.call("increment", 0), 17)
        await fiber.update({"initial": -1})
        replacement = self.root.get_as("counter", GuestService).arc()
        self.assertIsNot(replacement, service)
        self.assertEqual(replacement.call("increment", 0), -1)

    async def test_default_config_errors_and_application_prints(self) -> None:
        """Null uses typed defaults; errors and application prints leave the protocol usable."""
        guest = await self.start(self.root, None)
        self.assertEqual(guest.call("increment", 1), 1)
        for method, message in [
            ("fail", "counter refuses"),
            ("raise", "the guest panicked: Python exception 你好"),
            ("exit", "the guest panicked: guest requested exit"),
            ("unknown", "counter has no method unknown"),
        ]:
            with self.assertRaisesRegex(ValueError, f"^{message}$"):
                guest.call(method, None)
        self.assertEqual(guest.call("print", None), 1)
        self.assertEqual(guest.call("increment", 1), 2)
        await self.root.fiber().dispose()
        self.assertIn("Python guest disposed", [log.text for log in self.root.log_buffer()])
        with self.assertRaisesRegex(ValueError, "disposed"):
            guest.call("increment", 1)

    async def test_successful_cross_guest_calls_imports_and_null_views(self) -> None:
        """Exercise all callbacks through two exported Python guests and actual graph imports."""
        counter = await self.start(self.root, {"initial": 5})
        self.root.provide_serialized_as("nothing", None)
        path = Path(self.temp.name) / "proxy"
        self.build_guest("Proxy", path)
        definition = self.graph.import_(str(path)).plugin_def
        assert definition is not None
        await self.root.plugin_def(definition, {"initial": 2}).settled()
        proxy = self.root.get_as("proxy", GuestService).arc()
        self.assertEqual(counter.call("increment", 0), 7)
        self.assertEqual(proxy.value(), {"imports": {str(path.parent / "data"): {"text": "依赖"}}})
        self.assertEqual(
            proxy.call("invoke", {"key": "counter", "method": "increment", "args": 3}), 10
        )
        self.assertEqual(proxy.call("view", "counter"), {"initial": 5, "imports": {}})
        if self.kind == "process":
            with self.assertRaisesRegex(
                ValueError, "^EOF while parsing a value at line 1 column 0$"
            ):
                proxy.call("view", "nothing")
        else:
            self.assertIsNone(proxy.call("view", "nothing"))

    async def test_async_host_action_and_process_cancellation(self) -> None:
        """Run actual invoke traffic, keeping other requests live during a pending action."""
        entered, finished = threading.Event(), threading.Event()

        class Action(HostAction):
            """Return the payload or suspend until cancellation."""

            async def call_async(self, method: str, args: JsonValue) -> JsonValue:
                """Wait without occupying the protocol reader."""
                if method == "wait":
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        finished.set()
                await asyncio.sleep(0)
                return args

        register_action(self.root, "counter", Action())
        self.root.provide_serialized_as("nothing", None)
        path = Path(self.temp.name) / "proxy"
        self.build_guest("Proxy", path)
        definition = self.graph.import_(str(path)).plugin_def
        assert definition is not None
        await self.root.plugin_def(definition, {"initial": 2}).settled()
        proxy = self.root.get_as("proxy", GuestService).arc()
        echo: JsonValue = {"key": "counter", "method": "echo", "args": 5}
        self.assertEqual(proxy.call("invoke", echo), 5)
        if self.kind == "process":
            wait = asyncio.create_task(
                proxy.call_async("invoke", {"key": "counter", "method": "wait"})
            )
            self.assertTrue(await asyncio.to_thread(entered.wait, 2))
            self.assertEqual(await asyncio.wait_for(proxy.call_async("invoke", echo), 2), 5)
            wait.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await wait
            self.assertTrue(await asyncio.to_thread(finished.wait, 2))
            self.assertEqual(await proxy.call_async("invoke", echo), 5)

    async def test_metadata_builders_preserve_explicit_null_and_unnamed_plugins(self) -> None:
        """Builder output has the original protocol fields, including optional and null cases."""
        self.assertEqual(Meta().to_json(), {"deps": []})
        self.assertEqual(Meta.value(None).to_json(), {"deps": [], "value": None})
        self.assertEqual(
            Meta().dep("./data").inject("settings").provide("counter").to_json(),
            {
                "deps": ["./data"],
                "plugin": {"name": None, "inject": ["settings"], "provide": ["counter"]},
            },
        )

    async def test_calls_of_one_instance_run_at_the_same_time(self) -> None:
        """Two calls that each wait for the host finish together, not one after the other."""
        if self.kind != "process":
            self.skipTest("only the process transport multiplexes")
        counter = await self.start(self.root, {"initial": 0})
        start = time.monotonic()
        results = await asyncio.gather(
            counter.call_async("sleep", 400), counter.call_async("sleep", 400)
        )
        self.assertEqual(results, ["slept", "slept"])
        self.assertLess(time.monotonic() - start, 0.75)

    async def test_an_event_reaches_the_guest_between_exports(self) -> None:
        """Deliver the host's event without an export.

        The host it comes with reaches the host.
        """
        if self.kind != "process":
            self.skipTest("only the process transport carries events between exports")
        counter = await self.start(self.root, {"initial": 5})
        counter.emit("settings", {"theme": "dark"})
        sleeping = asyncio.ensure_future(counter.call_async("sleep", 200))
        await asyncio.sleep(0.05)
        counter.emit("settings", {"theme": "light"})
        self.assertEqual(await sleeping, "slept")
        self.assertEqual(
            counter.call("events", None),
            [
                ["settings", {"payload": {"theme": "dark"}, "seen": counter.value()}],
                ["settings", {"payload": {"theme": "light"}, "seen": counter.value()}],
            ],
        )

    async def test_a_guest_calls_the_host_from_outside_its_export(self) -> None:
        """A host the guest kept from apply reaches the host through no export."""
        if self.kind != "process":
            self.skipTest("only the process transport reaches the host outside an export")
        counter = await self.start(self.root, {"initial": 5})
        self.assertEqual(counter.call("detach", None), counter.value())


class ProcessProtocolTests(unittest.TestCase):
    """Drive an exported Python guest by hand: protocol 1, and kardia-guest/3 after hello."""

    def setUp(self) -> None:
        """Export the counter guest and start it with piped stdio."""
        self.temp = tempfile.TemporaryDirectory()
        path = Path(self.temp.name) / "counter"
        export_process(Path(__file__).with_name("counter.py"), "Counter", path)
        self.child = subprocess.Popen(
            [sys.executable, str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        assert self.child.stdin is not None and self.child.stdout is not None
        self.stdin, self.stdout = self.child.stdin, self.child.stdout

    def tearDown(self) -> None:
        """Reap the guest and remove its artifact."""
        self.stdin.close()
        self.child.wait(10)
        self.stdout.close()
        self.temp.cleanup()

    def send(self, message: JsonValue) -> None:
        """Write one protocol line."""
        self.stdin.write(json.dumps(message).encode() + b"\n")
        self.stdin.flush()

    def receive(self) -> JsonValue:
        """Read one protocol line."""
        return json.loads(self.stdout.readline())

    def test_serves_protocol_1_to_a_host_that_offers_nothing_else(self) -> None:
        """Exports without ids get answers without ids."""
        self.send({"export": "apply", "input": {"config": {"initial": 2}, "imports": {}}})
        provide = self.receive()
        assert isinstance(provide, dict)
        self.assertEqual(provide["call"], "provide")
        self.assertNotIn("id", provide)
        self.send({"result": None})
        self.assertEqual(
            self.receive(), {"call": "log", "level": 2, "text": "Python guest applied 你好"}
        )
        self.assertEqual(self.receive(), {"done": 0})
        self.send({"export": "call", "input": {"key": "counter", "method": "increment", "args": 1}})
        self.assertEqual(self.receive(), {"output": "3"})
        self.assertEqual(self.receive(), {"done": 0})

    def test_speaks_kardia_guest_3_after_the_handshake(self) -> None:
        """Ready, ids and seqs, pings during a call, cancellation, events and a kept host."""
        self.send({"export": "hello", "input": {"protocol": "kardia-guest/3"}})
        self.assertEqual(self.receive(), {"ready": "kardia-guest/3"})
        self.send({"id": 1, "export": "apply", "input": {"config": None, "imports": {}}})
        provide = self.receive()
        assert isinstance(provide, dict)
        self.assertEqual((provide["id"], provide["call"], provide["seq"]), (1, "provide", 0))
        self.send({"seq": 0, "result": None})
        self.assertEqual(
            self.receive(),
            {"call": "log", "level": 2, "text": "Python guest applied 你好", "id": 1},
        )
        self.assertEqual(self.receive(), {"done": 0, "id": 1})
        self.send(
            {
                "id": 2,
                "export": "call",
                "input": {"key": "counter", "method": "sleep", "args": 10_000},
            }
        )
        self.send({"ping": 7})
        self.assertEqual(self.receive(), {"pong": 7})
        self.send({"cancel": 2})
        self.assertEqual(self.receive(), {"output": '"cancelled"', "id": 2})
        self.assertEqual(self.receive(), {"done": 0, "id": 2})
        # an event reaches the guest between exports; the host it comes with reaches the host
        self.send({"event": "settings", "payload": {"theme": "dark"}})
        view = self.receive()
        assert isinstance(view, dict)
        self.assertEqual((view["call"], view["key"], view.get("id")), ("view", "counter", None))
        self.send({"seq": view["seq"], "result": {"initial": None, "imports": {}}})
        self.send(
            {
                "id": 3,
                "export": "call",
                "input": {"key": "counter", "method": "events", "args": None},
            }
        )
        output = self.receive()
        assert isinstance(output, dict) and isinstance(output["output"], str)
        self.assertEqual(
            json.loads(output["output"]),
            [
                [
                    "settings",
                    {"payload": {"theme": "dark"}, "seen": {"initial": None, "imports": {}}},
                ]
            ],
        )
        self.assertEqual(self.receive(), {"done": 0, "id": 3})
        # a host the guest kept from apply reaches the host outside any export
        self.send(
            {
                "id": 4,
                "export": "call",
                "input": {"key": "counter", "method": "detach", "args": None},
            }
        )
        view = self.receive()
        assert isinstance(view, dict)
        self.assertEqual(view["call"], "view")
        self.send({"seq": view["seq"], "result": {"initial": None, "imports": {}}})
        output = self.receive()
        assert isinstance(output, dict) and isinstance(output["output"], str)
        self.assertEqual(json.loads(output["output"]), {"initial": None, "imports": {}})
        self.assertEqual(self.receive(), {"done": 0, "id": 4})

    def test_answers_a_handshake_it_does_not_know_as_protocol_1(self) -> None:
        """The guest names its own version whatever the host offered; the host serves it."""
        self.send({"export": "hello", "input": {"protocol": "kardia-guest/9"}})
        self.assertEqual(self.receive(), {"ready": "kardia-guest/3"})
        self.send({"id": 1, "export": "dispose", "input": None})
        self.assertEqual(self.receive(), {"done": 0, "id": 1})
