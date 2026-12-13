"""Tools that change the data, followed step by step on a private copy."""

from __future__ import annotations

import json
from datetime import date

import pytest
from fastmcp import Client
from fastmcp.client.elicitation import ElicitResult
from mcp.types import CreateMessageResult, ImageContent, TextContent

from helpers import call

pytestmark = pytest.mark.anyio

GREEN, YELLOW, RED = "GRN001AA", "YLW002BB", "LAE448LW"
TWIN = "TWN001AA"  # added by _add_twin, same values as RED
TODAY = date.today().isoformat()


class Person:
    """The person at the client: gives ``answer`` to every confirmation form."""

    def __init__(self, answer) -> None:
        self.answer = answer
        self.asked: list[tuple[str, dict]] = []

    async def __call__(self, message, response_type, params, context):
        self.asked.append((message, params.requestedSchema))
        return self.answer


@pytest.fixture
async def confirming(app):
    """A client whose person confirms every form."""
    async with Client(app, elicitation_handler=Person({"confirm": True})) as c:
        yield c


def _report(work_dir, folder: str, serial: str) -> dict:
    path = next((work_dir / folder).glob(f"*_{serial}")) / "diagnostic_report.json"
    return json.loads(path.read_text())


def _add_twin(work_dir, serial: str, twin: str) -> None:
    """A second vehicle in diagnostic with the same measured values as ``serial``."""
    source = next((work_dir / "diagnostic").glob(f"*_{serial}"))
    report = json.loads((source / "diagnostic_report.json").read_text())
    report["serial_number"] = twin
    target = source.with_name(f"{report['model']}_{twin}")
    target.mkdir()
    (target / "diagnostic_report.json").write_text(json.dumps(report, indent=2))


def _folder_of(work_dir, serial: str) -> str | None:
    for folder in ("diagnostic", "manufactured"):
        if any((work_dir / folder).glob(f"*_{serial}")):
            return folder
    return None


def _set_reading(
    work_dir, serial: str, key: str, value: float, repeats: list | None = None
) -> None:
    """Change one stored reading of a vehicle in diagnostic, and its repeats."""
    path = (
        next((work_dir / "diagnostic").glob(f"*_{serial}")) / "diagnostic_report.json"
    )
    report = json.loads(path.read_text())
    area = next(a for a, p in report["technical_parameters"].items() if key in p)
    report["technical_parameters"][area][key] = value
    if repeats:
        report.setdefault("repeat_readings", {})[key] = repeats
    path.write_text(json.dumps(report, indent=2))


async def _measure_adas_again(client) -> None:
    """RED reads ADAS 96, GREEN at 94.5% only: a second reading of 97 makes the
    mean 96.5 GREEN with confidence, so the promotion can go on."""
    out = await call(
        client,
        "record_repeat_reading",
        {"serial_number": RED, "parameter": "adas_calibration_score", "value": 97},
    )
    assert (out["readings"], out["promotion"]) == (2, "pass")


async def _an_unsold_vehicle(client) -> str:
    rows = (await call(client, "unsold_vehicles", {"days_threshold": 0}))["result"]
    return min(r["serial_number"] for r in rows)


# ── Interventions ──────────────────────────────────────────────────────────


async def test_log_intervention_on_red_area(client, work_dir):
    out = await call(
        client,
        "log_intervention",
        {
            "serial_number": RED,
            "primary_area": "electrical",
            "actions_taken": ["Battery replacement"],
            "outcome": "PARTIAL",
            "technician_notes": "note",
        },
    )
    assert out == {
        "serial_number": RED,
        "primary_area": "electrical",
        "area_status": "RED",
        "outcome": "PARTIAL",
        "actions_taken": ["Battery replacement"],
        "date": TODAY,
        "message": "Intervention registered successfully.",
    }
    report = _report(work_dir, "diagnostic", RED)
    assert report["intervention_history"][-1] == {
        "date": TODAY,
        "primary_area": "electrical",
        "actions_taken": ["Battery replacement"],
        "outcome": "PARTIAL",
        "technician_notes": "note",
    }
    assert report["open_cases"] == {
        "electrical": {
            "technical_parameters_at_failure": report["technical_parameters"],
            "actions_taken": ["Battery replacement"],
        }
    }
    assert not list((work_dir / "interventions").glob(f"{RED}_*"))


async def test_log_intervention_without_actions(client, work_dir):
    """#9: without actions_taken each intervention gets its own empty list."""
    args = {"serial_number": RED, "primary_area": "electrical"}
    first = await call(client, "log_intervention", args)
    second = await call(client, "log_intervention", args)
    assert first["actions_taken"] == second["actions_taken"] == []
    entries = _report(work_dir, "diagnostic", RED)["intervention_history"][-2:]
    assert [e["actions_taken"] for e in entries] == [[], []]


async def test_log_intervention_refusals(client):
    green_area = await call(
        client, "log_intervention", {"serial_number": RED, "primary_area": "chassis"}
    )
    assert green_area["error"].startswith(f"Area chassis for vehicle {RED} is GREEN")
    on_pass = await call(
        client,
        "log_intervention",
        {"serial_number": "AAE932ZJ", "primary_area": "adas"},
    )
    assert (
        on_pass["error"] == "Vehicle AAE932ZJ is already PASS — no intervention needed."
    )
    unknown = await call(
        client,
        "log_intervention",
        {"serial_number": "ZZZ999ZZ", "primary_area": "adas"},
    )
    assert "not found" in unknown["error"]


async def _similar_serials(client, query: str = "WDL553JM") -> list[str]:
    """Cases the search returns for ``query`` (WDL553JM has a weak battery)."""
    args = {"serial_number": query, "top_k": 50}
    return [
        c["serial_number"]
        for c in (await call(client, "find_similar_cases", args))["result"]
    ]


async def _resolved_count(client) -> int:
    return (await call(client, "failure_area_heatmap"))["total_history_entries"]


async def test_case_is_resolved_only_when_the_vehicle_passes(confirming, work_dir):
    """#6: an intervention opens a case; promotion to PASS closes it, with the
    parameters measured at the first intervention."""
    client = confirming
    # RED has a CAN bus fault; the search finds its case only from a vehicle
    # with the same anomaly, and never from RED itself.
    _add_twin(work_dir, RED, TWIN)
    before = await _resolved_count(client)
    at_failure = _report(work_dir, "diagnostic", RED)["technical_parameters"]
    for actions in (["Replace battery"], ["Replace battery", "Clean terminals"]):
        await call(
            client,
            "log_intervention",
            {
                "serial_number": RED,
                "primary_area": "electrical",
                "actions_taken": actions,
            },
        )
    assert await _resolved_count(client) == before
    assert RED not in await _similar_serials(client, TWIN)

    repaired = {
        "battery_voltage_v": 12.6,
        "battery_soh_pct": 92,
        "alternator_output_v": 14.0,
        "can_bus_error_count": 0,
    }
    await call(
        client,
        "update_diagnostic_parameters",
        {"serial_number": RED, "area": "electrical", "new_values": repaired},
    )
    await _measure_adas_again(client)
    assert (await call(client, "confirm_repair_and_promote", {"serial_number": RED}))[
        "success"
    ]

    assert await _resolved_count(client) == before + 1
    assert RED in await _similar_serials(client, TWIN)
    case = json.loads(
        (work_dir / "interventions" / f"{RED}_electrical_history.json").read_text()
    )
    assert case["outcome"] == "PASS"
    assert case["resolved_date"] == TODAY
    assert case["actions_taken"] == ["Replace battery", "Clean terminals"]
    assert case["technical_parameters_at_failure"] == at_failure
    assert "similarity_vector" not in case  # always computed from the values
    assert "open_cases" not in _report(work_dir, "manufactured", RED)


async def test_promotion_without_interventions_adds_no_case(client):
    before = await _resolved_count(client)
    await call(client, "confirm_repair_and_promote", {"serial_number": GREEN})
    assert await _resolved_count(client) == before


async def test_only_readable_resolved_cases_are_loaded(client, work_dir):
    """#6: a damaged file or a record that is not PASS is skipped, not fatal."""
    before = await _resolved_count(client)
    folder = work_dir / "interventions"
    (folder / "BAD000AA_history.json").write_text("{not json")
    # The open record copies a weak-battery case, so only its outcome keeps it
    # out of the search from WDL553JM (weak battery too).
    weak = json.loads((folder / "BEG620VW_electrical_history.json").read_text())
    assert "BEG620VW" in await _similar_serials(client)
    (folder / "OPN000AA_history.json").write_text(
        json.dumps({**weak, "serial_number": "OPN000AA", "outcome": "OPEN"})
    )
    assert await _resolved_count(client) == before
    assert "OPN000AA" not in await _similar_serials(client)


# ── Promotion ──────────────────────────────────────────────────────────────


async def test_promote_red_is_blocked(client, work_dir):
    out = await call(client, "confirm_repair_and_promote", {"serial_number": RED})
    assert out["error"].startswith("Promotion BLOCKED.")
    assert "ELECTRICAL:" in out["error"]
    assert _folder_of(work_dir, RED) == "diagnostic"


async def test_promote_green(client, work_dir):
    out = await call(
        client,
        "confirm_repair_and_promote",
        {"serial_number": GREEN, "performed_action": "Final check"},
    )
    assert out == {
        "success": True,
        "previous_status": "FAIL",
        "current_status": "PASS",
        "message": "Vehicle successfully promoted to PASS.",
    }
    assert _folder_of(work_dir, GREEN) == "manufactured"
    report = _report(work_dir, "manufactured", GREEN)
    assert report["status"] == "PASS"
    assert report["pass_date"] == TODAY
    assert report["intervention_history"][-1] == {
        "date": TODAY,
        "primary_area": "all",
        "actions_taken": ["Final check"],
        "outcome": "PASS",
        "technician_notes": "Promoted to PASS after complete diagnostic verification.",
    }
    sale = json.loads(
        next((work_dir / "manufactured").glob(f"*_{GREEN}"))
        .joinpath("sales_record.json")
        .read_text()
    )
    assert sale["sold"] is False
    again = await call(client, "confirm_repair_and_promote", {"serial_number": GREEN})
    assert again["error"] == (
        f"Vehicle {GREEN} is already PASS (promoted on {TODAY}): nothing to promote."
    )


async def test_report_after_promotion(client):
    """The promotion entry reads like every other line of the history."""
    await call(
        client,
        "confirm_repair_and_promote",
        {"serial_number": GREEN, "performed_action": "Battery replaced"},
    )
    report = (await call(client, "generate_repair_report", {"serial_number": GREEN}))[
        "result"
    ]
    assert (
        f"[{TODAY}] Area: all | Outcome: PASS\n"
        "     Actions: Battery replaced\n"
        "     Notes: Promoted to PASS after complete diagnostic verification."
    ) in report
    assert "?" not in report


async def test_time_to_pass_counts_the_promotion(client, work_dir):
    """#7: a promotion adds its days to the average; a vehicle without pass_date is left out."""
    before = (await call(client, "avg_time_to_pass", {"model_filter": "Lepus"}))[
        "Lepus"
    ]
    await call(client, "confirm_repair_and_promote", {"serial_number": GREEN})
    report = _report(work_dir, "manufactured", GREEN)
    days = (
        date.fromisoformat(report["pass_date"])
        - date.fromisoformat(report["inspection_date"])
    ).days
    after = (await call(client, "avg_time_to_pass", {"model_filter": "Lepus"}))["Lepus"]
    assert after["count"] == before["count"] + 1
    expected = (before["avg_days"] * before["count"] + days) / after["count"]
    assert abs(after["avg_days"] - expected) <= 0.1  # averages are rounded to 0.1

    path = (
        next((work_dir / "manufactured").glob(f"*_{GREEN}")) / "diagnostic_report.json"
    )
    del report["pass_date"]
    path.write_text(json.dumps(report))
    without = (await call(client, "avg_time_to_pass", {"model_filter": "Lepus"}))[
        "Lepus"
    ]
    assert without["count"] == before["count"]


async def test_unsold_days_count_from_the_promotion(client, work_dir):
    """A vehicle is for sale from its promotion, not from its inspection."""
    await call(client, "confirm_repair_and_promote", {"serial_number": GREEN})
    report = _report(work_dir, "manufactured", GREEN)
    assert date.fromisoformat(report["inspection_date"]) < date.today()

    def rows(threshold: int) -> dict:
        return call(client, "unsold_vehicles", {"days_threshold": threshold})

    fresh = [r for r in (await rows(0))["result"] if r["serial_number"] == GREEN]
    assert fresh == [
        {
            "serial_number": GREEN,
            "model": "Lepus",
            "pass_date": TODAY,
            "days_since_pass": 0,
        }
    ]
    assert GREEN not in {r["serial_number"] for r in (await rows(1))["result"]}


async def test_promote_yellow_without_confirmation_form_is_suspended(client, work_dir):
    """A client that cannot show the form leaves the vehicle in FAIL (#5)."""
    out = await call(client, "confirm_repair_and_promote", {"serial_number": YELLOW})
    assert out["error"].startswith(
        "PROMOTION SUSPENDED — mandatory confirmation required."
    )
    assert "cannot show the confirmation form" in out["error"]
    assert "force_yellow" not in out["error"]
    assert _folder_of(work_dir, YELLOW) == "diagnostic"


async def _promote_answering(app, serial: str, answer) -> tuple[dict, list]:
    """Promote ``serial`` with a client whose person gives ``answer``."""
    person = Person(answer)
    async with Client(app, elicitation_handler=person) as c:
        out = await call(c, "confirm_repair_and_promote", {"serial_number": serial})
    return out, person.asked


async def _promote_yellow_answering(app, answer) -> tuple[dict, list]:
    return await _promote_answering(app, YELLOW, answer)


async def test_promote_yellow_confirmed_by_the_person(app, work_dir):
    out, asked = await _promote_yellow_answering(app, {"confirm": True})
    assert len(asked) == 1
    message, schema = asked[0]
    assert message.startswith(f"Vehicle {YELLOW} has YELLOW parameters in: chassis.")
    assert schema["properties"]["confirm"]["type"] == "boolean"
    assert out["success"] is True
    assert _folder_of(work_dir, YELLOW) == "manufactured"


# Each way of not confirming has its own words: "cancel" is also what a client
# that never showed the form may send, so its message says both.
NOT_CONFIRMED_ANSWERS = pytest.mark.parametrize(
    ("answer", "why"),
    [
        (
            {"confirm": False},
            "the person accepted the form without ticking the confirmation box",
        ),
        (ElicitResult(action="decline"), "the person answered no"),
        (
            ElicitResult(action="cancel"),
            (
                "the confirmation form was closed without an answer, or the client "
                "did not show it to the person"
            ),
        ),
    ],
    ids=["unchecked", "declined", "cancelled"],
)


@NOT_CONFIRMED_ANSWERS
async def test_promote_yellow_refused_by_the_person(app, work_dir, answer, why):
    out, asked = await _promote_yellow_answering(app, answer)
    assert len(asked) == 1
    assert out["success"] is False
    assert out["message"].startswith(f"Promotion not done: {why}")
    assert out["message"].endswith(
        "The vehicle stays in FAIL because of its YELLOW parameters."
    )
    assert _folder_of(work_dir, YELLOW) == "diagnostic"


async def test_promote_yellow_has_no_override_argument(client, work_dir):
    """The model cannot confirm by itself: the old force_yellow argument is gone (#5)."""
    out = await call(
        client,
        "confirm_repair_and_promote",
        {"serial_number": YELLOW, "force_yellow": True},
    )
    assert "error" in out
    assert "force_yellow" in out["error"]
    assert _folder_of(work_dir, YELLOW) == "diagnostic"


# ── Promotion with guard: measurement uncertainty ──────────────────────────
# The alternator is GREEN from 13.8 V and its uncertainty is 0.0375 V: a reading
# of 13.85 V is GREEN at 91% only.


async def test_uncertain_green_pauses_the_promotion(confirming, work_dir):
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.85)
    out = await call(confirming, "confirm_repair_and_promote", {"serial_number": GREEN})
    assert out["error"].startswith("PROMOTION PAUSED — measure again before deciding.")
    assert "alternator_output_v=13.85 (1 of 3 readings): GREEN 90.9%" in out["error"]
    assert "it is not blocked" in out["error"]
    assert _folder_of(work_dir, GREEN) == "diagnostic"


async def test_repeat_reading_then_promote(app, work_dir):
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.85)
    person = Person({"confirm": True})
    async with Client(app, elicitation_handler=person) as client:
        args = {
            "serial_number": GREEN,
            "parameter": "alternator_output_v",
            "value": 13.9,
        }
        out = await call(client, "record_repeat_reading", args)
        promoted = await call(
            client, "confirm_repair_and_promote", {"serial_number": GREEN}
        )
    [(message, schema)] = person.asked  # the reading only: the promotion asks nothing
    assert message.startswith(f"Save a repeat reading for vehicle {GREEN}?")
    assert "alternator_output_v: 13.9 (reading 2 of 3; earlier: 13.85)" in message
    assert schema["properties"]["confirm"]["type"] == "boolean"
    # mean 13.875, uncertainty 0.0375 / sqrt(2) = 0.0265: GREEN at 99.8%
    assert {k: out[k] for k in ("value", "readings", "uncertainty", "verdict")} == {
        "value": 13.875,
        "readings": 2,
        "uncertainty": 0.0265,
        "verdict": "GREEN",
    }
    assert promoted["success"] is True
    report = _report(work_dir, "manufactured", GREEN)
    assert report["repeat_readings"] == {"alternator_output_v": [13.9]}


async def test_still_uncertain_after_three_readings_asks_the_person(app, work_dir):
    # On the limit itself the mean of 3 readings is GREEN at 50% only.
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.8, [13.8, 13.8])
    out, asked = await _promote_answering(app, GREEN, {"confirm": True})
    [(message, _schema)] = asked
    assert message.startswith(
        f"Vehicle {GREEN} has GREEN readings still uncertain after 3 readings:"
    )
    assert "alternator_output_v=13.8 (3 of 3 readings): GREEN 50.0%" in message
    assert out["success"] is True


async def test_mean_of_readings_in_yellow_asks_the_person(app, work_dir):
    """The form used to say 'still uncertain after 3 readings' here."""
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.81, [13.60])
    out, asked = await _promote_answering(app, GREEN, {"confirm": False})
    [(message, _schema)] = asked
    assert message.startswith(
        f"Vehicle {GREEN} has GREEN readings whose mean is YELLOW:"
    )
    assert "alternator_output_v=13.705 (2 of 3 readings)" in message
    assert "still uncertain" not in message
    assert out["message"].endswith("stays in FAIL because of its YELLOW parameters.")


async def test_still_uncertain_refused_by_the_person(app, work_dir):
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.8, [13.8, 13.8])
    out, _asked = await _promote_answering(app, GREEN, {"confirm": False})
    assert out["message"] == (
        "Promotion not done: the person accepted the form without ticking the "
        "confirmation box. The vehicle stays in FAIL because of its uncertain "
        "parameters."
    )
    assert _folder_of(work_dir, GREEN) == "diagnostic"


async def test_still_uncertain_without_confirmation_form_is_suspended(client, work_dir):
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.8, [13.8, 13.8])
    out = await call(client, "confirm_repair_and_promote", {"serial_number": GREEN})
    assert out["error"].startswith(
        "PROMOTION SUSPENDED — mandatory confirmation required.\n"
        f"Vehicle {GREEN} has GREEN readings still uncertain after 3 readings:"
    )
    assert _folder_of(work_dir, GREEN) == "diagnostic"


async def test_mean_of_readings_in_red_blocks(client, work_dir):
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.85, [12.0, 12.0])
    out = await call(client, "confirm_repair_and_promote", {"serial_number": GREEN})
    assert out["error"].startswith("Promotion BLOCKED.")
    assert "mean of 3 readings alternator_output_v=12.6167 [RED]" in out["error"]


async def test_repeat_reading_refusals(confirming, work_dir):
    def args(serial: str, parameter: str) -> dict:
        return {"serial_number": serial, "parameter": parameter, "value": 1.0}

    async def error(serial: str, parameter: str) -> str:
        return (
            await call(confirming, "record_repeat_reading", args(serial, parameter))
        )["error"]

    no_need = "No repeat reading needed for"
    assert await error(GREEN, "alternator_output_v") == (
        f"{no_need} alternator_output_v of {GREEN}: it is GREEN with at least "
        "95% probability."
    )
    assert await error(YELLOW, "brake_pressure_bar") == (
        f"{no_need} brake_pressure_bar of {YELLOW}: the person decides at the "
        "promotion."
    )
    assert await error(RED, "can_bus_error_count") == (
        f"{no_need} can_bus_error_count of {RED}: the promotion blocks it: it "
        "needs a repair."
    )
    _set_reading(work_dir, GREEN, "alternator_output_v", 13.8, [13.8, 13.8])
    assert await error(GREEN, "alternator_output_v") == (
        f"{no_need} alternator_output_v of {GREEN}: the person decides at the "
        "promotion."
    )
    assert (await error(GREEN, "idle")).startswith("Unknown parameter 'idle'.")
    assert await error("AAE932ZJ", "idle_rpm") == (
        "Vehicle AAE932ZJ is already PASS — no reading needed."
    )
    assert "not found" in await error("ZZZ999ZZ", "idle_rpm")


@pytest.mark.parametrize(
    ("answer", "error"),
    [
        (
            {"confirm": False},
            "READING NOT SAVED — the person accepted the form without ticking",
        ),
        (None, "READING NOT SAVED — the person must confirm"),
    ],
    ids=["refused", "no form"],
)
async def test_repeat_reading_not_confirmed_saves_nothing(app, work_dir, answer, error):
    before = _report(work_dir, "diagnostic", RED)
    handler = Person(answer) if answer else None
    async with Client(app, elicitation_handler=handler) as client:
        out = await call(
            client,
            "record_repeat_reading",
            {"serial_number": RED, "parameter": "adas_calibration_score", "value": 97},
        )
    assert out["error"].startswith(error)
    assert _report(work_dir, "diagnostic", RED) == before


async def test_repair_clears_the_repeat_readings(confirming, work_dir):
    """A new value after a repair replaces the reading and its repeats."""
    _set_reading(work_dir, RED, "adas_calibration_score", 96, [97])
    await call(
        confirming,
        "update_diagnostic_parameters",
        {
            "serial_number": RED,
            "area": "adas",
            "new_values": {"adas_calibration_score": 99},
        },
    )
    assert "repeat_readings" not in _report(work_dir, "diagnostic", RED)


# ── Repair report written by the client model (#8) ─────────────────────────


async def _template_report(client) -> str:
    return (await call(client, "generate_repair_report", {"serial_number": RED}))[
        "result"
    ]


async def test_report_by_sampling(app):
    """#8: with use_sampling the client's model writes the report from the template's facts."""
    asked = []

    async def model(messages, params, context):
        asked.append((messages[0].content.text, params.systemPrompt, params.maxTokens))
        return "Report written by the model."

    async with Client(app, sampling_handler=model) as c:
        template = await _template_report(c)
        out = await call(
            c, "generate_repair_report", {"serial_number": RED, "use_sampling": True}
        )
    assert out["result"] == "Report written by the model."
    [(prompt, system, max_tokens)] = asked
    assert prompt.endswith(template)
    assert "Use only the facts below" in prompt
    assert system.startswith("You are a senior quality technician at Ferus")
    assert max_tokens == 1024


async def test_report_without_sampling_support_falls_back(client):
    """#8: a client without sampling gets the template report and the reason."""
    template = await _template_report(client)
    out = await call(
        client, "generate_repair_report", {"serial_number": RED, "use_sampling": True}
    )
    assert out["result"].startswith(
        "NOTE: the client could not write this report (ValueError: "
        "Client does not support sampling)."
    )
    assert out["result"].endswith(template)


async def test_report_when_the_client_model_fails(app):
    """#8: if the client's model fails, the template report comes back."""

    async def broken(messages, params, context):
        raise RuntimeError("model offline")

    async with Client(app, sampling_handler=broken) as c:
        template = await _template_report(c)
        out = await call(
            c, "generate_repair_report", {"serial_number": RED, "use_sampling": True}
        )
    assert out["result"].startswith("NOTE: the client could not write this report (")
    assert "model offline" in out["result"]
    assert out["result"].endswith(template)


@pytest.mark.parametrize(
    "content",
    [
        TextContent(type="text", text="  "),
        ImageContent(type="image", data="aW1hZ2U=", mimeType="image/png"),
    ],
    ids=["blank text", "only an image"],
)
async def test_report_when_the_client_model_writes_no_text(app, content):
    """An answer without text gave an internal error, or an empty report."""

    async def wordless(messages, params, context):
        return CreateMessageResult(role="assistant", content=content, model="test")

    async with Client(app, sampling_handler=wordless) as c:
        template = await _template_report(c)
        out = await call(
            c, "generate_repair_report", {"serial_number": RED, "use_sampling": True}
        )
    assert out["result"].startswith(
        "NOTE: the client could not write this report (the model answered without "
        "any text)."
    )
    assert out["result"].endswith(template)


# ── Parameter update ───────────────────────────────────────────────────────


REPAIRED = {
    "battery_voltage_v": 12.6,
    "battery_soh_pct": 92,
    "alternator_output_v": 14.0,
    "can_bus_error_count": 0,
}


def _update(values: dict) -> dict:
    return {"serial_number": RED, "area": "electrical", "new_values": values}


async def test_update_parameters_then_promote(app, work_dir):
    person = Person({"confirm": True})
    before = _report(work_dir, "diagnostic", RED)["technical_parameters"]["electrical"]
    async with Client(app, elicitation_handler=person) as client:
        bad = await call(
            client, "update_diagnostic_parameters", _update({"idle_rpm": 800})
        )
        assert bad["error"].startswith("Invalid parameters for area electrical")
        assert person.asked == []  # nothing to confirm: refused first

        out = await call(client, "update_diagnostic_parameters", _update(REPAIRED))
        message, schema = person.asked[0]
        assert message.startswith(
            f"Save new measured values for vehicle {RED}, area electrical?"
        )
        old = before["battery_voltage_v"]
        assert f"battery_voltage_v: {old} -> 12.6" in message
        assert schema["properties"]["confirm"]["type"] == "boolean"
        assert out["overall_status"] == "GREEN"
        last = _report(work_dir, "diagnostic", RED)["intervention_history"][-1]
        assert last["outcome"] == "PARTIAL" and last["primary_area"] == "electrical"

        await _measure_adas_again(client)
        promoted = await call(
            client, "confirm_repair_and_promote", {"serial_number": RED}
        )
        assert promoted["success"] is True
        on_pass = await call(client, "update_diagnostic_parameters", _update({}))
        assert on_pass["error"] == f"Vehicle {RED} is already PASS — no update needed."


@NOT_CONFIRMED_ANSWERS
async def test_update_parameters_refused_by_the_person(app, work_dir, answer, why):
    before = _report(work_dir, "diagnostic", RED)
    person = Person(answer)
    async with Client(app, elicitation_handler=person) as client:
        out = await call(client, "update_diagnostic_parameters", _update(REPAIRED))
    assert len(person.asked) == 1
    assert out["error"].startswith(f"UPDATE NOT SAVED — {why}")
    assert out["error"].endswith("Nothing was saved.")
    assert _report(work_dir, "diagnostic", RED) == before


async def test_update_parameters_without_confirmation_form(client, work_dir):
    """Without the form the model could write GREEN values and promote unasked."""
    before = _report(work_dir, "diagnostic", RED)
    out = await call(client, "update_diagnostic_parameters", _update(REPAIRED))
    assert out["error"].startswith("UPDATE SUSPENDED")
    assert _report(work_dir, "diagnostic", RED) == before
    blocked = await call(client, "confirm_repair_and_promote", {"serial_number": RED})
    assert blocked["error"].startswith("Promotion BLOCKED.")


# ── Sales ──────────────────────────────────────────────────────────────────


async def test_sale_once_only(client):
    serial = await _an_unsold_vehicle(client)
    before = await call(client, "sales_summary")
    args = {
        "serial_number": serial,
        "customer_name": "Test Customer",
        "customer_id": "CUST-999",
        "sale_price_eur": 20000.0,
        "dealer": "Test Dealer",
    }
    out = await call(client, "register_sale", args)
    assert out == {
        "serial_number": serial,
        "sold": True,
        "sale_date": TODAY,
        "customer_name": "Test Customer",
        "customer_id": "CUST-999",
        "sale_price_eur": 20000.0,
        "dealer": "Test Dealer",
        "warranty_years": 3,
    }
    after = await call(client, "sales_summary")
    assert after["total_sold"] == before["total_sold"] + 1
    assert after["total_unsold"] == before["total_unsold"] - 1
    again = await call(client, "register_sale", args)
    assert (
        again["error"]
        == f"Vehicle {serial} has already been sold to Test Customer on {TODAY}."
    )


async def test_sale_of_fail_vehicle_is_refused(client):
    out = await call(
        client,
        "register_sale",
        {
            "serial_number": RED,
            "customer_name": "X",
            "customer_id": "C",
            "sale_price_eur": 1.0,
            "dealer": "D",
        },
    )
    assert out["error"].startswith(
        f"Vehicle {RED} has status FAIL. Only PASS vehicles can be sold."
    )


# ── Notes ──────────────────────────────────────────────────────────────────


async def test_note_roundtrip(client, work_dir):
    out = await call(
        client,
        "log_technical_note",
        {"title": "brake-check", "content": "Pads worn", "serial_number": RED},
    )
    assert out == {
        "title": "brake-check",
        "associated_serial": RED,
        "message": "Technical note successfully saved and indexed.",
    }
    index = (await client.read_resource("diagnostics://notes/"))[0].text
    assert index == "brake-check"
    note = json.loads(
        (await client.read_resource("diagnostics://notes/brake-check"))[0].text
    )
    assert {k: note[k] for k in ("title", "content", "serial_number")} == {
        "title": "brake-check",
        "content": "Pads worn",
        "serial_number": RED,
    }
    bad = await call(
        client,
        "log_technical_note",
        {"title": "x", "content": "y", "serial_number": "bad"},
    )
    assert bad["error"].startswith("Invalid serial 'bad'.")


@pytest.mark.parametrize(
    "title",
    [
        "../escaped",
        "..\\escaped",
        "sub/note",
        "C:escaped",
        "with.dot",
        "with space",
        "",
        "a" * 101,
    ],
)
async def test_note_title_must_be_a_plain_name(client, work_dir, title):
    """#2: a title that is not a plain file name is refused and nothing is written."""
    before = sorted(p.relative_to(work_dir) for p in work_dir.rglob("*"))
    out = await call(client, "log_technical_note", {"title": title, "content": "c"})
    assert out["error"].startswith(f"Invalid note title '{title}'.")
    assert sorted(p.relative_to(work_dir) for p in work_dir.rglob("*")) == before


async def test_note_resource_refuses_unsafe_title(client):
    """#2: the resource that reads a note applies the same rule."""
    text = (await client.read_resource("diagnostics://notes/..%5Cescaped"))[0].text
    assert text.startswith("Invalid note title")
