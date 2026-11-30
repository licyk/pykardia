"""Filesystem service access with watcher effects attributed to the caller."""

from __future__ import annotations

import asyncio
import os
import re
from collections.abc import Awaitable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from pykardia.core.cleanup import Disposer
from pykardia.core.config import ValidationError
from pykardia.core.context import Context
from pykardia.core.effect import EffectHandle, EffectScope
from pykardia.core.plugin import Plugin
from pykardia.core.service import Service, Svc
from pykardia.fs.error import FsCode, FsError
from pykardia.fs.file import DirRef, FileRef, Mount
from pykardia.fs.filter import Filter
from pykardia.fs.provider import (
    COPY_DEFAULTS,
    MKDIR_DEFAULTS,
    REMOVE_DEFAULTS,
    CopyOptions,
    DirEntry,
    FsProvider,
    MkdirOptions,
    RemoveOptions,
    Stats,
    unsupported,
)
from pykardia.fs.url import directory, resolve
from pykardia.fs.watcher import Watcher


@dataclass
class FsConfig:
    """Default directory for resolving relative names."""

    base_url: str | None = field(default=None, metadata={"alias": "baseUrl"})


def base_directory(base: str | None, value: str) -> str:
    """Report invalid configured and intercepted base directories as validation issues."""
    try:
        return directory(resolve(base, value))
    except (ValueError, FsError) as error:
        raise ValidationError.message(f"baseUrl: {error}") from error


class Fs(Service):
    """Resolve locations through mounted providers."""

    NAME = "std:fs"

    def __init__(self, base_url: str | None = None) -> None:
        """Create an empty mount table under the configured base directory."""
        self.base = base_directory(None, base_url or ".")
        self.mounts: dict[str, Mount] = {}

    def mount_for(self, url: str) -> Mount:
        """Find the longest prefix matching a URL."""
        for prefix in sorted(self.mounts, key=len, reverse=True):
            if url.startswith(prefix) or url + "/" == prefix:
                return self.mounts[prefix]
        raise FsError(FsCode.NoProvider, url, "no provider mounted for file")

    def provider_of(self, url: str) -> FsProvider:
        """Capture the provider for work that must finish during unmount."""
        return self.mount_for(url).provider


class FsPlugin(Plugin[FsConfig]):
    """Provide the filesystem service and its base directory."""

    NAME = "fs"
    Config = FsConfig

    @staticmethod
    def provide() -> list[str]:
        """Declare the provided filesystem service."""
        return [Fs.NAME]

    @staticmethod
    async def apply(ctx: Context, config: FsConfig) -> None:
        """Install the service on this plugin episode."""
        ctx.provide(Fs(config.base_url))


@dataclass
class WatchOptions:
    """Select directory descendants with ordered patterns or a predicate."""

    filter: Filter | None = None


class FsExt(Svc[Fs]):
    """Expose watching through a checked, caller-attributed service handle."""

    def __init__(self, service: Svc[Fs]) -> None:
        """Keep the service binding and original resource-owning caller."""
        super().__init__(
            service.arc(), service.caller(), service.key(), service.impl_id(), service._provider
        )

    def watch(self, path: str | os.PathLike[str], options: WatchOptions | None = None) -> Watcher:
        """Start a file or recursive directory watch owned by this handle's caller."""
        return Watcher(self.caller(), path, options.filter if options is not None else None)

    def base_url(self) -> str:
        """Apply each scoped baseUrl overlay in order."""
        base = self.arc().base
        for meta in self.intercepts():
            if isinstance(meta, dict) and isinstance(value := meta.get("baseUrl"), str):
                base = base_directory(base, value)
        return base

    def resolve(self, path: str) -> str:
        """Resolve a location against the caller's scoped base."""
        return resolve(self.base_url(), path)

    def resolve_at(self, base: str, path: str) -> str:
        """Resolve a location against an explicit directory."""
        return resolve(base, path)

    def file(self, path: str) -> FileRef:
        """Create a file reference without performing I/O."""
        return FileRef(self.resolve(path), self)

    def dir(self, path: str) -> DirRef:
        """Create a directory reference without performing I/O."""
        return DirRef(directory(self.resolve(path)), self)

    def mount(self, prefix: str, provider: FsProvider) -> EffectHandle:
        """Mount a prefix until its owner is disposed and drain any pending streams."""
        if re.fullmatch(r"[a-zA-Z][a-zA-Z0-9+.-]*:", prefix):
            prefix = prefix.lower()
        elif prefix:
            if not urlsplit(prefix).scheme:
                raise FsError(FsCode.InvalidPath, None, "expected an absolute mount URL")
            prefix = resolve(None, prefix).rstrip("/") + "/"
        mounts = self.arc().mounts
        mount = Mount(provider)

        def install(scope: EffectScope) -> None:
            """Register the mount and its cleanup in the same effect."""
            if prefix in mounts:
                raise ValueError(f"provider already mounted at {prefix}")
            mounts[prefix] = mount

            def remove() -> Awaitable[None]:
                """Withdraw the mount synchronously before waiting for active reads."""
                del mounts[prefix]
                readers = list(mount.readers)
                for reader in readers:
                    reader.unmounted = True
                closing = [reader.aclose() for reader in readers]

                async def drain() -> None:
                    """Join every reader's cleanup."""
                    await asyncio.gather(*closing)

                return drain()

            scope.defer(Disposer.future(remove))

        return self.caller().effect_sync("fs.mount()", install)

    def _capable(self, path: str, capability: str) -> tuple[str, FsProvider]:
        """Locate a provider that advertises the requested operation."""
        url = self.resolve(path)
        provider = self.arc().provider_of(url)
        if not getattr(provider.capabilities(), capability):
            unsupported(url, capability)
        return url, provider

    async def write(self, path: str, data: bytes) -> None:
        """Replace file bytes."""
        url, provider = self._capable(path, "write")
        await provider.write(url, data)

    async def rename(self, path: str, to: str) -> None:
        """Move an entry using the source provider."""
        url, provider = self._capable(path, "rename")
        await provider.rename(url, self.resolve(to))

    async def stat(self, path: str) -> Stats:
        """Return entry metadata."""
        url, provider = self._capable(path, "stat")
        return await provider.stat(url)

    async def exists(self, path: str) -> bool:
        """Return whether an entry exists, preserving other provider errors."""
        try:
            await self.stat(path)
        except FsError as error:
            if error.code is FsCode.NotFound:
                return False
            raise
        return True

    async def remove(self, path: str, options: RemoveOptions = REMOVE_DEFAULTS) -> None:
        """Remove an entry and optionally its descendants."""
        url, provider = self._capable(path, "remove")
        try:
            await provider.remove(url, options)
        except FsError as error:
            if not options.force or error.code is not FsCode.NotFound:
                raise

    async def mkdir(self, path: str, options: MkdirOptions = MKDIR_DEFAULTS) -> None:
        """Create a directory."""
        url, provider = self._capable(path, "mkdir")
        await provider.mkdir(url, options)

    async def copy(self, path: str, to: str, options: CopyOptions = COPY_DEFAULTS) -> None:
        """Copy from the source provider."""
        url, provider = self._capable(path, "copy")
        if options.recursive and not provider.capabilities().copy_recursive:
            unsupported(url, "recursive copy")
        await provider.copy(url, self.resolve(to), options)

    async def realpath(self, path: str) -> str:
        """Resolve a location through symbolic links."""
        url, provider = self._capable(path, "realpath")
        return await provider.realpath(url)

    async def symlink(self, target: str, path: str) -> None:
        """Create a symbolic link storing the supplied target."""
        url, provider = self._capable(path, "symlink")
        await provider.symlink(target, url)

    async def readlink(self, path: str) -> str:
        """Read the target stored in a link."""
        url, provider = self._capable(path, "links")
        return await provider.readlink(url)

    async def readdir(self, path: str) -> list[DirEntry]:
        """List immediate children of a directory."""
        url, provider = self._capable(path, "readdir")
        return await provider.readdir(url)
