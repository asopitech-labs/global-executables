# Policy comparison replay: first study

This note reports a day-granularity comparison over published dictionary snapshots. It
does not name an overall winner. The measurements are shown side by side because the
short window and the name-level mapping expose different trade-offs at different
budgets.

The committed source of truth is
[`playground/probes/policy-compare/result.json`](../playground/probes/policy-compare/result.json).
That file fixes every input commit SHA and all numbers below. Reproduce it offline with:

```console
python3 tools/replay_policy_compare.py \
  --ref 453a3108836b57f53a9d04f7749bb5678f218b2a \
  --output playground/probes/policy-compare/result.json
```

The report timestamp is derived from the final selected commit, so the same repository
history produces byte-identical JSON.

## Window and step 0

The replay covers **2026-10-20 through 2026-12-02**, or **44 UTC calendar
days**, using **42 snapshots**. There was no metadata-changing snapshot on
2026-10-24 or 2026-10-25. The initial snapshot contains **900,905 path
identities**; **968,168** distinct identities occur anywhere in the window.

Step 0 checked the oldest available dictionary commit,
`fb69536f941f4258ab6eeb694a9bb484aa8ade7f` (2026-10-20 UTC), plus five points
including the first and last selected daily snapshots. The current
`data/executables` shard layout, `data/history.json`, and `data/metadata.json` are
present at the root and both JSON files parse at every sampled point. The series
therefore starts on **2026-10-20**; no earlier part of the available history was
discarded for a layout change. The result JSON records the root, the sampled SHAs, and
all 42 replay SHAs.

Only commits that changed `data/metadata.json` are snapshot candidates. The last such
commit in each UTC day is selected. This excludes report-only commits on the dictionary
branch without guessing from commit messages.

## Method

The tool runs `git ls-tree -r --name-only` for `data/executables/**` and does not open
executable blobs. A JSON path is the replay identity. This keeps hashed filenames
stable but means the replay does not recover every original command name or provider.

Transitions between adjacent snapshots form evaluation labels:

- An **appearance** is a path absent from the preceding snapshot and never seen before.
- A **disappearance** is a path present in the preceding snapshot and absent now.
- A **revival** is a later appearance of a previously seen path.

The window contains **67,263 appearances**, **9,650 disappearances**, and **31
revivals**. An event date is the date when the transition appears in a dictionary
snapshot, not the date when a registry changed.

The simulator and evaluator are separate. At time T, a scheduler receives only the
snapshot changes through T and its own prior observations. Labels derived from later
snapshots enter only `evaluate()` after the simulation is complete. In particular,
`data/history.json` and its future-aware `first_seen` values are never scheduler input.

The production policy is provider/package based. This replay maps each executable path
to one refresh unit and imports `recheck_interval()`, `record_check()`,
`BACKOFF_MAX_DAYS_PLAIN`, and `HARD_TTL_DAYS` from
`global_executables.refresh_policy`; it does not copy their rules. A first appearance
is admitted from the same-day catalog snapshot at zero check cost. Detecting a later
disappearance or revival requires a scheduled check. Free initial discovery is a
material simplification and is why every policy detects all 67,263 appearances with
0-day median, 0-day p90, and 0.0 miss rate.

### Equal budgets

There are separate 7-, 14-, and 30-day comparisons. On each snapshot day, both members
of a comparison execute the smaller of their two due-name counts. Due names are chosen
deterministically by due day and lexical path. Thus the current-policy and fixed-policy
rows have identical daily checks, identical total checks, and identical checks per
name within each comparison. An unmatched-budget result is not reported.

## Results

The rates below are fractions, not percentages. All delays are UTC calendar days. A
miss means that the expected state was not observed before the next transition for
that name or the end of the window.

### 7-day fixed-interval budget

Both policies perform **4,645,670** checks, or **4.798413** checks per distinct name.

| Policy | Overall median / p90 | Overall miss rate | Disappearance detected / missed | Disappearance median / p90 | Disappearance miss rate | Revival detected / missed | Revival median / p90 | Revival miss rate | False-dead counterfactual: later revivals / declarations / rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Current policy | 0.0 / 0 | 0.094562 | 2,395 / 7,255 | 0 / 5 | 0.751813 | 10 / 21 | 0.5 / 4 | 0.677419 | 15 / 2,395 / 0.006263 |
| Fixed 7 days | 0 / 1 | 0.017636 | 8,311 / 1,339 | 4 / 5 | 0.138756 | 13 / 18 | 5 / 11 | 0.580645 | 14 / 8,311 / 0.001685 |

### 14-day fixed-interval budget

Both policies perform **2,825,700** checks, or **2.918605** checks per distinct name.

| Policy | Overall median / p90 | Overall miss rate | Disappearance detected / missed | Disappearance median / p90 | Disappearance miss rate | Revival detected / missed | Revival median / p90 | Revival miss rate | False-dead counterfactual: later revivals / declarations / rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Current policy | 0 / 5 | 0.023199 | 7,888 / 1,762 | 5.0 / 5 | 0.182591 | 8 / 23 | 2.5 / 8 | 0.741935 | 9 / 7,888 / 0.001141 |
| Fixed 14 days | 0 / 0 | 0.066425 | 4,562 / 5,088 | 3.0 / 5 | 0.527254 | 8 / 23 | 6.0 / 13 | 0.741935 | 13 / 4,562 / 0.00285 |

### 30-day fixed-interval budget

Both policies perform **1,318,239** checks, or **1.361581** checks per distinct name.

| Policy | Overall median / p90 | Overall miss rate | Disappearance detected / missed | Disappearance median / p90 | Disappearance miss rate | Revival detected / missed | Revival median / p90 | Revival miss rate | False-dead counterfactual: later revivals / declarations / rate |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Current policy | 0 / 0 | 0.119554 | 480 / 9,170 | 11.0 / 24 | 0.950259 | 2 / 29 | 27.0 / 28 | 0.935484 | 7 / 480 / 0.014583 |
| Fixed 30 days | 0.0 / 0 | 0.095732 | 2,314 / 7,336 | 3.0 / 11 | 0.760207 | 1 / 30 | 21 / 21 | 0.967742 | 8 / 2,314 / 0.003457 |

The false-dead column is evaluation-only. It asks: if each detected disappearance had
been declared dead, how many such names later revived? The simulator itself makes no
dead decision because path snapshots contain no contemporaneously observed terminal
reason to pass to `catalog_coverage.dead_reason()`. Later-confirmed outcomes never feed
back into earlier decisions.

## Limits

- The 42-snapshot, 44-calendar-day window cannot measure the 120-day hard TTL or the
  60-day feed-backed maximum. The replay uses the plain-source 14-day cap because
  provider and feed state cannot be reconstructed from paths.
- Every delay is a whole number of UTC calendar days. The replay does not measure
  registry event time or claim hours, real-time detection, or production wall-clock
  latency.
- The provider/package policy is mapped onto executable paths. First appearances are
  discovered for free, provider multiplicity is absent, and hashed paths are not
  decoded by opening blobs.
- Production workflow cadence and dictionary contents are part of the observation
  series. This replay cannot isolate them from the scheduling algorithm.
- Only 31 revival labels occur in this window. Revival and false-dead estimates are
  therefore especially small-sample measurements.
- These are internal, preliminary comparisons. The tables intentionally provide no
  overall ranking or parameter-change recommendation.

## What the next study needs

A longer accumulated window is necessary before testing the 60- and 120-day behaviors.
A production-shaped replay additionally needs a recording layer for the package
catalog, feed state, provider identity, contemporaneous registry responses, and terminal
reasons visible at each T. Without that layer, this path-snapshot replay should remain a
day-granularity comparison rather than a reconstruction of production detection.
