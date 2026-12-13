"""OAuth 2.0 with an HTML consent page and a single password (MCP_AUTH_TOKEN).

Authentication is on only if MCP_AUTH_TOKEN is set when this module is imported.

  - MCP_AUTH_TOKEN in .env enables OAuth 2.0 at the MCP protocol level
  - ConsentOAuthProvider + PersistentOAuthProvider
  - HTML consent page at /oauth/consent with password field
  - Single password grants access to all tools
  - _RegistrationCompatMiddleware for clients that register without refresh_token
"""

from __future__ import annotations

import html
import json
import logging
import os
import secrets
import time
from pathlib import Path
from string import Template
from typing import Any

from fastmcp import FastMCP
from starlette.requests import Request
from starlette.responses import RedirectResponse, Response

from vehicle_diagnostics.storage import CRED_DIR

logger = logging.getLogger(__name__)

_TEMPLATES = (
    Path(__file__).parent / "templates"
)  # HTML templates for OAuth consent pages

# Limits on wrong passwords at the consent page.
MAX_ATTEMPTS_PER_REQUEST = 5  # then the request is cancelled
MAX_FAILURES = 10  # wrong passwords, all requests together...
FAILURE_WINDOW_S = 15 * 60  # ...within this time: every password is refused
LOCKOUT_S = 15 * 60  # for this long


class _FailureLimiter:
    """Counts wrong passwords across all requests and pauses the consent page.

    After ``max_failures`` wrong passwords within ``window_s`` seconds, every
    password (right or wrong) is refused for ``lockout_s`` seconds, so someone
    guessing learns nothing during the pause.
    """

    def __init__(self, max_failures: int, window_s: float, lockout_s: float) -> None:
        self._max = max_failures
        self._window = window_s
        self._lockout = lockout_s
        self._failures: list[float] = []
        self._blocked_until = 0.0

    def seconds_blocked(self, now: float) -> float:
        """Seconds left in the pause; 0 when passwords are accepted."""
        return max(0.0, self._blocked_until - now)

    def record_failure(self, now: float) -> None:
        self._failures = [t for t in self._failures if now - t < self._window]
        self._failures.append(now)
        if len(self._failures) >= self._max:
            self._blocked_until = now + self._lockout
            self._failures.clear()


def _password_matches(entered: str, expected: str) -> bool:
    """Compare in constant time, so response times do not reveal the password."""
    return secrets.compare_digest(entered.encode(), expected.encode())


# ---------------------------------------------------------------------------
# OAUTH 2.0 PROVIDER
# ---------------------------------------------------------------------------

if _MCP_AUTH_ENABLED := bool(os.getenv("MCP_AUTH_TOKEN")):
    import urllib.parse

    from fastmcp.server.auth.providers.in_memory import InMemoryOAuthProvider
    from mcp.server.auth.provider import (
        AccessToken,
        AuthorizationCode,
        AuthorizationParams,
        AuthorizeError,
        RefreshToken,
        construct_redirect_uri,
    )
    from mcp.server.auth.settings import ClientRegistrationOptions, RevocationOptions
    from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

    class ConsentOAuthProvider(InMemoryOAuthProvider):
        """InMemoryOAuthProvider that redirects to an HTML consent page."""

        def __init__(self, base_url: str) -> None:
            super().__init__(
                base_url=base_url,
                client_registration_options=ClientRegistrationOptions(
                    enabled=True,
                    valid_scopes=["mcp:full"],
                    default_scopes=["mcp:full"],
                ),
                revocation_options=RevocationOptions(enabled=True),
                required_scopes=["mcp:full"],
            )
            self._base_url = base_url.rstrip("/")
            self.pending: dict[
                str, tuple[OAuthClientInformationFull, AuthorizationParams]
            ] = {}

        async def authorize(
            self,
            client: OAuthClientInformationFull,
            params: AuthorizationParams,
        ) -> str:
            # The scopes are decided here, once: the consent page shows them and
            # approve grants them. No scope requested means mcp:full; a client
            # registered with scopes is limited to them, and if nothing is left
            # the request is refused instead of granting a token every call refuses.
            scopes = params.scopes or ["mcp:full"]
            if client.scope is not None:
                allowed = set(client.scope.split())
                scopes = [s for s in scopes if s in allowed]
            if not scopes:
                raise AuthorizeError(
                    error="invalid_scope",
                    error_description="No scope this client may be granted",
                )
            key = secrets.token_urlsafe(16)
            self.pending[key] = (client, params.model_copy(update={"scopes": scopes}))
            return f"{self._base_url}/oauth/consent?key={urllib.parse.quote(key)}"

        def approve(self, key: str) -> str | None:
            item = self.pending.pop(key, None)
            if item is None:
                return None
            client, params = item
            code_value = f"code_{secrets.token_hex(16)}"
            self.auth_codes[code_value] = AuthorizationCode(
                code=code_value,
                client_id=client.client_id or "",
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                scopes=params.scopes or [],
                expires_at=time.time() + 300,
                code_challenge=params.code_challenge,
            )
            return construct_redirect_uri(
                str(params.redirect_uri), code=code_value, state=params.state
            )

        def deny(self, key: str, description: str = "User denied access") -> str | None:
            item = self.pending.pop(key, None)
            if item is None:
                return None
            _, params = item
            return construct_redirect_uri(
                str(params.redirect_uri),
                error="access_denied",
                error_description=description,
                state=params.state,
            )

    class PersistentOAuthProvider(ConsentOAuthProvider):
        """ConsentOAuthProvider which persistently stores clients and tokens on disk."""

        def __init__(self, base_url: str, state_path: Path) -> None:
            super().__init__(base_url=base_url)
            self._state_path = state_path
            self._load()

        def _load(self) -> None:
            if not self._state_path.exists():
                return
            try:
                data = json.loads(self._state_path.read_text(encoding="utf-8"))
                now = time.time()
                for cdata in data.get("clients", {}).values():
                    c = OAuthClientInformationFull.model_validate(cdata)
                    if c.client_id:
                        self.clients[c.client_id] = c
                for tdata in data.get("refresh_tokens", {}).values():
                    refresh = RefreshToken.model_validate(tdata)
                    self.refresh_tokens[refresh.token] = refresh
                for tdata in data.get("access_tokens", {}).values():
                    access = AccessToken.model_validate(tdata)
                    if access.expires_at is None or access.expires_at > now:
                        self.access_tokens[access.token] = access
                self._access_to_refresh_map.update(data.get("access_to_refresh", {}))
                self._refresh_to_access_map.update(data.get("refresh_to_access", {}))
                logger.info(
                    "OAuth state loaded: %d client(s), %d access token(s)",
                    len(self.clients),
                    len(self.access_tokens),
                )
            except Exception as exc:  # noqa: BLE001 - any unreadable state: start fresh
                logger.warning("OAuth state unreadable (%s) — starting fresh", exc)
                try:
                    self._state_path.unlink()
                except OSError:
                    pass

        def _save(self) -> None:
            try:
                now = time.time()
                self._state_path.parent.mkdir(parents=True, exist_ok=True)
                data = {
                    "version": 1,
                    "clients": {
                        cid: c.model_dump(mode="json")
                        for cid, c in self.clients.items()
                    },
                    "refresh_tokens": {
                        tok: t.model_dump(mode="json")
                        for tok, t in self.refresh_tokens.items()
                    },
                    "access_tokens": {
                        tok: t.model_dump(mode="json")
                        for tok, t in self.access_tokens.items()
                        if t.expires_at is None or t.expires_at > now
                    },
                    "access_to_refresh": dict(self._access_to_refresh_map),
                    "refresh_to_access": dict(self._refresh_to_access_map),
                }
                self._state_path.write_text(
                    json.dumps(data, indent=2), encoding="utf-8"
                )
            except Exception as exc:  # noqa: BLE001 - a failed save must not stop the server
                logger.warning("Failed to save OAuth state: %s", exc)

        async def register_client(
            self, client_info: OAuthClientInformationFull
        ) -> None:
            await super().register_client(client_info)
            self._save()

        async def exchange_authorization_code(
            self,
            client: OAuthClientInformationFull,
            authorization_code: AuthorizationCode,
        ) -> OAuthToken:
            token = await super().exchange_authorization_code(
                client, authorization_code
            )
            self._save()
            return token

        async def exchange_refresh_token(
            self,
            client: OAuthClientInformationFull,
            refresh_token: RefreshToken,
            scopes: list[str],
        ) -> OAuthToken:
            token = await super().exchange_refresh_token(client, refresh_token, scopes)
            self._save()
            return token

        async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
            await super().revoke_token(token)
            self._save()

    _OAUTH_STATE_PATH = Path(
        os.getenv("MCP_OAUTH_STATE_PATH") or (CRED_DIR / "oauth_state.json")
    )
    _oauth_provider: PersistentOAuthProvider | None = PersistentOAuthProvider(
        base_url=f"http://localhost:{int(os.getenv('MCP_PORT', '8001'))}",
        state_path=_OAUTH_STATE_PATH,
    )
else:
    _oauth_provider = None


def _render_consent(
    template: str, key: str, client_name: str, scopes: list[str], error: str = ""
) -> str:
    """Fill the consent page. Every value is escaped: the client chooses its
    name and scopes when it registers, so they must never become HTML."""
    scope_items = "".join(f"<li>{html.escape(s)}</li>" for s in scopes)
    error_html = f'<p class="error">{html.escape(error)}</p>' if error else ""
    return Template(template).substitute(
        key=html.escape(key),
        client_name=html.escape(client_name),
        scope_items=scope_items,
        error_html=error_html,
    )


def _template(name: str) -> str:
    """An HTML page of templates/, read as UTF-8 on every operating system."""
    return (_TEMPLATES / name).read_text(encoding="utf-8")


def register_consent_routes(mcp: FastMCP) -> None:
    """Add the consent page (GET shows it, POST approves or denies)."""
    _CONSENT_HTML = _template("consent.html")
    _CONSENT_EXPIRED = _template("consent_expired.html")
    _failures = _FailureLimiter(MAX_FAILURES, FAILURE_WINDOW_S, LOCKOUT_S)
    _wrong_attempts: dict[str, int] = {}  # request key -> wrong passwords

    @mcp.custom_route("/oauth/consent", methods=["GET"])
    async def oauth_consent_page(request: Request) -> Response:
        if _oauth_provider is None:
            return Response("MCP auth disabled.", status_code=404)
        key = request.query_params.get("key", "")
        item = _oauth_provider.pending.get(key)
        if item is None:
            return Response(_CONSENT_EXPIRED, media_type="text/html", status_code=400)
        client, params = item
        client_name = client.client_name or client.client_id or "MCP Client"
        scopes = params.scopes or []  # decided in authorize
        return Response(
            _render_consent(_CONSENT_HTML, key, client_name, scopes),
            media_type="text/html",
        )

    @mcp.custom_route("/oauth/consent", methods=["POST"])
    async def oauth_consent_action(request: Request) -> Response:
        if _oauth_provider is None:
            return Response("MCP auth disabled.", status_code=404)
        form = await request.form()
        key = str(form.get("key", ""))
        action = str(form.get("action", "deny"))

        if action == "deny":
            _wrong_attempts.pop(key, None)
            redirect_url = _oauth_provider.deny(key)
            if redirect_url is None:
                return Response(
                    _CONSENT_EXPIRED, media_type="text/html", status_code=400
                )
            return RedirectResponse(redirect_url, status_code=302)

        item = _oauth_provider.pending.get(key)
        if item is None:
            return Response(_CONSENT_EXPIRED, media_type="text/html", status_code=400)

        now = time.monotonic()
        wait = _failures.seconds_blocked(now)
        if wait > 0:
            minutes = int(wait // 60) + 1
            return Response(
                f"Too many wrong passwords. Try again in {minutes} minute(s).",
                status_code=429,
                headers={"Retry-After": str(int(wait) + 1)},
            )

        entered = str(form.get("token", ""))
        expected = os.getenv("MCP_AUTH_TOKEN", "")
        if not _password_matches(entered, expected):
            _failures.record_failure(now)
            _wrong_attempts[key] = _wrong_attempts.get(key, 0) + 1
            if _wrong_attempts[key] >= MAX_ATTEMPTS_PER_REQUEST:
                del _wrong_attempts[key]
                redirect_url = _oauth_provider.deny(key, "Too many wrong passwords")
                if redirect_url is None:
                    return Response(
                        _CONSENT_EXPIRED, media_type="text/html", status_code=400
                    )
                return RedirectResponse(redirect_url, status_code=302)
            client, params = item
            client_name = client.client_name or client.client_id or "MCP Client"
            scopes = params.scopes or []  # decided in authorize
            page = _render_consent(
                _CONSENT_HTML,
                key,
                client_name,
                scopes,
                error="Incorrect password. Try again.",
            )
            return Response(page, media_type="text/html", status_code=401)

        _wrong_attempts.pop(key, None)
        redirect_url = _oauth_provider.approve(key)
        if redirect_url is None:
            return Response(_CONSENT_EXPIRED, media_type="text/html", status_code=400)
        return RedirectResponse(redirect_url, status_code=302)


# ---------------------------------------------------------------------------
# _RegistrationCompatMiddleware
# Some OAuth clients omit "refresh_token" from the grant_types list when
# registering (written for a client of the course version, not tried again).
# This ASGI middleware intercepts POST /register and patches the request body
# to add it, preventing a 400 error from the auth provider.
# ---------------------------------------------------------------------------


class _RegistrationCompatMiddleware:
    def __init__(self, app: Any) -> None:
        self._app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if (
            scope.get("type") == "http"
            and scope.get("path") == "/register"
            and scope.get("method") == "POST"
        ):
            chunks: list[bytes] = []
            more = True
            while more:
                msg = await receive()
                chunks.append(msg.get("body", b""))
                more = msg.get("more_body", False)
            body = b"".join(chunks)

            try:
                data = json.loads(body)
                grant_types: list[str] = data.get(
                    "grant_types", ["authorization_code", "refresh_token"]
                )
                if (
                    isinstance(grant_types, list)
                    and "authorization_code" in grant_types
                    and "refresh_token" not in grant_types
                ):
                    data["grant_types"] = grant_types + ["refresh_token"]
                    body = json.dumps(data).encode()
                    logger.info(
                        "RegistrationCompat: added refresh_token for %r",
                        data.get("client_name"),
                    )
            except (json.JSONDecodeError, TypeError):
                pass

            delivered = False

            async def patched_receive() -> Any:
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

            await self._app(scope, patched_receive, send)
        else:
            await self._app(scope, receive, send)
