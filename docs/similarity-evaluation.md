# How good is the similar-case search?

`find_similar_cases` gives a failed vehicle the past cases whose parameters look most
like its own, so the assistant can propose the repair that worked before. The
diagnosis prompt goes further: *if `similarity_score > 0.85`, propose the same
actions*. This page measures whether that is safe.

**Short answer.** With the method the server used first, nearly every pair of cases
scores above 0.85, so the threshold separates nothing. The ranking is right for clear
faults but drops to 80% on mild ones with a small history. Scoring how far each value lies *outside its GREEN
band* fixes both: 98–100% top-1, and same-cause pairs separate from different-cause
pairs.

**Adopted.** The server now uses method B. It returns only cases scoring above 0 and
refuses a vehicle with every value inside its GREEN band, which has no anomaly to
compare. The 0.85 threshold in the diagnosis prompt stays: with B about 2 pairs of
different causes in 10,000 reach it, and a same-cause case that falls below it leads
the assistant to analyse the anomalies itself, the less harmful mistake.

## Setup

- **Faults with a known cause.** The 12 root causes of `scripts/generate_dataset.py`
  (weak battery, worn injectors, brake fluid leak, ...). Each moves a few parameters
  out of their normal range; the other parameters stay healthy.
- **Two kinds of vehicle to diagnose**, 20 per cause:
  - *full* faults, drawn like the resolved cases in `data/seed`;
  - *mild* faults: each affected value moves 30–70% of the way from a healthy value to
    a full-fault value. They are drawn again until the vehicle is no longer all
    GREEN, because only failed vehicles reach the search.
- **Two histories** of resolved cases (always full faults): *small*, 1 case per
  cause, as in `data/seed`; *large*, 10 per cause.
- **10 seeds**, none of them the one that writes `data/seed`. Every number is
  mean ± standard deviation over the seeds.

## Methods

| | Vector compared | Score |
|---|---|---|
| A | previous server method: each value min-max scaled to [0, 1] | cosine similarity |
| B | deviation outside the GREEN band: 0 inside it, ±1 at the outer edge of YELLOW | cosine similarity |
| C | same as B | Euclidean distance (closer is more similar) |
| D | z-score against 50 healthy vehicles | cosine similarity |

B uses only the thresholds the server already has. D needs a healthy fleet;
counters that are always 0 in healthy vehicles use 1 as their spread.

## Metrics

- **Top-1**: how often the most similar past case has the same root cause. Picking a
  case at random would give 8.3%.
- **AUC**: the chance that a same-cause pair scores higher than a different-cause
  pair. 0.5 means the score cannot tell them apart, 1 means it always can.
- **Different cause ≥ 0.85**: pairs the prompt would wrongly call similar.
- **Same cause < 0.85**: pairs the prompt would miss. Not given for C, whose score is
  a distance.

**Rule, fixed before running:** the highest top-1 wins; where two methods are
within the seed-to-seed spread, the simpler one wins.

## Results

| History | Faults | A top-1 % | B top-1 % | C top-1 % | D top-1 % |
|---|---|---|---|---|---|
| small | full | 99.5 ± 0.8 | **100.0 ± 0.0** | 99.1 ± 1.0 | 99.8 ± 0.3 |
| small | mild | 80.4 ± 5.4 | **98.3 ± 0.8** | 52.0 ± 6.6 | 96.3 ± 1.3 |
| large | full | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 | 100.0 ± 0.0 |
| large | mild | 92.5 ± 1.7 | **98.8 ± 0.9** | 81.5 ± 3.4 | 98.4 ± 1.1 |

Separation, small history, mild faults (the hardest case):

| Method | AUC | Different cause ≥ 0.85, % | Same cause < 0.85, % |
|---|---|---|---|
| A | 0.959 ± 0.019 | **100.0** ± 0.0 | 0.0 ± 0.0 |
| B | 1.000 ± 0.000 | 0.0 ± 0.0 | 11.2 ± 3.8 |
| C | 0.844 ± 0.038 | — | — |
| D | 0.994 ± 0.003 | 0.0 ± 0.0 | 77.2 ± 2.4 |

All four scenarios, with every column, are printed by the script, together with the
other numbers on this page.

![Score of same-cause and different-cause pairs for each method](figures/similarity_scores.png)

## What the numbers say

- **A: the threshold is meaningless.** 14 of the 16 values are healthy and almost
  equal in every car, so every pair points in nearly the same direction: across all
  runs the lowest score is 0.829, and with mild faults 0.872. The ranking
  still works on clear faults, but a mild fault changes too little. Typical mistake:
  a CAN bus fault with a few errors (1–6 on a 0–10 scale) is matched to an unrelated
  area.
- **B: healthy values drop out.** Inside the GREEN band the deviation is 0, so only
  the abnormal values count. Faults in different areas score 0. Remaining mistakes
  are real ambiguities: worn injectors and a fouled EGR valve both raise CO; a
  failing alternator and a weak battery both lower battery voltage; mild worn
  dampers can show only steering play, like a worn steering rack.
- **C: severity drowns the pattern.** A mild fault lies close to the origin, so the
  nearest case is whichever past fault has the smallest deviation (worn dampers),
  whatever its cause.
- **D: ranks almost as well as B, but its scores are lower**, so 0.85 would miss 3
  same-cause pairs in 4, and it needs a healthy fleet to estimate.

**Winner: B**, now used by the server. Highest top-1 in every scenario (tied on large history, full faults);
it beats D on the small history with mild faults by more than the seed spread, and
it is the simpler of the two.

**The 0.85 threshold with B** (all seeds):

| Faults | Same-cause pairs ≥ 0.85 | Different-cause pairs ≥ 0.85 |
|---|---|---|
| full | 99.2–99.5% | 0 of 290,400 |
| mild | 88.8–90.0% | 58 of 290,400 (0.02%) |

The 58 are mild faults with a single abnormal value shared by another cause: worn
dampers showing only steering play (33, scored like a worn steering rack), worn
injectors and a fouled EGR valve (15), a failing alternator and a weak battery (10). Some
score 1.0, so no threshold can separate them; the case's actions have to be checked.

## Limits

- **The faults are simulated.** The same simulator draws the cases and the vehicles
  to diagnose; healthy values always fall inside the GREEN band, which is exactly
  what B relies on. Real vehicles drift near the band edges, faults can overlap, and
  measurements are noisy. These results are an upper bound, not a promise.
- One fault per vehicle; 12 causes; 16 parameters.
- B ignores how far inside the GREEN band a value is: two healthy-but-borderline
  readings look identical to it.

## Reproduce

```bash
uv run python scripts/evaluate_similarity.py              # tables + figure
uv run python scripts/evaluate_similarity.py --no-figure  # tables only
```

The seeds are fixed, so the output is the same on every run (about 20 seconds).
