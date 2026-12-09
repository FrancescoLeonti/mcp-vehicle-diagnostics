# Decisions under measurement uncertainty

Every reading has a measurement error. A brake pressure read as 101 bar, just
above the GREEN limit of 100, may truly be 99. The traffic light trusts the
reading; `check_conformity` says how far it can be trusted. This page explains the
rule and measures what it changes.

**Principle.** The system acts alone only when it is confident. A healthy vehicle
must never be blocked by a doubt: when in doubt, it measures again, and then a
person decides, as YELLOW already means.

**Short answer.** On simulated vehicles no rule blocked a healthy vehicle or
passed a faulty one. The promotion, which applies the guarded rule to GREEN
readings, cuts YELLOW parts that pass without the person, because their reading
fell in GREEN, from 6.7% to 0.6% near the limits, at the cost of a few more
readings there and more decisions for the person.

## The rule

1. **Uncertainty of one reading.** Not measured on real instruments: each follows
   the 4:1 test uncertainty ratio used in metrology, from the thresholds alone. The
   tolerance T must be at least 4 times the expanded uncertainty U = 2u, so
   u = T / 16. T is the GREEN width when both GREEN limits can be crossed (idle
   speed: 100 rpm, u = 6.25 rpm), otherwise the YELLOW margin beyond the one that
   can (brake pressure: 15 bar, u = 0.94 bar). Error and fault-code counters are
   exact.
2. **Probabilities.** The true value is taken as normally distributed around the
   reading, with standard deviation u (u/√n for the mean of n readings). Limits at
   the edge of the measuring range (0, 100 %) or placeholders (99, 999) cannot be
   crossed and are left out.
3. **Verdict**, with a confidence level of 95%:

   | Verdict | When | What happens |
   |---|---|---|
   | GREEN | GREEN with probability ≥ 95% | passes |
   | RED | RED with probability ≥ 95% | blocks |
   | YELLOW | YELLOW with probability ≥ 95% | the person confirms, as for every YELLOW |
   | UNCERTAIN | none of these | measure again, up to 3 readings, and decide on their mean; if the doubt remains, the operator or the department head decides |

Example: brake pressure read as 101 bar. GREEN with probability 86%, YELLOW 14%:
UNCERTAIN. A second reading of 102 gives a mean of 101.5 with u = 0.66 bar: GREEN
with probability 99%, so it passes.

The rule follows the idea of guarded acceptance in JCGM 106:2012 (*The role of
measurement uncertainty in conformity assessment*).

**In the promotion.** `confirm_repair_and_promote` applies the rule to GREEN
readings: one passes only when it is GREEN with 95% probability. Otherwise the
promotion pauses; each repeat reading, confirmed by the person, is recorded with
`record_repeat_reading`, up to 3 readings in all, and the verdict is taken on
their mean. If the doubt remains, the person decides. YELLOW and RED readings keep
their traffic light: YELLOW goes to the person, RED blocks. A healthy vehicle
cannot read RED, because YELLOW lies between GREEN and RED, and no one can
override a RED reading.

## Setup

Each simulated parameter has a known true value; a reading is the true value plus
a normal error of standard deviation u, kept within the instrument's measuring
range. Three rules decide, each with three outcomes: pass, person, block.

- **Traffic light**: one reading; GREEN passes, YELLOW goes to the person, RED
  blocks. This is what the promotion did before the guard.
- **Guarded**: the verdict above, on the mean of up to 3 readings, whatever the
  first reading. This is what `check_conformity` reports.
- **Promotion**: what `confirm_repair_and_promote` does, computed with the
  server's own functions. A first reading in YELLOW goes to the person and one in
  RED blocks at once; a GREEN one follows the guarded verdict.

Three populations, 10 seeds each:

- **Near the limits**: true values spread evenly within 3u of each of the 34 limits a
  value can cross (GREEN and RED limits of the 14 measured parameters), 2,000 per
  limit and seed. These are the hard cases.
- **Healthy fleet**: 1,000 vehicles per seed drawn like the healthy vehicles of
  `data/seed`; every true value is GREEN.
- **Faulty fleet**: 1,000 vehicles per seed with one full fault, as in `data/seed`.

A vehicle is blocked if any parameter blocks, goes to the person if any parameter
does, and passes otherwise. With the promotion, as on the server, a vehicle with a
RED area is blocked before anything is measured again.

## Results

Near the limits, % of parts by true band:

| Rule | GREEN blocked | GREEN to person | YELLOW passed | RED passed | RED to person | Readings per part |
|---|---|---|---|---|---|---|
| traffic light | 0.00 | 13.19 ± 0.17 | 6.66 ± 0.20 | 0.00 | 13.28 ± 0.25 | 1.00 |
| guarded | 0.00 | 27.93 ± 0.26 | 0.59 ± 0.05 | 0.00 | 28.40 ± 0.29 | 1.89 |
| promotion | 0.00 | 29.81 ± 0.34 | **0.56 ± 0.03** | 0.00 | 13.25 ± 0.37 | 1.22 |

Fleets, % of vehicles:

| Fleet | Rule | Passed | To person | Blocked | Readings per vehicle |
|---|---|---|---|---|---|
| healthy | traffic light | 97.56 ± 0.54 | 2.44 ± 0.54 | **0.00** | 16.00 |
| healthy | guarded | 96.07 ± 0.66 | 3.93 ± 0.66 | **0.00** | 16.49 ± 0.02 |
| healthy | promotion | 95.18 ± 0.55 | 4.82 ± 0.55 | **0.00** | 16.45 ± 0.02 |
| faulty | traffic light | **0.00** | 0.03 ± 0.05 | 99.97 ± 0.05 | 16.00 |
| faulty | guarded | **0.00** | 0.04 ± 0.05 | 99.96 ± 0.05 | 16.57 ± 0.04 |
| faulty | promotion | **0.00** | 0.04 ± 0.07 | 99.96 ± 0.07 | 16.00 |

![Share of parts passing near a GREEN limit and blocked near a RED limit](figures/conformity_decisions.png)

## What the numbers say

- **No healthy vehicle is blocked, with any rule, because YELLOW sits between
  GREEN and RED everywhere.** With the 4:1 rule the YELLOW band is at least 8
  uncertainties wide (idle speed, 700–750 rpm), so a healthy reading cannot reach
  RED. Until this change the
  alternator went from GREEN to RED at 14.4 V with no YELLOW in between, so a
  healthy reading just above 14.4 V was blocked. The alternator now has YELLOW from
  14.4 to 14.8 V, and a test requires a YELLOW band beyond every GREEN limit a
  value can cross.
- **What the guard adds is the person in the right place.** A YELLOW part whose
  reading falls in GREEN passes without anyone seeing it: 6.7% of YELLOW parts
  near a limit with the traffic light, 0.6% with the guarded rule and with the
  promotion.
- **The cost, for the promotion**: 1.22 readings per part near a limit instead of
  1, and more GREEN parts there go to the person (30% instead of 13%). On the
  whole healthy fleet that is 0.45 extra readings per vehicle and 4.8% of vehicles
  to the person instead of 2.4%: more than the guarded rule (3.9%), because a
  healthy part whose first reading falls in YELLOW goes straight to the person
  instead of being measured again.
- **Near a RED limit the promotion behaves like the traffic light** (right panel):
  a RED reading blocks at once and no one can override it, so a YELLOW part just
  inside its limit is blocked when its reading falls in RED. The guarded rule
  would measure it again.

## Limits

- **The uncertainties are not measured**: they follow from the thresholds with a
  rule. With real instruments they must come from calibration.
- Measurement errors are taken as normal and independent between readings; a
  drifting or badly calibrated instrument breaks both assumptions.
- The promotion differs from the guarded rule of `check_conformity`: a first
  reading in YELLOW or RED is not measured again. Both rules are measured above;
  the README quotes the promotion, which is what decides a vehicle.
- The stored reading may already be the mean of several; the server cannot know,
  so it may ask for readings already taken.

## Reproduce

```bash
uv run python scripts/evaluate_conformity.py              # tables + figure
uv run python scripts/evaluate_conformity.py --no-figure  # tables only
```

The seeds are fixed, so the output is the same on every run (about 40 seconds).
