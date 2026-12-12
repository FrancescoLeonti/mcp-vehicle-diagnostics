"""Wrong arguments on every tool: a clear refusal, never a crash, nothing written.

Each argument of each of the 23 tools gets values of the wrong kind (text for
numbers and the other way round, null, huge text, unknown options), while the
other arguments stay valid. The answer must be a result or a clear error, never
an unhandled Python exception, and an error must leave the data untouched.
A tool labelled as read-only must leave it untouched even when it succeeds.
"""

from __future__ import annotations

import hashlib

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult

from helpers import call

pytestmark = pytest.mark.anyio

RED, OTHER, UNSOLD = "LAE448LW", "WDL553JM", "VTA892LP"

# One valid call per tool; each test changes one argument at a time.
VALID: dict[str, dict] = {
    "list_vehicles": {"category": "diagnostic"},
    "get_diagnostic_details": {"serial_number": RED},
    "get_area_breakdown": {"serial_number": RED},
    "check_conformity": {"serial_number": RED},
    "get_vehicle_status": {"serial_number": RED},
    "get_fleet_anomalies": {},
    "find_similar_cases": {"serial_number": RED, "top_k": 3},
    "compare_vehicles": {"serial_a": RED, "serial_b": OTHER},
    "get_change_history": {"serial_number": RED, "limit": 5},
    "log_intervention": {
        "serial_number": RED,
        "primary_area": "electrical",
        "actions_taken": ["Replace CAN gateway"],
        "outcome": "OPEN",
        "technician_notes": "",
    },
    "update_diagnostic_parameters": {
        "serial_number": RED,
        "area": "electrical",
        "new_values": {"can_bus_error_count": 0},
    },
    "record_repeat_reading": {
        "serial_number": RED,
        "parameter": "adas_calibration_score",
        "value": 97,
    },
    "confirm_repair_and_promote": {"serial_number": RED, "performed_action": ""},
    "generate_repair_report": {"serial_number": RED, "use_sampling": False},
    "log_technical_note": {"title": "probe", "content": "text", "serial_number": RED},
    "register_sale": {
        "serial_number": UNSOLD,
        "customer_name": "Test Customer",
        "customer_id": "CUST-999",
        "sale_price_eur": 20000,
        "dealer": "Test Dealer",
        "warranty_years": 3,
    },
    "unsold_vehicles": {"days_threshold": 30},
    "sales_summary": {},
    "revenue_by_model": {},
    "top_customers": {"top_k": 5},
    "fleet_stats": {},
    "failure_area_heatmap": {},
    "avg_time_to_pass": {"model_filter": "Lepus"},
}

NOT_A_NUMBER = ["abc", "12", None, True, [], {}, -1e12, 1e12]
NOT_A_TEXT = [123, None, True, [], {}, "x" * 20_000, "../../outside", ""]


def _wrong_values(schema: dict) -> list:
    kinds = {schema.get("type")} | {s.get("type") for s in schema.get("anyOf", [])}
    if "enum" in schema:
        return ["NOT_AN_OPTION", None, 1]
    if kinds & {"number", "integer"}:
        return NOT_A_NUMBER
    if "array" in kinds:
        return ["text", [1, 2], [None], ["x" * 20_000], None]
    if "object" in kinds:
        return ["text", [], {"unknown_parameter": 1}, {"battery_voltage_v": "x"}]
    if "boolean" in kinds:
        return ["yes", 2, None, []]
    return NOT_A_TEXT


def _fingerprint(work_dir) -> str:
    """One hash of every file under the working data: names and contents."""
    h = hashlib.sha256()
    for path in sorted(work_dir.rglob("*")):
        if path.is_file():
            h.update(str(path.relative_to(work_dir)).encode())
            h.update(path.read_bytes())
    return h.hexdigest()


async def _declines(message, response_type, params, context):
    """The person says no to every form: nothing behind a form can be saved."""
    return ElicitResult(action="decline")


async def test_every_tool_is_covered(client):
    names = {t.name for t in await client.list_tools()}
    assert names == set(VALID)


async def test_every_tool_declares_its_effect(client):
    for tool in await client.list_tools():
        label = tool.annotations
        assert label is not None, tool.name
        assert label.readOnlyHint is not None, tool.name
        assert label.readOnlyHint or label.destructiveHint is not None, tool.name


async def test_read_only_tools_change_nothing(client, work_dir):
    readers = [t.name for t in await client.list_tools() if t.annotations.readOnlyHint]
    assert readers
    for name in readers:
        before = _fingerprint(work_dir)
        out = await call(client, name, VALID[name])
        assert "error" not in out, name
        assert _fingerprint(work_dir) == before, name


@pytest.mark.parametrize("tool", sorted(VALID))
async def test_wrong_arguments_never_crash_nor_write(app, work_dir, tool):
    async with Client(app, elicitation_handler=_declines) as c:
        schema = next(t for t in await c.list_tools() if t.name == tool).inputSchema
        cases = [
            (name, value)
            for name, prop in schema.get("properties", {}).items()
            for value in _wrong_values(prop)
        ] + [("unexpected_argument", 1)]
        problems = []
        for name, value in cases:
            before = _fingerprint(work_dir)
            try:
                out = await call(c, tool, VALID[tool] | {name: value})
            except Exception as e:  # noqa: BLE001 - any failure to read the answer counts
                problems.append(f"{name}={value!r:.40}: {type(e).__name__}: {e}")
                continue
            error = out.get("error") if isinstance(out, dict) else None
            if error is None:
                continue  # a valid answer: the wrong value was harmless here
            if error.startswith("Error calling tool"):
                problems.append(f"{name}={value!r:.40}: unhandled: {error[:160]}")
            if _fingerprint(work_dir) != before:
                problems.append(f"{name}={value!r:.40}: refused but data changed")
    assert problems == []


SERIAL_ARGS = ("serial_number", "serial_a", "serial_b")


@pytest.mark.parametrize(
    ("tool", "arg"),
    [(t, a) for t in sorted(VALID) for a in SERIAL_ARGS if a in VALID[t]],
)
@pytest.mark.parametrize("serial", ["", "AE448LW", "LAE448L"])
async def test_empty_or_partial_serial_is_refused(app, work_dir, tool, arg, serial):
    """An empty or partial serial must not reach the first vehicle that matches."""
    async with Client(app, elicitation_handler=_declines) as c:
        before = _fingerprint(work_dir)
        out = await call(c, tool, VALID[tool] | {arg: serial})
    assert isinstance(out, dict) and "error" in out, out
    assert "Invalid serial" in out["error"]
    assert _fingerprint(work_dir) == before


def test_find_vehicle_needs_the_whole_serial(app):  # app copies the working data
    from vehicle_diagnostics.storage import _find_vehicle

    assert _find_vehicle("LAE448LW")[0].name.endswith("_LAE448LW")
    for partial in ("", "LW", "AE448LW"):
        assert _find_vehicle(partial) == (None, None)
