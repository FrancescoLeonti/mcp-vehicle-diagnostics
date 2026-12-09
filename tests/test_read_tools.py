"""Answers of the tools that only read, on the seed data.

Outputs whose order follows the file system are compared without order,
and a separate check makes sure they are sorted as the tool promises.
Values that depend on today's date are moved to helpers.REFERENCE_DAY.
"""

from __future__ import annotations

import json
from itertools import pairwise

import pytest

from helpers import as_set, at_reference_day, call, check_snapshot, mask_today

pytestmark = pytest.mark.anyio

GREEN, YELLOW, RED = "GRN001AA", "YLW002BB", "LAE448LW"  # vehicles in diagnostic


def _is_sorted(values) -> bool:
    return all(a <= b for a, b in pairwise(values))


async def test_list_vehicles(client):
    diag = (await call(client, "list_vehicles"))["result"]
    prod = (await call(client, "list_vehicles", {"category": "manufactured"}))["result"]
    assert len(diag) == 10 and len(prod) == 20
    check_snapshot(
        "list_vehicles", {"diagnostic": as_set(diag), "manufactured": as_set(prod)}
    )


async def test_vehicle_views(client):
    out = {}
    for serial in (GREEN, YELLOW, RED, "AAE932ZJ"):
        out[serial] = {
            "details": await call(
                client, "get_diagnostic_details", {"serial_number": serial}
            ),
            "breakdown": await call(
                client, "get_area_breakdown", {"serial_number": serial}
            ),
            "status": await call(
                client, "get_vehicle_status", {"serial_number": serial}
            ),
        }
    check_snapshot("vehicle_views", out)


async def test_serial_errors(client):
    out = {}
    for tool in (
        "get_diagnostic_details",
        "get_area_breakdown",
        "get_vehicle_status",
        "find_similar_cases",
        "check_conformity",
        "generate_repair_report",
    ):
        out[tool] = {
            "malformed": await call(client, tool, {"serial_number": "bad1"}),
            "unknown": await call(client, tool, {"serial_number": "ZZZ999ZZ"}),
        }
    out["compare_vehicles"] = {
        "malformed": await call(
            client, "compare_vehicles", {"serial_a": "bad1", "serial_b": GREEN}
        ),
        "unknown_b": await call(
            client, "compare_vehicles", {"serial_a": GREEN, "serial_b": "ZZZ999ZZ"}
        ),
    }
    check_snapshot("serial_errors", out)


async def test_find_similar_cases(client):
    weak = "WDL553JM"  # low battery voltage and health
    every = (
        await call(client, "find_similar_cases", {"serial_number": weak, "top_k": 50})
    )["result"]
    scores = [c["similarity_score"] for c in every]
    assert _is_sorted(scores[::-1])
    assert all(0 < s <= 1 for s in scores)
    # Only cases that share an anomaly: three weak batteries, one alternator
    # failure (low voltage too). The other 12 resolved cases score 0.
    assert len(every) == 4
    default = (await call(client, "find_similar_cases", {"serial_number": weak}))[
        "result"
    ]
    assert [c["similarity_score"] for c in default] == scores[:3]
    check_snapshot(
        "find_similar_cases",
        {
            "all": as_set(every),
            "can_bus_fault": await call(
                client, "find_similar_cases", {"serial_number": RED}
            ),
            "every_value_green": await call(
                client, "find_similar_cases", {"serial_number": GREEN}
            ),
            "on_pass_vehicle": await call(
                client, "find_similar_cases", {"serial_number": "AAE932ZJ"}
            ),
        },
    )


async def test_check_conformity(client):
    out = {
        serial: await call(client, "check_conformity", {"serial_number": serial})
        for serial in (GREEN, YELLOW, RED, "AAE932ZJ")
    }
    green = out[GREEN]
    # GRN001AA is all GREEN; its compression (12.4 bar, GREEN from 12.0) is
    # 3.2 u inside: every parameter is GREEN with confidence.
    assert green["confirmed_green"] == 16
    assert green["needs_attention"] == []
    red = {
        c["parameter"]: (c["verdict"], c["promotion"])
        for c in out[RED]["needs_attention"]
    }
    # 3 CAN errors are RED for sure; ADAS 96 (GREEN from 95) is GREEN at 94.5%,
    # so the promotion asks to measure it again.
    assert red == {
        "can_bus_error_count": ("RED", "block"),
        "adas_calibration_score": ("UNCERTAIN", "measure"),
    }
    out["unknown"] = await call(
        client, "check_conformity", {"serial_number": "ZZZ999ZZ"}
    )
    check_snapshot("check_conformity", out)


async def test_compare_vehicles(client):
    out = await call(client, "compare_vehicles", {"serial_a": GREEN, "serial_b": RED})
    check_snapshot("compare_vehicles", out)


async def test_compare_never_calls_the_all_green_vehicle_worse(client):
    """With the same colour the first vehicle used to be called worse every time."""
    for a, b in ((GREEN, YELLOW), (YELLOW, GREEN), (GREEN, GREEN)):
        out = await call(client, "compare_vehicles", {"serial_a": a, "serial_b": b})
        worse = {d["worse"] for d in out["differences"].values()}
        assert GREEN not in worse
    assert worse == {None}  # a vehicle compared with itself: nothing is worse
    out = await call(
        client, "compare_vehicles", {"serial_a": GREEN, "serial_b": YELLOW}
    )
    assert {k for k, d in out["differences"].items() if d["worse"]} == {
        k for k, d in out["differences"].items() if d["status_b"] != "GREEN"
    }


async def test_fleet_anomalies(client):
    rows = (await call(client, "get_fleet_anomalies"))["result"]
    assert _is_sorted([(-r["red_parameters"], -r["yellow_parameters"]) for r in rows])
    wdl = next(r for r in rows if r["serial_number"] == "WDL553JM")
    assert (wdl["red_parameters"], wdl["red_areas"]) == (2, 1)  # battery: two values
    check_snapshot("fleet_anomalies", as_set(rows))


async def test_fleet_stats_and_heatmap(client):
    stats = await call(client, "fleet_stats")
    heatmap = await call(client, "failure_area_heatmap")
    check_snapshot(
        "fleet_stats", {"fleet_stats": stats, "failure_area_heatmap": heatmap}
    )


async def test_avg_time_to_pass(client):
    """#7: days from inspection to promotion, the same on any day the test runs."""
    every = await call(client, "avg_time_to_pass")
    one = await call(client, "avg_time_to_pass", {"model_filter": "Lepus"})
    none = await call(client, "avg_time_to_pass", {"model_filter": "Nonexistent"})
    check_snapshot(
        "avg_time_to_pass", {"all": every, "Lepus": one, "unknown_model": none}
    )


async def test_sales(client):
    summary = await call(client, "sales_summary")
    by_model = (await call(client, "revenue_by_model"))["result"]
    assert _is_sorted([-r["total_revenue_eur"] for r in by_model])
    customers = (await call(client, "top_customers", {"top_k": 100}))["result"]
    assert _is_sorted([(-c["purchases"], -c["total_spent_eur"]) for c in customers])
    default = (await call(client, "top_customers"))["result"]
    assert len(default) == min(5, len(customers))
    unsold = {}
    for threshold in (0, 30):
        rows = (await call(client, "unsold_vehicles", {"days_threshold": threshold}))[
            "result"
        ]
        assert _is_sorted([-r["days_since_pass"] for r in rows])
        for r in rows:
            r["days_since_pass"] = int(at_reference_day(r["days_since_pass"]))
        unsold[str(threshold)] = as_set(rows)
    check_snapshot(
        "sales",
        {
            "sales_summary": summary,
            "revenue_by_model": as_set(by_model),
            "top_customers": as_set(customers),
            "unsold_vehicles": unsold,
        },
    )


async def test_repair_reports(client):
    out = {}
    for serial in (GREEN, YELLOW, RED, "AAE932ZJ"):
        result = await call(client, "generate_repair_report", {"serial_number": serial})
        out[serial] = mask_today(result["result"]).splitlines()
    check_snapshot("repair_reports", out)


async def test_resources(client):
    out = {}
    for uri in (
        "diagnostics://config/thresholds",
        "diagnostics://config/benchmarks",
        "diagnostics://vehicles/diagnostic",
        "diagnostics://vehicles/manufactured",
    ):
        text = (await client.read_resource(uri))[0].text
        value = json.loads(text)
        out[uri] = as_set(value) if isinstance(value, list) else value
    out["diagnostics://notes/"] = (await client.read_resource("diagnostics://notes/"))[
        0
    ].text
    out["diagnostics://notes/missing"] = (
        await client.read_resource("diagnostics://notes/missing")
    )[0].text
    check_snapshot("resources", out)


async def test_prompts(client):
    out = {}
    for name, args in (
        ("complete_diagnosis", {"serial_number": RED}),
        ("report_fleet", {}),
        ("vehicle_comparison", {"serial_a": GREEN, "serial_b": RED}),
    ):
        prompt = await client.get_prompt(name, args)
        out[name] = [
            m.model_dump(mode="json", exclude_none=True) for m in prompt.messages
        ]
    check_snapshot("prompts", out)
