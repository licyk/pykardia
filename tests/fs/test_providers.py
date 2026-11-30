"""Run the upstream provider conformance cases against mounted local and memory providers."""

import asyncio
import tempfile
import unittest
from collections.abc import AsyncIterator
from pathlib import Path

from pykardia import Context
from pykardia.fs import (
    DirEntry,
    EntryType,
    Fs,
    FsCode,
    FsConfig,
    FsError,
    FsExt,
    FsPlugin,
    FsProvider,
    LocalFs,
    MemoryFs,
    MkdirOptions,
    RemoveOptions,
    WriteOptions,
)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    """Exercise real service handles and provider lifetimes."""

    async def test_conformance(self) -> None:
        """Run the same eleven operations and error contracts on both backends."""
        with tempfile.TemporaryDirectory() as tmp:
            for provider, base in ((LocalFs(), Path(tmp).as_uri()), (MemoryFs(), "mem://local")):
                with self.subTest(provider=type(provider).__name__):
                    ctx = Context()
                    await ctx.plugin(FsPlugin, FsConfig(base)).settled()
                    fs = FsExt(ctx.get(Fs))
                    fs.mount("", provider)
                    try:
                        await fs.mkdir("suite")
                        file = fs.file("suite/a")
                        await file.write(b"hello", WriteOptions(atomic=True))
                        self.assertEqual(await file.text(), "hello")
                        with self.assertRaises(FsError) as missing:
                            await fs.file("suite/missing").bytes()
                        self.assertEqual(missing.exception.code, FsCode.NotFound)
                        with self.assertRaises(FsError) as exclusive:
                            await file.write(b"two", WriteOptions(exclusive=True))
                        self.assertEqual(exclusive.exception.code, FsCode.AlreadyExists)
                        old = (await fs.stat("suite/a")).version
                        await file.write(b"0123456789")
                        with self.assertRaises(FsError) as stale:
                            await file.write(b"three", WriteOptions(if_match=old))
                        self.assertEqual(stale.exception.code, FsCode.VersionMismatch)
                        self.assertEqual(await file.slice(2, 5).text(), "234")
                        self.assertEqual(await file.slice(-3).text(), "789")
                        self.assertEqual(await file.slice(2, 8).slice(-3).text(), "567")
                        info = await fs.stat("suite/a")
                        self.assertEqual((info.kind, info.size), (EntryType.File, 10))
                        self.assertEqual(await fs.readdir("suite"), [DirEntry("a", EntryType.File)])
                        await fs.mkdir("suite/x/y/z", MkdirOptions(recursive=True))
                        self.assertEqual((await fs.stat("suite/x/y/z")).kind, EntryType.Directory)
                        await fs.rename("suite/a", "suite/moved")
                        self.assertFalse(await fs.exists("suite/a"))
                        self.assertEqual(await fs.file("suite/moved").text(), "0123456789")
                        with self.assertRaises(FsError) as nonempty:
                            await fs.remove("suite")
                        self.assertEqual(nonempty.exception.code, FsCode.DirectoryNotEmpty)
                        await fs.copy("suite/moved", "suite/copy")
                        self.assertEqual(await fs.file("suite/copy").text(), "0123456789")
                        await fs.remove("suite", RemoveOptions(recursive=True))
                    finally:
                        await ctx.fiber().dispose()

    async def test_scoped_literals_and_unmount(self) -> None:
        """Resolve scoped literal names and stop a blocked provider read on unmount."""
        root = Context()
        await root.plugin(FsPlugin, FsConfig("mem://app/root")).settled()
        fs = FsExt(root.intercept(Fs.NAME, {"baseUrl": "plugins"}).get(Fs))
        self.assertEqual(fs.resolve("a%?# b"), "mem://app/root/plugins/a%25%3F%23%20b")
        self.assertEqual(fs.resolve(r"\\server\share\a"), "mem://server/share/a")
        self.assertEqual(fs.resolve("D:/files/p"), "mem://app/D:/files/p")
        fs.mount("", MemoryFs())
        reading, closed = asyncio.Event(), asyncio.Event()

        class Blocked(FsProvider):
            """A real stream that remains pending until its mount goes away."""

            async def read(self, url: str) -> AsyncIterator[bytes]:
                """Expose cancellation through normal async generator cleanup."""
                try:
                    reading.set()
                    await asyncio.Future()
                    yield b""
                finally:
                    closed.set()

        mount = fs.mount("mem://app/root/plugins", Blocked())
        with self.assertRaisesRegex(Exception, "already mounted"):
            fs.mount("mem://app/root/plugins/", MemoryFs())
        stream = fs.file("a").stream()
        read = asyncio.create_task(anext(stream))
        await reading.wait()
        await mount.dispose()
        self.assertTrue(closed.is_set())
        with self.assertRaises(FsError) as removed:
            await read
        self.assertEqual(removed.exception.code, FsCode.NoProvider)
        await root.fiber().dispose()
