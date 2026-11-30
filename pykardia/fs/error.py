"""Errors shared by filesystem providers and the native watcher."""

from enum import Enum


class FsCode(Enum):
    """Provider-independent failure categories."""

    NoProvider = "NoProvider"
    NotSupported = "NotSupported"
    NotFound = "NotFound"
    AlreadyExists = "AlreadyExists"
    NotADirectory = "NotADirectory"
    IsADirectory = "IsADirectory"
    DirectoryNotEmpty = "DirectoryNotEmpty"
    PermissionDenied = "PermissionDenied"
    Busy = "Busy"
    CrossesDevices = "CrossesDevices"
    InvalidPath = "InvalidPath"
    VersionMismatch = "VersionMismatch"
    NotALink = "NotALink"
    Unknown = "Unknown"


class FsError(Exception):
    """A filesystem failure with an optional location."""

    def __init__(self, code: FsCode, url: str | None, message: str) -> None:
        """Record the category, location and original diagnostic."""
        self.code = code
        self.url = url
        super().__init__(message)
