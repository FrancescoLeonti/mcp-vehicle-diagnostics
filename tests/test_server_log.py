"""The server log: a refusal is one line, a bug keeps its traceback.

fastmcp logs every tool error with its full traceback. In a test with a real
client, a RED promotion refused as designed filled the terminal with red boxes
and looked like a crash.
"""

from __future__ import annotations

import logging

import pytest

from helpers import call
from vehicle_diagnostics import tools_diagnostics

pytestmark = pytest.mark.anyio

FASTMCP_LOG = "fastmcp.server.server"


def _records(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.name == FASTMCP_LOG]


async def test_a_refusal_is_one_line(client, caplog):
    caplog.set_level(logging.INFO, logger=FASTMCP_LOG)
    out = await call(
        client, "confirm_repair_and_promote", {"serial_number": "YTE779WF"}
    )
    assert out["error"].startswith("Promotion BLOCKED.")
    [record] = _records(caplog)
    assert record.levelname == "INFO"
    assert record.exc_info is None
    assert record.getMessage() == (
        "Refused: tool 'confirm_repair_and_promote': Promotion BLOCKED. "
        "The following areas are in RED status and require intervention:"
    )


async def test_invalid_arguments_are_one_line(client, caplog):
    caplog.set_level(logging.INFO, logger=FASTMCP_LOG)
    out = await call(client, "top_customers", {"top_k": 0})
    assert "error" in out
    [record] = _records(caplog)
    assert record.exc_info is None
    assert record.getMessage().startswith("Invalid arguments: tool 'top_customers': ")


async def test_a_bug_keeps_its_traceback(client, caplog, monkeypatch):
    """The client gets no internal detail (it could be a path with the user name);
    the log keeps the whole traceback."""

    def broken(serial):
        raise PermissionError(r"[Errno 13] Permission denied: 'D:\private\x.json'")

    monkeypatch.setattr(tools_diagnostics, "_find_vehicle", broken)
    caplog.set_level(logging.INFO, logger=FASTMCP_LOG)
    out = await call(client, "get_area_breakdown", {"serial_number": "LAE448LW"})
    assert "error" in out
    assert "private" not in out["error"] and "Errno" not in out["error"]
    [record] = _records(caplog)
    assert record.levelname == "ERROR"
    assert isinstance(record.exc_info[1], PermissionError)
