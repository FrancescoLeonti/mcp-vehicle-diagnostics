"""
Ferus Vehicle Diagnostics MCP Server
==========================================
Vehicle diagnostics for Ferus, a fictional car brand. All data is invented;
no affiliation with any real manufacturer.

This module builds the app and puts the pieces together:

  storage.py            data folders, working copy, vehicle lookup
  change_log.py         one line for every change saved
  domain.py             thresholds, traffic light, similarity (pure logic)
  models.py             shapes of the tool answers
  errors.py             domain errors and serial number check
  labels.py             what each tool does to the saved data
  auth.py               OAuth 2.0, consent page, registration middleware
  resources.py          MCP resources
  tools_diagnostics.py  MCP tools on single vehicles
  tools_fleet.py        MCP tools on the fleet
  tools_sales.py        MCP tools on sales
  prompts.py            MCP prompts
"""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from typing import Any

from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import JSONResponse

from vehicle_diagnostics import (
    __version__,
    prompts,
    resources,
    tools_diagnostics,
    tools_fleet,
    tools_sales,
)
from vehicle_diagnostics.auth import (
    _MCP_AUTH_ENABLED,
    _oauth_provider,
    _RegistrationCompatMiddleware,
    register_consent_routes,
)
from vehicle_diagnostics.errors import log_refusals_on_one_line
from vehicle_diagnostics.storage import ensure_work_data, reset_work_data

# Names used by __main__.py
__all__ = [
    "_MCP_AUTH_ENABLED",
    "_RegistrationCompatMiddleware",
    "build_app",
    "reset_work_data",
]

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LIFESPAN CONTEXT MANAGER
# FastMCP calls this async generator once at startup (yields) and once at
# shutdown (finally). The yielded dict becomes ctx.lifespan_context inside
# every tool, allowing shared server-wide state without global variables.
# ---------------------------------------------------------------------------

_lifespan: dict[str, Any] = {}  # module-level reference for custom HTTP routes


@asynccontextmanager
async def lifespan(server: FastMCP):
    """Initialize shared server state and clean up on shutdown."""
    logger.info("Ferus Diagnostics Server started")
    _lifespan.clear()
    try:
        yield _lifespan  # available as ctx.lifespan_context in all tools
    finally:
        logger.info("Server shutting down")


# ---------------------------------------------------------------------------
# BUILD_APP — FACTORY FUNCTION
# Using a factory instead of module-level decoration allows the server to be
# instantiated multiple times (e.g. in tests) and keeps all MCP primitives
# (tools, resources, prompts, routes) encapsulated in a single call.
# ---------------------------------------------------------------------------


def build_app() -> FastMCP:
    ensure_work_data()
    log_refusals_on_one_line()
    mcp = FastMCP(
        "Ferus Vehicle Diagnostics",
        version=__version__,  # without it, clients see the version of fastmcp
        instructions=(
            "MCP server for the diagnostics of Ferus vehicles (fictional brand, invented data). "
            "Vehicle serial numbers consist of 3 letters + 3 digits + 2 letters (e.g., FKZ125HZ). "
            "Available tools: vehicle diagnostics, fault analysis, search for similar cases, "
            "PASS promotion, fleet statistics, sales, and revenue."
        ),
        lifespan=lifespan,
        auth=_oauth_provider,
        # An unexpected error reaches the client as a generic message: its text
        # could hold a file path with the user name. The log keeps the details.
        mask_error_details=True,
    )

    resources.register(mcp)
    tools_diagnostics.register(mcp)
    tools_fleet.register(mcp)
    tools_sales.register(mcp)
    prompts.register(mcp)

    # ── CUSTOM ROUTES ──────────────────────────────

    @mcp.custom_route("/health", methods=["GET"])
    async def health(request: Request) -> JSONResponse:
        return JSONResponse(
            {"status": "ok", "version": __version__, "auth_enabled": _MCP_AUTH_ENABLED}
        )

    @mcp.custom_route("/auth-status", methods=["GET"])
    async def auth_status(request: Request) -> JSONResponse:
        return JSONResponse({"mcp_auth_enabled": _MCP_AUTH_ENABLED})

    register_consent_routes(mcp)

    return mcp
