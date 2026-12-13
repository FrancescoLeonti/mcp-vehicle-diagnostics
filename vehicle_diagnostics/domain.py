"""Pure diagnostic logic: thresholds, traffic light, similarity. No files, no server."""

from __future__ import annotations

import math
from typing import Literal

from vehicle_diagnostics.models import AreaBreakdown, AreaStatus, ParameterConformity

Light = Literal["GREEN", "YELLOW", "RED"]

# ---------------------------------------------------------------------------
# UTILITY FUNCTIONS & DOMAIN CLASSES
# ---------------------------------------------------------------------------

# THRESHOLDS maps each parameter name to a 4-tuple:
# (green_min, green_max, yellow_min, yellow_max)
# The yellow range contains the green one, so the bands have no gaps:
# GREEN is checked first, then YELLOW; values outside the yellow range are RED.
THRESHOLDS: dict[str, tuple] = {
    "engine_compression_bar": (12.0, 99, 10.0, 99),
    "idle_rpm": (750, 850, 700, 950),
    "throttle_response_ms": (0, 150, 0, 200),
    "exhaust_co_ppm": (0, 499, 0, 700),
    "battery_voltage_v": (12.4, 99, 12.0, 99),
    "battery_soh_pct": (85, 100, 70, 100),
    "alternator_output_v": (13.8, 14.4, 13.4, 14.8),
    "can_bus_error_count": (0, 0, 0, 2),
    "brake_pressure_bar": (100, 999, 85, 999),
    "brake_balance_pct": (60, 65, 55, 70),
    "steering_play_deg": (0, 4.99, 0, 8),
    "suspension_drop_mm": (0, 7.99, 0, 12),
    "headlight_alignment_mrad": (0, 9.99, 0, 15),
    "abs_response_ms": (0, 79, 0, 100),
    "ecu_fault_codes": (0, 0, 0, 1),
    "adas_calibration_score": (95, 100, 85, 100),
}

# NORM_RANGES defines the absolute min/max for each parameter used to
# normalise raw values into a [0, 1] vector. Its order is the order of
# _flatten_params, which _deviation relies on to name each value.
NORM_RANGES: list[tuple] = [
    ("engine_compression_bar", 6, 15),
    ("idle_rpm", 600, 1000),
    ("throttle_response_ms", 50, 300),
    ("exhaust_co_ppm", 0, 1000),
    ("battery_voltage_v", 10.5, 15.0),
    ("battery_soh_pct", 0, 100),
    ("alternator_output_v", 12.0, 15.0),
    ("can_bus_error_count", 0, 10),
    ("brake_pressure_bar", 50, 150),
    ("brake_balance_pct", 40, 80),
    ("steering_play_deg", 0, 20),
    ("suspension_drop_mm", 0, 25),
    ("headlight_alignment_mrad", 0, 30),
    ("abs_response_ms", 30, 180),
    ("ecu_fault_codes", 0, 10),
    ("adas_calibration_score", 50, 100),
]


def _traffic_light(key: str, val: float) -> Light:
    """Return GREEN / YELLOW / RED for a single parameter value.

    Unknown keys default to GREEN to avoid false positives on
    parameters not yet covered by the threshold table.
    """
    if key not in THRESHOLDS:
        return "GREEN"
    g_lo, g_hi, y_lo, y_hi = THRESHOLDS[key]
    if g_lo <= val <= g_hi:
        return "GREEN"
    if y_lo <= val <= y_hi:
        return "YELLOW"
    return "RED"


def _area_status(area_name: str, params: dict) -> AreaStatus:
    """Compute the aggregate traffic-light status for one functional area.

    The area status equals the worst status among its parameters:
    any RED parameter makes the area RED; otherwise any YELLOW makes it YELLOW.
    """
    anomalies: list[str] = []
    worst: Light = "GREEN"
    for key, val in params.items():
        light = _traffic_light(key, val)
        if light == "RED":
            anomalies.append(f"{key}={val} [RED]")
            worst = "RED"
        elif light == "YELLOW":
            anomalies.append(f"{key}={val} [YELLOW]")  # listed even after a RED one
            if worst != "RED":
                worst = "YELLOW"
    return AreaStatus(area=area_name, status=worst, anomalies=anomalies)


def _flatten_params(tp: dict) -> list[float]:
    """Flatten the nested technical_parameters dict into an ordered 16-dim vector.

    The fixed ordering is required for cosine similarity to be meaningful
    across different vehicles.
    """
    order = [
        ("powertrain", "engine_compression_bar"),
        ("powertrain", "idle_rpm"),
        ("powertrain", "throttle_response_ms"),
        ("powertrain", "exhaust_co_ppm"),
        ("electrical", "battery_voltage_v"),
        ("electrical", "battery_soh_pct"),
        ("electrical", "alternator_output_v"),
        ("electrical", "can_bus_error_count"),
        ("chassis", "brake_pressure_bar"),
        ("chassis", "brake_balance_pct"),
        ("chassis", "steering_play_deg"),
        ("chassis", "suspension_drop_mm"),
        ("adas", "headlight_alignment_mrad"),
        ("adas", "abs_response_ms"),
        ("adas", "ecu_fault_codes"),
        ("adas", "adas_calibration_score"),
    ]
    return [tp[area][key] for area, key in order]


def _normalize(vec: list[float]) -> list[float]:
    """Min-max normalise a raw parameter vector to the [0, 1] range.

    Clamps values outside the expected range to avoid negative or >1 scores.
    """
    return [
        max(0.0, min(1.0, (val - lo) / (hi - lo)))
        for val, (_, lo, hi) in zip(vec, NORM_RANGES)
    ]


def _deviation_unit(margin: float, green_width: float) -> float:
    """Width of the YELLOW margin on one side. A side without one is a physical
    bound or a placeholder that no value crosses; the GREEN width is a fallback."""
    return margin if margin > 0 else green_width if green_width > 0 else 1.0


def _deviation(vec: list[float]) -> list[float]:
    """How far each value of a raw 16-dim vector lies outside its GREEN band.

    0 inside the band; otherwise the distance from the band in units of the
    YELLOW margin on that side, so 1 is the YELLOW/RED edge. Negative below
    the band, positive above it. Healthy values all become 0, so only the
    abnormal ones count in the similarity search (docs/similarity-evaluation.md).
    """
    out = []
    for val, (name, _, _) in zip(vec, NORM_RANGES):
        g_lo, g_hi, y_lo, y_hi = THRESHOLDS[name]
        if val < g_lo:
            out.append(-(g_lo - val) / _deviation_unit(g_lo - y_lo, g_hi - g_lo))
        elif val > g_hi:
            out.append((val - g_hi) / _deviation_unit(y_hi - g_hi, g_hi - g_lo))
        else:
            out.append(0.0)
    return out


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    """Compute cosine similarity between two parameter vectors.

    Returns a score in [-1, 1] where 1 means the same profile; vectors with no
    negative values score in [0, 1]. Returns 0.0 for zero vectors to avoid
    division by zero.
    """
    dot = sum(x * y for x, y in zip(a, b))
    mag_a = math.sqrt(sum(x**2 for x in a))
    mag_b = math.sqrt(sum(x**2 for x in b))
    if mag_a == 0 or mag_b == 0:
        return 0.0
    return round(dot / (mag_a * mag_b), 4)


# Measurement uncertainty and guarded decisions (check_conformity).
# The uncertainties are not measured on real instruments: each one follows the
# 4:1 test uncertainty ratio used in metrology, from the thresholds alone.
EXACT_COUNTERS = {"can_bus_error_count", "ecu_fault_codes"}  # a count has no error
TEST_UNCERTAINTY_RATIO = 4
CONFIDENCE_LEVEL = 0.95
MAX_READINGS = 3  # the stored reading and up to 2 repeat readings
BANDS: tuple[Light, Light, Light] = ("GREEN", "YELLOW", "RED")


def _measured_value(key: str, value: object) -> int | float:
    """A measured value ready to be saved. TypeError or ValueError says why not.

    Only real numbers inside the measurement range of the parameter (NORM_RANGES):
    no text, no true/false, no NaN or infinity. The counters are whole numbers.
    """
    lo, hi = next((lo, hi) for name, lo, hi in NORM_RANGES if name == key)
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise TypeError(f"{key} must be a number, not {value!r}")
    if not math.isfinite(value):
        raise ValueError(f"{key} must be a finite number, not {value!r}")
    if key in EXACT_COUNTERS:
        if value != int(value):
            raise ValueError(
                f"{key} is a count: it must be a whole number, not {value}"
            )
        value = int(value)
    if not lo <= value <= hi:
        raise ValueError(
            f"{key}={value} is outside the measurement range {lo}–{hi}: "
            "check the reading"
        )
    return value


def _crossable(key: str, limit: float) -> float | None:
    """The limit if a true value can cross it, None otherwise.

    A limit at or beyond the edge of the parameter's measurement range
    (NORM_RANGES) is a physical bound (0, 100 %) or a placeholder (99, 999).
    """
    lo, hi = next((lo, hi) for name, lo, hi in NORM_RANGES if name == key)
    return limit if lo < limit < hi else None


def _uncertainty(key: str) -> float:
    """Standard uncertainty of one reading, from the 4:1 test uncertainty ratio.

    The tolerance T must be at least 4 times the expanded uncertainty
    U = 2u on each side, so u = T / 16. T is the GREEN width when both GREEN
    limits can be crossed, otherwise the YELLOW margin beyond the one that can.
    Exact counters have none.
    """
    if key in EXACT_COUNTERS:
        return 0.0
    g_lo, g_hi, y_lo, y_hi = THRESHOLDS[key]
    lo, hi = _crossable(key, g_lo), _crossable(key, g_hi)
    if lo is not None and hi is not None:
        tolerance = g_hi - g_lo
    elif lo is not None:
        tolerance = g_lo - y_lo
    else:
        tolerance = y_hi - g_hi
    return tolerance / (4 * TEST_UNCERTAINTY_RATIO)


UNCERTAINTY: dict[str, float] = {key: _uncertainty(key) for key in THRESHOLDS}


def _normal_cdf(z: float) -> float:
    """Probability that a standard normal variable is at most z."""
    return 0.5 * (1 + math.erf(z / math.sqrt(2)))


def _band_probabilities(
    key: str, val: float, uncertainty: float | None = None
) -> tuple[float, float, float]:
    """Probabilities that the true value is GREEN, YELLOW, RED, given a reading.

    The true value is taken as normally distributed around the reading, with
    standard deviation ``uncertainty`` (UNCERTAINTY[key] by default; the mean
    of n readings has UNCERTAINTY[key] / sqrt(n)). Exact counters follow the
    traffic light.
    """
    u = UNCERTAINTY[key] if uncertainty is None else uncertainty
    if u == 0:
        light = _traffic_light(key, val)
        green, yellow, red = (1.0 if band == light else 0.0 for band in BANDS)
        return green, yellow, red

    def inside(lo: float, hi: float) -> float:
        low, high = _crossable(key, lo), _crossable(key, hi)
        below_hi = 1.0 if high is None else _normal_cdf((high - val) / u)
        below_lo = 0.0 if low is None else _normal_cdf((low - val) / u)
        return below_hi - below_lo

    g_lo, g_hi, y_lo, y_hi = THRESHOLDS[key]
    green, not_red = inside(g_lo, g_hi), inside(y_lo, y_hi)
    return green, max(0.0, not_red - green), max(0.0, 1 - not_red)


def _guarded_verdict(
    probabilities: tuple[float, float, float],
) -> Literal["GREEN", "YELLOW", "RED", "UNCERTAIN"]:
    """The band the true value is in with CONFIDENCE_LEVEL, or UNCERTAIN.

    The system acts alone only when it is confident: GREEN passes, RED blocks,
    YELLOW goes to the person as always. UNCERTAIN means measure again, and if
    the doubt remains a person decides.
    """
    for band, p in zip(BANDS, probabilities):
        if p >= CONFIDENCE_LEVEL:
            return band
    return "UNCERTAIN"


PromotionAction = Literal["pass", "measure", "person", "block"]
VERDICT_ACTION: dict[str, PromotionAction] = {
    "GREEN": "pass",
    "YELLOW": "person",
    "RED": "block",
}


def _promotion_action(
    reading_light: str, verdict: str, readings: int
) -> PromotionAction:
    """What the promotion does with one parameter.

    A RED reading blocks and a YELLOW one goes to the person, as the traffic
    light says: a healthy vehicle cannot read RED, because YELLOW lies between.
    A GREEN reading passes only when the mean of its readings is GREEN with
    CONFIDENCE_LEVEL; while uncertain it is measured again, up to
    MAX_READINGS, then the person decides.
    """
    if reading_light != "GREEN":
        return VERDICT_ACTION[reading_light]
    if verdict == "UNCERTAIN":
        return "measure" if readings < MAX_READINGS else "person"
    return VERDICT_ACTION[verdict]


def _parameter_conformity(
    area: str, key: str, val: float, repeats: list[float] | None = None
) -> ParameterConformity:
    """Verdict on the mean of the stored reading ``val`` and its repeat readings."""
    readings = [val, *(repeats or [])]
    mean = math.fsum(readings) / len(readings)
    u = UNCERTAINTY[key] / math.sqrt(len(readings))
    green, yellow, red = _band_probabilities(key, mean, u)
    verdict = _guarded_verdict((green, yellow, red))
    return ParameterConformity(
        area=area,
        parameter=key,
        value=round(mean, 4),
        readings=len(readings),
        traffic_light=_traffic_light(key, mean),
        uncertainty=round(u, 4),
        probability_green=round(green, 4),
        probability_yellow=round(yellow, 4),
        probability_red=round(red, 4),
        verdict=verdict,
        promotion=_promotion_action(_traffic_light(key, val), verdict, len(readings)),
    )


def _overall_status(areas: list[AreaStatus]) -> Literal["GREEN", "YELLOW", "RED"]:
    """Return the worst status across all functional areas."""
    s = [a.status for a in areas]
    return "RED" if "RED" in s else "YELLOW" if "YELLOW" in s else "GREEN"


class TechnicalParametersVector:
    """Wraps the 16 technical parameters and exposes computed properties."""

    def __init__(self, tp: dict):
        self._tp = tp
        self._vector = _flatten_params(tp)
        self._normalized = _normalize(self._vector)

    @property
    def normalized(self) -> list[float]:
        """Values min-max scaled to [0, 1]. The similarity search used this until
        it was measured (docs/similarity-evaluation.md, method A)."""
        return self._normalized

    @property
    def deviation(self) -> list[float]:
        """Deviation outside the GREEN band: the vector of the similarity search."""
        return _deviation(self._vector)

    @property
    def overall_status(self) -> str:
        """Worst traffic-light status across all 4 areas."""
        areas = [
            _area_status("powertrain", self._tp["powertrain"]),
            _area_status("electrical", self._tp["electrical"]),
            _area_status("chassis", self._tp["chassis"]),
            _area_status("adas", self._tp["adas"]),
        ]
        return _overall_status(areas)

    def __repr__(self) -> str:
        return f"TechnicalParametersVector(status={self.overall_status})"

    def __len__(self) -> int:
        return len(self._vector)

    def __iter__(self):
        return iter(self._normalized)


def _compute_breakdown(serial: str, tp: dict, model: str) -> AreaBreakdown:
    """Build a full AreaBreakdown for all four functional systems.

    This is the central diagnostic summary used by get_area_breakdown,
    confirm_repair_and_promote, and generate_repair_report.
    """
    areas = [
        _area_status("powertrain", tp["powertrain"]),
        _area_status("electrical", tp["electrical"]),
        _area_status("chassis", tp["chassis"]),
        _area_status("adas", tp["adas"]),
    ]
    return AreaBreakdown(
        serial_number=serial,
        model=model,
        overall_status=_overall_status(areas),
        areas=areas,
    )
