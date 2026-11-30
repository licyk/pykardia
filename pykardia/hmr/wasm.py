"""Wasmtime modules with per-store limits and checked guest host callbacks."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass
from importlib import import_module
from importlib.metadata import PackageNotFoundError, distribution
from importlib.util import find_spec
from pathlib import Path
from types import ModuleType
from typing import Protocol

from pykardia.core.plugin import PluginDef
from pykardia.hmr.failure import GuestFailure, GuestFailureKind
from pykardia.hmr.graph import ModuleCode, ModuleSource
from pykardia.hmr.guest import (
    CallControl,
    Export,
    GuestCode,
    GuestHost,
    GuestInstance,
    GuestMeta,
    guest_module,
    guest_plugin,
)


@dataclass(frozen=True)
class WasmLimits:
    """Optional fuel per export, deadline in seconds, and linear memory limit in bytes."""

    fuel: int | None = None
    timeout: float | None = None
    memory: int | None = None


def _backend() -> ModuleType:
    """Use the native distribution when present, including reporting broken installations."""
    name = "pykardia_wasm_native"
    if find_spec(name) is None:
        try:
            distribution("pykardia-wasm-native")
        except PackageNotFoundError:
            return import_module("pykardia.hmr._wasm_python")
    try:
        return import_module(name)
    except (ImportError, OSError) as error:
        raise ImportError(f"Installed pykardia-wasm-native could not load: {error}") from error


_backend_module = _backend()


def set_macos_mach_ports(enabled: bool) -> None:
    """Choose macOS trap handling before constructing the first guest engine."""
    _backend_module.set_macos_mach_ports(enabled)


class WasmSource(ModuleSource):
    """Compile files and in-memory guests on a shared engine."""

    def __init__(self, limits: WasmLimits = WasmLimits()) -> None:
        """Create an engine with the requested limits."""
        self.limits = limits
        self.compiler = _backend_module.Compiler(
            limits.fuel, limits.memory, limits.timeout is not None
        )

    def guest(self, source: bytes | str) -> WasmGuest:
        """Compile WASM bytes or WAT source without instantiating it."""
        compiled = self.compiler.compile(source.encode() if isinstance(source, str) else source)
        return WasmGuest(compiled, self.limits)

    def load(self, id: str) -> ModuleCode:
        """Read the source file and resolve its module metadata."""
        return self.guest(Path(id).read_bytes()).module(id)


class Compiled(Protocol):
    """A module ready to instantiate using either engine."""

    def instantiate(self, host: GuestHost, ticks: int | None) -> Running:
        """Start a fresh guest instance."""


class Running(Protocol):
    """The store and exports of one guest instance."""

    def call(self, export: str, length: int, ticks: int | None) -> int:
        """Invoke the export on its current ABI buffers."""


class WasmGuest(GuestCode):
    """A compiled guest that creates an isolated store for each plugin instance."""

    def __init__(self, compiled: Compiled, limits: WasmLimits) -> None:
        """Retain the compiled module and its per-export budget."""
        self.limits = limits
        self.compiled = compiled

    @classmethod
    def new(cls, source: bytes | str, limits: WasmLimits = WasmLimits()) -> WasmGuest:
        """Compile a standalone guest on a fresh engine."""
        return WasmSource(limits).guest(source)

    def module(self, id: str) -> ModuleCode:
        """Read metadata from a separate instance and expose the guest as a module."""
        return guest_module(id, self)

    def plugin(self, meta: GuestMeta) -> PluginDef:
        """Build a plugin with caller-supplied metadata, checking it on first apply."""
        return guest_plugin(self, meta)

    def instantiate(self, host: GuestHost) -> WasmInstance:
        """Create a limited store before running the guest's start function."""
        return WasmInstance(self, host)


class WasmInstance(GuestInstance):
    """Serialize access to the store and ABI buffers and retain terminal failures."""

    def __init__(self, guest: WasmGuest, host: GuestHost) -> None:
        """Run the start function under the instance's budget."""
        self.host = host
        self.lock = threading.Lock()
        self.stopped: GuestFailure | None = None
        self.timeout = guest.limits.timeout
        try:
            self.running = guest.compiled.instantiate(host, self.ticks(CallControl()))
        except _backend_module.InstanceFailure as error:
            kind, reason = error.args
            raise GuestFailure(GuestFailureKind(kind), reason) from error

    def ticks(self, control: CallControl) -> int | None:
        """Round the earlier of the instance and call deadlines up to the next tick."""
        if self.timeout is None:
            return None
        deadline = control.deadline()
        delay = self.timeout if deadline is None else min(self.timeout, deadline - time.monotonic())
        return max(1, math.ceil(delay / 0.01))

    def call(self, export: Export, input: bytes, control: CallControl) -> bytes:
        """Invoke a guest export with fresh fuel and deadline."""
        with self.lock:
            if self.stopped is not None:
                raise self.stopped
            self.host.begin(input)
            try:
                status = self.running.call(export.value, len(input), self.ticks(control))
            except _backend_module.InstanceFailure as error:
                kind, reason = error.args
                failure = GuestFailure(GuestFailureKind(kind), reason)
                if failure.kind in (GuestFailureKind.OutOfFuel, GuestFailureKind.Timeout):
                    self.stopped = GuestFailure(failure.kind, f"the guest was stopped: {reason}")
                raise failure from error
            return self.host.finish(status)

    def close(self) -> None:
        """Release the store and its Python callbacks."""
        self.host.close_actions()
        del self.running
