"""Command-line entry point for the optional pykardia host."""

import asyncio
import sys


def main() -> int:
    """Start the configured host or explain how to install its dependencies."""
    try:
        from pykardia.host_cli import start
    except ModuleNotFoundError as error:
        if error.name not in {"yaml", "watchdog", "wasmtime"}:
            raise
        print(
            "To run the pykardia host, install it with: pip install 'pykardia[host]'",
            file=sys.stderr,
        )
        return 1
    return asyncio.run(start(sys.argv[1] if len(sys.argv) > 1 else "pykardia.yml"))
