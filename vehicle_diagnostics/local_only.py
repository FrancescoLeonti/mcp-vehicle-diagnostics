"""Refuse HTTP requests that are not addressed to this computer.

A web page open in the browser can make the browser send requests to
localhost under its own name ("DNS rebinding"). Such requests carry a foreign
Host or Origin header: they are refused before they reach the server, with or
without a password.
"""

from __future__ import annotations

import logging
import re

from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)

_LOCAL = r"(localhost|127\.0\.0\.1|\[::1\])(:\d{1,5})?"
_LOCAL_HOST = re.compile(_LOCAL)
_LOCAL_ORIGIN = re.compile(rf"https?://{_LOCAL}")


class LocalOnlyMiddleware:
    """Lets a request through only if its Host, and its Origin when present, are local."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {
            k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]
        }
        host, origin = headers.get("host", ""), headers.get("origin")
        if not _LOCAL_HOST.fullmatch(host):
            response = PlainTextResponse("Invalid Host header", status_code=421)
        elif origin is not None and not _LOCAL_ORIGIN.fullmatch(origin):
            response = PlainTextResponse("Invalid Origin header", status_code=403)
        else:
            await self.app(scope, receive, send)
            return
        logger.warning(
            "Refused request to %s: Host %r, Origin %r",
            scope.get("path", ""),
            host[:100],
            (origin or "")[:100],
        )
        await response(scope, receive, send)
