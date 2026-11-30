"""Per-fiber recovery decisions after a failed instance finishes cleanup."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from time import monotonic
from typing import TYPE_CHECKING

from pykardia.core.config import ValidationError
from pykardia.core.events import Event

if TYPE_CHECKING:
    from pykardia.core.fiber import Fiber


class Phase(Enum):
    """Identify a constructor failure or a fault of the running instance."""

    Start = "start"
    Running = "running"


class Backoff(Enum):
    """How a retry delay changes across attempts."""

    Fixed = "fixed"
    Exponential = "exponential"


@dataclass(frozen=True)
class Failure:
    """The cleaned-up fiber, its failure and the automatic restarts already made."""

    fiber: Fiber
    error: BaseException
    phase: Phase
    attempts: int


@dataclass(frozen=True)
class RecoveryAction:
    """Keep the fiber failed or retry after the supplied delay."""

    delay: timedelta | None = None

    def __post_init__(self) -> None:
        """Require a positive delay for an automatic retry."""
        if self.delay is not None and self.delay <= timedelta(0):
            raise ValueError("recovery retry delay must be greater than zero")


RecoveryHandler = Callable[[Failure], Awaitable[RecoveryAction]]


@dataclass(frozen=True)
class RecoveryPolicy:
    """A manual policy by default, or a host decision applied to every failure."""

    handler: RecoveryHandler | None = None
    window: timedelta | None = None

    @classmethod
    def host(cls, handler: RecoveryHandler) -> RecoveryPolicy:
        """Ask a host callback about each failed episode."""
        return cls(handler)

    @classmethod
    def retry(
        cls, delay: timedelta, max_retries: int | None = None, backoff: Backoff = Backoff.Fixed
    ) -> RecoveryPolicy:
        """Retry with a fixed or capped exponential delay, optionally limiting attempts."""
        first = RecoveryAction(delay)

        async def decide(failure: Failure) -> RecoveryAction:
            """Bound exponential growth at thirty-two times the base delay."""
            if max_retries is not None and failure.attempts >= max_retries:
                return RecoveryAction()
            if backoff is Backoff.Exponential:
                return RecoveryAction(delay * (1 << min(failure.attempts, 5)))
            return first

        return cls(decide)

    @classmethod
    def retry_delays(
        cls, delays: Sequence[timedelta], window: timedelta | None = None
    ) -> RecoveryPolicy:
        """Use each delay once, counting only restarts in the configured window."""
        actions = tuple(RecoveryAction(delay) for delay in delays)
        if not actions:
            raise ValueError("a delay table needs at least one delay")

        async def decide(failure: Failure) -> RecoveryAction:
            """Stay failed after the last configured automatic restart."""
            return (
                actions[failure.attempts] if failure.attempts < len(actions) else RecoveryAction()
            )

        return cls(decide, window)


@dataclass(frozen=True)
class RecoveryState:
    """A snapshot of automatic restarts and the next scheduled attempt."""

    attempts: int = 0
    due_in: timedelta | None = None
    next_attempt: int | None = None


@dataclass
class RecoveryScheduled(Event[None]):
    """The delay and ordinal of an upcoming automatic restart."""

    fiber: Fiber
    due_in: timedelta
    attempt: int


class Supervisor:
    """Own one fiber's policy across episodes, until replaced or retired."""

    def __init__(self, handler: RecoveryHandler, window: timedelta | None) -> None:
        """Start with a fresh restart budget."""
        self.handler = handler
        self.window = window
        self.history: list[float] = []
        self.state = RecoveryState()
        self.task: asyncio.Task[None] | None = None
        self.wake: asyncio.Event | None = None
        self.closed = False

    def cancel(self) -> None:
        """Interrupt a pending host decision or delay when the fiber retires."""
        self.closed = True
        self.interrupt()

    def interrupt(self) -> None:
        """Discard the pending decision when a new episode supersedes the failure."""
        if self.task is not None:
            self.task.get_loop().call_soon_threadsafe(self.task.cancel)
        self.wake = None
        self.state = RecoveryState(self.state.attempts)

    def retry_now(self) -> None:
        """Wake the currently scheduled attempt."""
        if self.wake is not None and self.task is not None:
            self.task.get_loop().call_soon_threadsafe(self.wake.set)

    async def recover(self, fiber: Fiber, error: BaseException, phase: Phase) -> None:
        """Consult the policy once the failed episode has released its resources."""
        if self.closed or fiber.error() is not error:
            return
        self.task = asyncio.current_task()
        if self.window is not None:
            cutoff = monotonic() - self.window.total_seconds()
            self.history = [when for when in self.history if when >= cutoff]
        attempts = len(self.history) if self.window is not None else self.state.attempts
        self.state = RecoveryState(attempts)
        try:
            action = await self.handler(Failure(fiber, error, phase, attempts))
            delay = action.delay
            if delay is None or isinstance(error, ValidationError):
                return
            if self.closed or fiber.error() is not error:
                return
            self.wake = asyncio.Event()
            self.state = RecoveryState(attempts, delay, attempts + 1)
            fiber.context().root().emit(RecoveryScheduled(fiber, delay, attempts + 1))
            try:
                await asyncio.wait_for(self.wake.wait(), delay.total_seconds())
            except asyncio.TimeoutError:
                pass
            if self.closed or fiber.error() is not error or fiber.is_removed():
                return
            if self.window is not None:
                self.history.append(monotonic())
            self.state = RecoveryState(attempts + 1)
            # The lifecycle driver owns the restart, including any new failure.
            fiber.update_with(fiber.config(), True)
        except Exception as failure:
            fiber.context().logger().log_error(failure)
        finally:
            if self.task is asyncio.current_task():
                self.task = None
                self.wake = None
                self.state = RecoveryState(self.state.attempts)
