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
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any


D1_API = "https://api.cloudflare.com/client/v4/accounts"
PYPISTATS_API = "https://pypistats.org/api/packages/global-executables/recent"
GITHUB_API = "https://api.github.com/repos/asopitech-labs/global-executables"
NAME_CHECK_RESULTS = {"collision", "clear_in_index", "unknown", "error"}
CAMPAIGN_BUCKETS = ("launch", "weekly", "other", "untagged")
PUBLIC_RETENTION = {
    "daily": {"days": 90, "files": 90},
    "weekly": {"days": 182, "files": 26},
}


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def request_json(
    url: str,
    *,
    token: str | None = None,
    params: list[tuple[str, str]] | None = None,
    payload: dict[str, Any] | None = None,
) -> Any:
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    headers = {
        "Accept": "application/json",
        "User-Agent": "global-executables-usage-measurement/1",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode()
    request = urllib.request.Request(url, headers=headers, data=data)
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.load(response)
    except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as error:
        raise RuntimeError(f"request failed for {url.split('?', 1)[0]}: {error}") from error


def integer(value: Any, *, field: str) -> int:
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def build_daily_report(
    counts: list[dict[str, Any]],
    *,
    day: date,
    generated_at: datetime,
) -> dict[str, Any]:
    result_counts = dict.fromkeys(NAME_CHECK_RESULTS, 0)
    campaign_counts = dict.fromkeys(CAMPAIGN_BUCKETS, 0)
    for item in counts:
        result = item["result"]
        if result not in result_counts:
            raise ValueError("unexpected result in daily counters")
        campaign = item["campaign"]
        if campaign not in campaign_counts:
            raise ValueError("unexpected campaign in daily counters")
        count = integer(item["count"], field="event count")
        result_counts[result] += count
        campaign_counts[campaign] += count

    executions = sum(result_counts.values())
    return {
        "schema_version": 1,
        "generated_at": iso(generated_at),
        "date": day.isoformat(),
        "timezone": "UTC",
        "source": "first_party_name_check_counter",
        "name_check_executions": executions,
        "queried_names": executions,
        "distinct_queried_names": None,
        "distinct_queried_names_status": "not_collected_for_privacy",
        "collisions": result_counts["collision"],
        "unknowns": result_counts["unknown"],
        "clear_in_index": result_counts["clear_in_index"],
        "errors": result_counts["error"],
        "other_results": 0,
        "referrers": [],
        "utm_campaigns": campaign_counts,
        "attribution_status": "allow_list_buckets",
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


def _dated_report_files(directory: Path) -> list[tuple[date, Path]]:
    reports = []
    if not directory.exists():
        return reports
    for path in directory.glob("*.json"):
        try:
            report_date = date.fromisoformat(path.stem)
        except ValueError:
            continue
        if path.name == f"{report_date.isoformat()}.json":
            reports.append((report_date, path))
    return reports


def prune_public_reports(root: Path, *, as_of: date) -> dict[str, int]:
    removed = {}
    for cadence, limits in PUBLIC_RETENTION.items():
        cutoff = as_of - timedelta(days=limits["days"] - 1)
        reports = sorted(
            _dated_report_files(root / cadence),
            key=lambda item: (item[0], item[1].name),
            reverse=True,
        )
        keep = {
            path
            for report_date, path in reports[:limits["files"]]
            if report_date >= cutoff
        }
        removed[cadence] = 0
        for _, path in reports:
            if path not in keep:
                path.unlink()
                removed[cadence] += 1
    return removed


def validate_destinations(output: Path, debug_dir: Path) -> None:
    output = output.resolve()
    debug_dir = debug_dir.resolve()
    if output == debug_dir or output.is_relative_to(debug_dir):
        raise ValueError("public output must not be written inside the debug directory")
    if debug_dir == output.parent or debug_dir.is_relative_to(output.parent):
        raise ValueError("debug files must not be written beside or below public output")


def collect_daily(args: argparse.Namespace) -> None:
    account = os.environ.get("USAGE_D1_ACCOUNT_ID")
    database = os.environ.get("USAGE_D1_DATABASE_ID")
    token = os.environ.get("USAGE_D1_TOKEN")
    start = os.environ.get("USAGE_COUNTER_START_DATE")
    if not all((account, database, token, start)):
        raise ValueError("daily counters require USAGE_D1_ACCOUNT_ID, USAGE_D1_DATABASE_ID, "
                         "USAGE_D1_TOKEN and USAGE_COUNTER_START_DATE")
    day = date.fromisoformat(args.date)
    now = utc_now()
    oldest = max(date.fromisoformat(start), now.date() - timedelta(days=90))
    if not oldest <= day < now.date():
        raise ValueError("daily counters require a completed UTC day within the collection window")
    url = f"{D1_API}/{urllib.parse.quote(account, safe='')}/d1/database/"
    url += f"{urllib.parse.quote(database, safe='')}/query"

    def query(sql: str, params: list[str]) -> list[dict[str, Any]]:
        document = request_json(url, token=token, payload={"sql": sql, "params": params})
        results = document.get("result")
        if not document.get("success") or not results or not results[0].get("success"):
            raise RuntimeError("D1 daily counter query failed")
        return results[0]["results"]

    query("DELETE FROM name_check_daily WHERE day < date('now', '-90 days')", [])
    counts = query("SELECT result, campaign, count FROM name_check_daily WHERE day = ?", [day.isoformat()])
    write_json(args.debug_dir / "name-check-counts.json", counts)
    write_json(args.output, build_daily_report(counts, day=day, generated_at=now))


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


def prune(args: argparse.Namespace) -> None:
    removed = prune_public_reports(args.root, as_of=date.fromisoformat(args.as_of))
    print(json.dumps({"removed": removed}, sort_keys=True))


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
    prune_parser = subparsers.add_parser("prune")
    prune_parser.add_argument("--root", type=Path, required=True)
    prune_parser.add_argument("--as-of", required=True)
    prune_parser.set_defaults(run=prune)
    return result


def main() -> int:
    args = parser().parse_args()
    try:
        if args.command in {"daily", "weekly"}:
            validate_destinations(args.output, args.debug_dir)
        args.run(args)
    except (RuntimeError, ValueError, OSError, json.JSONDecodeError) as error:
        print(f"usage measurement failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
