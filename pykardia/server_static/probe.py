"""Incremental file-type container readers over an independent provider stream."""

from __future__ import annotations

import json
import re
import struct
import zlib
from collections.abc import AsyncIterator
from typing import Literal

from pykardia.server.mime import ARCHIVES


def masked(data: bytes, signature: bytes, offset: int, mask: bytes) -> bool:
    """Match only the significant bits of a signature."""
    return all(
        data[offset + i] & bits == value
        for i, (value, bits) in enumerate(zip(signature, mask, strict=True))
    )


def tar(data: bytes) -> bool:
    """Compare the tar header's octal checksum with the byte sum."""
    match = re.match(rb"[0-7]+", data[148:154].strip())
    return match is not None and int(match[0], 8) == sum(data[:148]) + 256 + sum(data[156:512])


def asar(data: bytes) -> bool:
    """Look for the Electron ASAR manifest in the declared header."""
    size = int.from_bytes(data[12:16], "little")
    if not 12 < size <= len(data) - 16:
        return False
    try:
        header = json.loads(data[16 : 16 + size])
    except (ValueError, UnicodeError):
        return False
    files = header.get("files") if isinstance(header, dict) else None
    return isinstance(files, (list, dict)) or bool(files)


def brand(data: bytes) -> str:
    """Read the major ISO base media file-format brand."""
    name = data.replace(b"\0", b" ", 1).strip()
    if name.startswith(b"3g"):
        return "video/3gpp2" if name.startswith(b"3g2") else "video/3gpp"
    return {
        b"avif": "image/avif",
        b"avis": "image/avif",
        b"mif1": "image/heif",
        b"msf1": "image/heif-sequence",
        b"heic": "image/heic",
        b"heix": "image/heic",
        b"hevc": "image/heic-sequence",
        b"hevx": "image/heic-sequence",
        b"qt": "video/quicktime",
        b"M4V": "video/x-m4v",
        b"M4VH": "video/x-m4v",
        b"M4VP": "video/x-m4v",
        b"M4B": "audio/mp4",
        b"F4A": "audio/mp4",
        b"F4B": "audio/mp4",
        b"M4A": "audio/x-m4a",
        b"crx": "image/x-canon-cr3",
    }.get(name, "video/mp4")


class Probe:
    """Peek and consume chunks from the MIME reader without consuming the response body."""

    def __init__(self, source: AsyncIterator[bytes]) -> None:
        """Retain the separate streaming read and its cursor."""
        self.source = source
        self.buffer = bytearray()
        self.position = 0
        self.ended = False

    async def peek(self, length: int) -> bytes:
        """Read ahead by at most the requested prefix plus one provider chunk."""
        while len(self.buffer) < length and not self.ended:
            chunk = await anext(self.source, None)
            if chunk is None:
                self.ended = True
            else:
                self.buffer.extend(chunk)
        return bytes(self.buffer[:length])

    async def read(self, length: int) -> bytes:
        """Consume exactly the declared field or report a truncated structure."""
        data = await self.peek(length)
        if len(data) != length:
            raise EOFError("truncated file header")
        del self.buffer[:length]
        self.position += length
        return data

    async def skip(self, length: int) -> None:
        """Discard large payloads in bounded chunks."""
        while length:
            part = min(65536, length)
            await self.read(part)
            length -= part

    async def ogg(self) -> str:
        """Read the stream codec from the first Ogg packet."""
        await self.skip(28)
        header = await self.read(8)
        if header.startswith(b"OpusHead"):
            return "audio/ogg; codecs=opus"
        if header.startswith((b"\x80theora", b"\x01video\0")):
            return "video/ogg"
        if header.startswith((b"\x7fFLAC", b"Speex  ", b"\x01vorbis")):
            return "audio/ogg"
        return "application/ogg"

    async def pdf(self) -> str:
        """Recognize Illustrator's private data in a PDF container."""
        try:
            await self.skip(1350)
        except EOFError:
            return "application/pdf"
        return (
            "application/postscript"
            if b"AIPrivateData" in await self.peek(10 * 1024 * 1024)
            else "application/pdf"
        )

    async def png(self) -> str | None:
        """Scan PNG chunk headers until image or animation data."""
        await self.skip(8)
        while True:
            size, kind = struct.unpack(">I4s", await self.read(8))
            if size > 0x7FFF_FFFF:
                return None
            if kind == b"IDAT":
                return "image/png"
            if kind == b"acTL":
                return "image/apng"
            await self.skip(size + 4)

    async def tiff(self, head: bytes, order: Literal["big", "little"]) -> str | None:
        """Check camera-specific TIFF headers and image-directory tags."""
        version = int.from_bytes(head[2:4], order)
        if version == 43:
            return "image/tiff"
        if version != 42:
            return None
        offset = int.from_bytes(head[4:8], order)
        if offset >= 6 and head[8:10] == b"CR":
            return "image/x-canon-cr2"
        if offset >= 8 and (
            int.from_bytes(head[8:10], order),
            int.from_bytes(head[10:12], order),
        ) in ((28, 254), (31, 11)):
            return "image/x-nikon-nef"
        await self.skip(offset)
        for _ in range(int.from_bytes(await self.read(2), order)):
            tag = int.from_bytes(await self.read(2), order)
            await self.skip(10)
            if tag == 50341:
                return "image/x-sony-arw"
            if tag == 50706:
                return "image/x-adobe-dng"
        return "image/tiff"

    async def _ebml_number(self, length: bool) -> int:
        """Decode an EBML element identifier or variable-width length."""
        first = (await self.read(1))[0]
        width = 9 - first.bit_length()
        tail = await self.read(width - 1)
        if length:
            first ^= 0x80 >> (width - 1)
        return int.from_bytes(bytes([first]) + tail, "big")

    async def ebml(self) -> str | None:
        """Look up the document type inside the EBML header."""
        await self._ebml_number(False)
        end = await self._ebml_number(True) + self.position
        while self.position < end:
            kind = await self._ebml_number(False)
            size = await self._ebml_number(True)
            if kind == 0x4282:
                return {b"webm": "video/webm", b"matroska": "video/x-matroska"}.get(
                    (await self.read(size)).split(b"\0")[0]
                )
            await self.skip(size)
        return None

    async def asf(self) -> str:
        """Identify stream properties inside an ASF header object."""
        await self.skip(30)
        while True:
            guid, size = struct.unpack("<16sQ", await self.read(24))
            if size < 24:
                raise ValueError("invalid ASF object")
            if guid == bytes.fromhex("9107dcb7b7a9cf118ee600c00c205365"):
                return {
                    bytes.fromhex("409e69f84d5bcf11a8fd00805f5c442b"): "audio/x-ms-asf",
                    bytes.fromhex("c0ef19bc4d5bcf11a8fd00805f5c442b"): "video/x-ms-asf",
                }.get(await self.read(16), "application/vnd.ms-asf")
            await self.skip(size - 24)

    async def zip(self) -> str:
        """Inspect ZIP local records for document, application and archive manifests."""
        while True:
            sig = await self.read(4)
            if sig == b"PK\x01\x02":
                return "application/zip"
            if sig != b"PK\x03\x04":
                raise ValueError("unexpected ZIP signature")
            _, flags, method, _, _, _, size, _, name_size, extra = struct.unpack(
                "<5H3I2H", await self.read(26)
            )
            name = await self.read(name_size)
            await self.skip(extra)
            keep = name in (b"mimetype", b"[Content_Types].xml")
            data = bytearray()
            if flags & 8 and not size:
                while True:
                    block = await self.peek(262144)
                    at = block.find(b"PK\x07\x08")
                    if at < 0 and len(block) < 262144:
                        raise EOFError("missing ZIP descriptor")
                    part = await self.read(at if at >= 0 else len(block) - 3)
                    if keep:
                        data.extend(part)
                    if at >= 0:
                        break
            elif keep:
                data.extend(await self.read(size))
            else:
                await self.skip(size)
            if flags & 8 and not (await self.read(16)).startswith(b"PK\x07\x08"):
                raise ValueError("invalid ZIP descriptor")
            if name == b"META-INF/mozilla.rsa":
                return "application/x-xpinstall"
            if name == b"META-INF/MANIFEST.MF":
                return "application/java-archive"
            if re.search(rb"classes[0-9]*\.dex", name):
                return "application/vnd.android.package-archive"
            if keep:
                text = (zlib.decompress(data, -15) if method else data).decode("utf8", "replace")
                if name == b"mimetype":
                    return ARCHIVES.get(text.strip().lower(), "application/zip")
                if match := re.search(r'"([^"]+)\.main\+xml"', text):
                    return ARCHIVES.get(match[1].lower(), "application/zip")
                if 'ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"' in text:
                    return "model/3mf"
                return "application/zip"
