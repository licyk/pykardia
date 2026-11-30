"""Wasmtime modules with per-store limits and checked guest host callbacks."""

from __future__ import annotations

import threading
import time
import weakref

import wasmtime

from pykardia.hmr.guest import Export, GuestHost


class InstanceFailure(Exception):
    """A trap or epoch failure with the same category and message as the native backend."""


_mach_ports = True
_engine_created = False
_engine_lock = threading.Lock()


def set_macos_mach_ports(enabled: bool) -> None:
    """Choose macOS trap handling before constructing the first guest engine."""
    global _mach_ports
    with _engine_lock:
        if _engine_created and _mach_ports != enabled:
            raise ValueError("macos_use_mach_ports cannot change once a WASM engine exists")
        _mach_ports = enabled


class Compiler:
    """Compile files and in-memory guests on a shared engine."""

    def __init__(self, fuel: int | None, memory: int | None, timed: bool) -> None:
        """Create the engine with fuel and deadline instrumentation as requested."""
        self.fuel = fuel
        self.memory = memory
        global _engine_created
        config = wasmtime.Config()
        config.consume_fuel = fuel is not None
        config.epoch_interruption = timed
        with _engine_lock:
            config.macos_use_mach_ports = _mach_ports
            self.engine = wasmtime.Engine(config)
            _engine_created = True
        self.epoch_failure: str | None = None
        if timed:
            threading.Thread(
                target=tick, args=(weakref.ref(self),), name="wasm-epoch", daemon=True
            ).start()

    def compile(self, source: bytes) -> Compiled:
        """Compile WASM bytes or WAT source without instantiating it."""
        return Compiled(self, wasmtime.Module(self.engine, source))


def tick(reference: weakref.ReferenceType[Compiler]) -> None:
    """Advance the epoch until the last guest releases its source."""
    while (source := reference()) is not None:
        try:
            source.engine.increment_epoch()
        except Exception as error:
            source.epoch_failure = str(error)
            return
        del source
        time.sleep(0.01)


class Compiled:
    """A compiled module sharing its engine with all its instances."""

    def __init__(self, compiler: Compiler, module: wasmtime.Module) -> None:
        """Retain the engine and the compiled module."""
        self.compiler = compiler
        self.module = module

    def instantiate(self, host: GuestHost, ticks: int | None) -> Running:
        """Start a store with its initial budget."""
        return Running(self, host, ticks)


class Running:
    """An isolated Wasmtime store with a fresh budget for every export."""

    def __init__(self, guest: Compiled, host: GuestHost, ticks: int | None) -> None:
        """Install the host and enforce limits during instantiation."""
        self.host = host
        self.source = guest.compiler
        self.store = wasmtime.Store(self.source.engine)
        self.linker = wasmtime.Linker(self.source.engine)
        try:
            define(self.linker, host)
            memory_limit = self.source.memory
            if memory_limit is not None:
                self.store.set_limits(memory_size=memory_limit)
            self.budget(ticks)
            self.instance = self.linker.instantiate(self.store, guest.module)
        except wasmtime.Trap as error:
            self.close()
            raise self.failure(error) from error
        except Exception:
            self.close()
            raise

    def budget(self, ticks: int | None) -> None:
        """Reset the current invocation's limits."""
        if self.source.fuel is not None:
            self.store.set_fuel(self.source.fuel)
        if ticks is not None:
            if self.source.epoch_failure is not None:
                raise InstanceFailure("Panicked", self.source.epoch_failure)
            self.store.set_epoch_deadline(ticks)

    def failure(self, error: wasmtime.Trap) -> InstanceFailure:
        """Translate the binding's trap code and keep its diagnostic."""
        code = error.trap_code
        if code is wasmtime.TrapCode.OUT_OF_FUEL:
            kind = "OutOfFuel"
        elif code is wasmtime.TrapCode.INTERRUPT:
            kind = "Timeout"
        else:
            kind = "Trap"
        return InstanceFailure(kind, str(error).replace("\n\nCaused by:\n    ", ": ").rstrip("\n"))

    def call(self, name: str, length: int, ticks: int | None) -> int:
        """Execute one guest export under a fresh budget."""
        self.budget(ticks)
        export = Export(name)
        exports = self.instance.exports(self.store)
        name = f"kardia_{export.value}"
        function = exports.get(name)
        if not isinstance(function, wasmtime.Func):
            # a guest without the kardia_* name for this export
            name = f"cordis_{export.value}"
            function = exports.get(name)
        if not isinstance(function, wasmtime.Func):
            if export is Export.DISPOSE:
                return 0
            raise ValueError(f"failed to find function export `{name}`")
        signature = function.type(self.store)
        params = (
            [wasmtime.ValType.i32()]
            if export in (Export.APPLY, Export.RECONFIGURE, Export.CALL)
            else []
        )
        results = [] if export is Export.DISPOSE else [wasmtime.ValType.i32()]
        for field, expected, actual in (
            ("parameters", params, signature.params),
            ("results", results, signature.results),
        ):
            if expected == actual:
                continue
            if len(expected) != len(actual):
                detail = f"expected {len(expected)} types, found {len(actual)}"
            else:
                want, got = next(
                    (want, got) for want, got in zip(expected, actual, strict=True) if want != got
                )
                detail = f"type mismatch: expected {want}, found {got}"
            prefix = (
                ""
                if export is Export.DISPOSE
                else (f"failed to convert function `{name}` to given type: ")
            )
            raise ValueError(f"{prefix}type mismatch with {field}: {detail}")
        try:
            if params:
                return function(self.store, length)
            result = function(self.store)
            return 0 if export is Export.DISPOSE else result
        except wasmtime.Trap as error:
            raise self.failure(error) from error

    def close(self) -> None:
        """Release this instance's store memory and callback table after its last call."""
        self.store.close()
        self.linker.close()


def define(linker: wasmtime.Linker, host: GuestHost) -> None:
    """Bind the six guest imports under both modules, kardia and cordis, without WASI."""

    def read(caller: wasmtime.Caller, ptr: int) -> None:
        """Copy the current host message into a checked guest memory range."""
        mem = memory(caller)
        start = ptr & 0xFFFFFFFF
        if start + len(host.message) > mem.data_len(caller):
            raise wasmtime.Trap("guest memory access out of bounds")
        if host.message:
            mem.write(caller, host.message, start)

    def write(caller: wasmtime.Caller, ptr: int, length: int) -> None:
        """Copy the checked guest output buffer into the host result."""
        host.write(bytes_at(caller, ptr, length))

    def log(caller: wasmtime.Caller, level: int, ptr: int, length: int) -> None:
        """Forward a checked UTF-8 guest log buffer through the bridge."""
        host.log_raw(level, bytes_at(caller, ptr, length))

    def provide(caller: wasmtime.Caller, key: int, key_len: int, value: int, value_len: int) -> int:
        """Decode pointer slices before providing the guest's service."""
        return host.provide_raw(bytes_at(caller, key, key_len), bytes_at(caller, value, value_len))

    def view(caller: wasmtime.Caller, key: int, key_len: int) -> int:
        """Read a checked guest key and return the host reply byte length."""
        return host.view_raw(bytes_at(caller, key, key_len))

    def invoke(
        caller: wasmtime.Caller,
        key: int,
        key_len: int,
        method: int,
        method_len: int,
        args: int,
        args_len: int,
    ) -> int:
        """Resolve all ABI slices before entering another guest instance."""
        return host.invoke_raw(
            bytes_at(caller, key, key_len),
            bytes_at(caller, method, method_len),
            bytes_at(caller, args, args_len),
        )

    i32 = wasmtime.ValType.i32()
    for module in ("kardia", "cordis"):
        linker.define_func(module, "read", wasmtime.FuncType([i32], []), read, access_caller=True)
        linker.define_func(
            module, "write", wasmtime.FuncType([i32, i32], []), write, access_caller=True
        )
        linker.define_func(
            module, "log", wasmtime.FuncType([i32, i32, i32], []), log, access_caller=True
        )
        linker.define_func(
            module, "provide", wasmtime.FuncType([i32] * 4, [i32]), provide, access_caller=True
        )
        linker.define_func(
            module, "view", wasmtime.FuncType([i32, i32], [i32]), view, access_caller=True
        )
        linker.define_func(
            module, "invoke", wasmtime.FuncType([i32] * 6, [i32]), invoke, access_caller=True
        )


def memory(caller: wasmtime.Caller) -> wasmtime.Memory:
    """Require the guest's exported linear memory for an ABI buffer operation."""
    exported = caller.get("memory")
    if not isinstance(exported, wasmtime.Memory):
        raise wasmtime.Trap("the guest exports no memory")
    return exported


def bytes_at(caller: wasmtime.Caller, ptr: int, length: int) -> bytes:
    """Read an unsigned pointer/length slice, rejecting bounds before Wasmtime's clamping API."""
    mem = memory(caller)
    start, length = ptr & 0xFFFFFFFF, length & 0xFFFFFFFF
    if start + length > mem.data_len(caller):
        raise wasmtime.Trap("guest memory access out of bounds")
    return bytes(mem.read(caller, start, start + length))
