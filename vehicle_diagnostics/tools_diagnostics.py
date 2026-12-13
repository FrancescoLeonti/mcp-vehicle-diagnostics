"""MCP tools on single vehicles: inspection, interventions, promotion, report, notes."""

from __future__ import annotations

import copy
import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, cast

from fastmcp import Context, FastMCP
from fastmcp.dependencies import CurrentContext
from fastmcp.exceptions import McpError
from pydantic import BaseModel, Field, StrictFloat, StrictInt

from vehicle_diagnostics import storage
from vehicle_diagnostics.change_log import record_change
from vehicle_diagnostics.domain import (
    CONFIDENCE_LEVEL,
    MAX_READINGS,
    NORM_RANGES,
    TechnicalParametersVector,
    _area_status,
    _compute_breakdown,
    _cosine_similarity,
    _deviation,
    _flatten_params,
    _measured_value,
    _parameter_conformity,
    _traffic_light,
)
from vehicle_diagnostics.errors import (
    DiagnosticsError,
    VehicleNotFoundError,
    _handle_domain_errors,
    _validate_note_title,
)
from vehicle_diagnostics.labels import ADDS, READS, REPLACES
from vehicle_diagnostics.models import (
    AreaBreakdown,
    ConformityCheck,
    FleetAnomaly,
    InterventionResult,
    NoteResult,
    ParameterConformity,
    PromotionResult,
    SimilarCase,
    VehicleComparison,
    VehicleStatusSummary,
)
from vehicle_diagnostics.resources import tell_changed
from vehicle_diagnostics.storage import (
    _file_io_lock,
    _find_vehicle,
    _load_history,
    move_to_manufactured,
    save_json,
)

logger = logging.getLogger(__name__)

# Checked when a tool is called, before it runs: text, true/false, NaN or
# infinity in place of a number are refused, and the limits reach the model
# through the tool's input schema.
Measurement = StrictInt | StrictFloat
RepeatReading = Annotated[float, Field(strict=True, allow_inf_nan=False)]
TopK = Annotated[int, Field(strict=True, ge=1)]
# Free text is saved in the files: a limit keeps one call from filling the disk.
NoteText = Annotated[str, Field(max_length=10_000)]
ShortText = Annotated[str, Field(max_length=1_000)]
Actions = Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=20)]

SAMPLING_SYSTEM_PROMPT = (
    "You are a senior quality technician at Ferus, a fictional car maker. "
    "Write in English, at most 400 words, in a formal tone."
)


class Confirmation(BaseModel):
    """What every form asks: a box the person ticks. Each form says what it means."""

    confirm: bool = False


class YellowConfirmation(Confirmation):
    """Form the client shows to the person before a YELLOW or uncertain promotion."""

    confirm: bool = Field(
        default=False,
        description="Confirm promotion despite YELLOW or uncertain parameters",
    )


class RepeatReadingConfirmation(Confirmation):
    """Form the client shows to the person before a repeat reading is saved."""

    confirm: bool = Field(
        default=False,
        description="This value was just measured again, with no repair in between",
    )


def _checks(data: dict) -> list[ParameterConformity]:
    """Conformity of every parameter, on the mean of its readings."""
    repeats = data.get("repeat_readings", {})
    return [
        _parameter_conformity(area, key, val, repeats.get(key))
        for area, params in data["technical_parameters"].items()
        for key, val in params.items()
    ]


def _conformity_lines(checks: list[ParameterConformity]) -> str:
    return "\n".join(
        f"  {c.parameter}={c.value:g} ({c.readings} of {MAX_READINGS} readings): "
        f"GREEN {c.probability_green:.1%}, YELLOW {c.probability_yellow:.1%}, "
        f"RED {c.probability_red:.1%}"
        for c in checks
    )


class MeasurementConfirmation(Confirmation):
    """Form the client shows to the person before new measured values are saved."""

    confirm: bool = Field(
        default=False,
        description="These values were measured on the vehicle after a physical repair",
    )


# Why a form did not confirm, in words the assistant can pass on. "cancel" cannot
# be told apart from a client that answers without showing the form, as the
# Claude Code panel in VS Code did in a test: the message says both.
NOT_CONFIRMED = {
    "unchecked": "the person accepted the form without ticking the confirmation box",
    "decline": "the person answered no in the confirmation form",
    "cancel": (
        "the confirmation form was closed without an answer, or the client did "
        "not show it to the person; ask the person whether they saw it"
    ),
}


# What the person sees and confirms in a form: it must not change before saving.
CONFIRMED_FIELDS = ("status", "technical_parameters", "repeat_readings")


def _reread_unchanged(folder: Path, before: dict, serial_number: str) -> dict:
    """The vehicle data read again, under _file_io_lock, just before saving.

    While a form is open another session can write to the same vehicle. What it
    added (an intervention, an open case) is kept, because the change is applied
    to the data read now. If what the person confirmed changed, or the vehicle is
    now in another folder because it passed, nothing is saved.
    """
    found, now = _find_vehicle(serial_number)
    if (
        now is None
        or found != folder
        or any(now.get(f) != before.get(f) for f in CONFIRMED_FIELDS)
    ):
        raise DiagnosticsError(
            f"Vehicle {serial_number} changed while waiting for the person. Nothing "
            "was saved: run the tool again, so the person sees the current data."
        )
    return now


async def _ask_person(
    ctx: Context, message: str, form: type[Confirmation]
) -> str | None:
    """Ask the person through a form the client shows (MCP elicitation).

    Returns "confirmed", or a key of NOT_CONFIRMED, or None if the client
    declares it cannot show forms. Only the person answers the form: no tool
    argument can stand in for it. The answer is also written to the server log.
    """
    try:
        # mypy sees only the first form of elicit that fastmcp declares, without a type.
        result = await ctx.elicit(message=message, response_type=form)  # type: ignore[arg-type]
    except McpError as exc:
        await ctx.warning(f"Confirmation form not available: {exc}")
        logger.warning("Confirmation form: not available (%s)", exc)
        return None
    if result.action == "accept":
        answer = "confirmed" if cast(Confirmation, result.data).confirm else "unchecked"
    else:
        answer = result.action
    # Not confirmed is shown even without -v: it is what to check first.
    logger.log(
        logging.INFO if answer == "confirmed" else logging.WARNING,
        "Confirmation form answer: %s",
        answer,
    )
    return answer


def register(mcp: FastMCP) -> None:

    @mcp.tool(annotations=READS)
    async def list_vehicles(
        category: Literal["diagnostic", "manufactured"] = "diagnostic",
        ctx: Context = CurrentContext(),
    ) -> list[dict]:
        """
        List vehicles by category.
        - diagnostic: FAIL vehicles currently being processed
        - manufactured: PASS vehicles that have already been tested

        Args:
            category: ‘diagnostic’ or ‘manufactured’.
        """
        target = storage.DIAG_DIR if category == "diagnostic" else storage.PROD_DIR
        result = []
        for folder in target.iterdir():
            if folder.is_dir():
                f = folder / "diagnostic_report.json"
                if f.exists():
                    d = json.loads(f.read_text(encoding="utf-8"))
                    result.append(
                        {
                            "serial_number": d["serial_number"],
                            "model": d["model"],
                            "status": d["status"],
                            "inspection_date": d["inspection_date"],
                            "technician": d["technician"],
                        }
                    )
        await ctx.info(f"list_vehicles({category}): {len(result)} vehicles")
        return result

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def get_diagnostic_details(
        serial_number: str,
        ctx: Context = CurrentContext(),
    ) -> dict:
        """
        Returns a complete diagnostic report for a vehicle, including
        all 16 technical parameters grouped by category (powertrain, electrical,
        chassis, ADAS), the current status, and service history.

        Examples of natural language requests:
        - “Tell me everything about vehicle ABC123DE”
        - “Show me the technical parameters of vehicle XYZ789AB”
        - “How is vehicle ABC123DE doing?”

        Args:
            serial_number: Vehicle serial number (e.g., ‘FKZ125HZ’).
        """
        _folder, data = _find_vehicle(serial_number)
        if not data:
            raise VehicleNotFoundError(serial_number)
        await ctx.info(f"Details: {serial_number} ({data['model']}, {data['status']})")
        return data

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def get_area_breakdown(
        serial_number: str,
        ctx: Context = CurrentContext(),
    ) -> AreaBreakdown:
        """
        Analyze the vehicle's four functional areas (powertrain, electrical,
        chassis, ADAS) and assign each a GREEN/YELLOW/RED status.
        Show exactly which parameters are outside the threshold and by how much.
        Use this tool to determine where to intervene on a vehicle that has failed.

        Examples of natural language requests:
        - “Analyze the areas of vehicle ABC123DE”
        - “Where does vehicle XYZ789AB have problems?”
        - “What is the status of vehicle ABC123DE area by area?”

        Args:
            serial_number: Vehicle serial number.
        """
        _folder, data = _find_vehicle(serial_number)
        if not data:
            raise VehicleNotFoundError(serial_number)
        bd = _compute_breakdown(
            serial_number, data["technical_parameters"], data["model"]
        )
        await ctx.info(f"Breakdown {serial_number}: {bd.overall_status}")
        return bd

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def check_conformity(
        serial_number: str,
        ctx: Context = CurrentContext(),
    ) -> ConformityCheck:
        """
        Tell how far the traffic light can be trusted. Every reading has a
        measurement error, so a value read just inside a limit may truly lie
        just outside it, and the other way round. For each of the 16 parameters
        this tool gives the probability that the true value is GREEN, YELLOW or
        RED, on the mean of its readings, a verdict (GREEN, YELLOW or RED with
        at least 95% probability, otherwise UNCERTAIN) and what the promotion
        does with it:

        - pass: a GREEN reading that is GREEN with at least 95% probability.
        - measure: a GREEN reading that is uncertain. Measure it again and
          record it with record_repeat_reading, up to 3 readings in all; the
          verdict is then taken on their mean.
        - person: a YELLOW reading, or a GREEN one still uncertain after 3
          readings. The operator or the department head confirms: a healthy
          vehicle must never be blocked by a doubt.
        - block: a RED reading. A healthy vehicle cannot read RED, because
          YELLOW lies between GREEN and RED.

        Uncertainties are not measured on real instruments: each follows the
        4:1 test uncertainty ratio from the thresholds. Error and fault-code
        counters are exact, so their verdict is their traffic light.

        Examples of natural language requests:
        - “Can vehicle ABC123DE be declared GREEN with confidence?”
        - “Which measurements of vehicle XYZ789AB should be repeated?”
        - “Is the brake pressure of vehicle ABC123DE really GREEN?”

        Args:
            serial_number: Vehicle serial number.
        """
        _folder, data = _find_vehicle(serial_number)
        if not data:
            raise VehicleNotFoundError(serial_number)
        checks = _checks(data)
        attention = [c for c in checks if c.promotion != "pass"]

        def names(action: str) -> str:
            return ", ".join(c.parameter for c in attention if c.promotion == action)

        level = f"{CONFIDENCE_LEVEL:.0%}"
        parts = []
        if names("measure"):
            parts.append(
                f"Measure again: {names('measure')}. Record each new reading with "
                f"record_repeat_reading, up to {MAX_READINGS} readings in all."
            )
        if names("person"):
            parts.append(
                f"The person decides: {names('person')}. The operator or the "
                "department head confirms at the promotion."
            )
        if names("block"):
            parts.append(f"Blocks the promotion: {names('block')}.")
        if not parts:
            parts.append(f"Every parameter is GREEN with at least {level} probability.")
        await ctx.info(
            f"Conformity {serial_number}: "
            f"{sum(c.promotion == 'measure' for c in attention)} to measure again"
        )
        return ConformityCheck(
            serial_number=serial_number,
            confidence_level=CONFIDENCE_LEVEL,
            confirmed_green=len(checks) - len(attention),
            needs_attention=attention,
            advice=" ".join(parts),
        )

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def find_similar_cases(
        serial_number: str,
        top_k: TopK = 3,
        ctx: Context = CurrentContext(),
    ) -> list[SimilarCase]:
        """
        Compare the vehicle's abnormal parameters with all previously resolved
        cases. Each of the 16 parameters counts by how far it lies outside its
        GREEN band, so values in the norm are ignored; the score is the cosine
        similarity of these deviations. Returns the most similar cases along
        with the corrective actions that worked.
        Use this tool to understand how to resolve a known anomaly.

        A score of 1 means the same parameters are out of range in the same
        direction. Only cases with a score above 0 are returned, so the list
        can be shorter than top_k or empty. On simulated faults of known
        cause, about 2 pairs of different causes in 10,000 scored 0.85 or
        more: when a mild fault shows a single abnormal value, faults that
        share that value look alike. Check the case's area and actions.

        Examples of natural language queries:
        - “Are there any cases similar to vehicle ABC123DE in the history?”
        - “How was a similar problem resolved in the past?”
        - “Find the cases closest to vehicle XYZ789AB”

        Args:
            serial_number: Serial number of the FAIL vehicle to analyze.
            top_k: How many similar cases to return, at least 1 (default 3).
        """
        _folder, data = _find_vehicle(serial_number)
        if not data:
            raise VehicleNotFoundError(serial_number)
        if data["status"] != "FAIL":
            raise DiagnosticsError(
                f"Vehicle {serial_number} is already PASS — similarity search is only for FAIL."
            )

        query_vec = TechnicalParametersVector(data["technical_parameters"]).deviation
        if not any(query_vec):
            raise DiagnosticsError(
                f"Vehicle {serial_number} has every parameter inside its GREEN band: "
                "there is no anomaly to compare with past cases."
            )

        history = _load_history()
        if not history:
            raise DiagnosticsError("No historical cases available.")

        await ctx.info(
            f"Similarity analysis {serial_number}: {len(history)} historical cases"
        )
        scored = []
        for i, entry in enumerate(history):
            await ctx.report_progress(progress=i + 1, total=len(history))
            if entry["serial_number"] == serial_number:
                continue
            # Always computed from the measured values: a similarity_vector
            # stored by earlier versions holds the old [0, 1] values.
            hist_vec = TechnicalParametersVector(
                entry["technical_parameters_at_failure"]
            ).deviation
            score = _cosine_similarity(query_vec, hist_vec)
            if score > 0:
                scored.append((score, entry))

        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[:top_k]
        await ctx.info(f"Top-{top_k} scores: {[round(s, 3) for s, _ in top]}")
        return [
            SimilarCase(
                serial_number=e["serial_number"],
                model=e["model"],
                similarity_score=s,
                primary_area=e["primary_area"],
                actions_taken=e["actions_taken"],
                resolved_date=e["resolved_date"],
            )
            for s, e in top
        ]

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def compare_vehicles(
        serial_a: str,
        serial_b: str,
        ctx: Context = CurrentContext(),
    ) -> VehicleComparison:
        """
        Parameter-by-parameter comparison between two vehicles.
        For each parameter: value A, value B, delta, which is worse.
        "worse" is the vehicle with the worse colour; with the same colour, the
        one further outside the GREEN band; null when neither is worse.

        Args:
            serial_a: Serial number of the first vehicle.
            serial_b: Serial number of the second vehicle.
        """
        _, data_a = _find_vehicle(serial_a)
        _, data_b = _find_vehicle(serial_b)
        if not data_a:
            raise VehicleNotFoundError(serial_a)
        if not data_b:
            raise VehicleNotFoundError(serial_b)

        vec_a = _flatten_params(data_a["technical_parameters"])
        vec_b = _flatten_params(data_b["technical_parameters"])
        keys = [name for name, _, _ in NORM_RANGES]
        sev = {"GREEN": 0, "YELLOW": 1, "RED": 2}

        def worse(key: str, va: float, vb: float, da: float, db: float) -> str | None:
            """Worse colour first, then the distance outside the GREEN band."""
            rank_a = (sev[_traffic_light(key, va)], abs(da))
            rank_b = (sev[_traffic_light(key, vb)], abs(db))
            if rank_a == rank_b:
                return None
            return serial_a if rank_a > rank_b else serial_b

        differences = {
            key: {
                "value_a": va,
                "status_a": _traffic_light(key, va),
                "value_b": vb,
                "status_b": _traffic_light(key, vb),
                "delta": round(abs(va - vb), 4),
                "worse": worse(key, va, vb, da, db),
            }
            for key, va, vb, da, db in zip(
                keys, vec_a, vec_b, _deviation(vec_a), _deviation(vec_b)
            )
        }
        await ctx.info(f"Comparison {serial_a} vs {serial_b}")
        return VehicleComparison(
            serial_a=serial_a, serial_b=serial_b, differences=differences
        )

    @mcp.tool(annotations=READS)
    async def get_fleet_anomalies(
        ctx: Context = CurrentContext(),
    ) -> list[FleetAnomaly]:
        """
        List every vehicle in diagnostics (FAIL), most severe first: most RED
        parameters, then most YELLOW parameters. For each vehicle, how many of
        its 16 parameters and of its 4 areas are RED or YELLOW, and its worst
        area (null when all are GREEN). A vehicle with none is listed too: it
        is waiting for its promotion. Useful for prioritizing repairs.
        """
        result = []
        for folder in storage.DIAG_DIR.iterdir():
            if not folder.is_dir():
                continue
            f = folder / "diagnostic_report.json"
            if not f.exists():
                continue
            data = json.loads(f.read_text(encoding="utf-8"))
            tp = data["technical_parameters"]
            areas = [
                _area_status("powertrain", tp["powertrain"]),
                _area_status("electrical", tp["electrical"]),
                _area_status("chassis", tp["chassis"]),
                _area_status("adas", tp["adas"]),
            ]
            lights = [
                _traffic_light(name, value)
                for values in tp.values()
                for name, value in values.items()
            ]
            worst = max(
                areas,
                key=lambda a: (
                    2 if a.status == "RED" else 1 if a.status == "YELLOW" else 0
                ),
            )
            result.append(
                FleetAnomaly(
                    serial_number=data["serial_number"],
                    model=data["model"],
                    inspection_date=data["inspection_date"],
                    red_parameters=lights.count("RED"),
                    yellow_parameters=lights.count("YELLOW"),
                    red_areas=sum(a.status == "RED" for a in areas),
                    yellow_areas=sum(a.status == "YELLOW" for a in areas),
                    worst_area=None if worst.status == "GREEN" else worst.area,
                )
            )
        result.sort(key=lambda x: (-x.red_parameters, -x.yellow_parameters))
        await ctx.info(f"Fleet anomalies: {len(result)} vehicles")
        return result

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def get_vehicle_status(
        serial_number: str,
        ctx: Context = CurrentContext(),
    ) -> VehicleStatusSummary:
        """
        Vehicle summary: model, status, inspection date, technician.

        Args:
            serial_number: Vehicle serial number.
        """
        _folder, data = _find_vehicle(serial_number)
        if not data:
            raise VehicleNotFoundError(serial_number)
        await ctx.info(f"Status {serial_number}: {data['status']}")
        return VehicleStatusSummary(
            serial_number=data["serial_number"],
            model=data["model"],
            status=data["status"],
            inspection_date=data["inspection_date"],
            technician=data["technician"],
        )

    @mcp.tool(annotations=ADDS)
    @_handle_domain_errors
    async def log_intervention(
        serial_number: str,
        primary_area: Literal["powertrain", "electrical", "chassis", "adas"],
        actions_taken: Actions | None = None,
        outcome: Literal["PASS", "PARTIAL", "OPEN"] = "OPEN",
        technician_notes: ShortText = "",
        ctx: Context = CurrentContext(),
    ) -> InterventionResult:
        """
        Record a technical service call on a vehicle undergoing diagnostics.
        Use this tool when a technician has performed or needs to perform
        work on one of the four functional areas (powertrain, electrical,
        chassis, ADAS). The tool automatically verifies whether the area
        actually requires service — it blocks the entry if the area is already GREEN.
        The first intervention on an area opens a case with the parameters
        measured now; when the vehicle is promoted to PASS, each open case
        becomes a resolved case for future similarity searches.

        Examples of natural language requests:
        - “Record a service on the electrical system of vehicle ABC123DE”
        - “I replaced the battery on vehicle ABC123DE, electrical system, partial result”
        - “Note that I repaired the brakes on vehicle XYZ789AB”

        Args:
            serial_number: Vehicle serial number (e.g., ‘FKZ125HZ’).
            primary_area: Affected system: powertrain, electrical, chassis, or ADAS.
            actions_taken: Actions performed (e.g., [‘Battery replacement’]), at most
                20 of up to 200 characters each. Default empty.
            outcome: Result: PASS (resolved), PARTIAL (partial), OPEN (open). Default is OPEN.
            technician_notes: Additional notes from the technician, up to 1,000
                characters. Default is empty.
        """
        actions_taken = list(actions_taken or [])  # a new list on every call
        # Read and write under one lock: no other write can fall in between.
        async with _file_io_lock:
            folder, data = _find_vehicle(serial_number)
            if folder is None or not data:
                raise VehicleNotFoundError(serial_number)

            if data["status"] != "FAIL":
                raise DiagnosticsError(
                    f"Vehicle {serial_number} is already PASS — no intervention needed."
                )

            tp = data["technical_parameters"]
            area_st = _area_status(primary_area, tp[primary_area])
            if area_st.status == "GREEN":
                raise DiagnosticsError(
                    f"Area {primary_area} for vehicle {serial_number} is GREEN — "
                    "all parameters are nominal. No intervention needed. "
                    "Check get_area_breakdown to see which areas require attention."
                )

            today = datetime.now().date().isoformat()
            data["intervention_history"].append(
                {
                    "date": today,
                    "primary_area": primary_area,
                    "actions_taken": actions_taken,
                    "outcome": outcome,
                    "technician_notes": technician_notes,
                }
            )
            # The case stays open until the vehicle passes: see confirm_repair_and_promote.
            case = data.setdefault("open_cases", {}).setdefault(
                primary_area,
                {
                    "technical_parameters_at_failure": copy.deepcopy(
                        data["technical_parameters"]
                    ),
                    "actions_taken": [],
                },
            )
            case["actions_taken"] += [
                a for a in actions_taken if a not in case["actions_taken"]
            ]

            save_json(folder / "diagnostic_report.json", data)
            record_change(
                ctx,
                "log_intervention",
                serial_number,
                before=None,
                after={
                    "primary_area": primary_area,
                    "actions_taken": actions_taken,
                    "outcome": outcome,
                },
            )

        await ctx.info(
            f"Intervention: {serial_number} | {primary_area} [{area_st.status}] | {outcome}"
        )
        await tell_changed(ctx, "diagnostics://vehicles/diagnostic")

        return InterventionResult(
            serial_number=serial_number,
            primary_area=primary_area,
            area_status=area_st.status,
            outcome=outcome,
            actions_taken=actions_taken,
            date=today,
            message="Intervention registered successfully.",
        )

    @mcp.tool(annotations=REPLACES)
    @_handle_domain_errors
    async def confirm_repair_and_promote(
        serial_number: str,
        performed_action: ShortText = "",
        ctx: Context = CurrentContext(),
    ) -> PromotionResult:
        """
        Attempts to promote a vehicle from FAIL to PASS by moving it to
        Manufactured Vehicles. Before promotion, it automatically checks
        the status of all 4 functional areas:
          - At least one RED -> blocks the process and suggests log_intervention.
          - A GREEN reading that is not GREEN with 95% probability, given the
            measurement uncertainty -> the promotion pauses and lists what to
            measure again. Record each new reading with record_repeat_reading
            (up to 3 readings in all), then try again: the verdict is taken on
            their mean. The vehicle is not blocked.
          - One or more YELLOW, or a GREEN reading still uncertain after 3
            readings -> the server asks the person directly, through a
            confirmation form shown by the client (MCP elicitation). Only the
            person can answer it. If the client cannot show the form, the
            promotion is suspended: such a vehicle cannot be promoted from
            this client.
          - Everything GREEN with confidence -> immediate promotion.

        Examples of natural requests:
        - "Promote vehicle ABC123DE"
        - "Vehicle XYZ789AB is ready; move it to the tested vehicles"
        - "Move vehicle ABC123DE to the vehicles that have passed diagnostics"

        Args:
            serial_number: Serial number of the vehicle to be promoted.
            performed_action: Optional description of the last action performed,
                up to 1,000 characters.
        """
        # Manufactured first: a vehicle in both folders has passed.
        promoted = next(storage.PROD_DIR.glob(f"*_{serial_number}"), None)
        if promoted:
            pass_date = json.loads(
                (promoted / "diagnostic_report.json").read_text(encoding="utf-8")
            ).get("pass_date")
            when = f" (promoted on {pass_date})" if pass_date else ""
            raise DiagnosticsError(
                f"Vehicle {serial_number} is already PASS{when}: nothing to promote."
            )
        source = next(storage.DIAG_DIR.glob(f"*_{serial_number}"), None)
        if not source:
            raise VehicleNotFoundError(serial_number)

        data = json.loads(
            (source / "diagnostic_report.json").read_text(encoding="utf-8")
        )
        tp = data["technical_parameters"]

        areas = [
            _area_status("powertrain", tp["powertrain"]),
            _area_status("electrical", tp["electrical"]),
            _area_status("chassis", tp["chassis"]),
            _area_status("adas", tp["adas"]),
        ]
        red_areas = [a for a in areas if a.status == "RED"]
        yellow_areas = [a for a in areas if a.status == "YELLOW"]
        # GREEN readings the guard does not let pass; YELLOW and RED readings
        # are handled by their areas above.
        guarded = [
            c
            for c in _checks(data)
            if _traffic_light(c.parameter, tp[c.area][c.parameter]) == "GREEN"
            and c.promotion != "pass"
        ]

        def by_action(action: str) -> list[ParameterConformity]:
            return [c for c in guarded if c.promotion == action]

        # CASE 1 — at least one RED: block and indicate corrective actions
        if red_areas or by_action("block"):
            details = [f"{a.area.upper()}: {', '.join(a.anomalies)}" for a in red_areas]
            details += [
                f"{c.area.upper()}: mean of {c.readings} readings "
                f"{c.parameter}={c.value:g} [RED]"
                for c in by_action("block")
            ]
            msg = (
                "Promotion BLOCKED. The following areas are in RED status and require intervention:\n"
                + "\n".join(details)
                + "\nUse log_intervention to record necessary repairs."
            )
            raise DiagnosticsError(msg)

        # CASE 2 — a GREEN reading not GREEN with confidence: measure it again.
        # The vehicle is not blocked: a healthy vehicle must never be.
        if by_action("measure"):
            raise DiagnosticsError(
                "PROMOTION PAUSED — measure again before deciding. These GREEN "
                f"readings are not GREEN with {CONFIDENCE_LEVEL:.0%} probability, "
                "given the measurement uncertainty:\n"
                + _conformity_lines(by_action("measure"))
                + "\n\nMeasure each one again on the vehicle and record it with "
                "record_repeat_reading, then try the promotion again: the verdict "
                "is taken on the mean of the readings. The vehicle stays in FAIL; "
                "it is not blocked."
            )

        # CASE 3 — YELLOW, or still uncertain after the last reading: only the
        # person can confirm. The form is shown by the client and answered
        # there, so the model cannot fill it in; no tool argument can stand in
        # for it.
        to_person = by_action("person")
        if yellow_areas or to_person:
            reasons, causes = [], []
            if yellow_areas:
                yellow_list = ", ".join(a.area for a in yellow_areas)
                reasons.append(
                    f"Vehicle {serial_number} has YELLOW parameters in: {yellow_list}.\n"
                    + "\n".join(
                        f"{a.area.upper()}: {', '.join(a.anomalies)}"
                        for a in yellow_areas
                    )
                )
                causes.append("YELLOW")
            # A GREEN reading goes to the person when the mean of its readings is
            # YELLOW with confidence, or still uncertain after the last reading.
            yellow_mean = [c for c in to_person if c.verdict == "YELLOW"]
            uncertain = [c for c in to_person if c.verdict != "YELLOW"]
            if yellow_mean:
                reasons.append(
                    f"Vehicle {serial_number} has GREEN readings whose mean is "
                    "YELLOW:\n" + _conformity_lines(yellow_mean)
                )
                if "YELLOW" not in causes:
                    causes.append("YELLOW")
            if uncertain:
                reasons.append(
                    f"Vehicle {serial_number} has GREEN readings still uncertain "
                    f"after {MAX_READINGS} readings:\n" + _conformity_lines(uncertain)
                )
                causes.append("uncertain")
            situation = "\n\n".join(reasons)
            answer = await _ask_person(
                ctx,
                situation
                + "\n\nDo you want to proceed with the promotion to PASS anyway?",
                YellowConfirmation,
            )
            if answer is None:
                raise DiagnosticsError(
                    "PROMOTION SUSPENDED — mandatory confirmation required.\n"
                    + situation
                    + "\n\n"
                    "This client cannot show the confirmation form, so the person "
                    "cannot confirm and the vehicle stays in FAIL. Use a client that "
                    "supports MCP elicitation."
                )
            if answer != "confirmed":
                return PromotionResult(
                    success=False,
                    previous_status="FAIL",
                    current_status="FAIL",
                    message=(
                        f"Promotion not done: {NOT_CONFIRMED[answer]}. The vehicle "
                        f"stays in FAIL because of its {' and '.join(causes)} "
                        "parameters."
                    ),
                )

        # CASE 4 — all GREEN with confidence (or confirmed by the person): promote
        today = datetime.now().date().isoformat()

        async with _file_io_lock:
            # Interventions logged by another session meanwhile become resolved
            # cases too; changed values stop the promotion.
            data = _reread_unchanged(source, data, serial_number)
            data["status"] = "PASS"
            data["pass_date"] = today
            # Same fields as every other history entry; the promotion checks all areas.
            data["intervention_history"].append(
                {
                    "date": today,
                    "primary_area": "all",
                    "actions_taken": [performed_action or "Inspection completed."],
                    "outcome": "PASS",
                    "technician_notes": (
                        "Promoted to PASS after complete diagnostic verification."
                    ),
                }
            )
            # Every area repaired on this vehicle becomes a resolved case, with the
            # parameters measured when its first intervention was logged.
            resolved_cases = {
                area: {
                    "serial_number": serial_number,
                    "model": data["model"],
                    "resolved_date": today,
                    "technician": data["technician"],
                    "primary_area": area,
                    "actions_taken": case["actions_taken"],
                    "outcome": "PASS",
                    "technical_parameters_at_failure": case[
                        "technical_parameters_at_failure"
                    ],
                }
                for area, case in data.pop("open_cases", {}).items()
            }

            for area, resolved in resolved_cases.items():
                save_json(
                    storage.HIST_DIR / f"{serial_number}_{area}_history.json", resolved
                )
            not_sold = {
                "serial_number": serial_number,
                "sold": False,
                "sale_date": None,
                "customer_name": None,
                "customer_id": None,
                "sale_price_eur": None,
                "dealer": None,
                "warranty_years": None,
            }
            move_to_manufactured(source, data, not_sold)
            all_green = not yellow_areas and not to_person
            record_change(
                ctx,
                "confirm_repair_and_promote",
                serial_number,
                before={"status": "FAIL"},
                after={"status": "PASS", "resolved_cases": list(resolved_cases)},
                confirmed=not all_green,  # otherwise no form was needed
            )

        await ctx.info(
            f"Promoted to PASS: {serial_number} (all_green={all_green}, "
            f"resolved cases: {', '.join(resolved_cases) or 'none'})"
        )
        await tell_changed(ctx, "diagnostics://vehicles/diagnostic")
        await tell_changed(ctx, "diagnostics://vehicles/manufactured")

        return PromotionResult(
            success=True,
            previous_status="FAIL",
            current_status="PASS",
            message="Vehicle successfully promoted to PASS.",
        )

    @mcp.tool(annotations=READS)
    @_handle_domain_errors
    async def generate_repair_report(
        serial_number: str,
        use_sampling: bool = False,
        ctx: Context = CurrentContext(),
    ) -> str:
        """
        Generate a formal repair report.
        Includes identification data, fault analysis by area, service history,
        and a final recommendation based on the current status.

        By default the server writes the report from a fixed template: the
        same data always gives the same text. With use_sampling=True the
        server asks the client's language model to rewrite that report as
        prose (MCP sampling); if the client cannot, the template report is
        returned with a note saying why.

        Examples of natural language requests:
        - “Generate the repair report for vehicle ABC123DE”
        - “I want the formal report for vehicle XYZ789AB”
        - “Write the repair report of ABC123DE in your own words” (use_sampling=True)

        Args:
            serial_number: Vehicle serial number.
            use_sampling: Ask the client's language model to write the report.
                Default False: template report only.
        """
        _folder, data = _find_vehicle(serial_number)
        if not data:
            raise VehicleNotFoundError(serial_number)

        await ctx.report_progress(progress=0, total=3)
        tp = data["technical_parameters"]
        bd = _compute_breakdown(serial_number, tp, data["model"])
        await ctx.report_progress(progress=1, total=3)

        today = datetime.now().date().isoformat()

        # The template report: always available, the same text for the same data.
        area_lines = []
        for a in bd.areas:
            if a.anomalies:
                area_lines.append(
                    f"  {a.area.upper()} [{a.status}]: {', '.join(a.anomalies)}"
                )
            else:
                area_lines.append(f"  {a.area.upper()} [{a.status}]: no anomalies")
        areas_text = "\n".join(area_lines)

        if data["intervention_history"]:
            hist_lines = []
            for i, h in enumerate(data["intervention_history"], 1):
                date_h = h.get("date", "?")
                area_h = h.get("primary_area", h.get("action", "?"))
                outcome_h = h.get("outcome", "?")
                actions_h = h.get("actions_taken", [])
                notes_h = h.get("technician_notes", h.get("notes", ""))
                line = f"  {i}. [{date_h}] Area: {area_h} | Outcome: {outcome_h}"
                if actions_h:
                    line += f"\n     Actions: {', '.join(actions_h)}"
                if notes_h:
                    line += f"\n     Notes: {notes_h}"
                hist_lines.append(line)
            history_text = "\n".join(hist_lines)
        else:
            history_text = "  No interventions recorded."

        red_areas = [a.area for a in bd.areas if a.status == "RED"]
        yellow_areas = [a.area for a in bd.areas if a.status == "YELLOW"]

        if bd.overall_status == "GREEN":
            recommendation = (
                "All parameters are within factory nominal values. "
                "The vehicle is suitable for PASS promotion and delivery."
            )
        elif bd.overall_status == "YELLOW":
            recommendation = (
                f"The vehicle has YELLOW parameters in: {', '.join(yellow_areas)}. "
                "Close monitoring is recommended. Promotion requires confirmation."
            )
        else:
            recommendation = (
                f"The vehicle has critical (RED) anomalies in: {', '.join(red_areas)}. "
                "Complete corrective interventions before PASS promotion."
            )

        await ctx.report_progress(progress=2, total=3)

        sep = "=" * 60
        sep2 = "-" * 30
        report = "\n".join(
            [
                sep,
                "REPAIR REPORT — FERUS DIAGNOSTICS",
                sep,
                "",
                "IDENTIFICATION DATA",
                sep2,
                f"Serial:        {serial_number}",
                f"VIN:           {data['vin']}",
                f"Model:         {data['model']}",
                f"Status:        {data['status']}",
                f"Test date:     {data['inspection_date']}",
                f"Technician:    {data['technician']}",
                f"Report date:   {today}",
                "",
                "FUNCTIONAL AREAS ANALYSIS",
                sep2,
                areas_text,
                "",
                "INTERVENTION HISTORY",
                sep2,
                history_text,
                "",
                "FINAL RECOMMENDATION",
                sep2,
                recommendation,
                "",
                sep,
                f"Technician signature: {data['technician']}",
                f"Date:                 {today}",
                sep,
            ]
        )

        if use_sampling:
            written = None
            try:
                answer = await ctx.sample(
                    "Rewrite this repair report as a formal report for a quality "
                    "manager: executive summary, anomalies by area, interventions "
                    "and their effect, final recommendation. Use only the facts "
                    "below; do not add measurements or events.\n\n" + report,
                    system_prompt=SAMPLING_SYSTEM_PROMPT,
                    max_tokens=1024,
                )
                written = answer.text
                problem = "the model answered without any text"
            except (ValueError, McpError) as exc:
                # ValueError: the client does not offer sampling.
                # McpError: the client refused the request or its model failed.
                problem = f"{type(exc).__name__}: {exc}"
            if written and written.strip():
                await ctx.report_progress(progress=3, total=3)
                await ctx.info(
                    f"Report for {serial_number} written by the client model"
                )
                return written
            await ctx.warning(f"Sampling unavailable: {problem}")
            report = (
                f"NOTE: the client could not write this report ({problem}). "
                "This is the standard template report.\n\n" + report
            )

        await ctx.report_progress(progress=3, total=3)
        await ctx.info(
            f"Report generated for {serial_number} — status: {bd.overall_status}"
        )
        return report

    @mcp.tool(annotations=ADDS)
    @_handle_domain_errors
    async def log_technical_note(
        title: str,
        content: NoteText,
        serial_number: str | None = None,
        ctx: Context = CurrentContext(),
    ) -> NoteResult:
        """
        Save a persistent technical note to a JSON file.
        Accessible via the resource diagnostics://notes/{title}.
        A title already used is refused: an existing note is never replaced.

        Args:
            title: Note title, also its file name: 1 to 100 letters A-Z or a-z,
                digits, '-' and '_' (e.g. WDL553JM_battery).
            content: Note content, up to 10,000 characters.
            serial_number: Optional vehicle serial number to associate.
        """
        _validate_note_title(title)  # the serial number is checked by the decorator

        note_file = storage.NOTES_DIR / f"{title}.json"

        async with _file_io_lock:
            # Without regard to case: on Windows "Note" and "note" are the same file.
            titles = {f.stem.lower(): f.stem for f in storage.NOTES_DIR.glob("*.json")}
            if title.lower() in titles:
                raise DiagnosticsError(
                    f"A note titled '{titles[title.lower()]}' already exists and was "
                    "not changed. Nothing was saved: choose another title."
                )
            note = {
                "title": title,
                "content": content,
                "serial_number": serial_number,
                "created_at": datetime.now().isoformat(),
            }
            save_json(note_file, note, ensure_ascii=False)
            record_change(
                ctx,
                "log_technical_note",
                serial_number,
                before=None,
                after={"note": title},
            )

        await ctx.info(f"Note saved: '{title}'")
        await tell_changed(ctx, "diagnostics://notes/")
        await tell_changed(ctx, f"diagnostics://notes/{title}")
        return NoteResult(
            title=title,
            associated_serial=serial_number,
            message="Technical note successfully saved and indexed.",
        )

    @mcp.tool(annotations=REPLACES)
    @_handle_domain_errors
    async def update_diagnostic_parameters(
        serial_number: str,
        area: Literal["powertrain", "electrical", "chassis", "adas"],
        new_values: dict[str, Measurement],
        ctx: Context = CurrentContext(),
    ) -> AreaBreakdown:
        """
        Update a vehicle's technical parameters after a physical repair
        performed by the technician, then immediately recalculate the
        area traffic-light status with the new measured values.

        Before saving, the server shows the old and new values to the person in a
        confirmation form (MCP elicitation), and saves them only if the person
        confirms. If the client cannot show the form, nothing is saved.

        When to use this tool:
        - ONLY when the user states they physically repaired something and gives
          the new sensor readings.
        - NEVER to get past a YELLOW or RED promotion gate. On YELLOW the promotion
          itself asks the user through a confirmation form. On RED, tell the user
          which areas need repair and suggest log_intervention.
        - NEVER for a repeat reading with no repair in between: use
          record_repeat_reading. A new value saved here replaces the old reading
          and clears its repeat readings.

        Parameters by area:
        - powertrain: engine_compression_bar, idle_rpm, throttle_response_ms, exhaust_co_ppm
        - electrical: battery_voltage_v, battery_soh_pct, alternator_output_v, can_bus_error_count
        - chassis: brake_pressure_bar, brake_balance_pct, steering_play_deg, suspension_drop_mm
        - adas: headlight_alignment_mrad, abs_response_ms, ecu_fault_codes, adas_calibration_score

        Examples of correct natural language requests:
        - "I physically replaced the battery; voltage now reads 12.6V, SOH is 92%."
        - "After the repair the brake pressure is now 108 bar. Update chassis for XYZ789AB."

        Args:
            serial_number: Vehicle serial number.
            area: Functional area that was physically repaired.
            new_values: Dictionary of new measured values for the repaired area.
                Each value is a number inside the parameter's measurement range
                (below); the counters can_bus_error_count and ecu_fault_codes are
                whole numbers. A value outside the range is refused before the
                person is asked.

        Measurement ranges:
        - powertrain: engine_compression_bar 6–15, idle_rpm 600–1000,
          throttle_response_ms 50–300, exhaust_co_ppm 0–1000
        - electrical: battery_voltage_v 10.5–15.0, battery_soh_pct 0–100,
          alternator_output_v 12.0–15.0, can_bus_error_count 0–10
        - chassis: brake_pressure_bar 50–150, brake_balance_pct 40–80,
          steering_play_deg 0–20, suspension_drop_mm 0–25
        - adas: headlight_alignment_mrad 0–30, abs_response_ms 30–180,
          ecu_fault_codes 0–10, adas_calibration_score 50–100
        """
        folder, data = _find_vehicle(serial_number)
        if folder is None or not data:
            raise VehicleNotFoundError(serial_number)
        if data["status"] != "FAIL":
            raise DiagnosticsError(
                f"Vehicle {serial_number} is already PASS — no update needed."
            )

        valid_keys = {
            "powertrain": {
                "engine_compression_bar",
                "idle_rpm",
                "throttle_response_ms",
                "exhaust_co_ppm",
            },
            "electrical": {
                "battery_voltage_v",
                "battery_soh_pct",
                "alternator_output_v",
                "can_bus_error_count",
            },
            "chassis": {
                "brake_pressure_bar",
                "brake_balance_pct",
                "steering_play_deg",
                "suspension_drop_mm",
            },
            "adas": {
                "headlight_alignment_mrad",
                "abs_response_ms",
                "ecu_fault_codes",
                "adas_calibration_score",
            },
        }
        invalid = set(new_values.keys()) - valid_keys[area]
        if invalid:
            raise DiagnosticsError(
                f"Invalid parameters for area {area}: {invalid}. "
                f"Accepted parameters: {valid_keys[area]}"
            )
        if not new_values:
            raise DiagnosticsError("No values to update: new_values is empty.")
        try:
            new_values = {k: _measured_value(k, v) for k, v in new_values.items()}
        except (TypeError, ValueError) as e:
            raise DiagnosticsError(f"Invalid value: {e}. Nothing was saved.") from None

        # Only the person can vouch that the values were measured: otherwise the
        # model could write GREEN values and promote without any confirmation.
        current_area = data["technical_parameters"][area]
        changes = "\n".join(
            f"  {key}: {current_area.get(key)} -> {value}"
            for key, value in new_values.items()
        )
        answer = await _ask_person(
            ctx,
            f"Save new measured values for vehicle {serial_number}, area {area}?\n"
            f"{changes}\n\n"
            "Confirm only if these values were measured on the vehicle after a "
            "physical repair.",
            MeasurementConfirmation,
        )
        if answer is None:
            raise DiagnosticsError(
                "UPDATE SUSPENDED — the person must confirm the measured values, "
                "and this client cannot show the confirmation form. Nothing was saved."
            )
        if answer != "confirmed":
            raise DiagnosticsError(
                f"UPDATE NOT SAVED — {NOT_CONFIRMED[answer]}. Nothing was saved."
            )

        async with _file_io_lock:
            data = _reread_unchanged(folder, data, serial_number)
            old_values = {k: data["technical_parameters"][area][k] for k in new_values}
            data["technical_parameters"][area].update(new_values)
            # After a repair the new value replaces the old reading and its repeats.
            repeats = data.get("repeat_readings", {})
            for key in new_values:
                repeats.pop(key, None)
            if not repeats:
                data.pop("repeat_readings", None)

            data["intervention_history"].append(
                {
                    "date": datetime.now().date().isoformat(),
                    "primary_area": area,
                    "actions_taken": ["Post-intervention diagnostic parameters update"],
                    "outcome": "PARTIAL",
                    "technician_notes": f"New measured values: {new_values}",
                }
            )
            save_json(folder / "diagnostic_report.json", data)
            record_change(
                ctx,
                "update_diagnostic_parameters",
                serial_number,
                before=old_values,
                after=new_values,
                confirmed=True,
            )

        bd = _compute_breakdown(
            serial_number, data["technical_parameters"], data["model"]
        )
        new_area_status = next(a for a in bd.areas if a.area == area)

        await ctx.info(
            f"Parameters updated: {serial_number} | {area} → {new_area_status.status}"
        )
        await tell_changed(ctx, "diagnostics://vehicles/diagnostic")
        return bd

    @mcp.tool(annotations=ADDS)
    @_handle_domain_errors
    async def record_repeat_reading(
        serial_number: str,
        parameter: str,
        value: RepeatReading,
        ctx: Context = CurrentContext(),
    ) -> ParameterConformity:
        """
        Record a repeat reading of a parameter whose GREEN reading is uncertain,
        when confirm_repair_and_promote or check_conformity asks to measure it
        again. The verdict is then taken on the mean of the readings, which has
        a smaller uncertainty. Up to 3 readings in all, counting the stored one;
        if the doubt remains, the person decides at the promotion.

        Before saving, the server shows the value to the person in a
        confirmation form (MCP elicitation), and saves it only if the person
        confirms that it was just measured again on the vehicle, with no repair
        in between. If the client cannot show the form, nothing is saved.

        When to use this tool:
        - ONLY for a parameter the promotion or check_conformity says to
          measure again, with a value the user has just read on the vehicle.
        - NEVER after a repair: use update_diagnostic_parameters, which
          replaces the reading.

        Examples of natural language requests:
        - "I measured the alternator of ABC123DE again: 13.90 V."
        - "Second reading of the ADAS calibration score for XYZ789AB: 97."

        Args:
            serial_number: Vehicle serial number.
            parameter: Parameter measured again, e.g. alternator_output_v.
            value: The new reading, a number inside the parameter's measurement
                range (listed in update_diagnostic_parameters).
        """
        folder, data = _find_vehicle(serial_number)
        if folder is None or not data:
            raise VehicleNotFoundError(serial_number)
        if data["status"] != "FAIL":
            raise DiagnosticsError(
                f"Vehicle {serial_number} is already PASS — no reading needed."
            )
        tp = data["technical_parameters"]
        area = next((a for a, params in tp.items() if parameter in params), None)
        if area is None:
            raise DiagnosticsError(
                f"Unknown parameter '{parameter}'. Accepted parameters: "
                + ", ".join(name for name, _, _ in NORM_RANGES)
            )
        repeats = data.get("repeat_readings", {}).get(parameter, [])
        check = _parameter_conformity(area, parameter, tp[area][parameter], repeats)
        if check.promotion != "measure":
            reason = {
                "pass": f"it is GREEN with at least {CONFIDENCE_LEVEL:.0%} probability",
                "person": "the person decides at the promotion",
                "block": "the promotion blocks it: it needs a repair",
            }[check.promotion]
            raise DiagnosticsError(
                f"No repeat reading needed for {parameter} of {serial_number}: "
                f"{reason}."
            )
        try:
            value = _measured_value(parameter, value)
        except (TypeError, ValueError) as e:
            raise DiagnosticsError(f"Invalid value: {e}. Nothing was saved.") from None

        n = check.readings + 1
        earlier = ", ".join(f"{v:g}" for v in [tp[area][parameter], *repeats])
        answer = await _ask_person(
            ctx,
            f"Save a repeat reading for vehicle {serial_number}?\n"
            f"  {parameter}: {value:g} (reading {n} of {MAX_READINGS}; "
            f"earlier: {earlier})\n\n"
            "Confirm only if this value was just measured again on the vehicle, "
            "with no repair in between.",
            RepeatReadingConfirmation,
        )
        if answer is None:
            raise DiagnosticsError(
                "READING NOT SAVED — the person must confirm the measured value, "
                "and this client cannot show the confirmation form."
            )
        if answer != "confirmed":
            raise DiagnosticsError(
                f"READING NOT SAVED — {NOT_CONFIRMED[answer]}. Nothing was saved."
            )

        async with _file_io_lock:
            data = _reread_unchanged(folder, data, serial_number)
            data.setdefault("repeat_readings", {})[parameter] = [*repeats, value]
            save_json(folder / "diagnostic_report.json", data)
            readings = [tp[area][parameter], *repeats]
            record_change(
                ctx,
                "record_repeat_reading",
                serial_number,
                before={parameter: readings},
                after={parameter: [*readings, value]},
                confirmed=True,
            )

        result = _parameter_conformity(
            area, parameter, tp[area][parameter], [*repeats, value]
        )
        await ctx.info(
            f"Repeat reading: {serial_number} | {parameter} → {result.verdict} "
            f"({result.readings} readings)"
        )
        await tell_changed(ctx, "diagnostics://vehicles/diagnostic")
        return result
