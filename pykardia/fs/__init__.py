"""File watching and ordered path filters."""

from pykardia.fs.error import FsCode, FsError
from pykardia.fs.file import DirEntryRef, DirRef, FileRef, FileStream
from pykardia.fs.filter import Filter, Predicate, admits, compile
from pykardia.fs.local import LocalFs, LocalFsConfig, LocalFsPlugin
from pykardia.fs.memory import MemoryFs, MemoryFsConfig, MemoryFsPlugin
from pykardia.fs.provider import (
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
from pykardia.fs.service import Fs, FsConfig, FsExt, FsPlugin, WatchOptions
from pykardia.fs.watcher import Subscription, Watcher

__all__: list[str] = [
    "Filter",
    "Fs",
    "FsCode",
    "FsError",
    "LocalFs",
    "LocalFsConfig",
    "LocalFsPlugin",
    "MemoryFs",
    "MemoryFsConfig",
    "MemoryFsPlugin",
    "FileRef",
    "DirRef",
    "DirEntryRef",
    "FileStream",
    "FsProvider",
    "Stats",
    "EntryType",
    "DirEntry",
    "ReadOptions",
    "WriteOptions",
    "CopyOptions",
    "MkdirOptions",
    "RemoveOptions",
    "Capabilities",
    "FsConfig",
    "FsExt",
    "FsPlugin",
    "Predicate",
    "Subscription",
    "WatchOptions",
    "Watcher",
    "admits",
    "compile",
]
