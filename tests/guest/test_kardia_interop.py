"""Load a plugin built by this SDK with kardia's own loader, hot reload included."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any

from pykardia import Context
from pykardia.guest.export import export_dylib, export_process
from pykardia.hmr import GuestService, ModuleGraph, ProcessSource

KARDIA = os.environ.get("PYKARDIA_KARDIA", "")
"""The kardia checkout whose example runs the guests, from PYKARDIA_KARDIA."""
RUN_GUEST = "run_guest"
"""The example's name in kardia-hmr: it loads a guest and prints what it did."""


def run_guest(*arguments: str) -> dict[str, Any]:
    """Run kardia's example over a built guest and return its JSON report."""
    binary = Path(KARDIA) / "target" / "debug" / "examples" / RUN_GUEST
    process = subprocess.run([str(binary), *arguments], capture_output=True, text=True, timeout=300)
    if process.returncode:
        raise AssertionError(
            f"kardia exited {process.returncode}: {process.stderr}\n{process.stdout}"
        )
    report = json.loads(process.stdout.strip().splitlines()[-1])
    if not isinstance(report, dict):
        raise AssertionError(f"not a report: {process.stdout!r}")
    return report


class BuildOnce:
    """Build kardia's example for the whole class, and the guest once."""

    build: tempfile.TemporaryDirectory[str]
    guest: Path

    @classmethod
    def setUpClass(cls) -> None:
        """Compile kardia's example, then export the fixture guest for it."""
        if not KARDIA:
            raise unittest.SkipTest("set PYKARDIA_KARDIA to a kardia checkout")
        if not (Path(KARDIA) / "Cargo.toml").is_file():
            raise unittest.SkipTest(f"{KARDIA} is not a kardia checkout")
        subprocess.run(
            ["cargo", "build", "--quiet", "-p", "kardia-hmr", "--example", RUN_GUEST],
            cwd=KARDIA,
            check=True,
        )
        cls.build = tempfile.TemporaryDirectory()
        cls.guest = Path(cls.build.name) / "counter"
        export_process(Path(__file__).with_name("counter.py"), "Counter", cls.guest)
        cls.guest.chmod(cls.guest.stat().st_mode | 0o111)

    @classmethod
    def tearDownClass(cls) -> None:
        """Remove the exported guest."""
        cls.build.cleanup()


class KardiaInteropTests(BuildOnce, unittest.TestCase):
    """Drive kardia's loader and HMR against a plugin this SDK built."""

    def test_kardia_loads_a_plugin_this_sdk_built(self) -> None:
        """Its view, calls, errors and logs arrive through kardia's own loader."""
        report = run_guest(
            str(self.guest),
            "--provides",
            "counter",
            "--config",
            json.dumps({"initial": 5}),
            "--call",
            "increment",
            "3",
            "--call",
            "increment",
            "1",
            "--call",
            "nope",
            "null",
        )
        self.assertEqual(report["view"], {"initial": 5, "imports": {}})
        self.assertEqual(report["protocol"], 3, "kardia serves the newest version the guest speaks")
        self.assertEqual(
            report["steps"],
            [
                {"method": "increment", "result": {"ok": 8}},
                {"method": "increment", "result": {"ok": 9}},
                {"method": "nope", "result": {"error": "counter has no method nope"}},
            ],
        )
        self.assertIn("Python guest applied 你好", report["logs"])

    def test_kardia_reports_a_guest_error_without_failing_the_instance(self) -> None:
        """An error the guest raises stays an error of that call."""
        report = run_guest(
            str(self.guest),
            "--provides",
            "counter",
            "--call",
            "fail",
            "null",
            "--call",
            "increment",
            "1",
        )
        self.assertEqual(
            report["steps"][0], {"method": "fail", "result": {"error": "counter refuses"}}
        )
        self.assertEqual(report["steps"][1], {"method": "increment", "result": {"ok": 1}})

    def test_kardia_runs_the_guest_as_a_dynamic_library(self) -> None:
        """Load the CFFI guest with the Rust loader's dynamic library transport."""
        library = Path(self.build.name) / "counter.so"
        export_dylib(Path(__file__).with_name("counter.py"), "Counter", library)
        library.chmod(0o644)
        report = run_guest(str(library), "--provides", "counter", "--call", "increment", "4")
        self.assertEqual(report["steps"], [{"method": "increment", "result": {"ok": 4}}])

    def test_kardia_runs_the_guest_as_a_wasm_module(self) -> None:
        """The same source, linked for WASI, loads through kardia's WASM backend."""
        toolchain = {
            name: os.environ.get(name)
            for name in ("PYKARDIA_PYTHON_SOURCE", "PYKARDIA_PYTHON_BUILD", "PYKARDIA_WASI_SDK")
        }
        if not all(toolchain.values()):
            self.skipTest("requires the CPython WASI build and WASI SDK")
        from pykardia.guest.wasm_build import export_wasm

        wasm = Path(self.build.name) / "counter.wasm"
        export_wasm(
            Path(__file__).with_name("counter.py"),
            "Counter",
            wasm,
            Path(toolchain["PYKARDIA_PYTHON_SOURCE"] or ""),
            Path(toolchain["PYKARDIA_PYTHON_BUILD"] or ""),
            Path(toolchain["PYKARDIA_WASI_SDK"] or ""),
            (),
        )
        report = run_guest(
            str(wasm),
            "--provides",
            "counter",
            "--config",
            json.dumps({"initial": 2}),
            "--call",
            "increment",
            "4",
        )
        assert isinstance(report, dict)
        self.assertEqual(report["view"], {"initial": 2, "imports": {}})
        self.assertEqual(report["steps"], [{"method": "increment", "result": {"ok": 6}}])


class KardiaReloadTests(BuildOnce, unittest.TestCase):
    """Replace the plugin with kardia's HMR watching it."""

    def test_kardia_reloads_a_replaced_plugin(self) -> None:
        """A replaced plugin runs afresh, and kardia reports the old one disposed."""
        with tempfile.TemporaryDirectory() as directory:
            build = Path(directory)
            first = build / "counter"
            export_process(Path(__file__).with_name("counter.py"), "Counter", first)
            first.chmod(first.stat().st_mode | 0o111)
            second = build / "replacement"
            source = (Path(__file__).with_name("counter.py")).read_text()
            second_source = build / "counter_v2.py"
            second_source.write_text(
                source.replace('"Python guest applied 你好"', '"Python guest applied v2"')
            )
            export_process(second_source, "Counter", second)
            report = run_guest(
                str(first),
                "--provides",
                "counter",
                "--call",
                "increment",
                "1",
                "--replace",
                str(second),
                "--call",
                "increment",
                "1",
            )
            self.assertEqual(report["steps"][0], {"method": "increment", "result": {"ok": 1}})
            self.assertEqual(report["steps"][1], {"replace": 1}, "one fiber reloaded")
            # a fresh instance: the counter starts over, and it runs the new code
            self.assertEqual(report["steps"][2], {"method": "increment", "result": {"ok": 1}})
            self.assertIn("Python guest disposed", report["logs"])
            self.assertIn("Python guest applied v2", report["logs"])


@unittest.skipUnless(KARDIA, "set PYKARDIA_KARDIA to a kardia checkout")
class RustSdkInteropTests(unittest.IsolatedAsyncioTestCase):
    """Drive the current Rust SDK's own executable through the Python host."""

    async def test_rust_guest_in_python_host(self) -> None:
        """Read upstream metadata and invoke its real v3 echo service."""
        subprocess.run(
            ["cargo", "build", "--quiet", "-p", "kardia-guest", "--example", "process_guest"],
            cwd=KARDIA,
            check=True,
        )
        guest = Path(KARDIA).resolve() / "target/debug/examples/process_guest"
        definition = ModuleGraph(ProcessSource()).import_(str(guest)).plugin_def
        assert definition is not None
        ctx = Context()
        try:
            await ctx.plugin_def(definition, {"language": "rust"}).settled()
            echo = ctx.get_as("echo", GuestService).arc()
            self.assertEqual(echo.value(), {"config": {"language": "rust"}})
            self.assertEqual(await echo.call_async("detach", None), echo.value())
        finally:
            await ctx.fiber().dispose()
