"""Versioned in-memory provider and its lifecycle-owned mount."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from itertools import count
from urllib.parse import urlsplit

from pykardia.core.context import Context
from pykardia.core.plugin import Inject, Plugin
from pykardia.fs.error import FsCode, FsError
from pykardia.fs.provider import (
    COPY_DEFAULTS,
    FULL_CAPABILITIES,
    MKDIR_DEFAULTS,
    REMOVE_DEFAULTS,
    Capabilities,
    CopyOptions,
    DirEntry,
    EntryType,
    FsProvider,
    MkdirOptions,
    ReadOptions,
    RemoveOptions,
    Stats,
    WriteOptions,
)
from pykardia.fs.service import Fs, FsExt


@dataclass(frozen=True)
class Node:
    """One immutable tree entry."""

    kind: EntryType
    data: bytes
    mode: int
    mtime: float
    version: str


def key(url: str) -> str:
    """Use the path below the mount as the tree key."""
    return urlsplit(url).path.strip("/")


class MemoryFs(FsProvider):
    """Store each tree in a single provider with monotonically versioned entries."""

    def __init__(self) -> None:
        """Create an empty root directory."""
        self.nodes = {"": Node(EntryType.Directory, b"", 0o755, 0, "0")}
        self.versions = count(1)

    def capabilities(self) -> Capabilities:
        """Support the complete provider operation set."""
        return FULL_CAPABILITIES

    def entries(self) -> list[tuple[str, EntryType, bytes]]:
        """Inspect the entries below the implicit root."""
        return [(k, self.nodes[k].kind, self.nodes[k].data) for k in sorted(self.nodes) if k]

    def _node(self, url: str) -> Node:
        """Look up an existing entry."""
        try:
            return self.nodes[key(url)]
        except KeyError:
            raise FsError(FsCode.NotFound, url, "no such entry") from None

    def _parent(self, url: str) -> None:
        """Require the containing directory to exist."""
        parent = self.nodes.get(key(url).rpartition("/")[0])
        if parent is None:
            raise FsError(FsCode.NotFound, url, "a parent is missing")
        if parent.kind is not EntryType.Directory:
            raise FsError(FsCode.NotADirectory, url, "a parent is not a directory")

    async def stat(self, url: str) -> Stats:
        """Return metadata for the entry itself."""
        node = self._node(url)
        return Stats(
            node.kind,
            len(node.data),
            node.mtime,
            node.mode,
            node.version if node.kind is EntryType.File else None,
        )

    def read(self, url: str) -> AsyncIterator[bytes]:
        """Read the entire immutable buffer."""
        return self.read_range(url, ReadOptions())

    async def read_range(self, url: str, options: ReadOptions) -> AsyncIterator[bytes]:
        """Read a checked snapshot, slicing relative to its current size."""
        node = self._node(url)
        if node.kind is EntryType.Directory:
            raise FsError(FsCode.IsADirectory, url, "expected a file")
        if options.if_match is not None and node.version != options.if_match:
            raise FsError(FsCode.VersionMismatch, url, "file version changed")
        yield node.data[options.start : options.end]

    async def write(self, url: str, data: bytes) -> None:
        """Replace a file."""
        await self.write_with(url, data, WriteOptions())

    async def write_with(self, url: str, data: bytes, options: WriteOptions) -> str:
        """Publish a new revision in one assignment."""
        path = key(url)
        old = self.nodes.get(path)
        if options.if_match is not None and (
            old is None or old.kind is not EntryType.File or old.version != options.if_match
        ):
            raise FsError(FsCode.VersionMismatch, url, "file version changed")
        if not path:
            raise FsError(FsCode.IsADirectory, url, "the root is a directory")
        self._parent(url)
        if options.exclusive and old is not None:
            raise FsError(FsCode.AlreadyExists, url, "the file exists")
        mode = options.mode if options.mode is not None else old.mode if old else 0o644
        version = str(next(self.versions))
        self.nodes[path] = Node(EntryType.File, bytes(data), mode, time.time(), version)
        return version

    async def mkdir(self, url: str, options: MkdirOptions = MKDIR_DEFAULTS) -> None:
        """Create a directory and optionally its missing parents."""
        path = key(url)
        if not options.recursive:
            self._parent(url)
            if path in self.nodes:
                raise FsError(FsCode.AlreadyExists, url, "entry exists")
        current = ""
        for part in path.split("/"):
            current = f"{current}/{part}".lstrip("/")
            node = self.nodes.get(current)
            if node is None:
                self.nodes[current] = Node(
                    EntryType.Directory, b"", 0o755, time.time(), str(next(self.versions))
                )
            elif node.kind is not EntryType.Directory:
                raise FsError(FsCode.NotADirectory, url, "expected a directory")

    def _subtree(self, url: str) -> list[str]:
        """Select an existing entry and its descendants."""
        self._node(url)
        root = key(url)
        return [k for k in self.nodes if k == root or k.startswith(root + "/")]

    async def rename(self, url: str, to: str) -> None:
        """Move a subtree with its revisions intact."""
        paths = self._subtree(url)
        self._parent(to)
        source, dest = key(url), key(to)
        moved = {dest + p[len(source) :]: self.nodes.pop(p) for p in paths}
        self.nodes.update(moved)

    async def remove(self, url: str, options: RemoveOptions = REMOVE_DEFAULTS) -> None:
        """Remove a single entry or a subtree."""
        if options.force and key(url) not in self.nodes:
            return
        paths = self._subtree(url)
        if len(paths) > 1 and not options.recursive:
            raise FsError(FsCode.DirectoryNotEmpty, url, "directory is not empty")
        for path in paths:
            if path:
                del self.nodes[path]

    async def copy(self, url: str, to: str, options: CopyOptions = COPY_DEFAULTS) -> None:
        """Copy the entry and the requested descendants."""
        entries = self._subtree(url)
        self._parent(to)
        source, dest = key(url), key(to)
        if self.nodes[source].kind is EntryType.Directory and not options.recursive:
            raise FsError(FsCode.IsADirectory, url, "copying a directory requires recursive")
        self.nodes.update({dest + p[len(source) :]: self.nodes[p] for p in entries})

    async def realpath(self, url: str) -> str:
        """Return the existing tree location."""
        self._node(url)
        return url

    async def symlink(self, target: str, url: str) -> None:
        """Store the link target verbatim."""
        self._parent(url)
        if key(url) in self.nodes:
            raise FsError(FsCode.AlreadyExists, url, "entry exists")
        self.nodes[key(url)] = Node(
            EntryType.Symlink, target.encode(), 0o777, time.time(), str(next(self.versions))
        )

    async def readlink(self, url: str) -> str:
        """Return a stored link target."""
        node = self._node(url)
        if node.kind is not EntryType.Symlink:
            raise FsError(FsCode.NotALink, url, "not a symbolic link")
        return node.data.decode()

    async def readdir(self, url: str) -> list[DirEntry]:
        """List the immediate children of a directory."""
        if self._node(url).kind is not EntryType.Directory:
            raise FsError(FsCode.NotADirectory, url, "not a directory")
        return [
            DirEntry(k.rpartition("/")[2], n.kind)
            for k, n in self.nodes.items()
            if k and k.rpartition("/")[0] == key(url)
        ]


@dataclass
class MemoryFsConfig:
    """Mount prefix and initial UTF-8 files."""

    mount: str = "mem:"
    files: dict[str, str] = field(default_factory=dict)


class MemoryFsPlugin(Plugin[MemoryFsConfig]):
    """Initialize and mount a fresh in-memory provider."""

    NAME = "fs:memory"
    Config = MemoryFsConfig

    @staticmethod
    def inject() -> Inject:
        """Require the filesystem service."""
        return Inject.new().with_(Fs.NAME)

    @staticmethod
    async def apply(ctx: Context, config: MemoryFsConfig) -> None:
        """Populate files directly before exposing the mount."""
        fs = FsExt(ctx.get(Fs))
        provider = MemoryFs()
        root = config.mount + "//local/" if config.mount.endswith(":") else fs.resolve(config.mount)
        for path, content in config.files.items():
            url = fs.resolve_at(root, path)
            await provider.mkdir(url.rpartition("/")[0] + "/", MkdirOptions(recursive=True))
            await provider.write(url, content.encode())
        fs.mount(config.mount, provider)
