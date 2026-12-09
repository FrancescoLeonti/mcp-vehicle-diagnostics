"""The conformity simulation: repeatable, and its rules do what they say."""

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import evaluate_conformity as ev

from vehicle_diagnostics.domain import THRESHOLDS, UNCERTAINTY


def test_same_seed_same_result(monkeypatch):
    monkeypatch.setattr(ev, "PARTS_PER_LIMIT", 20)
    monkeypatch.setattr(ev, "FLEET_SIZE", 20)
    seed = ev.EVAL_SEEDS[0]
    assert ev.near_limits(seed) == ev.near_limits(seed)
    assert ev.fleets(seed) == ev.fleets(seed)


def test_every_measured_parameter_has_a_green_and_a_red_limit():
    for key in ev.MEASURED:
        kinds = {kind for k, kind, _ in ev.LIMITS if k == key}
        assert kinds == {"green", "red"}, key


def test_reading_stays_in_measuring_range():
    rng = random.Random(1)
    assert all(ev.read("battery_soh_pct", 99.9, rng) <= 100 for _ in range(1000))


def _just(key: str, limit: float, inside_band: str, offset: float) -> float:
    """A true value ``offset`` uncertainties from ``limit``, in ``inside_band``."""
    lo_limit = limit in (THRESHOLDS[key][0], THRESHOLDS[key][2])
    if inside_band == "RED":
        lo_limit = not lo_limit
    step = offset * UNCERTAINTY[key]
    return limit + step if lo_limit else limit - step


def test_guarded_never_blocks_green_nor_passes_red():
    rng = random.Random(1)
    for key, kind, limit in ev.LIMITS:
        band = "GREEN" if kind == "green" else "RED"
        true_value = _just(key, limit, band, 0.1)
        assert ev._traffic_light(key, true_value) == band
        outcomes = {ev.guarded(key, true_value, rng)[0] for _ in range(200)}
        forbidden = "block" if band == "GREEN" else "pass"
        assert forbidden not in outcomes, (key, limit)


def test_promotion_never_blocks_green_nor_passes_red():
    rng = random.Random(1)
    for key, kind, limit in ev.LIMITS:
        band = "GREEN" if kind == "green" else "RED"
        true_value = _just(key, limit, band, 0.1)
        outcomes = {ev.promotion(key, true_value, rng)[0] for _ in range(200)}
        forbidden = "block" if band == "GREEN" else "pass"
        assert forbidden not in outcomes, (key, limit)


def test_promotion_follows_the_first_reading_outside_green():
    """Unlike the guarded rule, a YELLOW or RED first reading is not measured again."""
    rng = random.Random(1)
    # Brake pressure: GREEN from 100, YELLOW 85-100, u = 0.94 bar.
    assert {ev.promotion("brake_pressure_bar", 92.0, rng) for _ in range(50)} == {
        ("person", 1)
    }
    assert {ev.promotion("brake_pressure_bar", 70.0, rng) for _ in range(50)} == {
        ("block", 1)
    }
    # A GREEN reading on the limit is measured again, up to MAX_READINGS.
    outcomes = [ev.promotion("brake_pressure_bar", 100.0, rng) for _ in range(200)]
    assert max(n for _, n in outcomes) == ev.MAX_READINGS


def test_promotion_blocks_a_vehicle_before_measuring_again():
    """As confirm_repair_and_promote: a RED area blocks before any repeat reading."""
    other, _, limit = next(x for x in ev.LIMITS if x[0] != "brake_pressure_bar")
    # Brake pressure in RED; the other parameter on a GREEN limit, often uncertain.
    values = {"brake_pressure_bar": 70.0, other: limit}
    rng = random.Random(1)
    first = [
        ev._vehicle(values, ev.promotion, rng, block_first=True) for _ in range(50)
    ]
    assert set(first) == {("block", 2)}
    rng = random.Random(1)
    each = [ev._vehicle(values, ev.promotion, rng) for _ in range(50)]
    assert {o for o, _ in each} == {"block"}
    assert max(n for _, n in each) > 2  # counted one parameter at a time


def test_promotion_rule_leaves_the_other_rules_unchanged(monkeypatch):
    """The promotion draws from its own stream: light and guarded give the same
    numbers with or without it."""
    monkeypatch.setattr(ev, "PARTS_PER_LIMIT", 20)
    monkeypatch.setattr(ev, "FLEET_SIZE", 20)
    seed = ev.EVAL_SEEDS[0]
    with_it = ev.near_limits(seed), ev.fleets(seed)
    monkeypatch.setattr(ev, "RULES", {k: ev.RULES[k] for k in ("light", "guarded")})
    without_it = ev.near_limits(seed), ev.fleets(seed)
    for rule in ("light", "guarded"):
        assert with_it[0][rule] == without_it[0][rule]
        assert with_it[1]["healthy"][rule] == without_it[1]["healthy"][rule]
        assert with_it[1]["faulty"][rule] == without_it[1]["faulty"][rule]


def test_guarded_asks_the_person_when_still_uncertain():
    rng = random.Random(1)
    # On the GREEN limit the mean of 3 readings stays uncertain in most cases.
    outcomes = [ev.guarded("brake_pressure_bar", 100.0, rng) for _ in range(200)]
    assert ("person", ev.MAX_READINGS) in outcomes
    assert all(n <= ev.MAX_READINGS for _, n in outcomes)
