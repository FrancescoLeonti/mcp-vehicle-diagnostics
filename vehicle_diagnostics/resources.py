"""MCP resources: thresholds, benchmarks, vehicle lists, technical notes."""

from __future__ import annotations

import json

from fastmcp import Context, FastMCP
from pydantic import AnyUrl

from vehicle_diagnostics import storage
from vehicle_diagnostics.domain import THRESHOLDS, _crossable
from vehicle_diagnostics.errors import InvalidNoteTitleError, _validate_note_title

BENCHMARK_AREAS: dict[str, list[str]] = {
    "powertrain": [
        "engine_compression_bar",
        "idle_rpm",
        "throttle_response_ms",
        "exhaust_co_ppm",
    ],
    "electrical": [
        "battery_voltage_v",
        "battery_soh_pct",
        "alternator_output_v",
        "can_bus_error_count",
    ],
    "chassis": [
        "brake_pressure_bar",
        "brake_balance_pct",
        "steering_play_deg",
        "suspension_drop_mm",
    ],
    "adas": [
        "headlight_alignment_mrad",
        "abs_response_ms",
        "ecu_fault_codes",
        "adas_calibration_score",
    ],
}


async def tell_changed(ctx: Context, address: str) -> None:
    """Tell the client that a resource it may have open is no longer up to date."""
    await ctx.session.send_resource_updated(AnyUrl(address))


def _green_band(key: str) -> str:
    """The GREEN band of a parameter as THRESHOLDS defines it. A limit that is a
    physical bound or a placeholder (see _crossable) is left out."""
    g_lo, g_hi, _, _ = THRESHOLDS[key]
    lo, hi = _crossable(key, g_lo), _crossable(key, g_hi)
    if lo is not None and hi is not None:
        return f"{g_lo:g} – {g_hi:g}"
    if lo is not None:
        return f"≥ {g_lo:g}"
    if hi is not None:
        return f"≤ {g_hi:g}"
    return f"{g_lo:g}"  # a count that must be exactly this


def register(mcp: FastMCP) -> None:

    @mcp.resource("diagnostics://config/thresholds")
    async def get_thresholds() -> str:
        """GREEN/YELLOW/RED thresholds for all 16 technical parameters."""
        return json.dumps(THRESHOLDS, indent=2)

    @mcp.resource("diagnostics://config/benchmarks")
    async def get_benchmarks() -> str:
        """Factory default settings for the 4 functional systems: the GREEN band
        of each parameter, written from the thresholds so the two always agree."""
        return json.dumps(
            {
                area: {key: _green_band(key) for key in keys}
                for area, keys in BENCHMARK_AREAS.items()
            },
            indent=2,
        )

    @mcp.resource("diagnostics://vehicles/diagnostic")
    async def get_diagnostic_list() -> str:
        """Updated list of vehicles undergoing diagnostics (FAIL)."""
        vehicles = []
        for folder in storage.DIAG_DIR.iterdir():
            if folder.is_dir():
                f = folder / "diagnostic_report.json"
                if f.exists():
                    d = json.loads(f.read_text(encoding="utf-8"))
                    vehicles.append(
                        {
                            "serial_number": d["serial_number"],
                            "model": d["model"],
                            "status": d["status"],
                            "inspection_date": d["inspection_date"],
                            "technician": d["technician"],
                        }
                    )
        return json.dumps(vehicles, indent=2)

    @mcp.resource("diagnostics://vehicles/manufactured")
    async def get_manufactured_list() -> str:
        """List of vehicles that have passed the diagnostic test (PASS)."""
        vehicles = []
        for folder in storage.PROD_DIR.iterdir():
            if folder.is_dir():
                f = folder / "diagnostic_report.json"
                if f.exists():
                    d = json.loads(f.read_text(encoding="utf-8"))
                    vehicles.append(
                        {
                            "serial_number": d["serial_number"],
                            "model": d["model"],
                            "inspection_date": d["inspection_date"],
                        }
                    )
        return json.dumps(vehicles, indent=2)

    @mcp.resource("diagnostics://notes/")
    async def get_notes_index() -> str:
        """Index of technical notes saved to a file."""
        notes = sorted(storage.NOTES_DIR.glob("*.json"))
        if not notes:
            return "(No notes available)"
        return "\n".join(f.stem for f in notes)

    @mcp.resource("diagnostics://notes/{title}")
    async def get_note_content(title: str) -> str:
        """Contents of a specific technical note."""
        try:
            _validate_note_title(title)
        except InvalidNoteTitleError as exc:
            return str(exc)
        note_file = storage.NOTES_DIR / f"{title}.json"
        if not note_file.exists():
            return f"Note '{title}' not found."
        return json.dumps(
            json.loads(note_file.read_text(encoding="utf-8")),
            indent=2,
            ensure_ascii=False,
        )
