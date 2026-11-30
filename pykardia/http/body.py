"""Byte and streaming bodies shared by HTTP clients and servers."""

from __future__ import annotations

import builtins
import json
from collections.abc import AsyncIterator, Callable

from pykardia.core.value import JsonValue


class Body:
    """A byte payload or a single-use async stream with deterministic cleanup."""

    def __init__(
        self,
        data: builtins.bytes | str | AsyncIterator[builtins.bytes] = b"",
        close: Callable[[], object] | None = None,
    ) -> None:
        """Retain bytes directly or take ownership of the stream."""
        self.data = data.encode() if isinstance(data, str) else data
        self._close = close

    async def into_stream(self) -> AsyncIterator[builtins.bytes]:
        """Yield chunks and release the request on completion or cancellation."""
        try:
            if isinstance(self.data, bytes):
                yield self.data
            else:
                async for chunk in self.data:
                    yield chunk
        finally:
            self.close()

    async def bytes(self) -> builtins.bytes:
        """Collect the complete payload."""
        return b"".join([chunk async for chunk in self.into_stream()])

    async def text(self) -> str:
        """Read UTF-8 text."""
        return (await self.bytes()).decode("utf-8-sig", errors="replace")

    async def json(self) -> JsonValue:
        """Read a JSON document."""
        return json.loads(await self.text())

    def close(self) -> None:
        """Stop a live transport when the body is no longer needed."""
        if self._close is not None:
            close, self._close = self._close, None
            close()

    def __del__(self) -> None:
        """Release a response abandoned by its caller."""
        self.close()
