"""Line-delimited transport used by the real upstream JavaScript client."""

import asyncio
import json
import sys
from typing import Any

from pykardia import Context, JsonValue
from pykardia.bridge import Bridge, BridgeError, BridgeExt, RemoteService


async def main() -> None:
    """Expose an echo endpoint and a round trip into a client-provided service."""
    ctx = Context()
    hub = Bridge()
    await ctx.plugin_def(hub.plugin()).settled()

    async def dispatch(method: str, args: JsonValue) -> JsonValue:
        """Dispatch one host method, optionally calling back into the client."""
        if method == "echo":
            return args
        if method == "ask":
            remote = ctx.live_as("client.prompt", RemoteService)
            if remote is None:
                raise BridgeError("unavailable", "client.prompt is unavailable")
            return await remote.arc().call("ask", args)
        raise BridgeError("invalid", f"unknown method {method}")

    BridgeExt(ctx.get(Bridge)).expose("echo", dispatch)

    def send(message: dict[str, Any]) -> bool:
        """Write a server-initiated message to the client."""
        print(json.dumps({"message": message}), flush=True)
        return True

    async def respond(frame: dict[str, Any]) -> None:
        """Route a client request independently of in-flight calls."""
        reply = {"id": frame["id"]}
        try:
            reply["ok"] = await hub.handle(frame["request"], send)
        except BridgeError as exc:
            reply["error"] = exc.to_wire()
        print(json.dumps(reply), flush=True)

    tasks = set()
    try:
        while line := await asyncio.to_thread(sys.stdin.readline):
            task = asyncio.create_task(respond(json.loads(line)))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
        await asyncio.gather(*tasks)
    finally:
        await ctx.fiber().dispose()


if __name__ == "__main__":
    asyncio.run(main())
