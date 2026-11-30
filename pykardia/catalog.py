"""Unified catalog for built-in plugins and their original Cordis package aliases."""

from pykardia.loader import Catalog, builtins
from pykardia.logger_console import ConsolePlugin
from pykardia.timer import TimerPlugin


def catalog() -> Catalog:
    """Create a fresh catalog with all built-ins and no implicit HMR module graph."""
    from pykardia.fs import FsPlugin, LocalFsPlugin, MemoryFsPlugin
    from pykardia.http import HttpPlugin
    from pykardia.include import IncludePlugin
    from pykardia.server import ServerPlugin
    from pykardia.server_acl import AclPlugin
    from pykardia.server_echo import EchoPlugin
    from pykardia.server_proxy import ProxyPlugin
    from pykardia.server_static import StaticPlugin

    result = builtins()
    result.register(TimerPlugin).alias("@cordisjs/plugin-timer", "timer")
    result.register(ConsolePlugin).alias("@cordisjs/plugin-logger-console", "logger-console")
    result.register(FsPlugin).alias("@cordisjs/plugin-fs-node", "fs")
    result.alias("@cordisjs/fs", "fs")
    result.register(HttpPlugin).alias("@cordisjs/http", "http")
    result.register(ServerPlugin).alias("@cordisjs/server", "server")
    result.register(AclPlugin).alias("@cordisjs/server-acl", "server:acl")
    result.register(EchoPlugin).alias("@cordisjs/server-echo", "server:echo")
    result.register(ProxyPlugin).alias("@cordisjs/server-proxy", "server:proxy")
    result.register(StaticPlugin).alias("@cordisjs/server-static", "server:static")
    result.register(LocalFsPlugin).alias("@cordisjs/fs-node", "fs:local")
    result.register(MemoryFsPlugin).alias("@cordisjs/fs-memory", "fs:memory")
    result.register(IncludePlugin).alias("@cordisjs/plugin-include", "include")
    return result
