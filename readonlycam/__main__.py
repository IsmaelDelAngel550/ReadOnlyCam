"""Arranque. En producción, systemd entrega un socket ya abierto en 127.0.0.1."""

from __future__ import annotations

import os
import socket
import sys

import uvicorn

from .app import create_app
from .config import ConfigError, load


def main() -> int:
    try:
        config = load()
    except ConfigError as exc:
        print(f"ReadOnlyCam no arranca: {exc}", file=sys.stderr)
        return 78
    if os.environ.get("LISTEN_FDS") == "1" and os.environ.get("LISTEN_PID") == str(os.getpid()):
        sock = socket.socket(fileno=3)
    else:  # desarrollo: nunca escucha fuera de este equipo
        sock = socket.create_server(("127.0.0.1", int(os.environ.get("PORT", "8787"))))
    if sock.getsockname()[0] not in ("127.0.0.1", "::1"):
        print("ReadOnlyCam solo acepta escuchar en localhost.", file=sys.stderr)
        return 78
    server = uvicorn.Server(uvicorn.Config(
        create_app(config), access_log=False, log_level="warning", server_header=False,
        date_header=False, proxy_headers=False, ws="none", http="h11", loop="asyncio",
        limit_concurrency=100, timeout_keep_alive=10, h11_max_incomplete_event_size=16 * 1024,
        timeout_graceful_shutdown=5,
    ))
    server.run(sockets=[sock])
    return 0


if __name__ == "__main__":
    sys.exit(main())
