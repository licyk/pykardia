# SPDX-License-Identifier: MIT OR Apache-2.0
"""Python guest SDK process adapter: JSON lines on stdin/stdout, version 1 or kardia-guest/3."""

from __future__ import annotations

import contextlib
import itertools
import sys
import time
import types
from typing import TYPE_CHECKING, BinaryIO, TypeVar, cast

if TYPE_CHECKING:
    import queue

from pykardia.core.json import dumps, loads
from pykardia.core.value import JsonValue
from pykardia.guest.abi import reply_value
from pykardia.guest.api import Error, Guest, Host, Level
from pykardia.guest.runtime import Runtime

C = TypeVar("C")
PROTOCOL = "kardia-guest/3"


class Channel(Host):
    """Synchronous host callbacks over one process's dedicated protocol streams.

    Under ``kardia-guest/3`` every host call goes out under a ``seq`` of its own and
    waits for its own reply, so calls of the instance may overlap and a host kept past
    its export reaches the host from any thread.
    """

    def __init__(self, stdin: BinaryIO, stdout: BinaryIO) -> None:
        """Capture the real pipes before application stdout is redirected to stderr."""
        self.stdin = stdin
        self.stdout = stdout
        self.lock: contextlib.AbstractContextManager[object] = contextlib.nullcontext()
        # imported lazily: a WASM guest embeds this module, and WASI CPython lacks them
        # set by serve() before any thread starts: WASI CPython has no threading to import
        self.threading: types.ModuleType = cast(types.ModuleType, _ABSENT)
        self.queue: queue.Queue[JsonValue] | None = None
        self.id: int | None = None
        self.active: dict[int, bool] = {}
        self.seq = itertools.count()
        self.replies: dict[int, queue.Queue[JsonValue]] = {}
        self.replies_lock: contextlib.AbstractContextManager[object] = contextlib.nullcontext()

    def detached(self) -> Host:
        """Return a host of no export: under version 3 it reaches the host from anywhere."""
        if self.queue is None:
            return _Unreachable()
        return self._shared()

    def _shared(self) -> Channel:
        """Return a channel over the same streams and reply table, of no export."""
        other = Channel(self.stdin, self.stdout)
        other.lock = self.lock
        other.threading = self.threading
        other.replies_lock = self.replies_lock
        other.queue = self.queue
        other.active = self.active
        other.seq = self.seq
        other.replies = self.replies
        return other

    def is_detached(self) -> bool:
        """Report whether the host reaches the host outside an export (version 3)."""
        return self.queue is not None

    def cancelled(self) -> bool:
        """Report cancellation of this export; a detached host has no export ID."""
        with self.replies_lock:
            return self.id is not None and self.active.get(self.id, False)

    def done(self, status: int) -> None:
        """Release the export's cancellation flag before announcing completion."""
        with self.replies_lock:
            if self.id is not None:
                self.active.pop(self.id, None)
        self.send({"done": status})

    def read(self) -> JsonValue:
        """Read one valid JSON line from stdin, raising EOF when it closes or is invalid."""
        line = self.stdin.readline()
        if not line:
            raise EOFError
        try:
            return loads(line)
        except ValueError as error:
            raise EOFError from error

    def receive(self) -> JsonValue:
        """Return the next message for the running export, raising EOF when the host is gone."""
        if self.queue is None:
            return self.read()
        message = self.queue.get()
        if message is EOF:
            raise EOFError
        return message

    def write(self, message: JsonValue) -> None:
        """Write and flush one protocol record through the retained stdout pipe."""
        with self.lock:
            self.stdout.write(dumps(message) + b"\n")
            self.stdout.flush()

    def send(self, message: dict[str, JsonValue]) -> None:
        """Write a message of the running export, with its id under kardia-guest/3."""
        self.write(message if self.id is None else {**message, "id": self.id})

    def log(self, level: Level, text: str) -> None:
        """Send a host log callback without expecting a reply."""
        self.send({"call": "log", "level": int(level), "text": text})

    def provide(self, key: str, value: JsonValue) -> None:
        """Publish one service and consume the host's acknowledgement."""
        self.request({"call": "provide", "key": key, "value": value})

    def view(self, key: str) -> JsonValue:
        """Read the host's service view using the original SDK's empty-null reply behavior."""
        return reply_value(self.request({"call": "view", "key": key}))

    def invoke(self, key: str, method: str, args: JsonValue) -> JsonValue:
        """Invoke another guest and decode the host's callback reply."""
        return reply_value(
            self.request({"call": "invoke", "key": key, "method": method, "args": args})
        )

    def request(self, message: dict[str, JsonValue]) -> bytes:
        """Exchange one callback and preserve the original process SDK's null-to-empty rule."""
        if self.queue is None:
            return self.exchange_v1(message)
        seq = next(self.seq)
        answer: queue.Queue[JsonValue] = _queues().Queue()
        with self.replies_lock:
            self.replies[seq] = answer
        self.send({**message, "seq": seq})
        response = answer.get()
        return self.decode(response)

    def exchange_v1(self, message: dict[str, JsonValue]) -> bytes:
        """Exchange one callback on the export's own thread (version 1)."""
        self.write(message)
        return self.decode(self.receive())

    def decode(self, response: JsonValue) -> bytes:
        """Raise the reply's error, or return its result as bytes (empty for null)."""
        obj = response if isinstance(response, dict) else {}
        if "error" in obj:
            error = obj["error"]
            raise Error(error if isinstance(error, str) else "")
        result = obj.get("result")
        return dumps(result) if result is not None else b""

    def listen(self) -> None:
        """Read stdin for kardia-guest/3: answer pings, record cancellations and replies.

        The rest is queued for the export it belongs to.
        """
        assert self.queue is not None
        try:
            while True:
                message = self.read()
                obj = message if isinstance(message, dict) else {}
                if "ping" in obj:
                    self.write({"pong": obj["ping"]})
                elif (cancel := obj.get("cancel")) is not None and type(cancel) is int:
                    with self.replies_lock:
                        if cancel in self.active:
                            self.active[cancel] = True
                elif (seq := obj.get("seq")) is not None and type(seq) is int:
                    if "result" in obj or "error" in obj:
                        with self.replies_lock:
                            answer = self.replies.pop(seq, None)
                        if answer is not None:
                            answer.put(message)
                else:
                    if type(identity := obj.get("id")) is int:
                        with self.replies_lock:
                            self.active[identity] = False
                    self.queue.put(message)
        except (EOFError, OSError, ValueError):
            self.queue.put(EOF)


class _Absent:
    """A module a guest has not needed yet; WASI CPython has no threading."""


_ABSENT = _Absent()


def _threads() -> types.ModuleType:
    """Import the threading module on first use, outside of WASI."""
    import threading

    return threading


def _queues() -> types.ModuleType:
    """Import the queue module on first use, outside of WASI."""
    import queue

    return queue


EOF: JsonValue = {"__eof__": True}
"""Queued when stdin closes; compared by identity."""


class _Unreachable(Host):
    """The host of a version 1 guest kept past its export: nothing carries a call."""

    def is_detached(self) -> bool:
        """Report that this host reaches the host outside an export."""
        return True

    def _refuse(self) -> Error:
        """Return the error of a call nothing carries."""
        return Error("this guest has no channel to its host outside an export")

    def log(self, level: Level, text: str) -> None:
        """Refuse the call: the host cannot be reached here."""
        raise self._refuse()

    def provide(self, key: str, value: JsonValue) -> None:
        """Refuse the call: the host cannot be reached here."""
        raise self._refuse()

    def view(self, key: str) -> JsonValue:
        """Refuse the call: the host cannot be reached here."""
        raise self._refuse()

    def invoke(self, key: str, method: str, args: JsonValue) -> JsonValue:
        """Refuse the call: the host cannot be reached here."""
        raise self._refuse()


def serve(guest: type[Guest[C]]) -> None:
    """Serve one guest until dispose or EOF, keeping application prints off protocol stdout.

    A host offering kardia-guest/3 gets it: a thread then reads stdin, so pings are answered
    and cancellations recorded while exports run; each ``call`` export runs on a thread of
    its own, so calls of the instance overlap; ``meta``, ``apply`` and ``dispose`` run alone
    after the calls in flight; an event the host sends is delivered as it comes. Any other
    host is served protocol version 1.
    """
    # A v3 listener may still be reading at shutdown. Its private buffer keeps the
    # interpreter free to finalize sys.stdin after the final dispose response.
    channel = Channel(open(sys.stdin.fileno(), "rb", closefd=False), sys.stdout.buffer)
    runtime = Runtime(guest)
    with contextlib.redirect_stdout(sys.stderr):
        try:
            first: JsonValue = channel.read()
        except EOFError:
            return
        obj = first if isinstance(first, dict) else {}
        input = obj.get("input")
        # the host offers the version a kardia-guest 0.2 guest knows; a guest answers
        # with the newest version it speaks, and the host serves that
        if obj.get("export") == "hello" and isinstance(input, dict):
            channel.threading = _threads()
            channel.lock = channel.threading.Lock()
            channel.queue = _queues().Queue()
            channel.replies_lock = channel.threading.Lock()
            channel.threading.Thread(target=channel.listen, daemon=True).start()
            channel.write({"ready": PROTOCOL})
            return serve_v3(guest, runtime, channel)
        serve_v1(runtime, channel, first)


def serve_v1(runtime: Runtime[C], channel: Channel, first: JsonValue) -> None:
    """Serve a version 1 host: one export at a time, host calls answered on this thread."""
    request: JsonValue = first
    while True:
        if request is None:
            try:
                request = channel.receive()
            except EOFError:
                return
        obj = request if isinstance(request, dict) else {}
        request = None
        export = obj.get("export")
        export = export if isinstance(export, str) else ""
        value = obj.get("input")
        input_bytes = dumps(value) if value is not None else b""
        status, output = runtime.dispatch(export, channel, input_bytes)
        if output is not None:
            channel.send({"output": output.decode("utf-8", errors="replace")})
        channel.send({"done": status})
        if export == "dispose":
            return


def serve_v3(guest: type[Guest[C]], runtime: Runtime[C], channel: Channel) -> None:
    """Serve kardia-guest/3: calls on threads of their own, events as they come."""
    assert channel.queue is not None
    calls = _Calls()
    try:
        while True:
            request = channel.queue.get()
            if request is EOF:
                return
            obj = request if isinstance(request, dict) else {}
            if "event" in obj:
                deliver_event(runtime, channel, obj)
                continue
            identity = obj.get("id")
            identity = identity if type(identity) is int else 0
            export = obj.get("export")
            export = export if isinstance(export, str) else ""
            value = obj.get("input")
            input_bytes = dumps(value) if value is not None else b""
            if export == "call":
                thread = channel.threading.Thread(
                    target=run_call,
                    args=(runtime, channel, calls, identity, input_bytes),
                    daemon=True,
                )
                calls.enter()
                thread.start()
                continue
            calls.wait()
            channel.id = identity
            status, output = runtime.dispatch(export, channel, input_bytes)
            if output is not None:
                channel.send({"output": output.decode("utf-8", errors="replace")})
            channel.done(status)
            channel.id = None
            if export == "dispose":
                return
    finally:
        calls.wait()


class _Calls:
    """The calls of the instance running on their own threads."""

    def __init__(self) -> None:
        """Start with no call in flight."""
        self.count = 0
        self.lock = _threads().Lock()

    def enter(self) -> None:
        """Count a call that starts."""
        with self.lock:
            self.count += 1

    def leave(self) -> None:
        """Uncount a call that ended."""
        with self.lock:
            self.count -= 1

    def wait(self) -> None:
        """Wait until no call is in flight."""
        while self.count:
            time.sleep(0.001)


def run_call(
    runtime: Runtime[C], channel: Channel, calls: _Calls, identity: int, input_bytes: bytes
) -> None:
    """Run one ``call`` export on its thread and report its end."""
    host = channel._shared()
    host.id = identity
    try:
        status, output = runtime.dispatch("call", host, input_bytes)
        if output is not None:
            host.send({"output": output.decode("utf-8", errors="replace")})
    finally:
        calls.leave()
    host.done(status)


def deliver_event(runtime: Runtime[C], channel: Channel, obj: dict[str, JsonValue]) -> None:
    """Hand an event to the instance; a guest that receives none ignores it."""
    instance = runtime.instance
    if instance is None:
        return
    host = channel.detached()
    name = obj.get("event")
    payload = obj.get("payload")
    try:
        instance.event(host, name if isinstance(name, str) else "", payload)
    except Exception:
        # a panic in an event callback is contained; the host has nothing to report it to
        pass
