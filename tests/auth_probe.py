"""Walk through the OAuth consent flow with authentication on, and print what happened as JSON.

Authentication is decided when the server module is imported, so this runs in a
child process started by test_http.py with MCP_AUTH_TOKEN set. Usage:
    python auth_probe.py <temporary folder>
"""

from __future__ import annotations

import base64
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).parent))

from starlette.testclient import TestClient

from helpers import use_data_root
from vehicle_diagnostics import auth, server

REDIRECT = "http://localhost:9999/callback"
VERIFIER = "v" * 64
CHALLENGE = (
    base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest())
    .rstrip(b"=")
    .decode()
)


def main(root: Path) -> None:
    use_data_root(setattr, root)
    app = server._RegistrationCompatMiddleware(server.build_app().http_app(path="/mcp"))
    out: dict = {"auth_enabled": server._MCP_AUTH_ENABLED}
    with TestClient(
        app, base_url="http://localhost:8001", follow_redirects=False
    ) as http:
        out["health"] = http.get("/health").json()
        out["auth_status"] = http.get("/auth-status").json()
        out["mcp_without_token"] = http.post("/mcp", json={}).status_code

        # Registration without refresh_token: the middleware adds it.
        reg = http.post(
            "/register",
            json={
                "redirect_uris": [REDIRECT],
                "client_name": "<b>Probe</b>",
                "grant_types": ["authorization_code"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
            },
        )
        out["register_status"] = reg.status_code
        client = reg.json()
        out["register_grant_types"] = client.get("grant_types")

        def start(scope: str | None = "mcp:full") -> str:
            params = {
                "response_type": "code",
                "client_id": client["client_id"],
                "redirect_uri": REDIRECT,
                "code_challenge": CHALLENGE,
                "code_challenge_method": "S256",
                "state": "xyz",
            }
            if scope is not None:
                params["scope"] = scope
            r = http.get("/authorize", params=params)
            location = r.headers["location"]
            out["authorize_redirect"] = location.split("?")[0]
            return parse_qs(urlparse(location).query)["key"][0]

        out["consent_unknown_key"] = http.get(
            "/oauth/consent", params={"key": "nope"}
        ).status_code

        key = start()
        page = http.get("/oauth/consent", params={"key": key})
        out["consent_page_status"] = page.status_code
        out["consent_page_client_name"] = {
            "raw": "<b>Probe</b>" in page.text,
            "escaped": "&lt;b&gt;Probe&lt;/b&gt;" in page.text,
        }

        wrong = http.post(
            "/oauth/consent", data={"key": key, "action": "approve", "token": "wrong"}
        )
        out["wrong_password"] = [
            wrong.status_code,
            "Incorrect password. Try again." in wrong.text,
        ]

        right = http.post(
            "/oauth/consent",
            data={"key": key, "action": "approve", "token": "probe-password"},
        )
        query = parse_qs(urlparse(right.headers["location"]).query)
        out["right_password"] = [right.status_code, sorted(query), query["state"][0]]

        reused = http.post(
            "/oauth/consent",
            data={"key": key, "action": "approve", "token": "probe-password"},
        )
        out["reused_key"] = reused.status_code

        token = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": query["code"][0],
                "redirect_uri": REDIRECT,
                "client_id": client["client_id"],
                "code_verifier": VERIFIER,
            },
        )
        out["token_status"] = token.status_code
        access = token.json().get("access_token", "")
        out["token_fields"] = sorted(token.json())
        out["mcp_with_token"] = (
            http.post(
                "/mcp",
                headers={"Authorization": f"Bearer {access}"},
                json={},
            ).status_code
            != 401
        )

        # A client that asks for no scope gets what the consent page showed.
        key = start(scope=None)
        page = http.get("/oauth/consent", params={"key": key})
        approved = http.post(
            "/oauth/consent",
            data={"key": key, "action": "approve", "token": "probe-password"},
        )
        code = parse_qs(urlparse(approved.headers["location"]).query)["code"][0]
        token = http.post(
            "/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": REDIRECT,
                "client_id": client["client_id"],
                "code_verifier": VERIFIER,
            },
        ).json()
        out["without_scope"] = {
            "page_shows_mcp_full": "<li>mcp:full</li>" in page.text,
            "token_scope": token.get("scope"),
            "mcp_status_refused": http.post(
                "/mcp",
                headers={"Authorization": f"Bearer {token.get('access_token', '')}"},
                json={},
            ).status_code
            in (401, 403),
        }

        # A client registered with no usable scope is refused at once, before any
        # consent page: the page and the token could not show the same scopes.
        blank = http.post(
            "/register",
            json={
                "redirect_uris": [REDIRECT],
                "client_name": "Blank scope",
                "grant_types": ["authorization_code", "refresh_token"],
                "response_types": ["code"],
                "token_endpoint_auth_method": "none",
                "scope": "   ",
            },
        )
        refused = http.get(
            "/authorize",
            params={
                "response_type": "code",
                "client_id": blank.json()["client_id"],
                "redirect_uri": REDIRECT,
                "code_challenge": CHALLENGE,
                "code_challenge_method": "S256",
                "state": "xyz",
            },
        )
        location = refused.headers.get("location", "")
        query = parse_qs(urlparse(location).query)
        out["blank_scope_client"] = [
            blank.status_code,
            refused.status_code,
            location.split("?")[0],
            query.get("error"),
            query.get("state"),
        ]

        key = start()
        deny = http.post("/oauth/consent", data={"key": key, "action": "deny"})
        query = parse_qs(urlparse(deny.headers["location"]).query)
        out["deny"] = [deny.status_code, query.get("error"), query.get("state")]

        def wrong_password(key: str):
            return http.post(
                "/oauth/consent", data={"key": key, "action": "approve", "token": "no"}
            )

        # #4: five wrong passwords on one request cancel it (1 wrong so far).
        key = start()
        answers = [wrong_password(key) for _ in range(auth.MAX_ATTEMPTS_PER_REQUEST)]
        query = parse_qs(urlparse(answers[-1].headers["location"]).query)
        out["per_request_limit"] = [
            [a.status_code for a in answers],
            query.get("error"),
            query.get("error_description"),
        ]
        out["cancelled_key"] = wrong_password(key).status_code

        # #4: 6 wrong so far; 4 more reach 10 and pause every password.
        key = start()
        statuses = [wrong_password(key).status_code for _ in range(4)]
        right = http.post(
            "/oauth/consent",
            data={"key": key, "action": "approve", "token": "probe-password"},
        )
        out["global_limit"] = [
            statuses,
            right.status_code,
            int(right.headers.get("retry-after", 0)) > 0,
        ]

    state = json.loads(auth._OAUTH_STATE_PATH.read_text())
    out["state_file"] = {
        k: len(v) if isinstance(v, dict) else v for k, v in state.items()
    }
    print(json.dumps(out))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
