#!/usr/bin/env python3
"""Replay refresh schedules over daily dictionary snapshots.

The replay maps the provider/package refresh policy onto executable-path identities.
That mapping is deliberately simple: a path first seen in a snapshot is admitted as a
known name for free, while later presence/absence observations require a scheduled
check.  Unsafe command names can have hashed filenames, so paths are stable identities;
the tool never opens executable blobs.

Simulation and evaluation are separate.  A simulator receives only the initial
snapshot and each later snapshot's same-day path additions/removals.  Labels such as
"this absence was followed by a revival" are built separately and are used only after
simulation.  Thus no future snapshot changes a decision at time T.

For every fixed interval (7, 14, and 30 days by default), the current-policy scheduler
and fixed scheduler share a daily budget equal to the smaller number of due names.
Both therefore execute exactly the same checks on every replay day.  Due names are
selected deterministically by due day and lexical path.
"""
from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from global_executables import refresh_policy  # noqa: E402


EXECUTABLE_PREFIX = "data/executables/"
REQUIRED_LAYOUT = ("data/executables", "data/history.json", "data/metadata.json")
EVENT_KINDS = ("appearance", "disappearance", "revival")


@dataclass(frozen=True)
class SnapshotRef:
    day: date
    sha: str


@dataclass(frozen=True)
class SnapshotDelta:
    day: date
    added: tuple[str, ...]
    removed: tuple[str, ...]


@dataclass(frozen=True)
class EventLabel:
    kind: str
    name: str
    day: date


@dataclass(frozen=True)
class Observation:
    name: str
    status: str
    day: date


@dataclass
class ReplaySeries:
    refs: list[SnapshotRef]
    initial_names: set[str]
    deltas: list[SnapshotDelta]
    labels: list[EventLabel]
    unique_names: int


def _git(repo: Path, *args: str) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True
    ).stdout


def _utc_day(value: str) -> date:
    return datetime.fromisoformat(value).astimezone(timezone.utc).date()


def select_daily_snapshots(repo: Path, ref: str) -> list[SnapshotRef]:
    """Select the last metadata-changing commit on every represented UTC day."""
    rows = _git(
        repo,
        "log",
        "--reverse",
        "--format=%H%x09%cI",
        ref,
        "--",
        "data/metadata.json",
    ).decode().splitlines()
    by_day: dict[date, str] = {}
    for row in rows:
        sha, timestamp = row.split("\t", 1)
        by_day[_utc_day(timestamp)] = sha
    refs = [SnapshotRef(day, sha) for day, sha in sorted(by_day.items())]
    if len(refs) < 2:
        raise ValueError(f"{ref} has fewer than two dictionary snapshots")
    return refs


def snapshot_names(repo: Path, sha: str) -> set[str]:
    """Return executable path identities without reading any executable blob."""
    paths = _git(
        repo, "ls-tree", "-r", "--name-only", sha, "--", "data/executables"
    ).decode().splitlines()
    names = {
        path
        for path in paths
        if path.startswith(EXECUTABLE_PREFIX) and path.endswith(".json")
    }
    if not names:
        raise ValueError(f"{sha} has no executable paths")
    if len(names) != len(paths):
        raise ValueError(f"{sha} has unexpected entries below data/executables")
    return names


def check_layout(repo: Path, refs: list[SnapshotRef]) -> dict:
    """Check representative commits and record the step-0 series boundary."""
    indexes = sorted({0, len(refs) // 4, len(refs) // 2, len(refs) * 3 // 4, len(refs) - 1})
    roots = _git(repo, "rev-list", "--max-parents=0", refs[-1].sha).decode().splitlines()
    if len(roots) != 1:
        raise ValueError("dictionary history must have exactly one root commit")
    root_sha = roots[0]
    root_day = _utc_day(
        _git(repo, "show", "-s", "--format=%cI", root_sha).decode().strip()
    )
    candidates = [SnapshotRef(root_day, root_sha), *(refs[index] for index in indexes)]
    checked = []
    seen_commits = set()
    for ref in candidates:
        if ref.sha in seen_commits:
            continue
        seen_commits.add(ref.sha)
        entries = set(
            _git(repo, "ls-tree", "-r", "--name-only", ref.sha, "--", "data").decode().splitlines()
        )
        missing = [
            path
            for path in REQUIRED_LAYOUT[1:]
            if path not in entries
        ]
        has_executables = any(path.startswith(EXECUTABLE_PREFIX) for path in entries)
        if missing or not has_executables:
            details = ", ".join(missing or ["data/executables/**"])
            raise ValueError(f"layout mismatch at {ref.sha}: missing {details}")
        for path in REQUIRED_LAYOUT[1:]:
            json.loads(_git(repo, "show", f"{ref.sha}:{path}"))
        checked.append({"date": ref.day.isoformat(), "sha": ref.sha})
    return {
        "oldest_available_commit": {"date": root_day.isoformat(), "sha": root_sha},
        "series_start_date": refs[0].day.isoformat(),
        "reason": (
            "The current data/executables shard layout plus data/history.json and "
            "data/metadata.json are present and parseable from the oldest available "
            "dictionary commit onward."
        ),
        "required_paths": list(REQUIRED_LAYOUT),
        "sampled_commits": checked,
    }


def build_evaluation_labels(
    deltas: Iterable[SnapshotDelta], initial_names: set[str]
) -> list[EventLabel]:
    """Build future-aware labels for evaluation; simulators never receive these."""
    seen = set(initial_names)
    labels: list[EventLabel] = []
    for delta in deltas:
        for name in delta.added:
            kind = "revival" if name in seen else "appearance"
            labels.append(EventLabel(kind, name, delta.day))
        labels.extend(
            EventLabel("disappearance", name, delta.day) for name in delta.removed
        )
        seen.update(delta.added)
    return labels


def build_series(repo: Path, refs: list[SnapshotRef]) -> ReplaySeries:
    previous = snapshot_names(repo, refs[0].sha)
    initial = set(previous)
    seen = set(previous)
    deltas: list[SnapshotDelta] = []
    for ref in refs[1:]:
        current = snapshot_names(repo, ref.sha)
        delta = SnapshotDelta(
            ref.day,
            tuple(sorted(current - previous)),
            tuple(sorted(previous - current)),
        )
        deltas.append(delta)
        seen.update(delta.added)
        previous = current
    labels = build_evaluation_labels(deltas, initial)
    return ReplaySeries(refs, initial, deltas, labels, len(seen))


class _DueQueue:
    def __init__(self) -> None:
        self._buckets: dict[int, list[str]] = defaultdict(list)
        self._backlog: deque[str] = deque()

    def schedule(self, name: str, due_day: int) -> None:
        self._buckets[due_day].append(name)

    def collect(self, day: int) -> int:
        due_days = sorted(due for due in self._buckets if due <= day)
        for due in due_days:
            self._backlog.extend(sorted(self._buckets.pop(due)))
        return len(self._backlog)

    def take(self, count: int) -> list[str]:
        return [self._backlog.popleft() for _ in range(count)]


class AdaptiveScheduler:
    """Name-level mapping of the imported production refresh interval policy."""

    def __init__(self, names: set[str], start: date) -> None:
        day = start.toordinal()
        self.checked = {
            name: refresh_policy.pack(day, 0, "present") for name in names
        }
        self.queue = _DueQueue()
        for name in sorted(names):
            self._schedule(name, day, 0)
        self.observations: list[Observation] = []
        self.total_checks = 0

    def _schedule(self, name: str, day: int, streak: int) -> None:
        interval = refresh_policy.recheck_interval(
            name, streak, refresh_policy.BACKOFF_MAX_DAYS_PLAIN
        )
        interval = min(interval, refresh_policy.HARD_TTL_DAYS)
        self.queue.schedule(name, day + interval)

    def admit(self, names: Iterable[str], day: date) -> list[str]:
        ordinal = day.toordinal()
        admitted = []
        for name in names:
            if name in self.checked:
                continue
            self.checked[name] = refresh_policy.pack(ordinal, 0, "present")
            self._schedule(name, ordinal, 0)
            self.observations.append(Observation(name, "present", day))
            admitted.append(name)
        return admitted

    def due_count(self, day: date) -> int:
        return self.queue.collect(day.toordinal())

    def check(self, names: Iterable[str], day: date, present: set[str]) -> None:
        ordinal = day.toordinal()
        for name in names:
            status = "present" if name in present else "absent"
            previous = refresh_policy.known_version(self.checked, name)
            refresh_policy.record_check(self.checked, name, status, ordinal)
            if status != previous:
                self.observations.append(Observation(name, status, day))
            unpacked = refresh_policy.unpack(self.checked[name])
            if unpacked is None:  # pragma: no cover - record_check always packs valid state
                raise AssertionError("refresh policy produced an invalid check")
            self._schedule(name, ordinal, unpacked[1])
            self.total_checks += 1


class FixedScheduler:
    def __init__(self, names: set[str], start: date, interval: int) -> None:
        self.interval = interval
        self.status = {name: "present" for name in names}
        self.queue = _DueQueue()
        for name in sorted(names):
            self._schedule_initial(name, start.toordinal())
        self.observations: list[Observation] = []
        self.total_checks = 0

    def _phase(self, name: str) -> int:
        digest = hashlib.sha256(name.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % self.interval + 1

    def _schedule_initial(self, name: str, day: int) -> None:
        self.queue.schedule(name, day + self._phase(name))

    def admit(self, names: Iterable[str], day: date) -> list[str]:
        admitted = []
        for name in names:
            if name in self.status:
                continue
            self.status[name] = "present"
            self._schedule_initial(name, day.toordinal())
            self.observations.append(Observation(name, "present", day))
            admitted.append(name)
        return admitted

    def due_count(self, day: date) -> int:
        return self.queue.collect(day.toordinal())

    def check(self, names: Iterable[str], day: date, present: set[str]) -> None:
        ordinal = day.toordinal()
        for name in names:
            status = "present" if name in present else "absent"
            if status != self.status[name]:
                self.status[name] = status
                self.observations.append(Observation(name, status, day))
            self.queue.schedule(name, ordinal + self.interval)
            self.total_checks += 1


def simulate_budget_pair(
    initial_names: set[str],
    start: date,
    deltas: Iterable[SnapshotDelta],
    fixed_interval: int,
) -> tuple[AdaptiveScheduler, FixedScheduler, list[dict]]:
    """Run both schedulers with identical daily budgets and no evaluation labels."""
    present = set(initial_names)
    adaptive = AdaptiveScheduler(initial_names, start)
    fixed = FixedScheduler(initial_names, start, fixed_interval)
    daily_checks = []
    for delta in deltas:
        present.difference_update(delta.removed)
        present.update(delta.added)
        adaptive_admitted = adaptive.admit(delta.added, delta.day)
        fixed_admitted = fixed.admit(delta.added, delta.day)
        if adaptive_admitted != fixed_admitted:
            raise AssertionError("policy candidate universes diverged")
        budget = min(adaptive.due_count(delta.day), fixed.due_count(delta.day))
        adaptive.check(adaptive.queue.take(budget), delta.day, present)
        fixed.check(fixed.queue.take(budget), delta.day, present)
        daily_checks.append({"date": delta.day.isoformat(), "checks": budget})
    if adaptive.total_checks != fixed.total_checks:
        raise AssertionError("budget normalization failed")
    return adaptive, fixed, daily_checks


def _rounded_ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 6) if denominator else 0.0


def _delay_summary(delays: list[int]) -> dict:
    if not delays:
        return {"median_days": None, "p90_days": None}
    ordered = sorted(delays)
    p90_index = max(0, math.ceil(len(ordered) * 0.9) - 1)
    return {
        "median_days": statistics.median(ordered),
        "p90_days": ordered[p90_index],
    }


def evaluate(
    labels: list[EventLabel], observations: list[Observation]
) -> dict:
    """Join future-aware labels to completed observations after simulation."""
    observations_by_key: dict[tuple[str, str], list[date]] = defaultdict(list)
    for observation in observations:
        observations_by_key[(observation.name, observation.status)].append(observation.day)
    for days in observations_by_key.values():
        days.sort()

    labels_by_name: dict[str, list[EventLabel]] = defaultdict(list)
    for label in labels:
        labels_by_name[label.name].append(label)
    next_event: dict[EventLabel, date | None] = {}
    for name_labels in labels_by_name.values():
        name_labels.sort(key=lambda item: item.day)
        for index, label in enumerate(name_labels):
            next_event[label] = (
                name_labels[index + 1].day if index + 1 < len(name_labels) else None
            )

    delays: dict[str, list[int]] = {kind: [] for kind in EVENT_KINDS}
    counts = {kind: 0 for kind in EVENT_KINDS}
    missed = {kind: 0 for kind in EVENT_KINDS}
    detected_disappearances: set[EventLabel] = set()
    for label in labels:
        counts[label.kind] += 1
        expected = "absent" if label.kind == "disappearance" else "present"
        days = observations_by_key.get((label.name, expected), [])
        index = bisect.bisect_left(days, label.day)
        detected = days[index] if index < len(days) else None
        boundary = next_event[label]
        if detected is None or (boundary is not None and detected >= boundary):
            missed[label.kind] += 1
            continue
        delays[label.kind].append((detected - label.day).days)
        if label.kind == "disappearance":
            detected_disappearances.add(label)

    by_type = {}
    for kind in EVENT_KINDS:
        by_type[kind] = {
            "events": counts[kind],
            "detected": len(delays[kind]),
            "missed": missed[kind],
            "miss_rate": _rounded_ratio(missed[kind], counts[kind]),
            **_delay_summary(delays[kind]),
        }
    all_delays = [delay for kind in EVENT_KINDS for delay in delays[kind]]
    total = sum(counts.values())
    total_missed = sum(missed.values())

    revival_names_after: dict[str, list[date]] = defaultdict(list)
    for label in labels:
        if label.kind == "revival":
            revival_names_after[label.name].append(label.day)
    false_dead = sum(
        any(day > label.day for day in revival_names_after.get(label.name, ()))
        for label in detected_disappearances
    )
    dead_denominator = len(detected_disappearances)
    return {
        "overall": {
            "events": total,
            "detected": len(all_delays),
            "missed": total_missed,
            "miss_rate": _rounded_ratio(total_missed, total),
            **_delay_summary(all_delays),
        },
        "by_event_type": by_type,
        "false_dead_evaluation": {
            "counterfactual_dead_declarations": dead_denominator,
            "later_revivals": false_dead,
            "false_dead_rate": _rounded_ratio(false_dead, dead_denominator),
        },
    }


def _commit_timestamp(repo: Path, sha: str) -> str:
    value = _git(repo, "show", "-s", "--format=%cI", sha).decode().strip()
    return datetime.fromisoformat(value).astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _missing_dates(start: date, end: date, refs: list[SnapshotRef]) -> list[str]:
    represented = {ref.day for ref in refs}
    return [
        (start + timedelta(days=offset)).isoformat()
        for offset in range((end - start).days + 1)
        if start + timedelta(days=offset) not in represented
    ]


def build_report(
    repo: Path,
    ref_name: str,
    series: ReplaySeries,
    layout: dict,
    intervals: Iterable[int],
) -> dict:
    policies = []
    budgets = []
    for interval in intervals:
        adaptive, fixed, daily = simulate_budget_pair(
            series.initial_names, series.refs[0].day, series.deltas, interval
        )
        comparison = f"fixed-{interval}d-budget"
        total_checks = adaptive.total_checks
        common = {
            "comparison": comparison,
            "total_checks": total_checks,
            "checks_per_name": round(total_checks / series.unique_names, 6),
        }
        policies.extend(
            [
                {
                    "id": f"current-policy@{comparison}",
                    "kind": "current_policy",
                    "max_backoff_days": refresh_policy.BACKOFF_MAX_DAYS_PLAIN,
                    **common,
                    "metrics": evaluate(series.labels, adaptive.observations),
                },
                {
                    "id": f"fixed-{interval}d",
                    "kind": "fixed_interval",
                    "interval_days": interval,
                    **common,
                    "metrics": evaluate(series.labels, fixed.observations),
                },
            ]
        )
        budgets.append(
            {
                "comparison": comparison,
                "method": "daily minimum of due-name counts",
                "total_checks_per_policy": total_checks,
                "daily_checks": daily,
            }
        )

    event_counts = {kind: 0 for kind in EVENT_KINDS}
    for label in series.labels:
        event_counts[label.kind] += 1
    start, end = series.refs[0].day, series.refs[-1].day
    return {
        "generated_at": _commit_timestamp(repo, series.refs[-1].sha),
        "source_ref": ref_name,
        "window": {
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "calendar_days": (end - start).days + 1,
            "snapshot_count": len(series.refs),
            "missing_snapshot_dates": _missing_dates(start, end, series.refs),
            "initial_names": len(series.initial_names),
            "unique_names": series.unique_names,
            "events": event_counts,
        },
        "layout_check": layout,
        "commits": [
            {"date": ref.day.isoformat(), "sha": ref.sha} for ref in series.refs
        ],
        "method": {
            "granularity": "UTC calendar days",
            "snapshot_selection": (
                "Last commit per UTC day that changed data/metadata.json"
            ),
            "name_identity": "data/executables/** JSON path; executable blobs are not opened",
            "labels": (
                "Evaluation-only transitions between adjacent snapshots: first addition is appearance, "
                "removal is disappearance, and a later addition is revival. Event dates are snapshot "
                "observation dates, not registry change times."
            ),
            "information_boundary": (
                "A decision on day T uses only snapshots through T and that policy's prior observations. "
                "Future-derived event and revival labels enter evaluate() only after simulation."
            ),
            "policy_mapping": (
                "Executable paths stand in for provider/package refresh units. First appearances are "
                "admitted from the same-day catalog snapshot at zero check cost; disappearance and "
                "revival detection require a scheduled check."
            ),
            "budget_normalization": (
                "Within each fixed-interval comparison, both policies execute the smaller of their "
                "due-name counts on every snapshot day, with deterministic due-day/lexical selection."
            ),
            "false_dead_evaluation": (
                "Evaluation-only counterfactual: among detected disappearances, count those followed "
                "by a later revival. The simulator makes no dead classification because path snapshots "
                "contain no observed terminal reason for catalog_coverage.dead_reason()."
            ),
        },
        "budgets": budgets,
        "policies": policies,
        "limitations": [
            (
                "All delays are measured in UTC calendar days between dictionary snapshots; this is "
                "not a measurement of registry event time or production wall-clock detection latency."
            ),
            (
                f"The {len(series.refs)}-snapshot, {(end - start).days + 1}-calendar-day window does not "
                f"measure HARD_TTL_DAYS={refresh_policy.HARD_TTL_DAYS} or the feed-backed "
                f"BACKOFF_MAX_DAYS_FEED={refresh_policy.BACKOFF_MAX_DAYS_FEED} long-cycle behavior."
            ),
            (
                "The provider/package policy is simplified to executable-path identities and uses the "
                f"plain-source cap of {refresh_policy.BACKOFF_MAX_DAYS_PLAIN} days; providers and feed "
                "state cannot be reconstructed from path-only snapshots."
            ),
            (
                "The replay cannot separate policy behavior from the cadence and contents of the "
                "production dictionary pipeline, and two UTC dates have no metadata-changing snapshot."
            ),
            (
                "First appearances are discovered for free from the current snapshot. Hashed filenames "
                "remain path identities because executable blobs are intentionally not opened."
            ),
            (
                "False-dead values are evaluation-only counterfactuals, not production dead decisions; "
                "no later-confirmed dead label is fed back into simulation."
            ),
        ],
    }


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=ROOT)
    parser.add_argument("--ref", default="origin/dictionary")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixed-intervals", type=int, nargs="+", default=[7, 14, 30])
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if any(interval < 1 for interval in args.fixed_intervals):
        raise ValueError("fixed intervals must be positive")
    refs = select_daily_snapshots(args.repo, args.ref)
    layout = check_layout(args.repo, refs)
    series = build_series(args.repo, refs)
    report = build_report(args.repo, args.ref, series, layout, args.fixed_intervals)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_name(f".{args.output.name}.tmp-{os.getpid()}")
    try:
        temporary.write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        os.replace(temporary, args.output)
    finally:
        temporary.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
