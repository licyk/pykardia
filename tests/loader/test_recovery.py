"""Verify entry policies through the real declarative loader."""

import asyncio

from pykardia import Context, Failure, JsonValue, PluginDef, RecoveryAction, RecoveryScheduled
from tests.loader.common import LoaderCase


class EntryRecoveryTests(LoaderCase):
    """Exercise entry-level recovery and live policy changes."""

    async def test_pending_retry_replaced_with_host_decision(self) -> None:
        """Attach a new policy to the same failed fiber and withdraw its pending retry."""
        scheduled = asyncio.Event()
        observed: asyncio.Queue[Failure] = asyncio.Queue()
        self.root.on(RecoveryScheduled, lambda _: scheduled.set())

        async def fail(ctx: Context, config: JsonValue) -> None:
            """Simulate a plugin constructor that refuses startup."""
            raise ValueError("startup")

        async def decide(failure: Failure) -> RecoveryAction:
            """Keep the failure available for host inspection."""
            observed.put_nowait(failure)
            return RecoveryAction()

        self.catalog.register_def("fault", PluginDef.new(fail))
        self.loader.register_recovery_handler("supervisor", decide)
        key = await self.loader.create(
            {"name": "fault", "recovery": {"mode": "delays", "delayMs": [60000]}}
        )
        await scheduled.wait()
        inner = self.loader.resolve(key).inner_fiber()
        assert inner is not None
        self.assertEqual(inner.recovery_state().next_attempt, 1)
        await self.loader.update(key, {"recovery": {"mode": "host", "handler": "supervisor"}})
        self.assertEqual((await observed.get()).fiber, inner)
        self.assertIsNone(inner.recovery_state().next_attempt)
