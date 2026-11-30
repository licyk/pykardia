"""Exercise supervised retries through the live fiber state machine."""

import asyncio
import unittest
from datetime import timedelta

from pykardia import (
    Backoff,
    Context,
    Failure,
    FiberState,
    JsonValue,
    Phase,
    PluginDef,
    RecoveryAction,
    RecoveryPolicy,
    RecoveryScheduled,
)


class RecoveryTests(unittest.IsolatedAsyncioTestCase):
    """Run policies against actual constructor failures and external faults."""

    async def asyncSetUp(self) -> None:
        """Own a real root and observe scheduled retries."""
        self.root = Context()
        self.events: asyncio.Queue[RecoveryScheduled] = asyncio.Queue()
        self.root.on(RecoveryScheduled, self.events.put_nowait)

    async def asyncTearDown(self) -> None:
        """Cancel any outstanding recovery with its owning fiber."""
        await self.root.fiber().dispose()

    async def test_retry_limit_and_backoff(self) -> None:
        """Wake two scheduled restarts and exhaust the budget on the third failure."""
        calls = 0
        exhausted = asyncio.Event()

        async def apply(ctx: Context, config: JsonValue) -> None:
            """Fail each new constructor with a distinct error."""
            nonlocal calls
            calls += 1
            if calls == 3:
                exhausted.set()
            raise ValueError("bad start")

        fiber = self.root.plugin_def(PluginDef.new(apply))
        fiber.set_recovery(RecoveryPolicy.retry(timedelta(seconds=5), 2, Backoff.Exponential))
        for attempt in (1, 2):
            event = await asyncio.wait_for(self.events.get(), 2)
            self.assertEqual((event.attempt, event.due_in.total_seconds()), (attempt, 5 * attempt))
            self.assertEqual(fiber.recovery_state().next_attempt, attempt)
            fiber.retry_now()
        await asyncio.wait_for(exhausted.wait(), 2)
        with self.assertRaisesRegex(ValueError, "bad start"):
            await fiber.settled()
        self.assertEqual(fiber.recovery_state().attempts, 2)
        self.assertIsNone(fiber.recovery_state().next_attempt)

    async def test_host_observes_cleanup_and_running_phase(self) -> None:
        """A failure in the constructor and an active fault reach the same supervisor."""
        cleaned = asyncio.Event()
        failures: asyncio.Queue[Failure] = asyncio.Queue()
        attempts = 0

        async def apply(ctx: Context, config: JsonValue) -> None:
            """Acquire a resource, failing only on the first apply."""
            nonlocal attempts
            attempts += 1
            cleaned.clear()
            ctx.on_dispose(cleaned.set)
            if attempts == 1:
                raise ValueError("constructor")

        async def decide(failure: Failure) -> RecoveryAction:
            """Observe actual cleanup before deciding whether to retry."""
            self.assertTrue(cleaned.is_set())
            failures.put_nowait(failure)
            return RecoveryAction()

        fiber = self.root.plugin_def(PluginDef.new(apply))
        fiber.set_recovery(RecoveryPolicy.host(decide))
        first = await asyncio.wait_for(failures.get(), 2)
        self.assertEqual(first.phase, Phase.Start)
        await fiber.update(None)
        fiber.fail(ValueError("running"))
        second = await asyncio.wait_for(failures.get(), 2)
        self.assertEqual(second.phase, Phase.Running)
        self.assertEqual(fiber.state(), FiberState.Failed)

    async def test_manual_and_dispose_cancel_the_delay(self) -> None:
        """A retired fiber and a manually supervised fiber both lose their pending retry."""

        async def fail(ctx: Context, config: JsonValue) -> None:
            """Fail the initial constructor."""
            raise ValueError("failure")

        fiber = self.root.plugin_def(PluginDef.new(fail))
        policy = RecoveryPolicy.retry_delays([timedelta(minutes=1)], timedelta(seconds=1))
        fiber.set_recovery(policy)
        await asyncio.wait_for(self.events.get(), 2)
        fiber.set_recovery(RecoveryPolicy())
        self.assertIsNone(fiber.recovery_state().next_attempt)
        fiber.set_recovery(policy)
        await asyncio.wait_for(self.events.get(), 2)
        await fiber.dispose()
        self.assertIsNone(fiber.recovery_state().next_attempt)
