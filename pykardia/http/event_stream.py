"""Incremental server-sent event decoding across arbitrary transport chunks."""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass


@dataclass(frozen=True)
class ServerSentEvent:
    """A dispatched event with the most recent event ID and retry interval."""

    event: str
    data: str
    id: str
    retry: int | None


class EventStream:
    """Accumulate complete lines and dispatch only blank-line-terminated events."""

    def __init__(self) -> None:
        """Create an empty parser."""
        self.pending = bytearray()
        self.skip_lf = False
        self.event = ""
        self.data: list[str] = []
        self.id = ""
        self.retry: int | None = None

    def push(self, chunk: bytes) -> list[ServerSentEvent]:
        """Feed bytes and return completed events, retaining split UTF-8 and CRLF."""
        if not chunk:
            return []
        if self.skip_lf:
            chunk = chunk.removeprefix(b"\n")
        self.skip_lf = chunk.endswith(b"\r")
        lines = re.split(b"\r\n|\r|\n", chunk)
        self.pending.extend(lines[0])
        events: list[ServerSentEvent] = []
        for next_line in lines[1:]:
            line = self.pending.decode(errors="replace")
            self.pending = bytearray(next_line)
            if not line:
                if self.data:
                    events.append(
                        ServerSentEvent(
                            self.event or "message", "\n".join(self.data), self.id, self.retry
                        )
                    )
                self.data.clear()
                self.event = ""
                continue
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "data":
                self.data.append(value)
            elif field == "event":
                self.event = value
            elif field == "id" and "\0" not in value:
                self.id = value
            elif field == "retry" and value.isascii() and value.isdecimal():
                self.retry = (
                    int(value)
                    if len(value.lstrip("0")) <= 20 and int(value.lstrip("0") or "0") < 2**64
                    else None
                )
        return events

    @classmethod
    def finish(cls, text: str) -> list[ServerSentEvent]:
        """Parse a complete body without dispatching an unfinished event."""
        return cls().push(text.encode())


async def parse_event_stream(source: AsyncIterator[bytes]) -> AsyncIterator[ServerSentEvent]:
    """Decode a streaming body incrementally and close its input when cancelled."""
    parser = EventStream()
    try:
        async for chunk in source:
            for event in parser.push(chunk):
                yield event
    finally:
        if close := getattr(source, "aclose", None):
            await close()
