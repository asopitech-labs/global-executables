#!/usr/bin/env python3
"""Assemble the small GitHub Pages shell and its crawl-status snapshot."""
from __future__ import annotations

import argparse
import html
import json
import math
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from global_executables import work_ledger  # noqa: E402


CRAWL_SCHEDULE = "17 */6 * * *"
CRAWL_MINUTE = 17
FORECAST_WINDOW = timedelta(hours=24)


def _timestamp(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def completion_forecast(history: list[dict]) -> dict:
    observations = []
    previous = None
    dated = [item for item in history if item.get("observed_at")]
    if dated:
        latest = max(_timestamp(item["observed_at"]) for item in dated)
        dated = [item for item in dated if _timestamp(item["observed_at"]) >= latest - FORECAST_WINDOW]
    for item in sorted(dated, key=lambda value: _timestamp(value["observed_at"])):
        source = item.get("source") or {}
        catalog_size = int(source.get("catalog_size") or 0)
        cursor = int(source.get("cursor") or 0)
        retry_pending = int(source.get("retry_pending") or 0)
        has_live = type(source.get("catalog_live")) is int
        live = int(source.get("catalog_live") or 0)
        checked = int(source.get("catalog_checked") or 0)
        remaining = source.get("catalog_unresolved")
        remaining = int(remaining) if type(remaining) is int else max(0, catalog_size - cursor) + retry_pending
        state = (
            remaining,
            live if has_live else catalog_size,
            checked if has_live else min(cursor, catalog_size),
            cursor,
            catalog_size,
            retry_pending,
        )
        if state[1] <= 0 or state == previous:
            continue
        observations.append((_timestamp(item["observed_at"]), state))
        previous = state

    result = {
        "source": "go",
        "model": "rolling-24h-published-net-backlog-v1",
        "window_hours": 24,
        "status": "insufficient_data",
        "samples": len(observations),
        "observed_from": _iso(observations[0][0]) if observations else None,
        "observed_to": _iso(observations[-1][0]) if observations else None,
        "remaining_work": None,
        "backlog_change_per_day": None,
        "estimated_completion_at": None,
    }
    if not observations:
        return result

    latest_time, (remaining, denominator, checked, _cursor, _catalog_size, _retry_pending) = observations[-1]
    result["remaining_work"] = remaining
    result["progress_percent"] = round(checked / denominator * 100, 2)
    if remaining == 0:
        result["status"] = "complete"
        result["estimated_completion_at"] = _iso(latest_time)
        return result
    if len(observations) < 2:
        return result

    first_time, (first_remaining, _first_denominator, _first_checked,
                 _first_cursor, _first_catalog, _first_retry) = observations[0]
    elapsed_days = (latest_time - first_time).total_seconds() / 86_400
    if elapsed_days <= 0:
        return result
    change_per_day = (remaining - first_remaining) / elapsed_days
    result["backlog_change_per_day"] = round(change_per_day, 1)
    if change_per_day >= 0:
        result["status"] = "non_converging"
        return result

    result["status"] = "estimated"
    result["estimated_completion_at"] = _iso(
        latest_time + timedelta(days=remaining / -change_per_day)
    )
    return result


def registry_progress(report: dict) -> float | None:
    sources = [source for source in (report.get("sources") or {}).values()
               if int(source.get("catalog_live") if type(source.get("catalog_live")) is int
                      else source.get("catalog_size") or 0) > 0]
    denominator = sum(
        int(source.get("catalog_live") if type(source.get("catalog_live")) is int
            else source.get("catalog_size"))
        for source in sources
    )
    if not denominator:
        return None
    checked = sum(
        min(
            int(source.get("catalog_checked") if source.get("catalog_live") is not None
                else source.get("cursor") or 0),
            int(source.get("catalog_live") if type(source.get("catalog_live")) is int
                else source.get("catalog_size")),
        )
        for source in sources
    )
    return round(checked / denominator * 100, 2)


def next_crawl(now: datetime) -> datetime:
    candidate = now.replace(hour=now.hour - now.hour % 6, minute=CRAWL_MINUTE, second=0, microsecond=0)
    return candidate if candidate > now else candidate + timedelta(hours=6)


def _valid_work_ledger(document: object, expected_source: str) -> bool:
    if not isinstance(document, dict) or document.get("version") != work_ledger.VERSION:
        return False
    source = document.get("source")
    try:
        work_ledger.empty_document(source)
    except (TypeError, ValueError):
        return False
    if source != expected_source:
        return False
    catalog = document.get("catalog")
    if not isinstance(catalog, dict):
        return False
    digest = catalog.get("digest")
    size = catalog.get("size")
    if (
        not isinstance(digest, str)
        or not digest.startswith("sha256:")
        or len(digest) != len("sha256:") + 64
        or any(character not in "0123456789abcdef" for character in digest[7:])
        or type(size) is not int
        or size < 0
    ):
        return False

    units = document.get("units")
    expected_units = {work_ledger.unit_id(bucket) for bucket in range(256)}
    if not isinstance(units, dict) or set(units) != expected_units:
        return False
    total_size = 0
    for unit in units.values():
        if not isinstance(unit, dict):
            return False
        unit_size = unit.get("size")
        position = unit.get("position")
        failures = unit.get("failures")
        status = unit.get("status")
        if (
            type(unit_size) is not int
            or type(position) is not int
            or type(failures) is not int
            or not 0 <= position <= unit_size
            or failures < 0
            or status not in {"available", "completed", "empty"}
            or (status == "completed" and (position != unit_size or failures != 0))
        ):
            return False
        total_size += unit_size
    if total_size != size:
        return False

    reservations = document.get("reservations")
    if not isinstance(reservations, dict):
        return False
    for actor, reservation in reservations.items():
        if not isinstance(actor, str) or not isinstance(reservation, dict):
            return False
        try:
            work_ledger.empty_document(actor)
        except (TypeError, ValueError):
            return False
        reserved_units = reservation.get("units")
        reservation_digest = reservation.get("catalog_digest")
        if (
            not isinstance(reserved_units, list)
            or not reserved_units
            or any(unit not in expected_units for unit in reserved_units)
            or len(set(reserved_units)) != len(reserved_units)
            or not isinstance(reservation_digest, str)
            or not reservation_digest.startswith("sha256:")
            or len(reservation_digest) != len("sha256:") + 64
            or any(character not in "0123456789abcdef" for character in reservation_digest[7:])
            or not isinstance(reservation.get("heartbeat"), str)
            or not isinstance(reservation.get("started_at"), str)
        ):
            return False
        try:
            _timestamp(reservation["heartbeat"])
            _timestamp(reservation["started_at"])
            ttl_hours = float(reservation.get("ttl_hours"))
        except (TypeError, ValueError):
            return False
        if not math.isfinite(ttl_hours) or ttl_hours <= 0:
            return False
    return isinstance(document.get("history"), list)


def work_ledger_summaries(directory: Path | None, now: datetime) -> list[dict]:
    """Read valid ledger snapshots and summarize them with library status semantics."""
    if directory is None or not directory.is_dir():
        return []
    summaries = []
    for path in sorted(directory.glob("*.json")):
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if not _valid_work_ledger(document, path.stem):
                continue
            summary = work_ledger.status(document, now)
            summary["completed_units"] += sum(unit["status"] == "empty" for unit in document["units"].values())
            catalog = summary["catalog"]
            if (
                not isinstance(summary["source"], str)
                or not isinstance(catalog, dict)
                or type(catalog.get("size")) is not int
                or catalog["size"] < 0
                or type(summary["units"]) is not int
                or summary["units"] < 0
                or type(summary["completed_units"]) is not int
                or not 0 <= summary["completed_units"] <= summary["units"]
                or type(summary["remaining_packages"]) is not int
                or summary["remaining_packages"] < 0
                or not isinstance(summary["live_reservations"], dict)
            ):
                continue
            reservations = []
            for actor, reservation in sorted(summary["live_reservations"].items()):
                if (
                    not isinstance(actor, str)
                    or not isinstance(reservation, dict)
                    or not isinstance(reservation.get("units"), list)
                    or not isinstance(reservation.get("heartbeat"), str)
                ):
                    raise ValueError("malformed live reservation")
                reservations.append({
                    "actor": actor,
                    "unit_count": len(reservation["units"]),
                    "heartbeat": reservation["heartbeat"],
                })
            summaries.append({
                "source": summary["source"],
                "catalog_size": catalog["size"],
                "units": summary["units"],
                "completed_units": summary["completed_units"],
                "remaining_packages": summary["remaining_packages"],
                "live_reservations": reservations,
            })
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            continue
    return summaries


def render_work_ledgers(summaries: list[dict]) -> str:
    cards = []
    for summary in summaries:
        reservations = summary["live_reservations"]
        if reservations:
            reservation_rows = "\n".join(
                "              <div class=\"source-stats\">"
                f"<span>{html.escape(item['actor'])} · {item['unit_count']} "
                f"{'unit' if item['unit_count'] == 1 else 'units'}</span>"
                f"<span>{html.escape(item['heartbeat'])}</span></div>"
                for item in reservations
            )
        else:
            reservation_rows = (
                "              <div class=\"source-stats\"><span>No live reservations</span>"
                "<span>—</span></div>"
            )
        cards.append(
            "          <article class=\"source-card\">\n"
            "            <div class=\"source-card-top\">"
            f"<span class=\"source-name\">{html.escape(summary['source'])}</span>"
            f"<span class=\"source-status\">Catalog size {summary['catalog_size']:,}</span></div>\n"
            "            <div class=\"source-stats\">"
            f"<span>{summary['completed_units']} / {summary['units']} units completed</span>"
            f"<span>{summary['remaining_packages']:,} packages remaining</span></div>\n"
            "            <div class=\"source-group-label\">Live reservations</div>\n"
            f"{reservation_rows}\n"
            "          </article>"
        )
    return (
        "      <section class=\"panel status-panel\" id=\"work-ledger\">\n"
        "        <div class=\"section-heading\">\n"
        "          <div><div class=\"section-kicker\">WORK DISTRIBUTION</div>"
        "<h2>Work ledger</h2></div>\n"
        "        </div>\n"
        "        <div class=\"source-grid\">\n"
        f"{chr(10).join(cards)}\n"
        "        </div>\n"
        "      </section>\n\n"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--crawl-report", type=Path, required=True)
    # The OS indexes are crawled by a separate pipeline, so their coverage never
    # reached the page even though it is the exhaustive half of the dataset.
    parser.add_argument("--production-report", type=Path, default=Path("reports/production-crawl.json"))
    # C and C++ recipe repositories are read whole on every run, so they report
    # records and coverage but never a cursor.
    parser.add_argument("--recipe-report", type=Path, default=Path("reports/cpp-registry-crawl.json"))
    parser.add_argument("--crawl-history", type=Path)
    parser.add_argument("--work-ledger-dir", type=Path)
    parser.add_argument("--artifact-data-commit", default="")
    parser.add_argument("--dictionary-commit", default="")
    parser.add_argument("--main-commit", default="")
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for source in (Path("playground/index.html"), Path("playground/styles.css"), Path("playground/app.js"), Path("playground/openapi.json")):
        shutil.copy2(source, args.output / source.name)
    probes = Path("playground/probes")
    if probes.is_dir():
        shutil.copytree(probes, args.output / "probes", dirs_exist_ok=True)
    report = json.loads(args.crawl_report.read_text()) if args.crawl_report.is_file() else {
        "status": "unavailable", "coverage_kind": "partial", "sources": {}
    }
    production = json.loads(args.production_report.read_text()) if args.production_report.is_file() else {
        "status": "unavailable", "coverage_kind": "partial", "sources": {}
    }
    recipes = json.loads(args.recipe_report.read_text()) if args.recipe_report.is_file() else {
        "status": "unavailable", "coverage_kind": "partial", "sources": {}
    }
    now = datetime.now(timezone.utc)
    ledger_summaries = work_ledger_summaries(args.work_ledger_dir, now)
    if ledger_summaries:
        page_path = args.output / "index.html"
        page = page_path.read_text(encoding="utf-8")
        marker = "      <section class=\"playground-layout\" id=\"playground\">"
        if marker not in page:
            raise ValueError("playground insertion point is missing")
        page_path.write_text(
            page.replace(marker, render_work_ledgers(ledger_summaries) + marker, 1),
            encoding="utf-8",
        )
    history = []
    if args.crawl_history and args.crawl_history.is_file():
        history = [json.loads(line) for line in args.crawl_history.read_text().splitlines() if line.strip()]
    forecast = completion_forecast(history)
    forecast["overall_progress_percent"] = registry_progress(report)
    status = {
        "generated_at": now.isoformat().replace("+00:00", "Z"),
        "next_crawl_at": next_crawl(now).isoformat().replace("+00:00", "Z"),
        "schedule": CRAWL_SCHEDULE,
        "artifact_data_commit": args.artifact_data_commit,
        "dictionary_commit": args.dictionary_commit,
        "main_commit": args.main_commit,
        "crawl_report": report,
        "production_report": production,
        "recipe_report": recipes,
        "forecast": forecast,
        "freshness": {"status": "published", "coverage_kind": report.get("coverage_kind", "partial")},
    }
    (args.output / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2) + "\n")


if __name__ == "__main__":
    main()
