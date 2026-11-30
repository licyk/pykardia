"""Compare complete responses with the upstream Rust static server."""

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import aiohttp

from pykardia import Context
from pykardia.fs import FsConfig, FsPlugin, LocalFsConfig, LocalFsPlugin
from pykardia.server import Server, ServerConfig, ServerExt, ServerPlugin
from pykardia.server_static import StaticConfig, StaticPlugin


@unittest.skipUnless(
    os.getenv("PYKARDIA_MIME_REFERENCE"), "requires kardia's prepared MIME fixtures"
)
class MimeReferenceTests(unittest.IsolatedAsyncioTestCase):
    """Serve the upstream corpus under extensionless names on both hosts."""

    async def test_upstream_files(self) -> None:
        """Compare status, content type and complete bytes of every upstream sample."""
        upstream = Path(os.environ["PYKARDIA_MIME_REFERENCE"]).resolve()
        fixtures = upstream / "cordis/.file-type-reference/fixture"
        subprocess.run(
            ["cargo", "build", "--quiet", "--example", "server-reference"], cwd=upstream, check=True
        )
        app = Context()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            names = sorted(p for p in fixtures.iterdir() if p.is_file())
            for index, fixture in enumerate(names):
                shutil.copyfile(fixture, root / f"sample{index}")
            self.assertGreater(len(names), 150)
            asf = bytearray(70)
            asf[:10] = bytes.fromhex("3026b2758e66cf11a6d9")
            asf[30:46] = bytes.fromhex("9107dcb7b7a9cf118ee600c00c205365")
            asf[46:54] = (40).to_bytes(8, "little")
            for name, data in (("generic-asf", asf), ("heic-sequence", b"\0\0\0\0ftyphevc")):
                (root / f"sample{len(names)}").write_bytes(data)
                names.append(Path(name))
            rust = await asyncio.create_subprocess_exec(
                str(upstream / "target/debug/examples/server-reference"),
                "static",
                env={**os.environ, "KARDIA_STATIC_CONFIG": json.dumps({"root": root.as_uri()})},
                stdout=subprocess.PIPE,
                stdin=subprocess.PIPE,
            )
            try:
                assert rust.stdout is not None
                url = json.loads(await asyncio.wait_for(rust.stdout.readline(), 10))["url"].rstrip(
                    "/"
                )
                await app.plugin(FsPlugin, FsConfig()).settled()
                await app.plugin(LocalFsPlugin, LocalFsConfig()).settled()
                await app.plugin(ServerPlugin, ServerConfig(0)).settled()
                await app.plugin(StaticPlugin, StaticConfig(root.as_uri())).settled()
                here = ServerExt(app.get(Server)).public_url().rstrip("/")
                async with aiohttp.ClientSession() as client:
                    for index, fixture in enumerate(names):
                        path = f"/sample{index}"
                        with self.subTest(file=fixture.name):
                            async with (
                                client.get(url + path) as expected,
                                client.get(here + path) as actual,
                            ):
                                self.assertEqual(actual.status, expected.status)
                                self.assertEqual(
                                    actual.headers["Content-Type"], expected.headers["Content-Type"]
                                )
                                self.assertEqual(await actual.read(), await expected.read())
            finally:
                assert rust.stdin is not None
                rust.stdin.write(b'{"op":"stop"}\n')
                rust.stdin.close()
                await rust.wait()
                await app.fiber().dispose()
