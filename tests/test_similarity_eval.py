"""The similarity evaluation script: repeatable, and its pieces do what they say."""

import random
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "scripts"))

import evaluate_similarity as ev
from generate_dataset import FAULTS, parameters

from vehicle_diagnostics.domain import TechnicalParametersVector

SEED = ev.EVAL_SEEDS[0]


def test_same_seed_same_world():
    assert ev.make_world(SEED) == ev.make_world(SEED)
    assert ev.make_world(SEED) != ev.make_world(SEED + 1)


def test_small_history_is_part_of_large_one():
    world = ev.make_world(SEED)
    small, large = ev.history_of(world, "small"), ev.history_of(world, "large")
    assert sorted(c.cause for c in small) == sorted(FAULTS)
    assert all(c in large for c in small)
    assert len(large) == len(FAULTS) * ev.HISTORY_PER_CAUSE["large"]


def test_method_a_is_the_server_method():
    tp = parameters(random.Random(1), FAULTS["weak_battery"])
    a = ev.methods(ev.make_world(SEED))[0]
    assert a.vector(tp) == TechnicalParametersVector(tp).normalized


def test_mild_faults_still_fail():
    rng = random.Random(1)
    for fault in FAULTS.values():
        tp = ev.mild_parameters(rng, fault)
        assert ev._area_status(fault.area, tp[fault.area]).status != "GREEN"


@pytest.mark.parametrize(
    "same, different, expected",
    [([3, 4], [1, 2], 1.0), ([1, 2], [3, 4], 0.0), ([1], [1], 0.5), ([1, 3], [2], 0.5)],
)
def test_auc(same, different, expected):
    assert ev.auc(same, different) == expected


def test_evaluate_counts_hits_and_mistakes():
    world = ev.make_world(SEED)
    b = ev.methods(world)[1]
    result = ev.evaluate(b, ev.history_of(world, "small"), world.full_queries)
    assert 0 <= result.top1 <= 1
    misses = sum(result.confusions.values())
    assert misses == round((1 - result.top1) * len(world.full_queries))
