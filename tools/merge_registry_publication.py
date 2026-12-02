#!/usr/bin/env python3
"""Merge one registry writer into the shared artifact-data snapshot.

Each publisher owns only its named source.  Updating the whole state or report from
one writer can roll another writer back, so this command performs a source-scoped,
monotonic merge immediately before the Git commit is created.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from global_executables import booster  # noqa: E402
from global_executables.registry_state import load_state, save_state  # noqa: E402


def read_json(path: Path, fallback: dict[str, Any]) -> dict[str, Any]:
    if not path.is_file():
        return fallback
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError(f"{path} must contain a JSON object")
    return value


def write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with temporary.open("w") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def cursor(entry: Any) -> int | None:
    value = entry.get("cursor") if isinstance(entry, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def catalog(entry: Any) -> str | None:
    if not isinstance(entry, dict):
        return None
    for field in ("modules_file", "packages_file", "projects_file", "names_file"):
        value = entry.get(field)
        if isinstance(value, str) and value:
            return value
    return None


def catalog_size(entry: Any) -> int | None:
    value = entry.get("catalog_size") if isinstance(entry, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def catalog_identity(entry: Any) -> tuple[str, str] | None:
    if not isinstance(entry, dict):
        return None
    for field in ("catalog_digest", "catalog_snapshot"):
        value = entry.get(field)
        if isinstance(value, str) and value:
            return field, value
    value = catalog(entry)
    return ("catalog", value) if value else None


def catalog_changed_forward(published: Any, local: Any) -> bool:
    before = published.get("catalog_snapshot") if isinstance(published, dict) else None
    after = local.get("catalog_snapshot") if isinstance(local, dict) else None
    if isinstance(before, str) and before:
        if not isinstance(after, str) or after <= before:
            return False
        previous_digest = published.get("catalog_digest")
        next_digest = local.get("catalog_digest") if isinstance(local, dict) else None
        valid_next_digest = (
            isinstance(next_digest, str)
            and len(next_digest) == 71
            and next_digest.startswith("sha256:")
            and all(character in "0123456789abcdef" for character in next_digest[7:])
        )
        return valid_next_digest and next_digest != previous_digest
    previous_catalog, next_catalog = catalog_identity(published), catalog_identity(local)
    return next_catalog is not None and (
        (previous_catalog is not None and previous_catalog != next_catalog)
        or (
            previous_catalog is None
            and catalog_size(published) is not None
            and catalog_size(published) != catalog_size(local)
        )
    )


def would_regress(published: Any, local: Any) -> bool:
    before, after = cursor(published), cursor(local)
    return before is not None and (after is None or after < before) and not catalog_changed_forward(published, local)


GO_CATALOG_PROGRESS_KEYS = frozenset({
    "catalog_complete", "catalog_fulfillment_complete", "catalog_discovered",
    "catalog_dead", "catalog_live", "catalog_checked", "catalog_resolved",
    "catalog_unresolved", "fulfillment", "catalog_size", "catalog_since", "cursor",
})


def go_catalog_progress_is_forward(published: Any, local: Any, base: Any) -> bool:
    """Whether a Go booster extended the append-only catalog from its captured base."""
    if not all(isinstance(entry, dict) for entry in (published, local, base)):
        return False
    if catalog(published) != catalog(local) or catalog(base) != catalog(local):
        return False
    coordinates = ("cursor", "catalog_size")
    for key in coordinates:
        before, after, origin = published.get(key), local.get(key), base.get(key)
        if not all(type(value) is int and value >= 0 for value in (before, after, origin)):
            return False
        if after < before or after < origin:
            return False
    if local["cursor"] > local["catalog_size"]:
        return False
    for previous in (published.get("catalog_since"), base.get("catalog_since")):
        current = local.get("catalog_since")
        if not isinstance(previous, str) or not previous or not isinstance(current, str) or current < previous:
            return False
    return any(local.get(key) != base.get(key) for key in ("cursor", "catalog_size", "catalog_since"))


def merge_state(source: str, published_path: Path, local_path: Path, base_path: Path | None = None,
                scalars: bool = True, local_cache: Path | None = None,
                base_cache: Path | None = None, owned_catalog: Path | None = None,
                owned_ranges: str | None = None) -> tuple[bool, int | None, int | None]:
    # State paths may name the sharded directory or the legacy file; saving writes the
    # directory and removes the legacy file, which migrates the published branch.
    published = load_state(published_path, {"version": 1, "sources": {}})
    local = load_state(local_path, {"version": 1, "sources": {}})
    published_sources = published.setdefault("sources", {})
    local_entry = local.get("sources", {}).get(source)
    if not isinstance(published_sources, dict) or not isinstance(local_entry, dict):
        raise ValueError(f"local state has no object for source {source!r}")
    previous = published_sources.get(source)
    before, after = cursor(previous), cursor(local_entry)
    if base_path is not None:
        # Delta publication (docs/OPERATIONS.md "Local booster"): apply only what this
        # writer changed since its base, so another writer's packages survive.
        base_entry = load_state(base_path, {"version": 1, "sources": {}}).get("sources", {}).get(source)
        if not isinstance(base_entry, dict):
            base_entry = previous if isinstance(previous, dict) else {}
        if scalars and would_regress(previous, local_entry):
            return False, before, after
        resolved: set[str] = set()
        succeeded: set[str] = set()
        if local_cache is not None:
            from global_executables import refresh_policy
            # A newer check than the base's is a newer result: it clears the package's
            # published failure even when another writer recorded it.
            local_checks, _, local_found = refresh_policy.read_cache(local_cache)
            base_checks, _, base_found = refresh_policy.read_cache(base_cache) if base_cache is not None else ({}, 0, False)
            if local_found:
                resolved, succeeded = booster.settled_since(
                    local_checks, base_checks if base_found else None, local_entry, base_entry)
            if owned_catalog is not None or owned_ranges is not None:
                # Only packages this writer owns: a check of a package missing from its
                # catalogue (or outside its buckets) can predate a failure the feed reader
                # recorded for a newer release, and nobody but the feed reader retries it.
                owned = booster.owned_names(resolved | succeeded, owned_catalog, owned_ranges)
                resolved &= owned
                succeeded &= owned
        go_progress_changed = source == "go" and not scalars and any(
            local_entry.get(key) != base_entry.get(key)
            for key in ("cursor", "catalog_size", "catalog_since")
        )
        go_progress_forward = go_catalog_progress_is_forward(previous, local_entry, base_entry)
        if go_progress_changed and not go_progress_forward:
            return False, before, after
        scalar_keys = (
            GO_CATALOG_PROGRESS_KEYS.intersection(local_entry)
            if go_progress_forward else frozenset()
        )
        merged, changed = booster.merge_source_delta(
            previous if isinstance(previous, dict) else {}, local_entry, base_entry,
            scalars, resolved, succeeded, scalar_keys,
        )
        if changed or source not in published_sources:
            published_sources[source] = merged
            save_state(published_path, published)
        return True, before, cursor(merged)
    if would_regress(previous, local_entry):
        return False, before, after
    published_sources[source] = local_entry
    save_state(published_path, published)
    return True, before, after


def aggregate_report(report: dict[str, Any]) -> None:
    sources = report.get("sources", {})
    entries = list(sources.values()) if isinstance(sources, dict) else []
    statuses = {entry.get("status") for entry in entries if isinstance(entry, dict)}
    if statuses & {"failure", "failed", "error"}:
        report["status"] = "failure"
    elif entries and statuses <= {None, "success"}:
        report["status"] = "success"
    else:
        report["status"] = "partial"
    report["coverage_kind"] = (
        "exhaustive"
        if entries
        and all(
            isinstance(entry, dict) and entry.get("coverage_kind") == "exhaustive"
            for entry in entries
        )
        else "partial"
    )
    report["aggregate"] = True
    for key in ("byte_budget", "package_budget", "state", "started_at", "interrupted", "snapshot_generation"):
        report.pop(key, None)


# Per-run effort and timing: how many requests a pass spent says nothing about what the
# published data is, and committing it would make every run a commit (history/cache
# split, docs/OPERATIONS.md). A report entry that differs only in these keys is not
# published; one that differs in anything else (status, cursors, failures, coverage,
# catalogue identity, generation, errors) is.
EFFORT_KEYS = frozenset({
    "started_at", "finished_at", "interrupted", "duration_seconds", "packages_per_minute", "modules_per_minute",
    "processed", "refreshed", "records", "downloaded_bytes", "requests", "rate_limited", "timeouts", "workers",
    "host_concurrency", "package_budget", "byte_budget", "unchanged", "skipped_not_due", "feed_works",
    "feed_events", "feed_enqueued", "feed_requests", "feed_bytes", "feed_resync", "feed_error", "feed",
    "feed_queue", "checked", "ttl", "catalog_added", "catalog_requests", "budget_exhausted", "refresh_cursor",
    "state",
})
REPORT_OVERLAY_KEYS = frozenset({"booster"})


def outcome(entry: Any) -> Any:
    if not isinstance(entry, dict):
        return entry
    return {key: value for key, value in entry.items() if key not in EFFORT_KEYS | REPORT_OVERLAY_KEYS}


# An idle run republishes only the report (its last-crawl time) once a day, so the status
# page keeps moving while the history stays untouched.
DEFAULT_HEARTBEAT_HOURS = 24.0


def booster_overlay(lease_path: Path, now: datetime) -> dict[str, Any] | None:
    """Return the first live lease as a report-only visibility block."""
    document = booster.read_document(lease_path)
    for owner, lease in sorted(document.get("leases", {}).items()):
        if not booster.is_live(lease, now):
            continue
        block = {"owner": owner, "ranges": lease.get("ranges"), "heartbeat": lease.get("heartbeat")}
        progress = lease.get("progress")
        if not isinstance(progress, dict):
            return block
        outcomes = {
            key: progress[key]
            for key in ("has_commands", "no_commands", "unreadable")
            if key in progress
        }
        if outcomes:
            block["outcomes"] = outcomes
        for key in ("catalog_size", "unavailable", "unaccounted", "rotation_cursor", "computed_at"):
            if key in progress:
                block[key] = progress[key]
        return block
    return None


def merge_report(source: str, published_path: Path, local_path: Path,
                 heartbeat_hours: float = DEFAULT_HEARTBEAT_HOURS,
                 now: datetime | None = None, lease_path: Path | None = None) -> bool:
    if not local_path.is_file():
        return False
    published = read_json(published_path, {"sources": {}})
    local = read_json(local_path, {"sources": {}})
    published_sources = published.setdefault("sources", {})
    local_entry = local.get("sources", {}).get(source)
    if not isinstance(published_sources, dict) or not isinstance(local_entry, dict):
        return False
    previous = published_sources.get(source)
    if would_regress(previous, local_entry):
        return False
    now = now or datetime.now(timezone.utc)
    lease_path = lease_path or published_path.parent.parent / booster.LEASE_PATH.format(source=source)
    candidate = dict(local_entry)
    overlay = booster_overlay(lease_path, now)
    if overlay is None:
        candidate.pop("booster", None)
    else:
        candidate["booster"] = overlay
    sentinel = object()
    previous_booster = previous.get("booster", sentinel) if isinstance(previous, dict) else sentinel
    booster_changed = previous_booster != candidate.get("booster", sentinel)
    if (previous is not None and outcome(previous) == outcome(candidate) and not booster_changed
            and not heartbeat_due(published, heartbeat_hours, now)):
        return False  # nothing but effort changed: no commit for a run that found nothing
    published_sources[source] = candidate
    finished = [
        value
        for value in (published.get("finished_at"),
                      # The Python crawlers' reports carry no time: stamp the publication, so the
                      # heartbeat has an anchor.
                      local.get("finished_at") or now.isoformat())
        if isinstance(value, str) and value
    ]
    if finished:
        published["finished_at"] = max(finished)
    aggregate_report(published)
    write_json_atomic(published_path, published)
    return True


def heartbeat_due(published: dict[str, Any], hours: float, now: datetime | None = None) -> bool:
    """The report is refreshed at least every ``hours`` even when idle (0 turns it off)."""
    if hours <= 0:
        return False
    finished = published.get("finished_at")
    try:
        last = datetime.fromisoformat(str(finished).replace("Z", "+00:00"))
    except ValueError:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=timezone.utc)
    return (now or datetime.now(timezone.utc)) - last >= timedelta(hours=hours)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--published-state", required=True, type=Path)
    parser.add_argument("--local-state", required=True, type=Path)
    parser.add_argument("--delta-base-state", type=Path,
                        help="publish only what the local state changed since this base state")
    parser.add_argument("--no-scalars", action="store_true",
                        help="with --delta-base-state: leave cursors and feed position to the other writer")
    parser.add_argument("--local-cache", type=Path,
                        help="with --delta-base-state: this writer's schedule cache; packages checked since "
                             "the base clear their published failure entries")
    parser.add_argument("--base-cache", type=Path,
                        help="with --local-cache: the schedule cache captured with the base state")
    parser.add_argument("--owned-catalog", type=Path,
                        help="with --local-cache: clear only packages this catalogue lists (a booster's own)")
    parser.add_argument("--owned-ranges",
                        help="with --local-cache: clear only packages in these buckets (a booster's lease)")
    parser.add_argument("--published-report", type=Path)
    parser.add_argument("--local-report", type=Path)
    parser.add_argument("--report-heartbeat-hours", type=float, default=float(os.environ.get("REPORT_HEARTBEAT_HOURS", str(DEFAULT_HEARTBEAT_HOURS))),
                        help="republish an idle report at least this often, in hours (0: never)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if (args.published_report is None) != (args.local_report is None):
        raise SystemExit("--published-report and --local-report must be supplied together")
    merged, before, after = merge_state(args.source, args.published_state, args.local_state,
                                           args.delta_base_state, not args.no_scalars,
                                           args.local_cache, args.base_cache,
                                           args.owned_catalog, args.owned_ranges)
    if not merged:
        print(f"refusing {args.source}: local cursor {after} is behind published cursor {before}")
        # A distinct status lets callers skip this source's catalogue and JSONL too.
        # Returning success here would protect state while still copying stale artifacts.
        return 3
    report_merged = False
    if args.published_report is not None:
        report_merged = merge_report(args.source, args.published_report, args.local_report,
                                     args.report_heartbeat_hours)
    movement = f"{before} -> {after}" if before != after else "cursor unchanged"
    print(f"{args.source} {movement}; report {'merged' if report_merged else 'unchanged'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
