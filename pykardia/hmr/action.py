"""Lifecycle-owned host actions and the event loop serving guest callbacks."""

import asyncio
import threading
from collections.abc import Callable, Coroutine
from concurrent.futures import Future
from dataclasses import dataclass
from typing import TypeVar

from pykardia.core.context import Context
from pykardia.core.effect import EffectHandle
from pykardia.core.value import JsonValue

T = TypeVar("T")


class HostAction:
    """Implement a synchronous or asynchronous method callable by a guest."""

    def call(self, method: str, args: JsonValue) -> JsonValue:
        """Answer a synchronous invocation."""
        raise NotImplementedError(method)

    async def call_async(self, method: str, args: JsonValue) -> JsonValue:
        """Run a synchronous action off the protocol and callback event loops."""
        return await asyncio.to_thread(self.call, method, args)


@dataclass
class Registered:
    """Erase the implementation type for checked lookup by a declared key."""

    action: HostAction


def register_action(ctx: Context, key: str, action: HostAction) -> EffectHandle:
    """Expose an action for the lifetime of the registering plugin."""
    return ctx.provide_as(key, Registered(action))


class ActionLoop:
    """Drive host callbacks while the caller and the protocol reader continue independently."""

    def __init__(self) -> None:
        """Start a dedicated event loop for this instance's host callbacks."""
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.run, name="guest-actions", daemon=True)
        self.thread.start()

    def run(self) -> None:
        """Finish cancelled host operations before releasing the loop."""
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_forever()
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        finally:
            self.loop.close()

    def submit(self, callback: Callable[[], Coroutine[object, object, T]]) -> Future[T]:
        """Submit a coroutine and return its cancellable cross-thread completion."""
        return asyncio.run_coroutine_threadsafe(callback(), self.loop)

    def close(self) -> None:
        """Stop the loop after previously submitted operations have been scheduled."""
        self.loop.call_soon_threadsafe(self.loop.stop)
