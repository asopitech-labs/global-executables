#!/usr/bin/env python3
"""Collect privacy-safe public usage aggregates from existing services."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any


VERCEL_API = "https://api.vercel.com/v1/query/web-analytics"
PYPISTATS_API = "https://pypistats.org/api/packages/global-executables/recent"
GITHUB_API = "https://api.github.com/repos/asopitech-labs/global-executables"
NAME_CHECK_RESULTS = {"collision", "clear_in_index", "unknown", "error"}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def request_json(
    url: str,
    *,
    token: str | None = None,
    params: list[tuple[str, str]] | None = None,
) -> Any:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    headers = {
        "Accept": "application/json",
        "User-Agent": "global-executables-usage-measurement/1",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(f"request failed for {url.split('?', 1)[0]}: {error}") from error


def integer(value: Any, *, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def rows(document: Any, *, source: str) -> list[dict[str, Any]]:
    if not isinstance(document, dict) or not isinstance(document.get("data"), list):
        raise ValueError(f"{source} response does not contain a data array")
    if not all(isinstance(item, dict) for item in document["data"]):
        raise ValueError(f"{source} data rows must be objects")
    return document["data"]


def build_daily_report(
    event_document: Any,
    referrer_document: Any,
    *,
    day: date,
    generated_at: datetime,
) -> dict[str, Any]:
    result_counts = {result: 0 for result in sorted(NAME_CHECK_RESULTS)}
    other = 0
    for item in rows(event_document, source="Vercel event aggregate"):
        result = item.get("eventData")
        count = integer(item.get("count"), field="event count")
        if result in result_counts:
            result_counts[result] += count
        else:
            other += count

    referrers = []
    for item in rows(referrer_document, source="Vercel referrer aggregate"):
        hostname = item.get("referrerHostname")
        count = integer(item.get("count"), field="referrer count")
        if not isinstance(hostname, str) or not hostname:
            hostname = "direct_or_unavailable"
        referrers.append({"hostname": hostname, "count": count})
    referrers.sort(key=lambda item: (-item["count"], item["hostname"]))

    executions = sum(result_counts.values()) + other
    return {
        "schema_version": 1,
        "generated_at": iso(generated_at),
        "date": day.isoformat(),
        "timezone": "UTC",
        "source": "vercel_web_analytics_aggregate_api",
        "name_check_executions": executions,
        "queried_names": executions,
        "distinct_queried_names": None,
        "distinct_queried_names_status": "not_collected_for_privacy",
        "collisions": result_counts["collision"],
        "unknowns": result_counts["unknown"],
        "clear_in_index": result_counts["clear_in_index"],
        "errors": result_counts["error"],
        "other_results": other,
        "referrers": referrers,
        "privacy": {
            "queried_name_values_collected": False,
            "public_output_contains_aggregates_only": True,
        },
    }


def _traffic_series(document: Any, key: str) -> list[dict[str, Any]]:
    if not isinstance(document, dict) or not isinstance(document.get(key), list):
        raise ValueError(f"GitHub {key} response does not contain {key}")
    series = []
    for item in document[key]:
        if not isinstance(item, dict) or not isinstance(item.get("timestamp"), str):
            raise ValueError(f"GitHub {key} row is malformed")
        series.append({
            "date": item["timestamp"][:10],
            "count": integer(item.get("count"), field=f"GitHub {key} count"),
            "uniques": integer(item.get("uniques"), field=f"GitHub {key} uniques"),
        })
    return series


def build_weekly_report(
    pypi_document: Any,
    views_document: Any,
    clones_document: Any,
    referrers_document: Any,
    *,
    generated_at: datetime,
) -> dict[str, Any]:
    if not isinstance(pypi_document, dict) or not isinstance(pypi_document.get("data"), dict):
        raise ValueError("PyPI Stats response does not contain a data object")
    views = _traffic_series(views_document, "views")
    clones = _traffic_series(clones_document, "clones")
    if not isinstance(referrers_document, list):
        raise ValueError("GitHub referrers response must be an array")
    referrers = []
    for item in referrers_document:
        if not isinstance(item, dict) or not isinstance(item.get("referrer"), str):
            raise ValueError("GitHub referrer row is malformed")
        referrers.append({
            "referrer": item["referrer"],
            "count": integer(item.get("count"), field="GitHub referrer count"),
            "uniques": integer(item.get("uniques"), field="GitHub referrer uniques"),
        })
    referrers.sort(key=lambda item: (-item["count"], item["referrer"]))
    traffic_dates = [item["date"] for item in views + clones]

    return {
        "schema_version": 1,
        "generated_at": iso(generated_at),
        "pypi": {
            "package": "global-executables",
            "source": "pypistats.org_recent_api",
            "period": "rolling_7_days",
            "downloads": integer(pypi_document["data"].get("last_week"), field="PyPI last_week"),
            "known_mirrors_excluded": True,
        },
        "github": {
            "repository": "asopitech-labs/global-executables",
            "source": "github_repository_traffic_api",
            "period": "rolling_14_days",
            "observed_from": min(traffic_dates) if traffic_dates else None,
            "observed_through": max(traffic_dates) if traffic_dates else None,
            "views": {
                "count": integer(views_document.get("count"), field="GitHub views count"),
                "uniques": integer(views_document.get("uniques"), field="GitHub views uniques"),
                "daily": views,
            },
            "clones": {
                "count": integer(clones_document.get("count"), field="GitHub clones count"),
                "uniques": integer(clones_document.get("uniques"), field="GitHub clones uniques"),
                "daily": clones,
            },
            "referrers": referrers,
        },
    }


def write_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    if len(encoded.encode("utf-8")) > 512 * 1024:
        raise ValueError(f"refusing to write an oversized measurement file: {path}")
    path.write_text(encoded, encoding="utf-8")


def validate_destinations(output: Path, debug_dir: Path) -> None:
    output = output.resolve()
    debug_dir = debug_dir.resolve()
    if output == debug_dir or output.is_relative_to(debug_dir):
        raise ValueError("public output must not be written inside the debug directory")
    if debug_dir == output.parent or debug_dir.is_relative_to(output.parent):
        raise ValueError("debug files must not be written beside or below public output")


def collect_daily(args: argparse.Namespace) -> None:
    token = os.environ.get("VERCEL_TOKEN")
    project = os.environ.get("VERCEL_PROJECT_ID")
    if not token or not project:
        raise ValueError("VERCEL_TOKEN and VERCEL_PROJECT_ID are required")
    day = date.fromisoformat(args.date)
    common = [
        ("projectId", project),
        ("since", day.isoformat()),
        ("until", day.isoformat()),
        ("limit", "50"),
        ("filter", "eventName eq 'name_check'"),
    ]
    team = os.environ.get("VERCEL_TEAM_ID")
    if team:
        common.append(("teamId", team))
    events = request_json(
        f"{VERCEL_API}/events/aggregate",
        token=token,
        params=common + [("by", "eventData/result")],
    )
    referrers = request_json(
        f"{VERCEL_API}/events/aggregate",
        token=token,
        params=common + [("by", "referrerHostname")],
    )
    write_json(args.debug_dir / "vercel-name-check-results.json", events)
    write_json(args.debug_dir / "vercel-name-check-referrers.json", referrers)
    write_json(
        args.output,
        build_daily_report(events, referrers, day=day, generated_at=utc_now()),
    )


def collect_weekly(args: argparse.Namespace) -> None:
    token = os.environ.get("TRAFFIC_GITHUB_TOKEN")
    if not token:
        raise ValueError("TRAFFIC_GITHUB_TOKEN is required")
    pypi = request_json(PYPISTATS_API)
    views = request_json(f"{GITHUB_API}/traffic/views", token=token)
    clones = request_json(f"{GITHUB_API}/traffic/clones", token=token)
    referrers = request_json(f"{GITHUB_API}/traffic/popular/referrers", token=token)
    write_json(args.debug_dir / "pypistats-recent.json", pypi)
    write_json(args.debug_dir / "github-traffic-views.json", views)
    write_json(args.debug_dir / "github-traffic-clones.json", clones)
    write_json(args.debug_dir / "github-traffic-referrers.json", referrers)
    write_json(
        args.output,
        build_weekly_report(pypi, views, clones, referrers, generated_at=utc_now()),
    )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    subparsers = result.add_subparsers(dest="command", required=True)
    for command in ("daily", "weekly"):
        subparser = subparsers.add_parser(command)
        subparser.add_argument("--output", type=Path, required=True)
        subparser.add_argument("--debug-dir", type=Path, required=True)
        if command == "daily":
            subparser.add_argument("--date", required=True)
            subparser.set_defaults(run=collect_daily)
        else:
            subparser.set_defaults(run=collect_weekly)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        validate_destinations(args.output, args.debug_dir)
        args.run(args)
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as error:
        print(f"usage measurement failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
