"""Incremental HTTP content decoding in reverse transfer-coding order."""

from __future__ import annotations

import sys
import zlib
from collections.abc import AsyncIterator
from importlib import import_module

import brotli

if sys.version_info >= (3, 14):
    from compression import zstd
else:
    zstd = import_module("backports.zstd")


async def decoded(source: AsyncIterator[bytes], coding: str) -> AsyncIterator[bytes]:
    """Decode one layer, allowing multiple gzip members and either deflate framing."""
    if coding == "br":
        brotli_decoder = brotli.Decompressor()
        async for chunk in source:
            if data := brotli_decoder.process(chunk):
                yield data
    elif coding == "zstd":
        zstd_decoder = zstd.ZstdDecompressor()
        async for chunk in source:
            while chunk:
                if zstd_decoder.eof:
                    zstd_decoder = zstd.ZstdDecompressor()
                if data := zstd_decoder.decompress(chunk):
                    yield data
                chunk = zstd_decoder.unused_data
    else:
        decoder = None
        async for chunk in source:
            while chunk:
                if decoder is None or decoder.eof:
                    bits = (
                        31 if coding in ("gzip", "x-gzip") else (15 if chunk[0] & 15 == 8 else -15)
                    )
                    decoder = zlib.decompressobj(bits)
                if data := decoder.decompress(chunk):
                    yield data
                chunk = decoder.unused_data
        if decoder is not None and (data := decoder.flush()):
            yield data
