"""Local filesystem provider with streaming reads and same-directory atomic replacement."""

from __future__ import annotations

import asyncio
import errno
import os
import shutil
import stat
import tempfile
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import ParamSpec, TypeVar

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
from pykardia.fs.url import local_path

P = ParamSpec("P")
T = TypeVar("T")
IO_CODES = {
    errno.ENOENT: FsCode.NotFound,
    errno.EEXIST: FsCode.AlreadyExists,
    errno.EACCES: FsCode.PermissionDenied,
    errno.EPERM: FsCode.PermissionDenied,
    errno.EROFS: FsCode.PermissionDenied,
    errno.ENOTDIR: FsCode.NotADirectory,
    errno.EISDIR: FsCode.IsADirectory,
    errno.ENOTEMPTY: FsCode.DirectoryNotEmpty,
    errno.EBUSY: FsCode.Busy,
    errno.EXDEV: FsCode.CrossesDevices,
    errno.ENOTSUP: FsCode.NotSupported,
    errno.EINVAL: FsCode.InvalidPath,
}


async def io(url: str, operation: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Run blocking filesystem work away from the event loop and translate OS errors."""
    try:
        return await asyncio.to_thread(operation, *args, **kwargs)
    except OSError as error:
        code = IO_CODES.get(error.errno or 0, FsCode.Unknown)
        if getattr(error, "winerror", None) == 145:
            code = FsCode.DirectoryNotEmpty
        raise FsError(code, url, str(error)) from error


def kind(mode: int) -> EntryType:
    """Translate an OS mode into the provider-independent entry type."""
    if stat.S_ISDIR(mode):
        return EntryType.Directory
    if stat.S_ISREG(mode):
        return EntryType.File
    if stat.S_ISLNK(mode):
        return EntryType.Symlink
    return EntryType.Other


def version(info: os.stat_result) -> str:
    """Identify a local file revision by its modification time and size."""
    return f"{info.st_mtime_ns}-{info.st_size}"


class LocalFs(FsProvider):
    """Read and update resources with local file URLs."""

    def capabilities(self) -> Capabilities:
        """Report the local provider's supported operations."""
        return FULL_CAPABILITIES

    def read(self, url: str) -> AsyncIterator[bytes]:
        """Read the entire file incrementally."""
        return self.read_range(url, ReadOptions())

    async def read_range(self, url: str, options: ReadOptions) -> AsyncIterator[bytes]:
        """Seek to a version-checked range and stream chunks from the open file."""
        file = await io(url, lambda: local_path(url).open("rb"))
        try:
            info = await io(url, os.fstat, file.fileno())
            if options.if_match is not None and options.if_match != version(info):
                raise FsError(FsCode.VersionMismatch, url, "file version changed")
            start, end, _ = slice(options.start, options.end).indices(info.st_size)
            if start:
                await io(url, file.seek, start)
            remaining = max(0, end - start)
            while remaining:
                chunk = await io(url, file.read, min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
        finally:
            file.close()

    async def write(self, url: str, data: bytes) -> None:
        """Replace the entire file."""
        await io(url, local_path(url).write_bytes, data)

    async def write_with(self, url: str, data: bytes, options: WriteOptions) -> str:
        """Check the previous revision and optionally publish using an atomic rename."""
        path = local_path(url)

        def replace() -> str:
            """Perform the filesystem operations on one worker."""
            if options.if_match is not None:
                if not path.exists() or version(path.stat()) != options.if_match:
                    raise FsError(FsCode.VersionMismatch, url, "file version changed")
            if options.atomic and options.exclusive:
                raise FsError(FsCode.NotSupported, url, "an atomic write cannot be exclusive")
            if options.atomic:
                with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
                    temporary = Path(stream.name)
                try:
                    temporary.write_bytes(data)
                    if options.mode is not None:
                        temporary.chmod(options.mode)
                    temporary.replace(path)
                finally:
                    temporary.unlink(missing_ok=True)
            else:
                with path.open("xb" if options.exclusive else "wb") as stream:
                    stream.write(data)
                if options.mode is not None:
                    path.chmod(options.mode)
            stamp = time.time_ns()
            os.utime(path, ns=(stamp, stamp))
            return version(path.stat())

        return await io(url, replace)

    async def stat(self, url: str) -> Stats:
        """Report type, modification time, permissions, size and version."""
        info = await io(url, local_path(url).stat)
        return Stats(
            kind(info.st_mode),
            info.st_size,
            info.st_mtime,
            stat.S_IMODE(info.st_mode) if os.name == "posix" else None,
            version(info),
        )

    async def rename(self, url: str, to: str) -> None:
        """Move an entry."""
        await io(url, local_path(url).replace, local_path(to))

    async def remove(self, url: str, options: RemoveOptions = REMOVE_DEFAULTS) -> None:
        """Remove a file, link, empty directory or opted-in subtree."""
        path = local_path(url)

        def remove() -> None:
            """Use link metadata when selecting directory removal."""
            if path.is_symlink() or not path.is_dir():
                path.unlink(missing_ok=options.force)
            elif options.recursive:
                shutil.rmtree(path)
            else:
                path.rmdir()

        await io(url, remove)

    async def mkdir(self, url: str, options: MkdirOptions = MKDIR_DEFAULTS) -> None:
        """Create the requested directory."""
        await io(url, local_path(url).mkdir, parents=options.recursive, exist_ok=options.recursive)

    async def copy(self, url: str, to: str, options: CopyOptions = COPY_DEFAULTS) -> None:
        """Copy file bytes, links or an entire directory tree."""
        source, dest = local_path(url), local_path(to)

        def copy() -> None:
            """Apply link and creation options to the OS copy."""
            if source.is_dir() and (options.recursive or options.dereference):
                shutil.copytree(source, dest, symlinks=not options.dereference, dirs_exist_ok=True)
            elif options.exclusive:
                with source.open("rb") as reader, dest.open("xb") as writer:
                    shutil.copyfileobj(reader, writer)
            else:
                shutil.copyfile(source, dest, follow_symlinks=not options.recursive)

        await io(url, copy)

    async def readdir(self, url: str) -> list[DirEntry]:
        """List entries using link metadata."""
        return await io(
            url,
            lambda: [DirEntry(p.name, kind(p.lstat().st_mode)) for p in local_path(url).iterdir()],
        )

    async def realpath(self, url: str) -> str:
        """Follow links in an existing path."""
        return (await io(url, local_path(url).resolve, strict=True)).as_uri()

    async def symlink(self, target: str, url: str) -> None:
        """Store the given link target."""
        path = local_path(url)
        await io(url, path.symlink_to, target, target_is_directory=(path.parent / target).is_dir())

    async def readlink(self, url: str) -> str:
        """Return the stored link target."""
        try:
            return await io(url, os.readlink, local_path(url))
        except FsError as error:
            if error.code is FsCode.InvalidPath:
                raise FsError(FsCode.NotALink, url, "not a symbolic link") from error
            raise


@dataclass
class LocalFsConfig:
    """Prefix for the local provider."""

    mount: str = "file:"


class LocalFsPlugin(Plugin[LocalFsConfig]):
    """Mount the operating system filesystem for the current episode."""

    NAME = "fs:local"
    Config = LocalFsConfig

    @staticmethod
    def inject() -> Inject:
        """Require the filesystem service."""
        return Inject.new().with_(Fs.NAME)

    @staticmethod
    async def apply(ctx: Context, config: LocalFsConfig) -> None:
        """Register the local provider at the configured prefix."""
        FsExt(ctx.get(Fs)).mount(config.mount, LocalFs())
