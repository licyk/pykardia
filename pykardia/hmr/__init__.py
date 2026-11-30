"""Module graph and hot replacement facilities."""

from pykardia.hmr.action import HostAction, register_action
from pykardia.hmr.dylib import DylibSource
from pykardia.hmr.exit import ExitCause, GuestExit, GuestExited, GuestHandle, GuestStarted
from pykardia.hmr.failure import GuestFailure, GuestFailureKind
from pykardia.hmr.graph import (
    ExportKind,
    Exports,
    Imports,
    ModuleCode,
    ModuleGraph,
    ModuleId,
    ModuleSource,
)
from pykardia.hmr.guest import (
    AbiInstance,
    CallControl,
    Export,
    GuestCode,
    GuestHost,
    GuestInstance,
    GuestMeta,
    GuestService,
    guest_module,
    guest_plugin,
)
from pykardia.hmr.hmr import Hmr, HmrConfig, HmrExt, WatchConfig
from pykardia.hmr.pipes import GuestChild
from pykardia.hmr.process import (
    GuestCommand,
    GuestProcess,
    ProcessGuest,
    ProcessSource,
    Spawner,
    StdSpawner,
)
from pykardia.hmr.transaction import ImportFailure, ReconcileResult
from pykardia.hmr.wasm import WasmGuest, WasmLimits, WasmSource, set_macos_mach_ports

__all__: list[str] = [
    "AbiInstance",
    "CallControl",
    "DylibSource",
    "ExitCause",
    "Export",
    "ExportKind",
    "Exports",
    "GuestChild",
    "GuestCode",
    "GuestFailure",
    "GuestFailureKind",
    "GuestCommand",
    "GuestExit",
    "GuestExited",
    "GuestHandle",
    "GuestHost",
    "GuestInstance",
    "GuestMeta",
    "GuestProcess",
    "GuestService",
    "GuestStarted",
    "Hmr",
    "HmrConfig",
    "HmrExt",
    "HostAction",
    "register_action",
    "ImportFailure",
    "Imports",
    "ModuleCode",
    "ModuleGraph",
    "ModuleId",
    "ModuleSource",
    "ProcessGuest",
    "ProcessSource",
    "ReconcileResult",
    "Spawner",
    "StdSpawner",
    "WasmSource",
    "WasmGuest",
    "WasmLimits",
    "set_macos_mach_ports",
    "WatchConfig",
    "guest_module",
    "guest_plugin",
]
