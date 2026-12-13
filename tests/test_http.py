"""HTTP side: health routes, consent page, OAuth flow, registration middleware, command line."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from helpers import check_snapshot
from vehicle_diagnostics import __main__ as command_line
from vehicle_diagnostics import __version__, auth, server, storage
from vehicle_diagnostics.__main__ import main as cli_main


@pytest.fixture
def http(app):
    with TestClient(app.http_app(path="/mcp"), follow_redirects=False) as c:
        yield c


def test_routes_without_auth(http):
    assert server._MCP_AUTH_ENABLED is False
    assert http.get("/health").json() == {
        "status": "ok",
        "version": __version__,
        "auth_enabled": False,
    }
    assert http.get("/auth-status").json() == {"mcp_auth_enabled": False}
    for response in (http.get("/oauth/consent"), http.post("/oauth/consent", data={})):
        assert (response.status_code, response.text) == (404, "MCP auth disabled.")


def _run_with_password(tmp_path: Path, args: list[str], **settings: str):
    """Runs Python in a child process with a fake password."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("MCP_")}
    env["MCP_AUTH_TOKEN"] = "probe-password"
    env["MCP_OAUTH_STATE_PATH"] = str(tmp_path / "oauth_state.json")
    env.update(settings)
    return subprocess.run(
        [sys.executable, *args],
        check=False,
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def _run_auth_probe(tmp_path: Path, **settings: str) -> dict:
    probe = Path(__file__).with_name("auth_probe.py")
    done = _run_with_password(tmp_path, [str(probe), str(tmp_path)], **settings)
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_oauth_flow_with_auth(tmp_path: Path):
    result = _run_auth_probe(tmp_path)
    # #3: the client name chosen at registration reaches the page escaped.
    # #4: per_request_limit cancels a request after 5 wrong passwords;
    #     global_limit refuses even the right password after 10 wrong ones.
    check_snapshot("oauth_flow", result)


def test_sign_in_links_use_the_server_port(tmp_path: Path):
    result = _run_auth_probe(tmp_path, MCP_PORT="8002")
    assert result["authorize_redirect"] == "http://localhost:8002/oauth/consent"


def test_password_matches():
    assert auth._password_matches("secret", "secret")
    assert not auth._password_matches("secreT", "secret")
    assert not auth._password_matches("", "secret")
    assert auth._password_matches("pässword", "pässword")  # non-ASCII is fine


def test_failure_limiter_pauses_after_too_many_failures():
    limiter = auth._FailureLimiter(max_failures=3, window_s=60, lockout_s=100)
    limiter.record_failure(0)
    limiter.record_failure(10)
    assert limiter.seconds_blocked(10) == 0
    limiter.record_failure(20)  # third within 60 s: pause until 120
    assert limiter.seconds_blocked(20) == 100
    assert limiter.seconds_blocked(119) == 1
    assert limiter.seconds_blocked(120) == 0


def test_failure_limiter_forgets_old_failures():
    limiter = auth._FailureLimiter(max_failures=3, window_s=60, lockout_s=100)
    limiter.record_failure(0)
    limiter.record_failure(30)
    limiter.record_failure(70)  # the one at 0 is older than 60 s
    assert limiter.seconds_blocked(70) == 0
    limiter.record_failure(75)  # 30, 70, 75 are within 60 s
    assert limiter.seconds_blocked(75) == 100


def test_consent_page_escapes_every_value():
    """#3: name, scopes, key and error message never become HTML."""
    template = (auth._TEMPLATES / "consent.html").read_text()
    attack = '<script>alert("x")</script>'
    page = auth._render_consent(
        template, key='k"><b>', client_name=attack, scopes=[attack], error=attack
    )
    assert "<script>" not in page
    assert '"><b>' not in page
    assert page.count("&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;") == 3
    assert 'value="k&quot;&gt;&lt;b&gt;"' in page


class _Recorder:
    def __init__(self):
        self.body = None

    async def __call__(self, scope, receive, send):
        self.body = (await receive())["body"]


async def _run_middleware(path: str, body: dict) -> dict:
    inner = _Recorder()
    raw = json.dumps(body).encode()
    sent = False

    async def receive():
        nonlocal sent
        sent = True
        return {"type": "http.request", "body": raw, "more_body": False}

    scope = {"type": "http", "path": path, "method": "POST"}
    await server._RegistrationCompatMiddleware(inner)(scope, receive, None)
    return json.loads(inner.body)


@pytest.mark.anyio
async def test_registration_middleware():
    added = await _run_middleware("/register", {"grant_types": ["authorization_code"]})
    assert added["grant_types"] == ["authorization_code", "refresh_token"]
    kept = await _run_middleware("/register", {"grant_types": ["client_credentials"]})
    assert kept["grant_types"] == ["client_credentials"]
    other = await _run_middleware("/token", {"grant_types": ["authorization_code"]})
    assert other["grant_types"] == ["authorization_code"]


def test_command_line_defaults():
    """#9: the server accepts connections from this computer only, and no option
    changes that (there is no --host)."""
    defaults = {p.name: p.default for p in cli_main.params}
    assert defaults == {"port": None, "verbose": 0, "reset_data": False}


def test_server_listens_on_this_computer_only(monkeypatch, work_dir):
    result, listened = _start_without_serving(monkeypatch, [])
    assert result.exit_code == 0, result.output
    assert listened["host"] == "127.0.0.1"
    result, _ = _start_without_serving(monkeypatch, ["--host", "0.0.0.0"])
    assert result.exit_code == 2 and "No such option: --host" in result.output


def test_startup_messages_are_plain_ascii(monkeypatch, work_dir):
    """A Windows console or log file may not encode '→': the server used to crash
    on start when its output was not a terminal."""
    result, _ = _start_without_serving(monkeypatch, [])
    assert result.exit_code == 0, result.output
    assert "Ferus Diagnostics Server at http://127.0.0.1:8001/mcp" in result.output
    result.output.encode("ascii")


def _start_without_serving(monkeypatch, args: list[str]):
    import dotenv
    import uvicorn
    from click.testing import CliRunner

    listened = {}
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(uvicorn, "run", lambda app, **k: listened.update(k, app=app))
    # These tests must pass also while a real server is using the port.
    monkeypatch.setattr(command_line, "_hold_port", lambda port: nullcontext())
    return CliRunner().invoke(cli_main, args), listened


@pytest.mark.parametrize("options", [[], ["--reset-data"]])
def test_a_second_server_does_not_touch_the_data(monkeypatch, work_dir, options):
    """The port used to be checked last: a second start restored the data of the
    server already running, then failed."""
    import dotenv
    from click.testing import CliRunner

    storage.ensure_work_data()
    (work_dir / "changes.jsonl").write_text("the first server's log")
    saving = work_dir / "notes" / "note.json.partial"
    saving.write_text("the first server is saving this")
    before = {p: p.stat().st_mtime_ns for p in work_dir.rglob("*") if p.is_file()}

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setenv("MCP_PORT", "8001")  # put back at the end: main changes it
    with socket.create_server(("127.0.0.1", 0)) as first:
        port = first.getsockname()[1]
        result = CliRunner().invoke(cli_main, ["--port", str(port), *options])
    assert result.exit_code == 1
    assert f"Port {port} is not available" in result.output
    after = {p: p.stat().st_mtime_ns for p in work_dir.rglob("*") if p.is_file()}
    assert after == before


@pytest.mark.parametrize(
    ("args", "setting", "refused"),
    [
        (["--port", "70000"], "8001", "70000"),
        (["--port", "-1"], "8001", "-1"),
        (["--port", "0"], "8001", "0"),  # used to start on 8001 without a word
        ([], "65536", "65536"),
        ([], "0", "0"),
        ([], "abc", "abc"),
    ],
)
def test_a_port_that_does_not_exist_is_refused_with_a_message(
    monkeypatch, work_dir, args, setting, refused
):
    monkeypatch.setenv("MCP_PORT", setting)
    result, listened = _start_without_serving(monkeypatch, args)
    assert result.exit_code == 1
    assert f"Port {refused} does not exist" in result.output
    assert not listened
    assert not work_dir.exists()


def test_a_wrong_port_is_refused_also_with_a_password(tmp_path: Path):
    """The sign-in links are built with the port when the server is imported: the
    MCP library used to stop there, with a Python error."""
    done = _run_with_password(
        tmp_path, ["-m", "vehicle_diagnostics", "--port", "70000"]
    )
    assert done.returncode == 1
    assert "Port 70000 does not exist" in done.stderr
    assert "Traceback" not in done.stderr


def test_an_empty_port_setting_means_the_default(monkeypatch, work_dir):
    monkeypatch.setenv("MCP_PORT", "")
    result, listened = _start_without_serving(monkeypatch, [])
    assert result.exit_code == 0, result.output
    assert listened["port"] == 8001


def test_the_port_is_free_again_when_the_server_starts(monkeypatch, work_dir):
    import dotenv
    import uvicorn
    from click.testing import CliRunner

    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    listened = []

    def listen(app, host, port, **kwargs):
        with socket.create_server((host, port)):
            listened.append(port)

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr(uvicorn, "run", listen)
    monkeypatch.setenv("MCP_PORT", "8001")
    result = CliRunner().invoke(cli_main, ["--port", str(port)])
    assert result.exit_code == 0, result.output
    assert listened == [port]


def test_port_option_reaches_the_sign_in_links(monkeypatch, work_dir):
    """--port used to be ignored by the sign-in links, which kept MCP_PORT."""
    monkeypatch.setenv("MCP_PORT", "8009")
    result, listened = _start_without_serving(monkeypatch, ["--port", "8002"])
    assert result.exit_code == 0, result.output
    assert listened["port"] == 8002
    assert os.environ["MCP_PORT"] == "8002"  # read by auth.py when it is imported


def test_server_refuses_requests_not_addressed_to_this_computer(monkeypatch, work_dir):
    from vehicle_diagnostics.local_only import LocalOnlyMiddleware

    result, listened = _start_without_serving(monkeypatch, [])
    assert result.exit_code == 0, result.output
    assert isinstance(listened["app"], LocalOnlyMiddleware)  # the outermost layer


@pytest.mark.parametrize(
    ("host", "origin", "status"),
    [
        ("localhost:8001", None, 200),
        ("127.0.0.1:8001", None, 200),
        ("[::1]:8001", None, 200),
        ("localhost", None, 200),
        ("localhost:8001", "http://localhost:6274", 200),
        ("localhost:8001", "https://127.0.0.1", 200),
        # DNS rebinding: a page of another site reaches the server under its own name.
        ("evil.example:8001", None, 421),
        ("evil.example:8001", "http://evil.example:8001", 421),
        ("localhost.evil.example", None, 421),
        ("127.0.0.1.evil.example:8001", None, 421),
        ("", None, 421),
        ("localhost:8001", "http://evil.example:8001", 403),
        ("localhost:8001", "http://localhost.evil.example", 403),
        ("localhost:8001", "null", 403),
    ],
)
def test_local_only_middleware(app, host, origin, status):
    from vehicle_diagnostics.local_only import LocalOnlyMiddleware

    headers = {"host": host} | ({"origin": origin} if origin is not None else {})
    with TestClient(LocalOnlyMiddleware(app.http_app(path="/mcp"))) as http:
        assert http.get("/health", headers=headers).status_code == status
