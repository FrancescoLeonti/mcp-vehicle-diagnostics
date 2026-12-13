"""Every saved change leaves one line in the change log, and nothing else does."""

from __future__ import annotations

import codecs
import logging
from datetime import datetime

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from mcp.types import Implementation
from test_robustness import OTHER, RED, UNSOLD, VALID

from helpers import call

pytestmark = pytest.mark.anyio

YELLOW, ALL_GREEN = "YLW002BB", "GRN001AA"
PROGRAM = Implementation(name="test-program", version="1.2")


async def _accepts(message, response_type, params, context):
    return {"confirm": True}


async def _declines(message, response_type, params, context):
    return ElicitResult(action="decline")


async def _history(client, **args) -> list[dict]:
    return (await call(client, "get_change_history", args))["result"]


async def _save(client, tool: str, args: dict) -> None:
    out = await call(client, tool, args)
    assert "error" not in out, (tool, out)


# Tool, arguments, then what the line must say.
CHANGES = [
    (
        "log_intervention",
        VALID["log_intervention"] | {"technician_notes": "private remark"},
        None,
        {
            "primary_area": "electrical",
            "actions_taken": ["Replace CAN gateway"],
            "outcome": "OPEN",
        },
        False,
    ),
    (
        "update_diagnostic_parameters",
        {
            "serial_number": OTHER,
            "area": "electrical",
            "new_values": {"battery_voltage_v": 12.6, "battery_soh_pct": 95},
        },
        {"battery_voltage_v": 11.77, "battery_soh_pct": 51},
        {"battery_voltage_v": 12.6, "battery_soh_pct": 95},
        True,
    ),
    (
        "record_repeat_reading",
        VALID["record_repeat_reading"],
        {"adas_calibration_score": [96]},
        {"adas_calibration_score": [96, 97]},
        True,
    ),
    (
        "confirm_repair_and_promote",
        {"serial_number": YELLOW},
        {"status": "FAIL"},
        {"status": "PASS", "resolved_cases": []},
        True,
    ),
    (
        "confirm_repair_and_promote",
        {"serial_number": ALL_GREEN},
        {"status": "FAIL"},
        {"status": "PASS", "resolved_cases": []},
        False,
    ),
    (
        "register_sale",
        VALID["register_sale"],
        {"sold": False},
        {
            "sold": True,
            "customer_id": "CUST-999",
            "sale_price_eur": 20000,
            "dealer": "Test Dealer",
        },
        False,
    ),
    (
        "log_technical_note",
        {"title": "probe", "content": "private text"},
        None,
        {"note": "probe"},
        False,
    ),
]


@pytest.mark.parametrize(
    ("tool", "args", "before", "after", "confirmed"),
    CHANGES,
    ids=[f"{c[0]}-{c[1].get('serial_number')}" for c in CHANGES],
)
async def test_a_change_leaves_one_exact_line(
    app, work_dir, tool, args, before, after, confirmed
):
    async with Client(app, elicitation_handler=_accepts, client_info=PROGRAM) as client:
        assert await _history(client) == []
        await _save(client, tool, args)
        [line] = await _history(client)
    age = datetime.now().astimezone() - datetime.fromisoformat(line.pop("time"))
    assert 0 <= age.total_seconds() < 60
    assert line == {
        "tool": tool,
        "serial_number": args.get("serial_number"),
        "before": before,
        "after": after,
        "confirmed_by_person": confirmed,
        "program": "test-program 1.2",
    }
    written = (work_dir / "changes.jsonl").read_text(encoding="utf-8")
    assert "private" not in written
    assert "Test Customer" not in written


async def test_what_is_not_saved_leaves_no_line(app, work_dir):
    async with Client(app, elicitation_handler=_declines) as client:
        for tool, args in [
            ("update_diagnostic_parameters", VALID["update_diagnostic_parameters"]),
            ("record_repeat_reading", VALID["record_repeat_reading"]),
            ("confirm_repair_and_promote", {"serial_number": YELLOW}),
            ("confirm_repair_and_promote", {"serial_number": OTHER}),  # RED
            ("register_sale", VALID["register_sale"] | {"serial_number": RED}),  # FAIL
        ]:
            await call(client, tool, args)
        assert await _history(client) == []
    assert not (work_dir / "changes.jsonl").exists()


async def test_newest_first_by_vehicle_and_limited(app):
    async with Client(app, elicitation_handler=_accepts) as client:
        await _save(client, "log_intervention", VALID["log_intervention"])
        await _save(client, "register_sale", VALID["register_sale"])
        await _save(client, "confirm_repair_and_promote", {"serial_number": ALL_GREEN})
        serials = [c["serial_number"] for c in await _history(client)]
        assert serials == [ALL_GREEN, UNSOLD, RED]
        assert [c["tool"] for c in await _history(client, serial_number=RED)] == [
            "log_intervention"
        ]
        assert await _history(client, serial_number=OTHER) == []
        assert len(await _history(client, limit=2)) == 2
        out = await call(client, "get_change_history", {"serial_number": "AAA000AA"})
        assert "AAA000AA" in out["error"]


async def test_half_a_line_does_not_hide_the_others(app, work_dir):
    """The server stopped in the middle of a line: only that one is lost."""
    log = work_dir / "changes.jsonl"
    async with Client(app, elicitation_handler=_accepts) as client:
        await _save(client, "log_intervention", VALID["log_intervention"])
        with log.open("ab") as f:
            f.write(b'{"time": "2026-12-12T18:')
        await _save(client, "register_sale", VALID["register_sale"])
        tools = [c["tool"] for c in await _history(client)]
    assert tools == ["register_sale", "log_intervention"]


@pytest.mark.parametrize("line", ["[]", "5", "{}", '{"tool": "register_sale"}'])
async def test_a_line_that_is_not_a_change_is_skipped(app, work_dir, line):
    """The file can be edited by hand: one wrong line used to stop the whole tool."""
    async with Client(app, elicitation_handler=_accepts) as client:
        await _save(client, "log_intervention", VALID["log_intervention"])
        with (work_dir / "changes.jsonl").open("a", encoding="utf-8") as f:
            f.write(line + "\n")
        assert len(await _history(client)) == 1
        assert len(await _history(client, serial_number=RED)) == 1


async def test_a_log_saved_again_by_an_editor_keeps_its_first_line(app, work_dir):
    """Some Windows editors put an invisible mark (BOM) at the start of the file."""
    log = work_dir / "changes.jsonl"
    async with Client(app, elicitation_handler=_accepts) as client:
        await _save(client, "log_intervention", VALID["log_intervention"])
        log.write_bytes(codecs.BOM_UTF8 + log.read_bytes())
        await _save(client, "register_sale", VALID["register_sale"])
        assert len(await _history(client)) == 2


async def test_a_saved_change_is_not_reported_as_failed(app, work_dir, caplog):
    """The change is already saved when the line is written: if the disk refuses
    the line, the answer stays true and the server log has the line."""
    (work_dir / "changes.jsonl").mkdir()  # nothing can be written there
    async with Client(app, elicitation_handler=_accepts) as client:
        with caplog.at_level(logging.ERROR):
            await _save(client, "register_sale", VALID["register_sale"])
        out = await call(client, "register_sale", VALID["register_sale"])
    assert "already been sold" in out["error"]
    assert "Change saved but not logged" in caplog.text
    assert "CUST-999" in caplog.text
