"""Wrong inputs are refused before anything is saved or anyone is asked.

Each case comes from a probe of the server before this check existed: text,
true/false, NaN, negative or absurd numbers reached the files, and a text
value made every later call on that vehicle fail.
"""

from __future__ import annotations

import inspect
import json

import pytest
from fastmcp import Client

from helpers import call
from vehicle_diagnostics import tools_diagnostics
from vehicle_diagnostics.domain import NORM_RANGES

pytestmark = pytest.mark.anyio

RED, GREEN = "LAE448LW", "GRN001AA"


class Person:
    """The person at the client: confirms every form, and counts them."""

    def __init__(self) -> None:
        self.asked = 0

    async def __call__(self, message, response_type, params, context):
        self.asked += 1
        return {"confirm": True}


def _report(work_dir, serial: str) -> dict:
    path = (
        next((work_dir / "diagnostic").glob(f"*_{serial}")) / "diagnostic_report.json"
    )
    return json.loads(path.read_text())


# The check of one measured value is tested in test_domain.py.


def test_description_lists_the_measurement_ranges():
    """The model reads the ranges in the tool description: they must be the server's."""
    source = inspect.getsource(tools_diagnostics)
    for name, lo, hi in NORM_RANGES:
        assert f"{name} {lo}–{hi}" in source, name


# ── Measured values ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "value",
    ["abc", "12.6", None, True, -50, 1e9, 10.4],
    ids=["text", "numeric-text", "null", "bool", "negative", "huge", "below-range"],
)
async def test_update_with_a_wrong_value_saves_nothing(app, work_dir, value):
    before = _report(work_dir, RED)
    person = Person()
    async with Client(app, elicitation_handler=person) as c:
        args = {
            "serial_number": RED,
            "area": "electrical",
            "new_values": {"battery_voltage_v": value},
        }
        out = await call(c, "update_diagnostic_parameters", args)
        assert "error" in out
        assert person.asked == 0  # refused before the person is asked
        assert _report(work_dir, RED) == before
        # The vehicle still works: a wrong value used to break every later call.
        assert (await call(c, "get_area_breakdown", {"serial_number": RED}))[
            "overall_status"
        ] == "RED"


async def test_update_with_a_fractional_count_saves_nothing(app, work_dir):
    before = _report(work_dir, RED)
    async with Client(app, elicitation_handler=Person()) as c:
        args = {
            "serial_number": RED,
            "area": "electrical",
            "new_values": {"can_bus_error_count": 2.5},
        }
        out = await call(c, "update_diagnostic_parameters", args)
    assert out["error"].startswith("Invalid value: can_bus_error_count is a count")
    assert _report(work_dir, RED) == before


async def test_update_with_no_values_is_refused(app, work_dir):
    before = _report(work_dir, RED)
    async with Client(app, elicitation_handler=Person()) as c:
        args = {"serial_number": RED, "area": "electrical", "new_values": {}}
        out = await call(c, "update_diagnostic_parameters", args)
    assert out["error"] == "No values to update: new_values is empty."
    assert _report(work_dir, RED) == before


@pytest.mark.parametrize(
    "value",
    ["abc", "97", None, True, -40, 1e9],
    ids=["text", "numeric-text", "null", "bool", "negative", "huge"],
)
async def test_repeat_reading_with_a_wrong_value_saves_nothing(app, work_dir, value):
    # LAE448LW: ADAS 96 is GREEN but uncertain, so a repeat reading is wanted.
    before = _report(work_dir, RED)
    person = Person()
    async with Client(app, elicitation_handler=person) as c:
        args = {
            "serial_number": RED,
            "parameter": "adas_calibration_score",
            "value": value,
        }
        out = await call(c, "record_repeat_reading", args)
    assert "error" in out
    assert person.asked == 0
    assert _report(work_dir, RED) == before


# ── Sales ──────────────────────────────────────────────────────────────────


async def _an_unsold_vehicle(client) -> str:
    rows = (await call(client, "unsold_vehicles", {"days_threshold": 0}))["result"]
    return min(r["serial_number"] for r in rows)


def _sale(serial: str, **changes) -> dict:
    return {
        "serial_number": serial,
        "customer_name": "Test Customer",
        "customer_id": "CUST-999",
        "sale_price_eur": 20000.0,
        "dealer": "Test Dealer",
    } | changes


@pytest.mark.parametrize(
    "changes",
    [
        {"sale_price_eur": -5000},
        {"sale_price_eur": 0},
        {"sale_price_eur": 1_000_001},
        {"sale_price_eur": 1e30},
        {"sale_price_eur": "abc"},
        {"sale_price_eur": "21000"},
        {"sale_price_eur": "NaN"},
        {"sale_price_eur": True},
        {"warranty_years": -2},
        {"warranty_years": 11},
        {"warranty_years": 2.5},
        {"warranty_years": "3"},
        {"customer_name": ""},
        {"customer_name": "   "},
        {"customer_id": "x" * 101},
        {"dealer": ""},
    ],
    ids=lambda c: f"{next(iter(c))}={next(iter(c.values()))!r}"[:40],
)
async def test_sale_with_a_wrong_value_is_refused(client, changes):
    serial = await _an_unsold_vehicle(client)
    out = await call(client, "register_sale", _sale(serial, **changes))
    assert "error" in out
    # Nothing was sold: the vehicle is still unsold.
    assert serial == await _an_unsold_vehicle(client)


@pytest.mark.parametrize(
    "changes",
    [
        {"sale_price_eur": 1_000_000},
        {"sale_price_eur": 0.01},
        {"sale_price_eur": 18500},
        {"warranty_years": 0},
        {"warranty_years": 10},
    ],
)
async def test_sale_at_the_limits_is_accepted(client, changes):
    serial = await _an_unsold_vehicle(client)
    out = await call(client, "register_sale", _sale(serial, **changes))
    assert out["sold"] is True


# ── Counts in queries ──────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "tool, args",
    [
        ("find_similar_cases", {"serial_number": RED, "top_k": 0}),
        ("find_similar_cases", {"serial_number": RED, "top_k": -1}),
        ("find_similar_cases", {"serial_number": RED, "top_k": "3"}),
        ("top_customers", {"top_k": 0}),
        ("top_customers", {"top_k": -1}),
        ("unsold_vehicles", {"days_threshold": -10}),
        ("unsold_vehicles", {"days_threshold": "30"}),
    ],
)
async def test_query_with_a_wrong_count_is_refused(client, tool, args):
    assert "error" in await call(client, tool, args)


async def test_query_counts_at_the_limits_are_accepted(client):
    assert "error" not in await call(
        client, "find_similar_cases", {"serial_number": RED, "top_k": 1}
    )
    assert "error" not in await call(client, "top_customers", {"top_k": 1})
    assert "error" not in await call(client, "unsold_vehicles", {"days_threshold": 0})


# ── Free text: a limit keeps one call from filling the disk ────────────────


def _intervention(**changes) -> dict:
    return {"serial_number": RED, "primary_area": "electrical"} | changes


@pytest.mark.parametrize(
    "changes, accepted",
    [
        ({"technician_notes": "x" * 1_000}, True),
        ({"technician_notes": "x" * 1_001}, False),
        ({"actions_taken": ["x" * 200] * 20}, True),
        ({"actions_taken": ["x" * 201]}, False),
        ({"actions_taken": ["Replace battery"] * 21}, False),
    ],
    ids=["notes-1000", "notes-1001", "20-actions", "action-201", "21-actions"],
)
async def test_intervention_text_limits(client, work_dir, changes, accepted):
    before = _report(work_dir, RED)
    out = await call(client, "log_intervention", _intervention(**changes))
    assert ("error" not in out) is accepted
    if not accepted:
        assert _report(work_dir, RED) == before


@pytest.mark.parametrize(
    "length, accepted", [(10_000, True), (10_001, False)], ids=["10000", "10001"]
)
async def test_note_length_limit(client, work_dir, length, accepted):
    args = {"title": "long_note", "content": "x" * length}
    out = await call(client, "log_technical_note", args)
    assert ("error" not in out) is accepted
    assert (work_dir / "notes" / "long_note.json").exists() is accepted


async def test_promotion_action_length_limit(client, work_dir):
    before = _report(work_dir, GREEN)
    args = {"serial_number": GREEN, "performed_action": "x" * 1_001}
    out = await call(client, "confirm_repair_and_promote", args)
    assert "error" in out
    assert _report(work_dir, GREEN) == before
