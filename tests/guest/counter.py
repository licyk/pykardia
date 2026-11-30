"""A typed Python guest used unchanged by every exported transport."""

import contextlib
import time
from dataclasses import dataclass

from typing_extensions import Self

from pykardia.guest import Error, Guest, Host, JsonValue, Level, Meta, Request, serve


def _lock() -> contextlib.AbstractContextManager[object]:
    """Return a lock where threads exist, and a no-op guard where they do not."""
    try:
        import threading
    except ImportError:
        return contextlib.nullcontext()
    return threading.Lock()


@dataclass
class CounterConfig:
    """Initial per-instance state, with defaults used for null guest config."""

    initial: int = 0


class Counter(Guest[CounterConfig]):
    """A per-fiber counter exposing all guest SDK host callback operations."""

    Config = CounterConfig

    def __init__(self, count: int) -> None:
        """Retain this instance's mutable counter and the events it received."""
        self.count = count
        # a no-op on the single-threaded WASM transport; a real lock elsewhere
        self.lock: contextlib.AbstractContextManager[object] = _lock()
        self.events: list[tuple[str, JsonValue]] = []
        self.detached: Host | None = None

    @staticmethod
    def meta() -> Meta:
        """Declare one counter plugin and its provided service."""
        return Meta.plugin("python-counter").provide("counter")

    @classmethod
    def apply(cls, host: Host, config: CounterConfig, imports: dict[str, JsonValue]) -> Self:
        """Provide the initial view, log application and create independent mutable state."""
        host.provide("counter", {"initial": config.initial, "imports": imports})
        host.log(Level.Info, "Python guest applied 你好")
        guest = cls(config.initial)
        guest.detached = host.detached()
        return guest

    def call(self, host: Host, request: Request) -> JsonValue:
        """Handle counter updates, host forwarding and explicit error/print cases."""
        if request.method == "increment":
            assert isinstance(request.args, int)
            with self.lock:
                self.count += request.args
                return self.count
        if request.method == "events":
            with self.lock:
                return [[name, payload] for name, payload in self.events]
        if request.method == "detach":
            # the host kept from apply reaches the host outside any export
            assert self.detached is not None
            try:
                return self.detached.view("counter")
            except Error as error:
                return str(error)
        if request.method == "view":
            assert isinstance(request.args, str)
            return host.view(request.args)
        if request.method == "invoke":
            assert isinstance(request.args, dict)
            key, method = request.args["key"], request.args["method"]
            assert isinstance(key, str) and isinstance(method, str)
            return host.invoke(key, method, request.args.get("args"))
        if request.method == "fail":
            raise Error("counter refuses")
        if request.method == "raise":
            raise ValueError("Python exception 你好")
        if request.method == "exit":
            raise SystemExit("guest requested exit")
        if request.method == "print":
            print("application output 你好")
            return self.count
        if request.method == "sleep":
            assert isinstance(request.args, int)
            until = time.monotonic() + request.args / 1000
            while time.monotonic() < until:
                if host.cancelled():
                    return "cancelled"
                time.sleep(0.005)
            return "slept"
        return super().call(host, request)

    def reconfigure(self, host: Host, config: CounterConfig) -> None:
        """Add a positive configuration to retained state and refuse negative values."""
        if config.initial < 0:
            raise Error("restart required")
        self.count += config.initial

    def dispose(self, host: Host) -> None:
        """Report release through the original host logging ABI."""
        host.log(Level.Info, "Python guest disposed")

    def event(self, host: Host, name: str, payload: JsonValue) -> None:
        """Record the event with what the host's view of this counter was when it arrived."""
        try:
            seen = host.view("counter")
        except Error as error:
            seen = str(error)
        with self.lock:
            self.events.append((name, {"payload": payload, "seen": seen}))


if __name__ == "__main__":
    serve(Counter)


class Proxy(Counter):
    """Forward real calls to another guest while exposing imported dependency data."""

    @staticmethod
    def meta() -> Meta:
        """Declare both external services and one static value dependency."""
        return (
            Meta.plugin("python-proxy")
            .inject("counter")
            .inject("nothing")
            .provide("proxy")
            .dep("data")
        )

    @classmethod
    def apply(cls, host: Host, config: CounterConfig, imports: dict[str, JsonValue]) -> Self:
        """Invoke the existing counter during apply and publish the actual imported values."""
        host.invoke("counter", "increment", config.initial)
        host.provide("proxy", {"imports": imports})
        return cls(0)
