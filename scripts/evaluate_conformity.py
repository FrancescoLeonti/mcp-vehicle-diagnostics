"""Measure what the guarded verdicts of check_conformity change.

    uv run python scripts/evaluate_conformity.py              # tables + figure
    uv run python scripts/evaluate_conformity.py --no-figure  # tables only

Each simulated parameter has a known true value; a reading is the true value
plus a normal error with the parameter's UNCERTAINTY (4:1 rule), kept within the
instrument's measuring range (NORM_RANGES: no reading above 100 %). A decision has
three outcomes: pass, person (a person decides) or block. Three rules:

  light      the traffic light of one reading: GREEN passes, YELLOW goes to the
             person, RED blocks (the promotion before the guard)
  guarded    the verdict of check_conformity on the mean of the readings: GREEN
             passes, RED blocks, YELLOW goes to the person; UNCERTAIN takes one
             more reading, up to MAX_READINGS, then goes to the person
  promotion  what confirm_repair_and_promote does, with the server's own
             functions: a first reading in YELLOW goes to the person and one in
             RED blocks at once; a GREEN one follows the guarded verdict. A
             vehicle with a RED area is blocked before anything is measured
             again, as the server does

The promotion rule draws its readings from its own random stream, so adding it
left the numbers of the other two rules unchanged.

Three populations:

  near the limits  true values spread evenly within LIMIT_SPAN uncertainties of
                   every limit a value can cross: the hard cases
  healthy fleet    vehicles drawn like the healthy ones of data/seed, all GREEN
  faulty fleet     vehicles with one full fault, as in data/seed

The uncertainties are not measured on real instruments, so the results show how
the rules behave, not how a real workshop performs.
"""

from __future__ import annotations

import argparse
import io
import math
import random
import statistics
import sys
from pathlib import Path
from typing import Any

from generate_dataset import FAULTS, parameters

from vehicle_diagnostics.domain import (
    MAX_READINGS,
    NORM_RANGES,
    THRESHOLDS,
    UNCERTAINTY,
    _band_probabilities,
    _crossable,
    _guarded_verdict,
    _parameter_conformity,
    _traffic_light,
)

EVAL_SEEDS = [20261206 + i for i in range(10)]
PARTS_PER_LIMIT = 2000  # per seed, near the limits
LIMIT_SPAN = 3.0  # true values within this many uncertainties of the limit
FLEET_SIZE = 1000  # vehicles per seed, in each fleet
OUTCOMES = ("pass", "person", "block")
FIGURE = Path(__file__).parent.parent / "docs" / "figures" / "conformity_decisions.png"

MEASURED = [k for k in THRESHOLDS if UNCERTAINTY[k] > 0]  # counters are exact
# (key, which limit, value): GREEN limits and RED limits a true value can cross
LIMITS = [
    (key, kind, limit)
    for key in MEASURED
    for kind, pair in (("green", THRESHOLDS[key][:2]), ("red", THRESHOLDS[key][2:]))
    for limit in pair
    if _crossable(key, limit) is not None
]
ACTION = {"GREEN": "pass", "YELLOW": "person", "RED": "block"}
RANGE = {name: (lo, hi) for name, lo, hi in NORM_RANGES}


def read(key: str, true_value: float, rng: random.Random) -> float:
    """One reading: true value plus error, within the measuring range."""
    lo, hi = RANGE[key]
    return min(hi, max(lo, true_value + rng.gauss(0, UNCERTAINTY[key])))


def light(key: str, true_value: float, rng: random.Random) -> tuple[str, int]:
    """(outcome, readings) with the traffic light of one reading."""
    return ACTION[_traffic_light(key, read(key, true_value, rng))], 1


def guarded(key: str, true_value: float, rng: random.Random) -> tuple[str, int]:
    """(outcome, readings) with the guarded verdict on the mean of the readings."""
    u, readings = UNCERTAINTY[key], []
    for n in range(1, MAX_READINGS + 1):
        readings.append(read(key, true_value, rng))
        mean = statistics.fmean(readings)
        verdict = _guarded_verdict(_band_probabilities(key, mean, u / math.sqrt(n)))
        if verdict != "UNCERTAIN":
            return ACTION[verdict], n
    return "person", MAX_READINGS


def promotion(key: str, true_value: float, rng: random.Random) -> tuple[str, int]:
    """(outcome, readings) as confirm_repair_and_promote decides, measuring
    again while the server asks for it."""
    readings = [read(key, true_value, rng)]
    while True:
        check = _parameter_conformity("", key, readings[0], readings[1:])
        if check.promotion != "measure":
            return check.promotion, len(readings)
        readings.append(read(key, true_value, rng))


RULES = {"light": light, "guarded": guarded, "promotion": promotion}


def _streams(seed: int, rng: random.Random) -> dict[str, random.Random]:
    """Readings of light and guarded come from ``rng``, as before the promotion
    rule existed; the promotion rule has a stream of its own."""
    return {
        "light": rng,
        "guarded": rng,
        "promotion": random.Random(f"promotion-{seed}"),
    }


def _empty() -> dict:
    return {band: dict.fromkeys(OUTCOMES, 0) for band in ("GREEN", "YELLOW", "RED")}


def near_limits(seed: int) -> dict[str, dict]:
    """Per rule: outcome counts by true band, readings, and points for the figure."""
    rng = random.Random(seed)
    streams = _streams(seed, rng)
    out: dict[str, dict[str, Any]] = {
        r: {"by_band": _empty(), "readings": 0, "n": 0, "points": []} for r in RULES
    }
    for key, kind, limit in LIMITS:
        u = UNCERTAINTY[key]
        # +1 when moving up goes inside (a lower limit), -1 when it goes outside
        inward = 1 if limit == THRESHOLDS[key][0 if kind == "green" else 2] else -1
        for _ in range(PARTS_PER_LIMIT):
            offset = rng.uniform(-LIMIT_SPAN, LIMIT_SPAN)
            true_value = limit + offset * u
            band = _traffic_light(key, true_value)
            for name, rule in RULES.items():
                outcome, n = rule(key, true_value, streams[name])
                o = out[name]
                o["by_band"][band][outcome] += 1
                o["readings"] += n
                o["n"] += 1
                o["points"].append((kind, inward * offset, outcome))
    return out


def _vehicle(
    values: dict, rule, rng: random.Random, block_first: bool = False
) -> tuple[str, int]:
    """A vehicle blocks if any parameter blocks, else goes to the person if any does.

    With ``block_first`` the vehicle is checked as confirm_repair_and_promote does:
    a RED area blocks before anything is measured again, so a blocked vehicle
    counts one reading per parameter. Every parameter is still decided, so the
    random draws, and every other number, stay the same."""
    results = []
    for key, value in values.items():
        if UNCERTAINTY[key] == 0:
            results.append((ACTION[_traffic_light(key, value)], 1))
        else:
            results.append(rule(key, value, rng))
    outcomes = {o for o, _ in results}
    worst = next(o for o in ("block", "person", "pass") if o in outcomes)
    if block_first and worst == "block":
        return worst, len(results)
    return worst, sum(n for _, n in results)


def fleets(seed: int) -> dict[str, dict]:
    """Per fleet and rule: vehicle outcomes and readings per vehicle."""
    rng = random.Random(seed)
    streams = _streams(seed, rng)
    out = {
        fleet: {r: {**dict.fromkeys(OUTCOMES, 0), "readings": 0} for r in RULES}
        for fleet in ("healthy", "faulty")
    }
    faults = list(FAULTS.values())
    for _ in range(FLEET_SIZE):
        for fleet, tp in (
            ("healthy", parameters(rng)),
            ("faulty", parameters(rng, rng.choice(faults))),
        ):
            values = {k: v for area in tp.values() for k, v in area.items()}
            for name, rule in RULES.items():
                outcome, n = _vehicle(
                    values, rule, streams[name], block_first=name == "promotion"
                )
                out[fleet][name][outcome] += 1
                out[fleet][name]["readings"] += n
    return out


def _ms(values: list[float], digits: int = 2) -> str:
    sd = statistics.stdev(values) if len(values) > 1 else 0.0
    return f"{statistics.fmean(values):.{digits}f} ± {sd:.{digits}f}"


def _share(counts: dict, outcome: str) -> float:
    total = sum(counts[o] for o in OUTCOMES)
    return 100 * counts[outcome] / total if total else 0.0


def report(seeds: list[int]) -> tuple[str, list[dict]]:
    near = [near_limits(s) for s in seeds]
    fleet = [fleets(s) for s in seeds]
    lines = [
        (
            f"{len(LIMITS)} crossable limits on {len(MEASURED)} measured parameters, "
            f"{len(seeds)} seeds, mean ± standard deviation, % of parts or vehicles"
        ),
        f"\n### Near the limits (true value within {LIMIT_SPAN:g} uncertainties)\n",
        (
            "| Rule | GREEN blocked | GREEN to person | YELLOW passed | RED passed "
            "| RED to person | Readings per part |"
        ),
        "|---|---|---|---|---|---|---|",
    ]
    for r in RULES:
        by_band = [n[r]["by_band"] for n in near]

        def cell(band: str, outcome: str, by_band: list = by_band) -> str:
            return _ms([_share(b[band], outcome) for b in by_band])

        lines.append(
            f"| {r} | {cell('GREEN', 'block')} | {cell('GREEN', 'person')} | "
            f"{cell('YELLOW', 'pass')} | {cell('RED', 'pass')} | "
            f"{cell('RED', 'person')} | "
            f"{_ms([n[r]['readings'] / n[r]['n'] for n in near])} |"
        )
    for name, title in (
        ("healthy", "Healthy fleet (every true value GREEN)"),
        ("faulty", "Faulty fleet (one full fault each)"),
    ):
        lines += [
            f"\n### {title}, {FLEET_SIZE} vehicles per seed\n",
            "| Rule | Passed | To person | Blocked | Readings per vehicle |",
            "|---|---|---|---|---|",
        ]
        for r in RULES:
            cells = [_ms([_share(f[name][r], o) for f in fleet]) for o in OUTCOMES]
            readings = _ms([f[name][r]["readings"] / FLEET_SIZE for f in fleet])
            lines.append(f"| {r} | {' | '.join(cells)} | {readings} |")
    return "\n".join(lines), near


def figure(near: list[dict], path: Path) -> None:
    """Left: share passing near a GREEN limit. Right: share blocked near a RED limit."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    # reference palette, slots 2, 1, 3; the line styles tell the rules apart too
    colors = {"light": "#f47230", "guarded": "#257de0", "promotion": "#00b894"}
    styles = {"light": "--", "guarded": "-", "promotion": "-."}
    labels = {
        "light": "traffic light, one reading",
        "guarded": "guarded verdict, up to 3 readings",
        "promotion": "promotion: guarded verdict on GREEN readings only",
    }
    text, grid, bins = "#191919", "#e5e5e5", 24
    panels = (
        (
            "green",
            "pass",
            "Near a GREEN limit: passes without a person",
            "inside GREEN (negative: in YELLOW)",
        ),
        (
            "red",
            "block",
            "Near a RED limit: blocked",
            "inside YELLOW (negative: in RED)",
        ),
    )
    fig, axes = plt.subplots(1, 2, figsize=(11, 4.1), sharey=True)
    for ax, (kind, outcome, title, side) in zip(axes, panels):
        for r in RULES:
            counts, hits = [0] * bins, [0] * bins
            for n in near:
                for k, distance, o in n[r]["points"]:
                    if k != kind:
                        continue
                    i = min(
                        bins - 1, int((distance + LIMIT_SPAN) / (2 * LIMIT_SPAN) * bins)
                    )
                    counts[i] += 1
                    hits[i] += o == outcome
            xs = [-LIMIT_SPAN + (i + 0.5) * 2 * LIMIT_SPAN / bins for i in range(bins)]
            ys = [h / c for h, c in zip(hits, counts)]
            ax.plot(
                xs,
                ys,
                color=colors[r],
                linestyle=styles[r],
                linewidth=2,
                label=labels[r],
            )
        ax.axvline(0, color=text, linewidth=1, linestyle=":")
        ax.set_title(title, fontsize=9, color=text, loc="left")
        ax.set_xlabel(f"true value, uncertainties {side}", fontsize=8)
        ax.tick_params(labelsize=7, colors=text)
        ax.grid(color=grid, linewidth=0.8)
        ax.set_axisbelow(True)
        for s in ("top", "right"):
            ax.spines[s].set_visible(False)
    axes[0].set_ylabel("share of parts", fontsize=8)
    # Below both panels: inside them the legend would cover the curves.
    handles, names = axes[0].get_legend_handles_labels()
    fig.legend(handles, names, fontsize=8, frameon=False, loc="lower center", ncol=3)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=150, metadata={"Software": None})
    plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the guarded verdicts.")
    parser.add_argument("--no-figure", action="store_true")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # the Windows default lacks ±

    text, near = report(EVAL_SEEDS)
    print(text)
    if not args.no_figure:
        figure(near, FIGURE)
        print(f"\nFigure written to {FIGURE.relative_to(FIGURE.parent.parent.parent)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
