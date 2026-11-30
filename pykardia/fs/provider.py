"""Filesystem provider contract, metadata and operation options."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from enum import Enum
from typing import NoReturn

from pykardia.fs.error import FsCode, FsError


@dataclass(frozen=True)
class Capabilities:
    """Operations supported in addition to reading."""

    write: bool = False
    rename: bool = False
    remove: bool = False
    stat: bool = False
    mkdir: bool = False
    copy: bool = False
    copy_recursive: bool = False
    realpath: bool = False
    symlink: bool = False
    readdir: bool = False
    links: bool = False
    read_range: bool = False
    atomic_write: bool = False


class EntryType(Enum):
    """Type of a filesystem entry."""

    File = "file"
    Directory = "directory"
    Symlink = "symlink"
    Other = "other"


@dataclass(frozen=True)
class Stats:
    """Entry type, size, timestamp in seconds, Unix mode and opaque version."""

    kind: EntryType
    size: int
    mtime: float | None = None
    mode: int | None = None
    version: str | None = None


@dataclass(frozen=True)
class DirEntry:
    """Name and type observed during a directory listing."""

    name: str
    kind: EntryType


@dataclass(frozen=True)
class ReadOptions:
    """Read a byte range, optionally requiring a particular version."""

    start: int = 0
    end: int | None = None
    if_match: str | None = None


@dataclass(frozen=True)
class WriteOptions:
    """Control creation, permissions, atomic replacement and version checks."""

    exclusive: bool = False
    mode: int | None = None
    atomic: bool = False
    if_match: str | None = None


@dataclass(frozen=True)
class CopyOptions:
    """Select recursive copies, link handling and destination semantics."""

    recursive: bool = False
    dereference: bool = False
    exclusive: bool = False
    atomic: bool = False


@dataclass(frozen=True)
class MkdirOptions:
    """Create missing parent directories when recursive."""

    recursive: bool = False


@dataclass(frozen=True)
class RemoveOptions:
    """Allow removal of subtrees and tolerate missing entries."""

    recursive: bool = False
    force: bool = False


WRITE_DEFAULTS = WriteOptions()
COPY_DEFAULTS = CopyOptions()
MKDIR_DEFAULTS = MkdirOptions()
REMOVE_DEFAULTS = RemoveOptions()


def unsupported(url: str, operation: str) -> NoReturn:
    """Report a missing capability at the addressed location."""
    raise FsError(FsCode.NotSupported, url, f"the provider of {url} does not support {operation}")


class FsProvider:
    """Providers implement reading and the optional operations they advertise."""

    def capabilities(self) -> Capabilities:
        """Return the provider's optional operations."""
        return Capabilities()

    def read(self, url: str) -> AsyncIterator[bytes]:
        """Open a stream of byte chunks."""
        unsupported(url, "reading")

    async def read_range(self, url: str, options: ReadOptions) -> AsyncIterator[bytes]:
        """Provide a buffered range for providers implementing only streaming reads."""
        if options.if_match is not None and (await self.stat(url)).version != options.if_match:
            raise FsError(FsCode.VersionMismatch, url, "file version changed")
        data = b"".join([chunk async for chunk in self.read(url)])
        yield data[options.start : options.end]

    async def write(self, url: str, data: bytes) -> None:
        """Replace a file's content."""
        unsupported(url, "writing")

    async def write_with(self, url: str, data: bytes, options: WriteOptions) -> str | None:
        """Replace a file and return its new version when available."""
        await self.write(url, data)
        return None

    async def rename(self, url: str, to: str) -> None:
        """Move an entry to a new location."""
        unsupported(url, "renaming")

    async def stat(self, url: str) -> Stats:
        """Read entry metadata."""
        unsupported(url, "stat")

    async def remove(self, url: str, options: RemoveOptions = REMOVE_DEFAULTS) -> None:
        """Remove an entry and optionally its descendants."""
        unsupported(url, "removing")

    async def mkdir(self, url: str, options: MkdirOptions = MKDIR_DEFAULTS) -> None:
        """Create a directory."""
        unsupported(url, "creating a directory")

    async def copy(self, url: str, to: str, options: CopyOptions = COPY_DEFAULTS) -> None:
        """Copy an entry to a new location."""
        unsupported(url, "copying")

    async def realpath(self, url: str) -> str:
        """Resolve symbolic links."""
        unsupported(url, "realpath")

    async def symlink(self, target: str, url: str) -> None:
        """Store the target at the symbolic link's location."""
        unsupported(url, "creating a symbolic link")

    async def readlink(self, url: str) -> str:
        """Read the target of a symbolic link."""
        unsupported(url, "readlink")

    async def readdir(self, url: str) -> list[DirEntry]:
        """List the immediate entries at a directory."""
        unsupported(url, "readdir")


FULL_CAPABILITIES = Capabilities(
    write=True,
    rename=True,
    remove=True,
    stat=True,
    mkdir=True,
    copy=True,
    copy_recursive=True,
    realpath=True,
    symlink=True,
    readdir=True,
    links=True,
    read_range=True,
    atomic_write=True,
)
