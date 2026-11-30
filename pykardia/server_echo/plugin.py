"""HTTP and WebSocket echo endpoints."""

from types import NoneType

from pykardia.core import Context, Inject, Plugin
from pykardia.server import Accept, Next, Request, Response, Server, ServerExt


class EchoPlugin(Plugin[None]):
    """Echo request bodies and WebSocket messages at the scoped path."""

    NAME = "server:echo"
    Config = NoneType

    @staticmethod
    def inject() -> Inject:
        """Require the server."""
        return Inject.new().with_(Server.NAME)

    @staticmethod
    async def apply(ctx: Context, config: None) -> None:
        """Bind the POST and upgrade handlers to this owner."""
        server = ServerExt(ctx.get(Server))

        async def echo(req: Request, res: Response, next_: Next) -> None:
            """Stream the incoming payload with its declared media type."""
            if mime := req.headers.get("Content-Type"):
                res.set_header("Content-Type", mime)
            res.set_body(req.take_body())

        async def socket(req: Request, accept: Accept) -> None:
            """Echo until the peer disconnects or the route unloads."""
            ws = await accept.accept()
            while (message := await ws.recv()) is not None:
                await ws.send(message)

        server.post("", echo)
        server.ws("", socket)
