"""Mounted file and directory references and caller-owned asynchronous reads."""

from __future__ import annotations

import asyncio
import builtins
import json
from collections.abc import AsyncIterator, Awaitable
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from weakref import WeakSet

from pykardia.core.cleanup import Disposer
from pykardia.core.context import Context
from pykardia.core.value import JsonValue
from pykardia.fs.error import FsCode, FsError
from pykardia.fs.provider import (
    WRITE_DEFAULTS,
    EntryType,
    FsProvider,
    ReadOptions,
    WriteOptions,
    unsupported,
)
from pykardia.fs.url import directory, resolve

if TYPE_CHECKING:
    from pykardia.fs.service import FsExt


@dataclass
class Mount:
    """A registration and its currently open reads."""

    provider: FsProvider
    readers: WeakSet[FileStream] = field(default_factory=WeakSet)


class Reader:
    """Active provider iterator with cancellable pending I/O."""

    def __init__(self, source: AsyncIterator[bytes]) -> None:
        """Retain the input until disposal or exhaustion."""
        self.source = source
        self.pending: asyncio.Future[bytes] | None = None
        self.closed = False

    def stop(self) -> Awaitable[None]:
        """Cancel pending I/O immediately and wait for the iterator to close."""
        self.closed = True
        if self.pending is not None:
            self.pending.cancel()
        return self.finish()

    async def finish(self) -> None:
        """Drain a cancelled read before closing its source."""
        if self.pending is not None:
            await asyncio.gather(self.pending, return_exceptions=True)
        close = getattr(self.source, "aclose", None)
        if close is not None:
            await close()


class FileStream(AsyncIterator[bytes]):
    """A pull-driven stream scoped to both its caller and its mount."""

    def __init__(self, ctx: Context, mount: Mount, url: str, source: AsyncIterator[bytes]) -> None:
        """Register the stream before the first read."""
        self.url = url
        self.mount = mount
        self.reader = Reader(source)
        self.unmounted = False
        self.handle = ctx.defer("fs file stream", Disposer.future(self.reader.stop))
        mount.readers.add(self)

    async def __anext__(self) -> bytes:
        """Read a single chunk, reporting a withdrawn mount to the consumer."""
        if not self.reader.closed:
            self.reader.pending = asyncio.ensure_future(anext(self.reader.source))
            try:
                return await self.reader.pending
            except asyncio.CancelledError:
                if not self.reader.closed:
                    raise
            except StopAsyncIteration:
                pass
            except Exception:
                await self.aclose()
                raise
            finally:
                self.reader.pending = None
            await self.aclose()
        if self.unmounted:
            self.unmounted = False
            raise FsError(FsCode.NoProvider, self.url, "file provider was unmounted")
        raise StopAsyncIteration

    def aclose(self) -> Awaitable[None]:
        """Start cleanup and return its completion."""
        self.mount.readers.discard(self)
        return self.handle.dispose()

    def __del__(self) -> None:
        """Release abandoned reads while the caller is still active."""
        if hasattr(self, "handle") and self.handle.is_active():
            self.handle.dispose()


@dataclass(frozen=True)
class FileRef:
    """A location and optional slices resolved at read time."""

    url: str
    fs: FsExt
    slices: tuple[builtins.slice, ...] = ()

    def slice(self, start: int, end: int | None = None) -> FileRef:
        """Select a range relative to the preceding range."""
        return FileRef(self.url, self.fs, (*self.slices, slice(start, end)))

    def stream(self) -> FileStream:
        """Open a stream from the current provider with caller-scoped cleanup."""
        mount = self.fs.arc().mount_for(self.url)
        provider = mount.provider

        async def sliced() -> AsyncIterator[bytes]:
            """Resolve negative and chained slice bounds against current metadata."""
            span = range((await provider.stat(self.url)).size)
            for bounds in self.slices:
                span = span[bounds]
            async for chunk in provider.read_range(self.url, ReadOptions(span.start, span.stop)):
                yield chunk

        source = sliced() if self.slices else provider.read(self.url)
        return FileStream(self.fs.caller(), mount, self.url, source)

    async def bytes(self) -> builtins.bytes:
        """Collect all chunks."""
        stream = self.stream()
        try:
            return b"".join([chunk async for chunk in stream])
        finally:
            await stream.aclose()

    async def text(self) -> str:
        """Decode UTF-8 with replacement and strip a leading byte order mark."""
        return (await self.bytes()).decode("utf-8-sig", errors="replace")

    async def json(self) -> JsonValue:
        """Parse UTF-8 JSON content."""
        return json.loads(await self.text())

    async def write(
        self, data: builtins.bytes, options: WriteOptions = WRITE_DEFAULTS
    ) -> str | None:
        """Replace a whole file using its provider's write options."""
        if self.slices:
            raise FsError(FsCode.InvalidPath, self.url, "cannot write a slice")
        provider = self.fs.arc().provider_of(self.url)
        caps = provider.capabilities()
        if options.if_match is not None and not caps.stat:
            unsupported(self.url, "checking a version")
        if options.atomic and not caps.atomic_write:
            unsupported(self.url, "atomic writing")
        return await provider.write_with(self.url, data, options)


@dataclass(frozen=True)
class DirRef:
    """A hierarchical directory URL used as a base for child references."""

    url: str
    fs: FsExt

    def dir(self, path: str) -> DirRef:
        """Address a directory below this one."""
        return DirRef(directory(resolve(self.url, path)), self.fs)

    def file(self, path: str) -> FileRef:
        """Address a file below this directory."""
        return FileRef(resolve(self.url, path), self.fs)

    async def list(self) -> builtins.list[DirEntryRef]:
        """List addressable references for current entries."""
        return [
            DirEntryRef(resolve(self.url, e.name), e.kind, e.name, self.fs)
            for e in await self.fs.readdir(self.url)
        ]


@dataclass(frozen=True)
class DirEntryRef:
    """An address and its type at listing time."""

    url: str
    kind: EntryType
    name: str
    fs: FsExt

    def file(self) -> FileRef:
        """Use this address as a file."""
        return FileRef(self.url, self.fs)

    def dir(self) -> DirRef:
        """Use this address as a directory."""
        return DirRef(directory(self.url), self.fs)
