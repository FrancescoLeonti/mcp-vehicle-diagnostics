"""MCP tools on the whole fleet: statistics, failure areas, time to PASS, changes."""

from __future__ import annotations

import json
from datetime import date
from typing import Annotated

from fastmcp import Context, FastMCP
from fastmcp.dependencies import CurrentContext
from pydantic import Field

from vehicle_diagnostics import storage
from vehicle_diagnostics.change_log import read_changes
from vehicle_diagnostics.errors import VehicleNotFoundError, _handle_domain_errors
from vehicle_diagnostics.labels import READS
from vehicle_diagnostics.models import (
    Change,
    FailAreaHeatmap,
    FleetStats,
)
from vehicle_diagnostics.storage import _find_vehicle, _load_history

Limit = Annotated[int, Field(strict=True, ge=1, le=200)]


def _days_to_pass(report: dict) -> int | None:
    """Days from the inspection to the promotion to PASS.

    None when either date is missing or not a valid ISO date, so a vehicle
    without a recorded promotion is left out instead of counted as zero.
    """
    try:
        passed = date.fromisoformat(report["pass_date"])
        inspected = date.fromisoformat(report["inspection_date"])
    except (KeyError, TypeError, ValueError):
        return None
    return (passed - inspected).days


def register(mcp: FastMCP) -> None:
    @mcp.tool(annotations=READS)
    async def fleet_stats(ctx: Context = CurrentContext()) -> FleetStats:
        """
        Complete overview of the fleet: total number of vehicles,
        number in diagnostics, number tested, success rate,
        average days from inspection to PASS, and which area causes the most issues.

        Examples of natural language queries:
        - “How's production going?”
        - “Give me the fleet statistics”
        - “How many vehicles do we have in total, and how many have passed diagnostics?”
        """
        diag_n = sum(1 for f in storage.DIAG_DIR.iterdir() if f.is_dir())
        prod_n = sum(1 for f in storage.PROD_DIR.iterdir() if f.is_dir())
        total = diag_n + prod_n
        rate = round(prod_n / total * 100, 1) if total else 0.0

        history = _load_history()
        area_c: dict[str, int] = {}
        for e in history:
            a = e.get("primary_area", "unknown")
            area_c[a] = area_c.get(a, 0) + 1
        most_common = max(area_c, key=lambda a: area_c[a]) if area_c else "N/A"

        days = []
        for folder in storage.PROD_DIR.iterdir():
            if folder.is_dir():
                f = folder / "diagnostic_report.json"
                if f.exists():
                    n = _days_to_pass(json.loads(f.read_text(encoding="utf-8")))
                    if n is not None:
                        days.append(n)
        avg = round(sum(days) / len(days), 1) if days else 0.0
        await ctx.info(f"Fleet: total={total}, PASS={prod_n}, FAIL={diag_n}")
        return FleetStats(
            total_vehicles=total,
            in_diagnostic=diag_n,
            manufactured=prod_n,
            pass_rate_pct=rate,
            avg_days_to_pass=avg,
            most_common_fail_area=most_common,
        )

    @mcp.tool(annotations=READS)
    async def failure_area_heatmap(ctx: Context = CurrentContext()) -> FailAreaHeatmap:
        """
        Distribution of failures by functional area based on historical
        maintenance records. Identifies the most problematic area in the production process.
        """
        history = _load_history()
        counts = {"powertrain": 0, "electrical": 0, "chassis": 0, "adas": 0}
        for e in history:
            a = e.get("primary_area", "")
            if a in counts:
                counts[a] += 1
        await ctx.info(f"Heatmap: {counts}")
        return FailAreaHeatmap(
            powertrain_failures=counts["powertrain"],
            electrical_failures=counts["electrical"],
            chassis_failures=counts["chassis"],
            adas_failures=counts["adas"],
            total_history_entries=len(history),
        )

    @mcp.tool(annotations=READS)
    async def avg_time_to_pass(
        model_filter: str | None = None,
        ctx: Context = CurrentContext(),
    ) -> dict:
        """
        Average days from the inspection (inspection_date) to the promotion to
        PASS (pass_date), for each model. Vehicles without a recorded
        promotion date are left out.

        Args:
            model_filter: Filter by model (e.g., ‘Lepus’). Omit to include all.
        """
        by_model: dict[str, list[int]] = {}
        for folder in storage.PROD_DIR.iterdir():
            if not folder.is_dir():
                continue
            f = folder / "diagnostic_report.json"
            if not f.exists():
                continue
            d = json.loads(f.read_text(encoding="utf-8"))
            m = d["model"]
            if model_filter and m != model_filter:
                continue
            n = _days_to_pass(d)
            if n is not None:
                by_model.setdefault(m, []).append(n)
        result = {
            m: {"count": len(v), "avg_days": round(sum(v) / len(v), 1)}
            for m, v in by_model.items()
        }
        await ctx.info(f"Avg time to pass: {result}")
        return result

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def get_change_history(
        serial_number: str | None = None,
        limit: Limit = 20,
        ctx: Context = CurrentContext(),
    ) -> list[Change]:
        """
        Changes saved by this server, newest first: when, with which tool, the
        values before and after, whether the person confirmed them, and the
        program that asked. The person behind the program is not known.

        Examples of natural requests:
        - "What changed on vehicle WDL553JM?"
        - "Show me the last 5 changes"

        Args:
            serial_number: Only the changes of this vehicle. Omit for all.
            limit: How many changes at most, from 1 to 200.
        """
        if serial_number is not None and _find_vehicle(serial_number)[1] is None:
            raise VehicleNotFoundError(serial_number)
        changes = read_changes(serial_number)[:limit]
        await ctx.info(f"Change history: {len(changes)} changes")
        return [Change(**c) for c in changes]
