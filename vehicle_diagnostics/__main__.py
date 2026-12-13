"""
Entry point — Ferus Vehicle Diagnostics MCP Server
"""

from __future__ import annotations

import logging
import os
import socket

import click

# The server is used from this computer only (README, Limitations): it listens
# here, and LocalOnlyMiddleware refuses requests addressed to anything else.
HOST = "127.0.0.1"


def _choose_port(option: int | None) -> int:
    """The port of --port, else of MCP_PORT, else 8001. A wrong one stops here,
    before the server module is imported and builds the sign-in links with it."""
    wanted = (os.getenv("MCP_PORT") or "8001") if option is None else str(option)
    try:
        port = int(wanted)
    except ValueError:
        port = 0
    if not 1 <= port <= 65535:
        raise click.ClickException(
            f"Port {wanted} does not exist: choose one from 1 to 65535."
        )
    return port


def _hold_port(port: int) -> socket.socket:
    """Take the port, or stop here: a second server must not touch the data of the first."""
    try:
        return socket.create_server((HOST, port))
    except OSError as exc:
        raise click.ClickException(
            f"Port {port} is not available: another server may be running. Stop it, "
            "or choose another port with --port. The working data was not changed."
        ) from exc


@click.command()
@click.option("--port", "-p", type=int, default=None)
@click.option("-v", "--verbose", count=True)
@click.option(
    "--reset-data",
    is_flag=True,
    help="Restore the working data from data/seed before starting.",
)
def main(port: int | None, verbose: int, reset_data: bool) -> None:
    """Start the Ferus Vehicle Diagnostics MCP server."""
    level = {0: logging.WARNING, 1: logging.INFO}.get(verbose, logging.DEBUG)
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")

    from dotenv import load_dotenv

    load_dotenv()

    effective_port = _choose_port(port)
    # The sign-in links are built when the server module is imported: they must
    # carry the port the server really listens on, including one set by --port.
    os.environ["MCP_PORT"] = str(effective_port)

    import uvicorn
    from starlette.middleware.cors import CORSMiddleware
    from starlette.types import ASGIApp

    from vehicle_diagnostics.local_only import LocalOnlyMiddleware
    from vehicle_diagnostics.server import (
        _MCP_AUTH_ENABLED,
        _RegistrationCompatMiddleware,
        build_app,
        reset_work_data,
    )

    with _hold_port(effective_port):  # released for uvicorn once the data is ready
        if reset_data:
            reset_work_data()
            click.echo("Working data restored from data/seed")
        mcp = build_app()
    app = mcp.http_app(path="/mcp", stateless_http=False)
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=r"https?://(localhost|127\.0\.0\.1)(:\d+)?",
        allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "mcp-session-id"],
        expose_headers=["mcp-session-id"],
    )
    served: ASGIApp = app
    if _MCP_AUTH_ENABLED:
        served = _RegistrationCompatMiddleware(served)
        click.echo("OAuth 2.0 enabled - first connection opens /oauth/consent")
    else:
        click.echo("WARNING: MCP_AUTH_TOKEN not set - server is open")
    served = LocalOnlyMiddleware(served)  # outermost: checked before anything else

    click.echo(f"Ferus Diagnostics Server at http://{HOST}:{effective_port}/mcp")
    uvicorn.run(served, host=HOST, port=effective_port, log_level=None)


if __name__ == "__main__":
    main()
