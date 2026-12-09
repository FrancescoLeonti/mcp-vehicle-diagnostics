"""Pure logic: thresholds, traffic light, similarity. No server is started."""

from __future__ import annotations

import math

import pytest

from vehicle_diagnostics.domain import (
    NORM_RANGES,
    THRESHOLDS,
    UNCERTAINTY,
    TechnicalParametersVector,
    _area_status,
    _band_probabilities,
    _cosine_similarity,
    _deviation,
    _flatten_params,
    _guarded_verdict,
    _measured_value,
    _normalize,
    _parameter_conformity,
    _promotion_action,
    _traffic_light,
)


def test_benchmarks_agree_with_the_traffic_light():
    """The benchmarks resource used to say '< 500 ppm' while 499.5 ppm is YELLOW."""
    from vehicle_diagnostics.resources import BENCHMARK_AREAS, _green_band

    keys = [k for area in BENCHMARK_AREAS.values() for k in area]
    assert sorted(keys) == sorted(THRESHOLDS)
    eps = 0.001
    for key in keys:
        band = _green_band(key)
        if " – " in band:
            lo, hi = map(float, band.split(" – "))
            inside, outside = [lo, hi], [lo - eps, hi + eps]
        elif band.startswith("≥ "):
            lo = float(band[2:])
            inside, outside = [lo], [lo - eps]
        elif band.startswith("≤ "):
            hi = float(band[2:])
            inside, outside = [hi], [hi + eps]
        else:
            inside, outside = [float(band)], [float(band) + 1]
        assert [_traffic_light(key, v) for v in inside] == ["GREEN"] * len(inside), key
        assert "GREEN" not in [_traffic_light(key, v) for v in outside], key
    assert _green_band("exhaust_co_ppm") == "≤ 499"
    assert _green_band("alternator_output_v") == "13.8 – 14.4"
    assert _green_band("ecu_fault_codes") == "0"


def test_area_lists_every_anomaly_whatever_the_order():
    """A YELLOW value after a RED one used to be left out of the list."""
    red, yellow = ("brake_pressure_bar", 72), ("brake_balance_pct", 58.9)
    for params in (dict([red, yellow]), dict([yellow, red])):
        area = _area_status("chassis", params)
        assert area.status == "RED"
        assert sorted(area.anomalies) == [
            "brake_balance_pct=58.9 [YELLOW]",
            "brake_pressure_bar=72 [RED]",
        ]


@pytest.mark.parametrize(
    ("key", "value", "error"),
    [
        ("battery_voltage_v", "abc", "must be a number"),
        ("battery_voltage_v", "12.6", "must be a number"),
        ("battery_voltage_v", None, "must be a number"),
        ("battery_voltage_v", True, "must be a number"),
        ("battery_voltage_v", math.nan, "must be a finite number"),
        ("battery_voltage_v", math.inf, "must be a finite number"),
        ("battery_voltage_v", -50, "outside the measurement range 10.5–15.0"),
        ("battery_voltage_v", 1e9, "outside the measurement range 10.5–15.0"),
        ("battery_voltage_v", 10.4, "outside the measurement range"),
        ("can_bus_error_count", 2.5, "must be a whole number"),
        ("can_bus_error_count", -1, "outside the measurement range 0–10"),
    ],
)
def test_measured_value_refused(key, value, error):
    with pytest.raises((TypeError, ValueError), match=error):
        _measured_value(key, value)


@pytest.mark.parametrize(
    ("key", "value", "saved"),
    [
        ("battery_voltage_v", 10.5, 10.5),  # both ends of the range are accepted
        ("battery_voltage_v", 15, 15),
        ("battery_soh_pct", 92, 92),
        ("can_bus_error_count", 2.0, 2),  # a whole float is saved as a count
        ("ecu_fault_codes", 0, 0),
    ],
)
def test_measured_value_accepted(key, value, saved):
    out = _measured_value(key, value)
    assert out == saved and type(out) is type(saved)


@pytest.mark.parametrize(
    ("key", "value", "light"),
    [
        ("brake_pressure_bar", 100, "GREEN"),
        ("brake_pressure_bar", 99, "YELLOW"),
        ("brake_pressure_bar", 85, "YELLOW"),
        ("brake_pressure_bar", 84.9, "RED"),
        ("battery_voltage_v", 12.4, "GREEN"),
        ("battery_voltage_v", 12.39, "YELLOW"),
        ("idle_rpm", 800, "GREEN"),
        ("idle_rpm", 900, "YELLOW"),
        ("idle_rpm", 1000, "RED"),
        ("can_bus_error_count", 0, "GREEN"),
        ("can_bus_error_count", 2, "YELLOW"),
        ("can_bus_error_count", 3, "RED"),
        ("not_a_parameter", 1e9, "GREEN"),
    ],
)
def test_traffic_light(key, value, light):
    assert _traffic_light(key, value) == light


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("brake_pressure_bar", 99.5),
        ("battery_voltage_v", 12.395),
        ("engine_compression_bar", 11.995),
        ("throttle_response_ms", 150.5),
        ("abs_response_ms", 79.5),
        ("steering_play_deg", 4.995),
        ("adas_calibration_score", 94.5),
        ("alternator_output_v", 13.795),
    ],
)
def test_values_between_green_and_yellow_limits_are_yellow(key, value):
    """#1: a value just past a GREEN limit is YELLOW, never RED."""
    assert _traffic_light(key, value) == "YELLOW"


@pytest.mark.parametrize("key", list(THRESHOLDS))
def test_yellow_range_contains_green_range(key):
    """#1: the bands are contiguous, so no value falls in a gap."""
    g_lo, g_hi, y_lo, y_hi = THRESHOLDS[key]
    assert y_lo <= g_lo <= g_hi <= y_hi


@pytest.mark.parametrize(("key", "lo", "hi"), NORM_RANGES)
def test_every_crossable_green_limit_has_a_yellow_band(key, lo, hi):
    """Between GREEN and RED there is always YELLOW, where the person decides.
    Limits at or beyond the measurement range are physical bounds (0, 100 %)
    or placeholders (99, 999): no value crosses them."""
    g_lo, g_hi, y_lo, y_hi = THRESHOLDS[key]
    if lo < g_lo < hi:
        assert y_lo < g_lo
    if lo < g_hi < hi:
        assert g_hi < y_hi


def test_tables_cover_the_same_16_parameters():
    assert len(THRESHOLDS) == 16
    assert [name for name, _, _ in NORM_RANGES] == list(THRESHOLDS)


def test_normalize_clamps_to_unit_range():
    low = [lo - 1 for _, lo, _ in NORM_RANGES]
    high = [hi + 1 for _, _, hi in NORM_RANGES]
    assert _normalize(low) == [0.0] * 16
    assert _normalize(high) == [1.0] * 16


def test_cosine_similarity():
    assert _cosine_similarity([1, 0], [1, 0]) == 1.0
    assert _cosine_similarity([1, 0], [0, 1]) == 0.0
    assert _cosine_similarity([0, 0], [1, 1]) == 0.0
    assert _cosine_similarity([1, 2, 3], [2, 4, 6.5]) == 0.9993


HEALTHY = {
    "powertrain": {
        "engine_compression_bar": 12.4,
        "idle_rpm": 779,
        "throttle_response_ms": 114,
        "exhaust_co_ppm": 457,
    },
    "electrical": {
        "battery_voltage_v": 12.54,
        "battery_soh_pct": 90,
        "alternator_output_v": 14.18,
        "can_bus_error_count": 0,
    },
    "chassis": {
        "brake_pressure_bar": 105,
        "brake_balance_pct": 61.6,
        "steering_play_deg": 3.3,
        "suspension_drop_mm": 4.57,
    },
    "adas": {
        "headlight_alignment_mrad": 8.28,
        "abs_response_ms": 64,
        "ecu_fault_codes": 0,
        "adas_calibration_score": 98,
    },
}


def test_parameter_vector():
    tp = {area: dict(values) for area, values in HEALTHY.items()}
    vec = TechnicalParametersVector(tp)
    assert len(vec) == 16
    assert vec.overall_status == "GREEN"
    assert list(vec) == vec.normalized
    tp["chassis"]["brake_pressure_bar"] = 90
    assert TechnicalParametersVector(tp).overall_status == "YELLOW"


def test_healthy_vehicle_has_no_deviation():
    assert TechnicalParametersVector(HEALTHY).deviation == [0.0] * 16


@pytest.mark.parametrize(
    ("key", "value", "expected"),
    [
        ("brake_pressure_bar", 100, 0.0),  # GREEN edge
        ("brake_pressure_bar", 92.5, -0.5),  # halfway into YELLOW, below
        ("brake_pressure_bar", 85, -1.0),  # YELLOW/RED edge
        ("idle_rpm", 950, 1.0),  # YELLOW/RED edge, above
        ("idle_rpm", 700, -1.0),  # YELLOW/RED edge, below
        ("can_bus_error_count", 3, 1.5),
        ("alternator_output_v", 15.0, 1.5),  # YELLOW above: 14.4 – 14.8
    ],
)
def test_deviation_in_units_of_the_yellow_margin(key, value, expected):
    names = [name for name, _, _ in NORM_RANGES]
    vec = _flatten_params(HEALTHY)
    vec[names.index(key)] = value
    dev = _deviation(vec)
    assert dev[names.index(key)] == pytest.approx(expected)
    assert sum(1 for d in dev if d) == (1 if expected else 0)


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("idle_rpm", 100 / 16),  # both GREEN limits: T is the GREEN width
        ("alternator_output_v", 0.6 / 16),
        ("brake_pressure_bar", 15 / 16),  # one limit: T is the YELLOW margin
        ("adas_calibration_score", 10 / 16),
        ("can_bus_error_count", 0.0),  # exact counter
    ],
)
def test_uncertainty_follows_the_4_to_1_rule(key, expected):
    assert UNCERTAINTY[key] == pytest.approx(expected)


@pytest.mark.parametrize(
    ("key", "value", "green", "red"),
    [
        ("brake_pressure_bar", 101, 0.8569, 0.0),  # 1.07 u above the GREEN limit
        ("brake_pressure_bar", 100, 0.5, 0.0),  # on the GREEN limit
        ("brake_pressure_bar", 85, 0.0, 0.5),  # on the RED limit
        ("brake_pressure_bar", 500, 1.0, 0.0),  # 999 is a placeholder, not a limit
        ("battery_soh_pct", 99.9, 1.0, 0.0),  # 100 % is a physical bound
        ("alternator_output_v", 14.41, 0.3949, 0.0),  # YELLOW above GREEN: never RED
        ("can_bus_error_count", 0, 1.0, 0.0),  # exact counter
        ("can_bus_error_count", 3, 0.0, 1.0),
    ],
)
def test_band_probabilities(key, value, green, red):
    g, y, r = _band_probabilities(key, value)
    assert (g, r) == pytest.approx((green, red), abs=1e-4)
    assert g + y + r == pytest.approx(1.0)


def test_mean_of_readings_has_smaller_uncertainty():
    one = _band_probabilities("brake_pressure_bar", 101)[0]
    four = _band_probabilities(
        "brake_pressure_bar", 101, UNCERTAINTY["brake_pressure_bar"] / 2
    )[0]
    assert four > one


@pytest.mark.parametrize(
    ("probabilities", "verdict"),
    [
        ((0.95, 0.05, 0.0), "GREEN"),
        ((0.03, 0.02, 0.95), "RED"),
        ((0.02, 0.96, 0.02), "YELLOW"),
        ((0.94, 0.06, 0.0), "UNCERTAIN"),
        ((0.0, 0.5, 0.5), "UNCERTAIN"),
    ],
)
def test_guarded_verdict(probabilities, verdict):
    assert _guarded_verdict(probabilities) == verdict


@pytest.mark.parametrize(
    ("reading_light", "verdict", "readings", "action"),
    [
        ("GREEN", "GREEN", 1, "pass"),
        ("GREEN", "UNCERTAIN", 1, "measure"),
        ("GREEN", "UNCERTAIN", 2, "measure"),
        ("GREEN", "UNCERTAIN", 3, "person"),  # the doubt remains: the person
        ("GREEN", "YELLOW", 3, "person"),
        ("GREEN", "RED", 3, "block"),
        ("YELLOW", "UNCERTAIN", 1, "person"),  # YELLOW keeps its traffic light
        ("RED", "UNCERTAIN", 1, "block"),  # so does RED: no one overrides it
    ],
)
def test_promotion_action(reading_light, verdict, readings, action):
    assert _promotion_action(reading_light, verdict, readings) == action


def test_conformity_on_the_mean_of_the_readings():
    # alternator GREEN from 13.8 V, u = 0.0375 V
    one = _parameter_conformity("electrical", "alternator_output_v", 13.85)
    assert (one.readings, one.probability_green, one.promotion) == (
        1,
        pytest.approx(0.9088, abs=1e-4),
        "measure",
    )
    two = _parameter_conformity("electrical", "alternator_output_v", 13.85, [13.9])
    assert (two.value, two.readings, two.uncertainty) == (13.875, 2, 0.0265)
    assert two.probability_green == pytest.approx(0.9977, abs=1e-4)
    assert (two.verdict, two.promotion) == ("GREEN", "pass")
