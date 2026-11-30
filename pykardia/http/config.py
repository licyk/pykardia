"""HTTP service configuration, per-request overrides and proxy bypass matching."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from yarl import URL

from pykardia.http.body import Body


@dataclass
class HttpConfig:
    """Defaults for HTTP and WebSocket connections. Timeouts are milliseconds."""

    base_url: str | None = field(default=None, metadata={"alias": "baseUrl"})
    headers: dict[str, str] | None = None
    timeout: int | None = None
    keep_alive: bool | None = field(default=None, metadata={"alias": "keepAlive"})
    proxy_agent: str | None = field(default=None, metadata={"alias": "proxyAgent"})
    no_proxy: list[str] = field(default_factory=list, metadata={"alias": "noProxy"})
    root_certificates: list[str] = field(
        default_factory=list, metadata={"alias": "rootCertificates"}
    )


class Redirect(Enum):
    """How an HTTP request handles a redirect response."""

    Follow = "follow"
    Manual = "manual"
    Error = "error"


@dataclass
class RequestConfig:
    """Override service and scope defaults for one operation."""

    method: str = "GET"
    headers: dict[str, str] | None = None
    body: Body | None = None
    params: list[tuple[str, str]] = field(default_factory=list)
    base_url: str | None = None
    timeout: int | None = None
    keep_alive: bool | None = None
    proxy_agent: str | None = None
    no_proxy: list[str] | None = None
    redirect: Redirect = Redirect.Follow


def bypass_proxy(url: URL, rules: list[str]) -> bool:
    """Match hosts, subdomains, IPv6 literals and optional ports."""
    host = (url.host or "").lower().rstrip(".")
    for rule in rules:
        if rule == "*":
            return True
        entry = URL("//" + rule.removeprefix("*.").lstrip("."))
        domain = (entry.host or "").lower().rstrip(".")
        if domain and (entry.port is None or entry.port == url.port):
            if host == domain or host.endswith("." + domain):
                return True
    return False
