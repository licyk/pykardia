"""Machine-readable failures of guest instances and their transports."""

from enum import Enum


class GuestFailureKind(Enum):
    """The runtime condition that failed a guest instance."""

    Trap = "Trap"
    OutOfFuel = "OutOfFuel"
    Timeout = "Timeout"
    OutOfMemory = "OutOfMemory"
    Exited = "Exited"
    Killed = "Killed"
    Panicked = "Panicked"


class GuestFailure(ValueError):
    """A transport or execution failure carrying its original diagnostic."""

    def __init__(self, kind: GuestFailureKind, message: str) -> None:
        """Record the category separately from the human-readable message."""
        self.kind = kind
        super().__init__(message)
