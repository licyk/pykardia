"""Static files served through the scoped filesystem provider."""

from __future__ import annotations

import re
import zlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from urllib.parse import quote, unquote, urlsplit

from pykardia.core import Context, Inject, Plugin
from pykardia.fs import Fs, FsCode, FsError, FsExt
from pykardia.fs.glob import Glob
from pykardia.server import Body, Next, Request, Response, Server, ServerExt
from pykardia.server.mime import EXTENSIONS
from pykardia.server_static.probe import Probe
from pykardia.server_static.signatures import detect


@dataclass
class StaticConfig:
    """Directory, fallback, exclusion and response settings for static files."""

    root: str
    disposition: str | None = None
    fallthrough: bool = False
    exclude: list[str] = field(default_factory=list)
    index: list[str] = field(default_factory=lambda: ["index.html", "index.htm"])
    redirect: bool = True
    extensions: list[str] = field(default_factory=list)
    error_pages: dict[str, str] = field(default_factory=dict, metadata={"alias": "errorPages"})


class Files:
    """Resolve and serve a static root without leaving its provider namespace."""

    def __init__(self, ctx: Context, config: StaticConfig) -> None:
        """Capture the scoped filesystem and compile exclusion patterns."""
        self.fs = FsExt(ctx.intercept(Fs.NAME, {"baseUrl": config.root}).get(Fs))
        self.root = self.fs.base_url()
        self.config = config
        self.excluded = [Glob(p) for p in config.exclude]

    def locate(self, path: str) -> str | None:
        """Keep the requested location under the root after normalizing segments."""
        url = self.fs.resolve(path)
        return url if url.startswith(self.root) else None

    async def serve(self, req: Request, res: Response, next_: Next) -> Response | None:
        """Serve files, indexes, extension fallbacks and configured error pages."""
        path = str(req.params.get("path") or "") if isinstance(req.params, dict) else ""
        url = self.locate(path.lstrip("/"))
        status = 403 if url is None else 404
        if url is not None:
            names = [path + index for index in self.config.index] if url.endswith("/") else [path]
            for name in names:
                for ext in ["", *self.config.extensions]:
                    location = self.locate(name + ext)
                    if location is None or any(g.matches(name + ext) for g in self.excluded):
                        continue
                    try:
                        return await self.read(location, req, self.config.disposition)
                    except FsError as error:
                        if error.code is FsCode.IsADirectory:
                            if self.config.redirect and not req.path.endswith("/"):
                                res.set_status(301)
                                res.set_header("Location", req.path + "/")
                                return res
                            break
                        if error.code is FsCode.PermissionDenied:
                            status = 403
                            break
                        if error.code not in (
                            FsCode.NotFound,
                            FsCode.NotADirectory,
                            FsCode.InvalidPath,
                        ):
                            raise
        if status == 404 and self.config.fallthrough:
            return await next_()
        if (page := self.config.error_pages.get(str(status))) and (
            location := self.locate(page.lstrip("/"))
        ):
            try:
                res = await self.read(location, req, None)
            except FsError as error:
                if error.code is not FsCode.NotFound:
                    raise
        res.set_status(status)
        return res

    async def read(self, url: str, req: Request, disposition: str | None) -> Response:
        """Identify the content, preserve streamed bytes, and answer single byte ranges."""
        file = self.fs.file(url)
        stream = file.stream()
        mime = None
        try:
            first = await anext(stream, None)
            if first is not None:
                probe = file.stream()
                try:
                    mime = await detect(Probe(probe))
                except (EOFError, ValueError, FsError, zlib.error):
                    pass
                finally:
                    await probe.aclose()
        except BaseException:
            await stream.aclose()
            raise
        response = Response()
        filename = unquote(urlsplit(url).path.rpartition("/")[2])
        extension = filename.rsplit(".", 1)[-1].lower()
        mime = mime or EXTENSIONS.get(extension, "application/octet-stream")
        response.set_header("Content-Type", mime)
        if disposition == "attachment":
            response.set_header(
                "Content-Disposition", "attachment; filename*=UTF-8''" + quote(filename, safe="")
            )
        elif disposition == "inline":
            response.set_header("Content-Disposition", "inline")
        response.set_header("Accept-Ranges", "bytes")
        if value := req.headers.get("Range"):
            await stream.aclose()
            size = (await self.fs.stat(url)).size
            match = re.fullmatch(r"bytes=(\d*)-(\d*)", value)
            first, last = match.groups() if match else ("", "")
            start = int(first) if first else max(0, size - int(last or 0))
            end = min(size, int(last) + 1) if first and last else size
            if not (first or last) or start >= end:
                response.set_status(416)
                response.set_header("Content-Range", f"bytes */{size}")
                return response
            response.set_status(206)
            response.set_header("Content-Range", f"bytes {start}-{end - 1}/{size}")
            response.set_header("Content-Length", str(end - start))
            response.set_body(Body(file.slice(start, end).stream()))
            return response

        async def chunks() -> AsyncIterator[bytes]:
            """Replay the first chunk once and continue the same provider stream."""
            try:
                if first is not None:
                    yield first
                async for chunk in stream:
                    yield chunk
            finally:
                await stream.aclose()

        response.set_body(Body(chunks()))
        return response


class StaticPlugin(Plugin[StaticConfig]):
    """Serve provider-backed files under a scoped server prefix."""

    NAME = "server:static"
    Config = StaticConfig

    @staticmethod
    def inject() -> Inject:
        """Require server and filesystem services."""
        return Inject.new().with_(Server.NAME).with_(Fs.NAME)

    @staticmethod
    async def apply(ctx: Context, config: StaticConfig) -> None:
        """Register the catch-all GET route."""
        ServerExt(ctx.get(Server)).get("{/*path}", Files(ctx, config).serve)
