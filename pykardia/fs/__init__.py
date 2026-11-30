"""File watching and ordered path filters."""

from pykardia.fs.error import FsCode, FsError
from pykardia.fs.filter import Filter, Predicate, admits, compile
from pykardia.fs.service import Fs, FsExt, FsPlugin, WatchOptions
from pykardia.fs.watcher import Subscription, Watcher

__all__: list[str] = [
    "Filter",
    "Fs",
    "FsCode",
    "FsError",
    "FsExt",
    "FsPlugin",
    "Predicate",
    "Subscription",
    "WatchOptions",
    "Watcher",
    "admits",
    "compile",
]
