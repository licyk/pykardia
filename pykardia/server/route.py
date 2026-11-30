"""Path matching and lifecycle-owned route registrations."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable
from dataclasses import dataclass
from urllib.parse import unquote

from pykardia.core import Context, Disposal, Disposer, Fiber, JsonValue
from pykardia.server.message import Request


class RegexPath:
    """A regex route with optional global or sticky match position."""

    def __init__(self, source: str, flags: str = "") -> None:
        """Compile the supported path expression flags."""
        if (
            set(flags) - set("dgimsuvy")
            or len(set(flags)) != len(flags)
            or {"u", "v"} <= set(flags)
        ):
            raise ValueError("invalid regular expression flags")
        self.re = re.compile(
            source,
            (re.I if "i" in flags else 0)
            | (re.M if "m" in flags else 0)
            | (re.S if "s" in flags else 0),
        )
        self.flags = flags
        self.index = 0

    def check(self, value: str) -> list[JsonValue] | None:
        """Return captures and advance the cursor for stateful expressions."""
        match = (self.re.match if "y" in self.flags else self.re.search)(value, self.index)
        if "y" in self.flags or "g" in self.flags:
            self.index = match.end() if match else 0
        return list(match.groups()) if match else None


def pattern(path: str) -> tuple[re.Pattern[str], list[str]]:
    """Compile literal segments, named parameters, wildcards and optional groups."""
    tokens = re.compile(r'\\(.)|([:*])(?:"([^"]+)"|(\w+))|([{}])|([^\\:*{}]+)')
    output, names = [], []
    index = 0
    for token in tokens.finditer(path):
        if token.start() != index:
            raise ValueError("invalid route pattern")
        index = token.end()
        escape, param, quoted, name, group, literal = token.groups()
        if param:
            names.append(quoted or name)
            output.append("(.+?)" if param == "*" else "([^/]+?)")
        elif group:
            output.append("(?:" if group == "{" else ")?")
        else:
            output.append(re.escape(escape or literal))
    if index != len(path):
        raise ValueError("invalid route pattern")
    return re.compile("^" + "".join(output) + "/?$", re.I), names


def decode_path(value: str) -> str:
    """Decode complete UTF-8 percent escapes in a request or captured segment."""
    if re.search(r"%(?![A-Fa-f0-9]{2})", value):
        raise ValueError("malformed percent escape")
    return unquote(value, errors="strict")


@dataclass
class RouteInfo:
    """Public metadata for a route and its owning fiber."""

    method: str
    path: str | RegexPath
    options: dict[str, JsonValue]
    prefix: str
    fiber: Fiber


class Route:
    """A registered route and the work it owns."""

    def __init__(self, ctx: Context, info: RouteInfo, routes: list[Route]) -> None:
        """Register the route and remove it before draining its in-flight requests."""
        self.info = info
        self.pattern = pattern(info.path) if isinstance(info.path, str) else None
        self.active: set[asyncio.Task[object]] = set()
        self.routes = routes
        self.handle = ctx.defer("server route", Disposer.future(self._remove))
        routes.append(self)

    def _remove(self) -> Awaitable[None]:
        """Remove the route now and wait for requests to observe cancellation."""
        self.routes.remove(self)
        tasks = list(self.active)
        for task in tasks:
            task.cancel()

        async def drain() -> None:
            """Wait for every cancelled handler to release its resources."""
            await asyncio.gather(*tasks, return_exceptions=True)

        return drain()

    def dispose(self) -> Disposal:
        """Release this route early."""
        return self.handle.dispose()

    def params(self, req: Request) -> JsonValue:
        """Match the configured prefix and decode path parameters."""
        if not req.path.startswith(self.info.prefix):
            return None
        path = req.path[len(self.info.prefix) :]
        if isinstance(self.info.path, RegexPath):
            return self.info.path.check(path)
        assert self.pattern is not None
        regex, names = self.pattern
        match = regex.fullmatch(path)
        if not match:
            return None
        try:
            return {
                name: decode_path(raw)
                for name, raw in zip(names, match.groups(), strict=True)
                if raw is not None
            }
        except ValueError:
            return None

    def own_call(self) -> None:
        """Keep streamed responses and handler work in the route's lifetime."""
        task = asyncio.current_task()
        if task is not None:
            self.active.add(task)
            task.add_done_callback(self.active.discard)
