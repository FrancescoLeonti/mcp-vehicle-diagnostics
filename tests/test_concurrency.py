"""Two sessions on one vehicle, while a confirmation form is open.

The tool used to read the vehicle, wait for the person, and then write back what
it had read: an intervention logged by another session meanwhile was lost. Now
the change is applied to the data read again before saving; if what the person
confirmed changed, nothing is saved.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from fastmcp import Client

from helpers import call
from vehicle_diagnostics import storage

pytestmark = pytest.mark.anyio

YELLOW, RED = "YLW002BB", "LAE448LW"
CHANGED = "changed while waiting for the person"


async def _confirm(message, response_type, params, context):
    return {"confirm": True}


class OtherSessionFirst:
    """The person confirms, but first another session calls ``tool``."""

    def __init__(self, app, tool: str, args: dict) -> None:
        self.app, self.tool, self.args = app, tool, args
        self.result: dict | None = None

    async def __call__(self, message, response_type, params, context):
        async with Client(self.app, elicitation_handler=_confirm) as other:
            self.result = await call(other, self.tool, self.args)
        return {"confirm": True}


async def _run(app, person, tool: str, args: dict) -> dict:
    async with Client(app, elicitation_handler=person) as c:
        return await call(c, tool, args)


def _report(work_dir, serial: str) -> dict:
    [path] = work_dir.glob(f"*/*_{serial}/diagnostic_report.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _intervention(area: str, action: str) -> dict:
    return {
        "serial_number": "",  # set by the caller
        "primary_area": area,
        "actions_taken": [action],
        "outcome": "PARTIAL",
        "technician_notes": "",
    }


async def test_promotion_keeps_an_intervention_logged_meanwhile(app, work_dir):
    other = OtherSessionFirst(
        app,
        "log_intervention",
        _intervention("chassis", "Bleed brake lines") | {"serial_number": YELLOW},
    )
    out = await _run(
        app, other, "confirm_repair_and_promote", {"serial_number": YELLOW}
    )
    assert "error" not in other.result, other.result
    assert out["success"] is True, out
    report = _report(work_dir, YELLOW)
    assert report["status"] == "PASS"
    actions = [a for e in report["intervention_history"] for a in e["actions_taken"]]
    assert "Bleed brake lines" in actions
    case = json.loads(
        (work_dir / "interventions" / f"{YELLOW}_chassis_history.json").read_text()
    )
    assert case["actions_taken"] == ["Bleed brake lines"]


async def test_promotion_stops_if_the_values_changed_meanwhile(app, work_dir):
    other = OtherSessionFirst(
        app,
        "update_diagnostic_parameters",
        {
            "serial_number": YELLOW,
            "area": "chassis",
            "new_values": {"brake_pressure_bar": 70},
        },
    )
    out = await _run(
        app, other, "confirm_repair_and_promote", {"serial_number": YELLOW}
    )
    assert "error" not in other.result, other.result
    assert CHANGED in out["error"]
    report = _report(work_dir, YELLOW)
    assert report["status"] == "FAIL"
    assert report["technical_parameters"]["chassis"]["brake_pressure_bar"] == 70


async def test_update_keeps_an_intervention_logged_meanwhile(app, work_dir):
    other = OtherSessionFirst(
        app,
        "log_intervention",
        _intervention("electrical", "Replace CAN gateway") | {"serial_number": RED},
    )
    out = await _run(
        app,
        other,
        "update_diagnostic_parameters",
        {
            "serial_number": RED,
            "area": "electrical",
            "new_values": {"can_bus_error_count": 0},
        },
    )
    assert "error" not in out, out
    report = _report(work_dir, RED)
    assert report["technical_parameters"]["electrical"]["can_bus_error_count"] == 0
    actions = [a for e in report["intervention_history"] for a in e["actions_taken"]]
    assert "Replace CAN gateway" in actions
    assert "Post-intervention diagnostic parameters update" in actions
    assert report["open_cases"]["electrical"]["actions_taken"] == [
        "Replace CAN gateway"
    ]


async def test_repeat_reading_stops_if_another_was_saved_meanwhile(app, work_dir):
    args = {"serial_number": RED, "parameter": "adas_calibration_score"}
    other = OtherSessionFirst(app, "record_repeat_reading", args | {"value": 97})
    out = await _run(app, other, "record_repeat_reading", args | {"value": 96.5})
    assert "error" not in other.result, other.result
    assert CHANGED in out["error"]
    assert _report(work_dir, RED)["repeat_readings"] == {"adas_calibration_score": [97]}


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        ("confirm_repair_and_promote", {}),
        (
            "update_diagnostic_parameters",
            {"area": "chassis", "new_values": {"brake_pressure_bar": 105}},
        ),
    ],
)
async def test_nothing_is_saved_on_the_old_copy_of_a_vehicle_that_passed(
    app, work_dir, monkeypatch, tool, args
):
    """The other session promotes the vehicle, but its old folder is in use and stays.
    What the person confirmed used to be saved there, and lost at the next start."""
    real = shutil.rmtree

    def refused(folder, *a, **k):
        if Path(folder).parent == storage.DIAG_DIR:
            raise PermissionError("in use by another program")
        real(folder, *a, **k)

    monkeypatch.setattr(shutil, "rmtree", refused)
    vehicle = {"serial_number": YELLOW}
    [old] = work_dir.glob(f"diagnostic/*_{YELLOW}/diagnostic_report.json")
    before = old.read_bytes()
    other = OtherSessionFirst(app, "confirm_repair_and_promote", vehicle)
    out = await _run(app, other, tool, vehicle | args)
    assert other.result["success"] is True, other.result
    assert CHANGED in out["error"]
    assert old.read_bytes() == before
    assert not [*work_dir.rglob("*.partial")]
