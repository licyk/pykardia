"""Hierarchical filesystem URLs and literal path segments."""

import os
import posixpath
import re
from pathlib import Path
from urllib.parse import quote, urlsplit
from urllib.request import url2pathname

from pykardia.fs.error import FsCode, FsError


def directory(url: str) -> str:
    """Treat a hierarchical URL as a directory, discarding query and fragment."""
    parts = urlsplit(url)
    if not parts.scheme or (not parts.netloc and not parts.path.startswith("/")):
        raise FsError(FsCode.InvalidPath, url, "baseUrl must be a hierarchical directory URL")
    location = url.split("#", 1)[0].split("?", 1)[0]
    return location if location.endswith("/") else location + "/"


def resolve(base: str | None, path: str) -> str:
    """Resolve a URL or literal local, drive, UNC or relative path against a directory."""
    if re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]+:", path):
        parts = urlsplit(path)
        return parts.scheme + ":" + quote(path.split(":", 1)[1], safe="/:%@?!#$&'()*+,;=[]~")
    base = directory(base or Path.cwd().as_uri())
    parts = urlsplit(base)
    path = path.replace("\\", "/")
    authority = "//" + parts.netloc if base.startswith(parts.scheme + "://") else ""
    if path.startswith("//") and path[2:3] not in ("", "/"):
        host, _, path = path[2:].partition("/")
        authority = "//" + host
        parent = "/"
    elif re.match(r"^[a-zA-Z]:/", path):
        parent = "/"
        if parts.scheme == "file":
            authority = "//"
    else:
        parent = parts.path
    tail = path.split("/")[-1]
    segments = quote(path, safe="/:@!$&'()*+,;=~")
    value = "/" + posixpath.normpath(posixpath.join(parent, segments)).lstrip("/")
    if tail in ("", ".", "..") and not value.endswith("/"):
        value += "/"
    return f"{parts.scheme}:{authority}{value}"


def local_path(url: str) -> Path:
    """Convert a local file URL to a platform path for native file operations."""
    parts = urlsplit(url)
    if parts.scheme != "file":
        raise FsError(FsCode.InvalidPath, url, "expected a local file URL")
    path = parts.path
    if parts.netloc not in ("", "localhost"):
        if os.name != "nt":
            raise FsError(FsCode.InvalidPath, url, "expected a local file URL")
        path = "//" + parts.netloc + path
    return Path(url2pathname(path))
