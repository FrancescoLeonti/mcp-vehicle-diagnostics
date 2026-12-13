"""Measure how often find_similar_cases puts a case with the same root cause first.

    uv run python scripts/evaluate_similarity.py              # tables + figure
    uv run python scripts/evaluate_similarity.py --no-figure  # tables only

Faults come from the same simulator as data/seed (scripts/generate_dataset.py),
with other seeds, so data/seed is not touched. Every number is the mean and the
standard deviation over EVAL_SEEDS.

Four ways to score a past case against the vehicle to diagnose:

  A  first server method: cosine similarity on the 16 values min-max scaled to [0, 1]
  B  cosine similarity on the deviation outside the GREEN band (server thresholds);
     the server has used it since this measurement
  C  Euclidean distance on the same deviation as B
  D  cosine similarity on z-scores against a population of healthy vehicles

Faults are simulated, so the results are optimistic: real faults are noisier
and can have more than one cause.
"""

from __future__ import annotations

import argparse
import io
import math
import random
import statistics
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from generate_dataset import FAULTS, NOMINAL, Fault, parameters

from vehicle_diagnostics.domain import (
    NORM_RANGES,
    TechnicalParametersVector,
    _area_status,
    _cosine_similarity,
    _flatten_params,
)

EVAL_SEEDS = [20261205 + i for i in range(10)]
QUERIES_PER_CAUSE = 20  # vehicles to diagnose, per root cause and kind
HISTORY_PER_CAUSE = {"small": 1, "large": 10}  # resolved cases, per root cause
HEALTHY_COUNT = 50  # healthy vehicles used by method D
MILD_SHARE = (0.3, 0.7)  # a mild fault moves this share of the way to a full one
OLD_THRESHOLD = 0.85  # "propose the same actions" in the diagnosis prompt

PARAM_ORDER = [name for name, _, _ in NORM_RANGES]  # same order as _flatten_params
FIGURE = Path(__file__).parent.parent / "docs" / "figures" / "similarity_scores.png"


# ---------------------------------------------------------------------------
# Simulated vehicles
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Case:
    cause: str
    tp: dict  # technical_parameters, as in a vehicle report


def _decimals(area: str, name: str) -> int:
    return NOMINAL[area][name][2]


def mild_parameters(rng: random.Random, fault: Fault) -> dict:
    """A fault only partly developed: each affected value moves part of the way
    from a healthy draw to a full-fault draw. Drawn again until at least one area
    is no longer GREEN, because only failed vehicles reach the similarity search.
    """
    while True:
        healthy, full = parameters(rng), parameters(rng, fault)
        share = rng.uniform(*MILD_SHARE)
        tp = {area: dict(values) for area, values in healthy.items()}
        for name in fault.effects:
            h, f = healthy[fault.area][name], full[fault.area][name]
            value = round(h + share * (f - h), _decimals(fault.area, name))
            tp[fault.area][name] = (
                int(value) if _decimals(fault.area, name) == 0 else value
            )
        if any(_area_status(a, tp[a]).status != "GREEN" for a in tp):
            return tp


@dataclass(frozen=True)
class World:
    """Everything one seed draws: history, vehicles to diagnose, healthy fleet."""

    history: list[Case]  # HISTORY_PER_CAUSE["large"] full faults per cause
    full_queries: list[Case]
    mild_queries: list[Case]
    healthy: list[dict]


def make_world(seed: int) -> World:
    rng = random.Random(seed)
    large = HISTORY_PER_CAUSE["large"]
    history = [
        Case(c, parameters(rng, f)) for c, f in FAULTS.items() for _ in range(large)
    ]
    full = [
        Case(c, parameters(rng, f))
        for c, f in FAULTS.items()
        for _ in range(QUERIES_PER_CAUSE)
    ]
    mild = [
        Case(c, mild_parameters(rng, f))
        for c, f in FAULTS.items()
        for _ in range(QUERIES_PER_CAUSE)
    ]
    healthy = [parameters(rng) for _ in range(HEALTHY_COUNT)]
    return World(history, full, mild, healthy)


def history_of(world: World, size: str) -> list[Case]:
    """The first n cases of each cause: the small history is part of the large one."""
    n, out = HISTORY_PER_CAUSE[size], []
    seen: dict[str, int] = {}
    for case in world.history:
        seen[case.cause] = seen.get(case.cause, 0) + 1
        if seen[case.cause] <= n:
            out.append(case)
    return out


# ---------------------------------------------------------------------------
# Methods
# ---------------------------------------------------------------------------


def deviation(tp: dict) -> list[float]:
    """Deviation outside the GREEN band, exactly as the server computes it."""
    return TechnicalParametersVector(tp).deviation


def z_scorer(healthy: list[dict]) -> Callable[[dict], list[float]]:
    """z-scores against healthy vehicles. A value that never varies in the healthy
    fleet (error and fault-code counters, always 0) uses 1 as its spread.
    """
    columns = list(zip(*(_flatten_params(tp) for tp in healthy)))
    means = [statistics.fmean(c) for c in columns]
    sds = [statistics.pstdev(c) or 1.0 for c in columns]
    return lambda tp: [(v - m) / s for v, m, s in zip(_flatten_params(tp), means, sds)]


def _negative_distance(a: list[float], b: list[float]) -> float:
    return -math.dist(a, b)


@dataclass(frozen=True)
class Method:
    name: str
    label: str
    vector: Callable[[dict], list[float]]
    score: Callable[[list[float], list[float]], float]
    cosine: bool  # scores in [-1, 1], so the 0.85 threshold can be checked


def methods(world: World) -> list[Method]:
    return [
        Method(
            "A",
            "previous: cosine on [0, 1] values",
            lambda tp: TechnicalParametersVector(tp).normalized,
            _cosine_similarity,
            True,
        ),
        Method("B", "cosine on deviation", deviation, _cosine_similarity, True),
        Method("C", "distance on deviation", deviation, _negative_distance, False),
        Method(
            "D", "cosine on z-scores", z_scorer(world.healthy), _cosine_similarity, True
        ),
    ]


# ---------------------------------------------------------------------------
# Metrics
# ---------------------------------------------------------------------------


def auc(same: list[float], different: list[float]) -> float:
    """Chance that a same-cause pair scores higher than a different-cause pair
    (ties count half). 0.5 means the score does not tell them apart, 1 means
    it always does. Computed from ranks (Mann-Whitney U).
    """
    values = sorted([(v, True) for v in same] + [(v, False) for v in different])
    rank_sum, i = 0.0, 0
    while i < len(values):
        j = i
        while j < len(values) and values[j][0] == values[i][0]:
            j += 1
        mean_rank = (i + 1 + j) / 2  # ranks i+1 .. j share their average
        rank_sum += mean_rank * sum(1 for _, is_same in values[i:j] if is_same)
        i = j
    n_same, n_diff = len(same), len(different)
    return (rank_sum - n_same * (n_same + 1) / 2) / (n_same * n_diff)


@dataclass
class Result:
    top1: float
    auc: float
    different_above: float | None  # share of different-cause pairs >= OLD_THRESHOLD
    same_below: float | None  # share of same-cause pairs < OLD_THRESHOLD
    same_scores: list[float]
    different_scores: list[float]
    confusions: dict[tuple[str, str], int]  # (true cause, cause found first) -> count
    # different-cause pairs >= OLD_THRESHOLD, by the two causes in alphabetical order
    above_pairs: dict[tuple[str, str], int]


def evaluate(method: Method, history: list[Case], queries: list[Case]) -> Result:
    hist = [(c.cause, method.vector(c.tp)) for c in history]
    hits = 0
    same: list[float] = []
    different: list[float] = []
    confusions: dict[tuple[str, str], int] = {}
    above_pairs: dict[tuple[str, str], int] = {}
    for query in queries:
        q = method.vector(query.tp)
        scored = [(method.score(q, h), cause) for cause, h in hist]
        best = max(scored, key=lambda s: s[0])  # first best, like the stable sort
        if best[1] == query.cause:
            hits += 1
        else:
            key = (query.cause, best[1])
            confusions[key] = confusions.get(key, 0) + 1
        for score, cause in scored:
            (same if cause == query.cause else different).append(score)
            if method.cosine and cause != query.cause and score >= OLD_THRESHOLD:
                pair = (min(query.cause, cause), max(query.cause, cause))
                above_pairs[pair] = above_pairs.get(pair, 0) + 1
    above = below = None
    if method.cosine:
        above = sum(s >= OLD_THRESHOLD for s in different) / len(different)
        below = sum(s < OLD_THRESHOLD for s in same) / len(same)
    return Result(
        hits / len(queries),
        auc(same, different),
        above,
        below,
        same,
        different,
        confusions,
        above_pairs,
    )


SCENARIOS = [
    ("small", "full"),
    ("small", "mild"),
    ("large", "full"),
    ("large", "mild"),
]


def run(seeds: list[int]) -> dict[tuple[str, str, str], list[Result]]:
    """Results per (history size, fault kind, method), one per seed."""
    out: dict[tuple[str, str, str], list[Result]] = {}
    for seed in seeds:
        world = make_world(seed)
        for size, kind in SCENARIOS:
            queries = world.full_queries if kind == "full" else world.mild_queries
            for m in methods(world):
                result = evaluate(m, history_of(world, size), queries)
                out.setdefault((size, kind, m.name), []).append(result)
    return out


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _pct(values: list[float | None]) -> str:
    known = [v for v in values if v is not None]
    if not known:
        return "—"
    mean = statistics.fmean(known)
    sd = statistics.stdev(known) if len(known) > 1 else 0
    return f"{100 * mean:.1f} ± {100 * sd:.1f}"


def _num(values: list[float]) -> str:
    sd = statistics.stdev(values) if len(values) > 1 else 0
    return f"{statistics.fmean(values):.3f} ± {sd:.3f}"


def tables(results: dict, labels: dict[str, str]) -> str:
    lines = []
    for size, kind in SCENARIOS:
        n = HISTORY_PER_CAUSE[size]
        lines += [
            f"\n### History {size} ({n} per cause), {kind} faults\n",
            "| Method | Top-1 % | AUC | Different cause ≥ 0.85, % | Same cause < 0.85, % |",
            "|---|---|---|---|---|",
        ]
        for name, label in labels.items():
            rs = results[(size, kind, name)]
            lines.append(
                f"| {name}: {label} | {_pct([r.top1 for r in rs])} | "
                f"{_num([r.auc for r in rs])} | {_pct([r.different_above for r in rs])} | "
                f"{_pct([r.same_below for r in rs])} |"
            )
    return "\n".join(lines)


def top_confusions(results: dict, size: str, kind: str, name: str, n: int = 5) -> str:
    total: dict[tuple[str, str], int] = {}
    for r in results[(size, kind, name)]:
        for key, count in r.confusions.items():
            total[key] = total.get(key, 0) + count
    worst = sorted(total.items(), key=lambda kv: (-kv[1], kv[0]))[:n]
    return "\n".join(f"- {t} found as {f}: {c}" for (t, f), c in worst) or "- none"


def threshold_report(results: dict) -> str:
    """The 0.85 threshold with B, both histories and all seeds pooled, and the
    lowest score of A: the numbers behind the text of docs/similarity-evaluation.md.
    """
    sizes = list(HISTORY_PER_CAUSE)
    lines = [
        "\n### The 0.85 threshold with B (both histories, all seeds)\n",
        "| Faults | Same-cause pairs ≥ 0.85 | Different-cause pairs ≥ 0.85 |",
        "|---|---|---|",
    ]
    for kind in ("full", "mild"):
        shares = []
        for size in sizes:
            scores = [s for r in results[(size, kind, "B")] for s in r.same_scores]
            shares.append(100 * sum(s >= OLD_THRESHOLD for s in scores) / len(scores))
        different = [
            s
            for size in sizes
            for r in results[(size, kind, "B")]
            for s in r.different_scores
        ]
        above = sum(s >= OLD_THRESHOLD for s in different)
        lines.append(
            f"| {kind} | {min(shares):.1f}–{max(shares):.1f}% | "
            f"{above:,} of {len(different):,} ({100 * above / len(different):.2f}%) |"
        )
    pairs: dict[tuple[str, str], int] = {}
    for size in sizes:
        for r in results[(size, "mild", "B")]:
            for key, count in r.above_pairs.items():
                pairs[key] = pairs.get(key, 0) + count
    lines.append("\nDifferent-cause pairs ≥ 0.85 with B, mild faults:")
    lines += [
        f"- {a} and {b}: {c}"
        for (a, b), c in sorted(pairs.items(), key=lambda kv: (-kv[1], kv[0]))
    ] or ["- none"]
    highest = max(
        s
        for size in sizes
        for r in results[(size, "mild", "B")]
        for s in r.different_scores
    )
    lines.append(f"Highest different-cause score with B, mild faults: {highest:.3f}")
    for kind in ("full", "mild"):
        lowest = min(
            min(r.same_scores + r.different_scores)
            for size in sizes
            for r in results[(size, kind, "A")]
        )
        lines.append(f"Lowest score with A, {kind} faults: {lowest:.3f}")
    return "\n".join(lines)


def figure(results: dict, labels: dict[str, str], path: Path) -> None:
    """One panel per method: score of same-cause and different-cause pairs.
    Large history, mild faults, first seed."""
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    same_color, diff_color = "#257de0", "#f47230"  # reference palette, slots 1-2
    text, grid = "#191919", "#e5e5e5"
    fig, axes = plt.subplots(1, 4, figsize=(13, 3.4))
    for ax, (name, label) in zip(axes, labels.items()):
        r = results[("large", "mild", name)][0]
        lo = min(r.same_scores + r.different_scores)
        hi = max(r.same_scores + r.different_scores)
        bins = [lo + (hi - lo) * i / 40 for i in range(41)]
        for scores, color, style, what in (
            (r.different_scores, diff_color, "--", "different cause"),
            (r.same_scores, same_color, "-", "same cause"),
        ):
            ax.hist(
                scores,
                bins=bins,
                weights=[1 / len(scores)] * len(scores),
                histtype="step",
                linewidth=2,
                linestyle=style,
                color=color,
                label=what,
            )
        if name != "C":
            ax.axvline(OLD_THRESHOLD, color=text, linewidth=1, linestyle=":")
            ax.text(
                OLD_THRESHOLD, ax.get_ylim()[1] * 0.95, " 0.85", color=text, fontsize=8
            )
        ax.set_title(f"{name}: {label}", fontsize=9, color=text)
        ax.set_xlabel("negative distance" if name == "C" else "score", fontsize=8)
        ax.tick_params(labelsize=7, colors=text)
        ax.grid(axis="y", color=grid, linewidth=0.8)
        ax.set_axisbelow(True)
        for side in ("top", "right"):
            ax.spines[side].set_visible(False)
    axes[0].set_ylabel("share of pairs", fontsize=8)
    handles, names = axes[0].get_legend_handles_labels()
    fig.legend(handles, names, fontsize=8, frameon=False, loc="upper right", ncol=2)
    fig.suptitle(
        "Same-cause vs different-cause pairs (history 10 per cause, mild faults)",
        fontsize=10,
        color=text,
        x=0.01,
        ha="left",
    )
    fig.tight_layout(rect=(0, 0, 1, 0.97))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, dpi=150, metadata={"Software": None})
    plt.close(fig)


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate the similar-case search.")
    parser.add_argument("--no-figure", action="store_true")
    args = parser.parse_args()
    if isinstance(sys.stdout, io.TextIOWrapper):
        sys.stdout.reconfigure(encoding="utf-8")  # the Windows default lacks ≥ ±

    results = run(EVAL_SEEDS)
    labels = {m.name: m.label for m in methods(make_world(EVAL_SEEDS[0]))}
    print(
        f"{len(FAULTS)} root causes, {len(EVAL_SEEDS)} seeds, mean ± standard deviation"
    )
    print(f"Chance level for top-1: {100 / len(FAULTS):.1f} %")
    print(tables(results, labels))
    for name in labels:
        print(f"\nMost frequent mistakes, {name}, history small, mild faults:")
        print(top_confusions(results, "small", "mild", name))
    print(threshold_report(results))
    if not args.no_figure:
        figure(results, labels, FIGURE)
        print(f"\nFigure written to {FIGURE.relative_to(FIGURE.parent.parent.parent)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
