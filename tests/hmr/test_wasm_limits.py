"""Exercise real Wasmtime limits, with the same module on both backends."""

import unittest
from importlib.util import find_spec

from pykardia.hmr import (
    CallControl,
    Export,
    GuestFailure,
    GuestFailureKind,
    GuestHost,
    WasmGuest,
    WasmLimits,
)


class WasmLimitsTests(unittest.TestCase):
    """Check machine-readable failures at the execution boundary."""

    def test_refused_memory_growth(self) -> None:
        """Python returns -1 to the guest and the native limiter traps at the instruction."""
        guest = WasmGuest.new(
            '(module (memory 1) (func (export "kardia_meta") (result i32) '
            "i32.const 1 memory.grow i32.const -1 i32.ne memory.size i32.const 1 i32.ne i32.or))",
            WasmLimits(memory=65536),
        )
        instance = guest.instantiate(GuestHost(None, None))
        try:
            if find_spec("pykardia_wasm_native") is None:
                self.assertEqual(instance.call(Export.META, b"", CallControl()), b"")
            else:
                with self.assertRaises(GuestFailure) as caught:
                    instance.call(Export.META, b"", CallControl())
                self.assertEqual(caught.exception.kind, GuestFailureKind.OutOfMemory)
        finally:
            instance.close()

    def test_fuel_and_deadline_stop_subsequent_exports(self) -> None:
        """Exhaustion and interruption retain the cause on later calls."""
        for limits, kind in (
            (WasmLimits(fuel=100), GuestFailureKind.OutOfFuel),
            (WasmLimits(timeout=1), GuestFailureKind.Timeout),
        ):
            with self.subTest(kind=kind):
                guest = WasmGuest.new(
                    '(module (func (export "kardia_meta") (result i32) '
                    "(loop $spin br $spin) i32.const 0))",
                    limits,
                )
                instance = guest.instantiate(GuestHost(None, None))
                try:
                    for _ in range(2):
                        with self.assertRaises(GuestFailure) as caught:
                            instance.call(Export.META, b"", CallControl.timeout(0.03))
                        self.assertEqual(caught.exception.kind, kind)
                finally:
                    instance.close()
