from __future__ import annotations

import importlib.util
import json
from datetime import date, datetime, timezone
from pathlib import Path


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "tools/usage_measurement.py"


def load_collector():
    spec = importlib.util.spec_from_file_location("usage_measurement", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_daily_report_keeps_names_out_and_aggregates_results():
    collector = load_collector()
    events = {"data": [
        {"eventData": "collision", "count": 3, "queriedName": "private-name"},
        {"eventData": "unknown", "count": 2},
        {"eventData": "clear_in_index", "count": 1},
        {"eventData": "error", "count": 1},
        {"eventData": "future-result", "count": 1},
    ]}
    referrers = {"data": [
        {"referrerHostname": "example.com", "count": 2},
        {"referrerHostname": "", "count": 5},
    ]}
    campaigns = {"data": [
        {"utmCampaign": "launch-week", "count": 4},
        {"utmCampaign": "", "count": 3},
    ]}

    report = collector.build_daily_report(
        events,
        referrers,
        campaigns,
        day=date(2026, 12, 14),
        generated_at=datetime(2026, 12, 15, tzinfo=timezone.utc),
    )

    assert report["name_check_executions"] == 8
    assert report["queried_names"] == 8
    assert report["distinct_queried_names"] is None
    assert report["collisions"] == 3
    assert report["unknowns"] == 2
    assert report["clear_in_index"] == 1
    assert report["errors"] == 1
    assert report["other_results"] == 1
    assert report["referrers"] == [
        {"hostname": "direct_or_unavailable", "count": 5},
        {"hostname": "example.com", "count": 2},
    ]
    assert report["utm_campaigns"] == [
        {"campaign": "launch-week", "count": 4},
        {"campaign": "none_or_unavailable", "count": 3},
    ]
    assert "private-name" not in json.dumps(report)


def test_daily_report_publishes_observed_zeroes():
    collector = load_collector()

    report = collector.build_daily_report(
        {"data": []},
        {"data": []},
        {"data": []},
        day=date(2026, 12, 20),
        generated_at=datetime(2026, 12, 21, tzinfo=timezone.utc),
    )

    assert report["name_check_executions"] == 0
    assert report["collisions"] == 0
    assert report["unknowns"] == 0
    assert report["referrers"] == []
    assert report["utm_campaigns"] == []


def test_weekly_report_preserves_each_source_window():
    collector = load_collector()
    pypi = {"data": {"last_day": 2, "last_week": 22, "last_month": 131}}
    views = {
        "count": 12,
        "uniques": 4,
        "views": [{"timestamp": "2026-12-01T00:00:00Z", "count": 12, "uniques": 4}],
    }
    clones = {
        "count": 30,
        "uniques": 20,
        "clones": [{"timestamp": "2026-12-13T00:00:00Z", "count": 30, "uniques": 20}],
    }
    referrers = [
        {"referrer": "vercel.com", "count": 1, "uniques": 1},
        {"referrer": "example.com", "count": 4, "uniques": 2},
    ]

    report = collector.build_weekly_report(
        pypi,
        views,
        clones,
        referrers,
        generated_at=datetime(2026, 12, 15, tzinfo=timezone.utc),
    )

    assert report["pypi"]["period"] == "rolling_7_days"
    assert report["pypi"]["downloads"] == 22
    assert report["github"]["period"] == "rolling_14_days"
    assert report["github"]["observed_from"] == "2026-12-01"
    assert report["github"]["observed_through"] == "2026-12-13"
    assert report["github"]["views"]["count"] == 12
    assert report["github"]["clones"]["uniques"] == 20
    assert report["github"]["referrers"][0]["referrer"] == "example.com"


def test_public_output_and_debug_directory_must_be_separate(tmp_path: Path):
    collector = load_collector()
    public = tmp_path / "reports/usage/daily.json"

    collector.validate_destinations(public, tmp_path / ".usage-debug")

    try:
        collector.validate_destinations(public, tmp_path / "reports/usage/debug")
    except ValueError as error:
        assert "debug files" in str(error)
    else:
        raise AssertionError("a debug directory below public output was accepted")


def test_measurement_files_are_capped(tmp_path: Path):
    collector = load_collector()

    collector.write_json(tmp_path / "small.json", {"count": 1})

    try:
        collector.write_json(tmp_path / "large.json", {"value": "x" * (513 * 1024)})
    except ValueError as error:
        assert "oversized" in str(error)
    else:
        raise AssertionError("an oversized measurement file was accepted")


def test_public_reports_are_pruned_by_age_and_amount(tmp_path: Path):
    collector = load_collector()
    root = tmp_path / "reports/usage"
    daily = root / "daily"
    weekly = root / "weekly"
    daily.mkdir(parents=True)
    weekly.mkdir(parents=True)

    for day_number in range(100):
        report_date = date(2026, 12, 21) - collector.timedelta(days=day_number)
        (daily / f"{report_date}.json").write_text("{}\n", encoding="utf-8")
    for week_number in range(30):
        report_date = date(2026, 12, 21) - collector.timedelta(days=7 * week_number)
        (weekly / f"{report_date}.json").write_text("{}\n", encoding="utf-8")
    (root / "latest-daily.json").write_text("{}\n", encoding="utf-8")

    removed = collector.prune_public_reports(root, as_of=date(2026, 12, 21))

    assert removed == {"daily": 10, "weekly": 4}
    assert len(list(daily.glob("20??-??-??.json"))) == 90
    assert len(list(weekly.glob("20??-??-??.json"))) == 26
    assert (root / "latest-daily.json").exists()
