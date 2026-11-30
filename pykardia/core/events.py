"""Typed events, listener records and configuration interception hooks."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Generic, TypeVar, cast

from pykardia.core.error import AggregateError, Panicked
from pykardia.core.key import Key, RealmId
from pykardia.core.status import FiberState
from pykardia.core.value import JsonValue

if TYPE_CHECKING:
    from pykardia.core.context import Context
    from pykardia.core.fiber import Fiber

Output = TypeVar("Output", covariant=True)


class Event(Generic[Output]):
    """An event dispatched by concrete type, with overridable filtering and bail behavior."""

    def on_listener_panic(self, listener: Context, error: Panicked) -> None:
        """Report an unawaited callback failure through its registering fiber."""
        listener.logger().log_error(error)

    def filter(self, listener: Context) -> bool:
        """Deliver to every listener unless the event specializes its scope."""
        return True

    def is_bailed(self, output: object) -> bool:
        """Handle unit/bool/value outputs; optional false can override this per event."""
        return output is not None and output is not False


@dataclass
class PluginInserted(Event[None]):
    """A child fiber has entered the registry."""

    fiber: Fiber


@dataclass
class PluginRemoved(Event[None]):
    """A fiber's instantiation has been retired."""

    fiber: Fiber


@dataclass
class StatusChanged(Event[None]):
    """A fiber changed its observable lifecycle state."""

    fiber: Fiber
    old: FiberState
    new: FiberState


@dataclass
class ServiceChanged(Event[None]):
    """A live binding appeared, disappeared or changed provider availability."""

    key: Key
    realm: RealmId

    def filter(self, listener: Context) -> bool:
        """Deliver only to contexts currently resolving this key to the changed realm."""
        return listener.realm(self.key) == self.realm


@dataclass
class ConfigCommitted(Event[None]):
    """An update is about to replace a fiber's source configuration."""

    fiber: Fiber
    config: JsonValue


@dataclass
class Replaced(Event[None]):
    """A fiber was moved to a replacement plugin definition."""

    fiber: Fiber


@dataclass(eq=False)
class Listener:
    """A registration snapshot whose removed flag remains visible during dispatch."""

    context: Context
    callback: Callable[[Event[object]], object]
    asynchronous: bool = False
    removed: bool = False

    def invoke(self, event: Event[object]) -> object:
        """Attribute callback construction and execution failures to the registration."""
        try:
            result = self.callback(event)
        except Exception as error:
            raise Panicked(str(error), self.context.fiber_id()) from error
        if self.asynchronous:
            return self.resolve(cast(Awaitable[object], result))
        return result

    async def resolve(self, future: Awaitable[object]) -> object:
        """Keep ownership of an exception raised after the listener suspends."""
        try:
            return await future
        except Exception as error:
            raise Panicked(str(error), self.context.fiber_id()) from error

    def report(self, event: Event[object], error: Panicked) -> None:
        """Offer a failure to the event, isolating a failure of the report hook itself."""
        try:
            event.on_listener_panic(self.context, error)
        except Exception as failure:
            self.context.logger().log_error(failure)

    async def finish(self, event: Event[object], future: Awaitable[object]) -> None:
        """Deliver a background listener failure to its event's supervisor."""
        try:
            await future
        except Panicked as error:
            self.report(event, error)


@dataclass
class UpdateHook:
    """A removable hook offering decoded configurations to a typed callback."""

    accept: Callable[[object], Awaitable[bool] | None]
    removed: bool = False

    def offer(self, config: object) -> Awaitable[bool] | None:
        """Skip hooks removed after an update took its listener snapshot."""
        return None if self.removed else self.accept(config)


ConfigHook = Callable[["Fiber", JsonValue, Callable[[JsonValue], object]], object]


def listeners_for(context: Context, event: Event[object]) -> list[Listener]:
    """Snapshot registrations and run user filters after leaving the state lock."""
    entries = context._root.read(lambda state: list(state.listeners.get(type(event), [])))
    return [entry for entry in entries if event.filter(entry.context)]


def dispatch(context: Context, event: Event[object], *, bail: bool) -> object:
    """Dispatch synchronous callbacks now and supervise the asynchronous ones."""
    for entry in listeners_for(context, event):
        if entry.removed:
            continue
        try:
            value = entry.invoke(event)
        except Panicked as error:
            entry.report(event, error)
            continue
        if entry.asynchronous:
            context._root.driver.spawn(entry.finish(event, cast(Awaitable[object], value)))
        elif bail and event.is_bailed(value):
            return value
    return None


async def dispatch_parallel(context: Context, event: Event[object]) -> None:
    """Start synchronous callbacks in order and collect all asynchronous outcomes."""
    tasks: list[Awaitable[object]] = []
    for entry in listeners_for(context, event):
        if entry.removed:
            continue
        try:
            value = entry.invoke(event)
        except Exception as error:
            tasks.append(_ready(error))
        else:
            if entry.asynchronous:
                tasks.append(cast(Awaitable[object], value))
            else:
                tasks.append(_ready(value))
    outcomes = await asyncio.gather(*tasks, return_exceptions=True)
    errors = [value for value in outcomes if isinstance(value, BaseException)]
    if errors:
        raise AggregateError(
            f"one or more listeners of event {type(event).__name__} failed", errors
        )


async def _ready(value: object) -> object:
    """Represent an already evaluated synchronous output in a parallel join."""
    return value
