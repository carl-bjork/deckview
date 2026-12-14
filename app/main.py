"""Entrypoint: run the deckview dashboard.

    python -m app [--host 0.0.0.0] [--port 8080]

Discovers the PRIME 2 via StagelinQ broadcast autodetect and serves the
dashboard over HTTP/SSE. Stdlib + the vendored PyStageLinQ fork only.
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import socket

from .client import DeckViewClient
from .server import DashboardServer

logger = logging.getLogger("deckview")


async def _run_forever(client: DeckViewClient) -> None:
    client.start()  # must be called inside the running event loop
    while True:
        await asyncio.sleep(3600)


def main() -> None:
    parser = argparse.ArgumentParser(description="deckview — PRIME 2 live deck overview")
    parser.add_argument("--host", default="0.0.0.0", help="HTTP bind host")
    parser.add_argument("--port", type=int, default=8080, help="HTTP port")
    parser.add_argument(
        "--bind-interface",
        default=None,
        help="Only process StagelinQ discovery traffic arriving on this network "
        "interface (e.g. enxc84d4421a12e, lo). Default: all interfaces.",
    )
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    if args.bind_interface is not None:
        known = {name for _, name in socket.if_nameindex()}
        if args.bind_interface not in known:
            parser.error(
                f"--bind-interface {args.bind_interface!r} is not a known network "
                f"interface (available: {', '.join(sorted(known))})"
            )

    logging.basicConfig(
        level=args.log_level,
        format="[%(asctime)s %(levelname)s %(name)s] %(message)s",
    )

    client = DeckViewClient(bind_device=args.bind_interface)
    server = DashboardServer(client, host=args.host, port=args.port)
    server.start()

    try:
        asyncio.run(_run_forever(client))
    except KeyboardInterrupt:
        pass
    finally:
        client.stop()
        server.stop()


if __name__ == "__main__":
    main()
