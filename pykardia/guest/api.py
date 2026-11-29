# SPDX-License-Identifier: MIT OR Apache-2.0
"""Guest implementation interface and synchronous host operations."""

from __future__ import annotations

import contextlib
from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import IntEnum
from typing import Generic, TypeVar

from typing_extensions import Self, TypeForm

from pykardia.core.value import JsonValue
from pykardia.guest.meta import Meta

C = TypeVar("C")


class Error(Exception):
    """A guest error whose message is sent to the host unchanged."""

    @classmethod
    def msg(cls, message: object) -> Error:
        """Create a guest error from a displayable value."""
        return cls(str(message))

    def message(self) -> str:
        """Return the protocol error text."""
        return str(self)


class Level(IntEnum):
    """Guest log levels encoded by the original integer ABI."""

    Error = 0
    Warn = 1
    Info = 2
    Debug = 3


@dataclass
class Request:
    """A service method request received by one guest instance."""

    key: str
    method: str
    args: JsonValue


class Cancellation:
    """The running export (0: none) and whether its host cancelled it; one per thread.

    A WASM guest runs one export at a time and has no threading module, so its
    cancellation lives in a single slot there; a process guest keeps one per thread.
    """

    def __init__(self) -> None:
        """Start with no export running and none cancelled."""
        self.cancelled: set[int] = set()
        self.current = 0
        self.threads = None
        self.lock: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
        try:
            import threading
        except ImportError:
            return
        self.threads = threading.local()
        self.lock = threading.Lock()

    def begin(self, identity: int) -> None:
        """Run export ``identity`` on this thread, not cancelled yet."""
        if self.threads is None:
            self.current = identity
            return
        self.threads.identity = identity

    def end(self) -> None:
        """Leave the export of this thread."""
        if self.threads is None:
            self.current = 0
            return
        identity = self.threads.identity
        with self.lock:
            self.cancelled.discard(identity)
        self.threads.identity = 0

    def cancel(self, identity: int) -> None:
        """Cancel export ``identity``; its thread sees it on its next check."""
        with self.lock:
            self.cancelled.add(identity)

    def is_cancelled(self) -> bool:
        """Report whether the export running on this thread was cancelled."""
        identity = self.current if self.threads is None else getattr(self.threads, "identity", 0)
        return identity != 0 and identity in self.cancelled


CANCELLATION = Cancellation()


class Host(ABC):
    """Synchronous host calls available while a guest export is running.

    Under ``kardia-guest/3`` a host the guest keeps (``detached()``) reaches the host
    from any thread at any time while the instance runs, between exports too.
    """

    def detached(self) -> Host:
        """Return a host that reaches the host outside of any export.

        The WASM and dylib backends, and a process guest under version 1, have no
        channel there: a call through the returned host fails.
        """
        return self

    def is_detached(self) -> bool:
        """Report whether ``detached()`` reaches the host outside an export."""
        return False

    def cancelled(self) -> bool:
        """Report whether the host cancelled the running export, so a long call may stop.

        Only a process guest served under ``kardia-guest/3`` is told; elsewhere this is False.
        """
        return CANCELLATION.is_cancelled()

    @abstractmethod
    def log(self, level: Level, text: str) -> None:
        """Send a log message without writing to the protocol's stdout."""

    @abstractmethod
    def provide(self, key: str, value: JsonValue) -> None:
        """Provide a service whose method calls are routed to this guest instance."""

    @abstractmethod
    def view(self, key: str) -> JsonValue:
        """Read a JSON view allowed by the plugin's declared injection and context."""

    @abstractmethod
    def invoke(self, key: str, method: str, args: JsonValue) -> JsonValue:
        """Call another guest service synchronously through its actual host binding."""


class Guest(Generic[C], ABC):
    """Implement one plugin instance, with a typed configuration and static module metadata.

    ``call`` and ``event`` take the instance by its shared reference: under ``kardia-guest/3``
    they may run at the same time on threads of their own, so state they share goes behind
    a lock. ``apply`` and ``dispose`` run alone.
    """

    Config: TypeForm[C]

    @staticmethod
    @abstractmethod
    def meta() -> Meta:
        """Describe the module's exports and static dependencies."""

    @classmethod
    @abstractmethod
    def apply(cls, host: Host, config: C, imports: dict[str, JsonValue]) -> Self:
        """Start a fresh instance using decoded config and dependency JSON values."""

    def call(self, host: Host, request: Request) -> JsonValue:
        """Reject methods by default with the original guest SDK's diagnostic."""
        raise Error(f"{request.key} has no method {request.method}")

    def event(self, host: Host, name: str, payload: JsonValue) -> None:
        """Receive an event the host sent outside of any call, while the instance runs.

        The host's host reaches the host from any thread. A guest that receives no
        event ignores it.
        """
        return None

    def reconfigure(self, host: Host, config: C) -> None:
        """Take a new configuration into this instance, keeping its state.

        The bridge runs this against the instance's lifecycle, never alongside a
        call, so a plain attribute swap is enough. The default refuses, and the
        bridge then restarts the guest the way it did before the export existed.
        """
        raise Error("this guest cannot be reconfigured")

    def dispose(self, host: Host) -> None:
        """Release this guest instance before its transport is closed."""
        return None
