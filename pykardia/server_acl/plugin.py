"""Per-route allowed-hosts policy."""

from dataclasses import dataclass, field

from pykardia.core import Context, Inject, Plugin
from pykardia.server import Request, RouteInfo, Server, ServerExt


@dataclass
class AclConfig:
    """Permit all hosts, only loopback, or the listed domains."""

    allowed_hosts: bool | list[str] | None = field(default=None, metadata={"alias": "allowedHosts"})


def allowed(policy: object, host: str) -> bool:
    """Match explicit hosts and leading-dot subdomain patterns."""
    if policy is None or policy is True:
        return True
    if host.startswith("["):
        host = host.partition("]")[0] + "]"
    else:
        host = host.partition(":")[0]
    host = host.lower()
    if host in ("localhost", "127.0.0.1", "[::1]"):
        return True
    if policy is False:
        return False
    if not isinstance(policy, list):
        raise ValueError("allowedHosts must be boolean or string array")
    for name in policy:
        if not isinstance(name, str):
            raise ValueError("allowedHosts pattern must be a string")
        domain = name.lower()
        if host == domain.lstrip(".") or (domain.startswith(".") and host.endswith(domain)):
            return True
    return False


class AclPlugin(Plugin[AclConfig]):
    """Filter matching routes by request host."""

    NAME = "server:acl"
    Config = AclConfig

    @staticmethod
    def inject() -> Inject:
        """Require the server."""
        return Inject.new().with_(Server.NAME)

    @staticmethod
    async def apply(ctx: Context, config: AclConfig) -> None:
        """Install one route check for this plugin episode."""

        def denied(req: Request, info: RouteInfo) -> bool:
            """Prefer an explicit route policy over the plugin default."""
            policy = info.options.get("allowedHosts")
            return not allowed(
                config.allowed_hosts if policy is None else policy, req.headers.get("Host", "")
            )

        ServerExt(ctx.get(Server)).on_route_check(denied)
