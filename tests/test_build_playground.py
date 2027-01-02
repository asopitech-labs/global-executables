from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from global_executables import work_ledger


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "tools/build_playground.py"


def load_builder():
    spec = importlib.util.spec_from_file_location("build_playground", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _build(output: Path, crawl: Path, recipes: Path, work_ledger_dir: Path | None = None) -> Path:
    builder = load_builder()
    argv = sys.argv
    sys.argv = ["build_playground.py", "--output", str(output), "--crawl-report", str(crawl),
                "--recipe-report", str(recipes)]
    if work_ledger_dir is not None:
        sys.argv.extend(["--work-ledger-dir", str(work_ledger_dir)])
    try:
        cwd = Path.cwd()
        import os
        os.chdir(ROOT)
        try:
            builder.main()
        finally:
            os.chdir(cwd)
    finally:
        sys.argv = argv
    return output / "status.json"


def test_next_ci_refresh_is_every_six_hours_at_minute_17():
    builder = load_builder()

    before = datetime(2026, 8, 25, 6, 16, tzinfo=timezone.utc)
    after = datetime(2026, 8, 25, 6, 18, tzinfo=timezone.utc)

    assert builder.next_crawl(before) == datetime(2026, 8, 25, 6, 17, tzinfo=timezone.utc)
    assert builder.next_crawl(after) == datetime(2026, 8, 25, 12, 17, tzinfo=timezone.utc)
    assert builder.CRAWL_SCHEDULE == "17 */6 * * *"


def test_playground_fallback_and_placeholder_match_ci_refresh_schedule():
    app = (ROOT / "playground/app.js").read_text()
    page = (ROOT / "playground/index.html").read_text()
    builder = SCRIPT.read_text()

    for contents in (app, page, builder):
        assert "17 */6 * * *" in contents or "every six hours" in contents
    assert "hour - (hour % 6) + 6" in app
    assert 'state.status?.schedule || "17 */6 * * *"' in app
    assert "Next CI registry refresh" in page


def test_build_excludes_probes_and_links_to_vercel(tmp_path):
    crawl = tmp_path / "crawl.json"
    crawl.write_text(json.dumps({"status": "success", "coverage_kind": "partial", "sources": {}}))
    output = tmp_path / "site"

    _build(output, crawl, tmp_path / "missing-recipes.json")

    assert not (output / "probes").exists()
    page = (output / "index.html").read_text(encoding="utf-8")
    assert (
        'href="https://probes.asopi.tech/preflight/">Before you publish that name</a>'
        in page
    )
    assert (
        'href="https://probes.asopi.tech/map/">The shape of the command namespace</a>'
        in page
    )
    assert 'href="./probes/' not in page
    assert (output / "provider-groups.mjs").read_bytes() == (
        ROOT / "playground/provider-groups.mjs"
    ).read_bytes()


def browser_coverage_groups(metadata: dict, status: dict, app: Path = ROOT / "playground/app.js") -> dict:
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("Node.js is required for Playground checks")
    script = app.read_text().rsplit("boot();", 1)[0]
    counter_url = (app.parent.parent / "name-check-counter.mjs").as_uri()
    script = script.replace('"../name-check-counter.mjs"', json.dumps(counter_url))
    script += """
import { readFileSync } from "node:fs";
const fixture = JSON.parse(readFileSync(0, "utf8"));
console.log(JSON.stringify(coverageGroups(fixture.metadata, fixture.status)));
"""
    return json.loads(subprocess.check_output(
        [node, "--input-type=module", "-e", script], input=json.dumps({"metadata": metadata, "status": status}), text=True,
    ))


def test_playground_progress_is_data_driven_and_preserves_catalog_semantics():
    metadata = {"coverage": {
        "coursier": {"status": "success", "coverage_kind": "exhaustive", "records": 110,
                     "catalog_packages": 110, "catalog_checked": 110, "catalog_resolved": 110},
        "jbang": {"status": "success", "coverage_kind": "exhaustive", "records": 20,
                  "catalog_packages": 20, "catalog_checked": 20, "catalog_resolved": 20},
        "sdkman": {"status": "success", "coverage_kind": "partial", "records": 186,
                   "catalog_packages": 80, "catalog_checked": 80, "catalog_resolved": 72},
        "npm": {"coverage_kind": "exhaustive"},
        "pypi": {"coverage_kind": "partial"},
        "go": {"coverage_kind": "partial"},
        "conan": {"coverage_kind": "partial"},
        "hackage": {"status": "success", "coverage_kind": "exhaustive", "records": 8201,
                    "catalog_packages": 19859, "catalog_checked": 19859},
        "future-ecosystem": {"status": "success", "coverage_kind": "partial", "records": 7},
    }}

    status = {
        "crawl_report": {"sources": {
            "npm": {"status": "success", "records": 26, "catalog_live": 2500,
                    "catalog_checked": 2500, "catalog_resolved": 2500,
                    "catalog_unresolved": 0},
            "pypi": {"status": "success", "records": 0, "catalog_live": 100,
                     "catalog_checked": 60, "catalog_resolved": 64,
                     "catalog_unresolved": 40},
            "go": {"status": "success", "records": 0, "catalog_live": 50,
                   "catalog_checked": 40, "catalog_resolved": 45,
                   "catalog_unresolved": 10},
            "conan": {"status": "success", "records": 0, "catalog_live": 20,
                      "catalog_checked": 12, "catalog_resolved": 12,
                      "catalog_unresolved": 8},
        }},
        "production_report": {"sources": {
            "arch": {"status": "success", "coverage_kind": "exhaustive", "records": 24977,
                     "indexes": [{"packages": 14600}]},
        }},
        "recipe_report": {"sources": {
            "future-recipe": {"status": "success", "coverage_kind": "partial", "records": 3,
                              "indexes": [{"packages": 30, "declaring_packages": 3}]},
        }},
    }
    apps = [ROOT / "playground/app.js", ROOT / "playground/probes/playground/app.js"]
    for app in apps:
        assert '"catalogs", "Catalog resolution progress"' in app.read_text()
        groups = browser_coverage_groups(metadata, status, app)
        catalogs = {card["name"]: card for card in groups["catalogs"]}
        snapshots = {card["name"]: card for card in groups["snapshots"]}
        recipes = {card["name"]: card for card in groups["recipes"]}

        assert set(catalogs) == {
            "conan", "coursier", "go", "hackage", "jbang", "npm", "pypi", "sdkman",
        }
        assert snapshots["future-ecosystem"]["label"] == "partial"
        assert snapshots["arch"]["position"] == "published exhaustive snapshot"
        assert recipes["future-recipe"]["position"] == "3 / 30 packages declare a command"
        assert catalogs["coursier"]["position"] == "110 / 110 resolved"
        assert catalogs["sdkman"]["position"] == "72 / 80 resolved"
        assert catalogs["sdkman"]["width"] == 90
        assert catalogs["sdkman"]["stats"] == "8 unresolved"
        assert catalogs["sdkman"]["label"] == "partial"
        assert catalogs["pypi"]["position"] == "60 / 100 live checked"
        assert catalogs["pypi"]["stats"] == "40 unresolved"
        assert catalogs["conan"]["position"] == "12 / 20 live checked"
        assert catalogs["npm"]["position"] == "2,500 / 2,500 live checked"
        for name in ("conan", "go", "npm", "pypi", "sdkman"):
            assert "records" not in catalogs[name]["stats"]


def test_registry_progress_prefers_live_catalog_fulfillment():
    builder = load_builder()
    report = {"sources": {
        "go": {"catalog_size": 10, "cursor": 10, "catalog_live": 4, "catalog_checked": 3},
        "crates": {"catalog_size": 6, "cursor": 3},
    }}

    assert builder.registry_progress(report) == 60.0


def test_forecast_prefers_published_live_unresolved_count():
    builder = load_builder()
    history = [
        {"observed_at": "2026-09-01T00:00:00Z", "source": {
            "cursor": 100, "catalog_size": 1_000,
            "catalog_live": 400, "catalog_checked": 200, "catalog_unresolved": 200,
        }},
        {"observed_at": "2026-09-02T00:00:00Z", "source": {
            "cursor": 200, "catalog_size": 1_100,
            "catalog_live": 400, "catalog_checked": 300, "catalog_unresolved": 100,
        }},
    ]

    forecast = builder.completion_forecast(history)

    assert forecast["remaining_work"] == 100
    assert forecast["progress_percent"] == 75.0
    assert forecast["backlog_change_per_day"] == -100


def test_forecast_uses_net_backlog_change_from_published_history():
    builder = load_builder()
    history = [
        {"observed_at": "2026-09-01T00:00:00Z", "source": {"cursor": 100, "catalog_size": 1_000, "retry_pending": 0}},
        {"observed_at": "2026-09-02T00:00:00Z", "source": {"cursor": 300, "catalog_size": 1_100, "retry_pending": 0}},
    ]

    forecast = builder.completion_forecast(history)

    assert forecast["status"] == "estimated"
    assert forecast["remaining_work"] == 800
    assert forecast["backlog_change_per_day"] == -100
    assert forecast["estimated_completion_at"] == "2026-09-10T00:00:00Z"


def test_forecast_refuses_a_completion_date_when_backlog_is_growing():
    builder = load_builder()
    history = [
        {"observed_at": "2026-09-01T00:00:00Z", "source": {"cursor": 100, "catalog_size": 1_000, "retry_pending": 0}},
        {"observed_at": "2026-09-02T00:00:00Z", "source": {"cursor": 200, "catalog_size": 1_200, "retry_pending": 0}},
    ]

    forecast = builder.completion_forecast(history)

    assert forecast["status"] == "non_converging"
    assert forecast["backlog_change_per_day"] == 100
    assert forecast["estimated_completion_at"] is None


def test_forecast_orders_mixed_timezone_offsets_chronologically():
    builder = load_builder()
    history = [
        {"observed_at": "2026-08-31T16:00:00Z", "source": {"cursor": 300, "catalog_size": 1_100}},
        {"observed_at": "2026-09-01T00:00:00+09:00", "source": {"cursor": 100, "catalog_size": 1_000}},
    ]

    forecast = builder.completion_forecast(history)

    assert forecast["status"] == "estimated"
    assert forecast["backlog_change_per_day"] == -2_400
    assert forecast["estimated_completion_at"] == "2026-09-01T00:00:00Z"


def test_forecast_ignores_old_publication_catchup_outside_recent_window():
    builder = load_builder()
    history = [
        {"observed_at": "2026-09-01T00:00:00Z", "source": {"cursor": 0, "catalog_size": 2_000}},
        {"observed_at": "2026-09-02T00:00:00Z", "source": {"cursor": 200, "catalog_size": 1_000}},
        {"observed_at": "2026-09-03T00:00:00Z", "source": {"cursor": 300, "catalog_size": 1_000}},
    ]

    forecast = builder.completion_forecast(history)

    assert forecast["samples"] == 2
    assert forecast["backlog_change_per_day"] == -100
    assert forecast["estimated_completion_at"] == "2026-09-10T00:00:00Z"


def test_pages_pipeline_exports_history_and_renders_forecast():
    workflow = (ROOT / ".github/workflows/pages.yml").read_text()
    app = (ROOT / "playground/app.js").read_text()
    page = (ROOT / "playground/index.html").read_text()

    assert "go-crawl-history.jsonl" in workflow
    assert "--crawl-history /tmp/go-crawl-history.jsonl" in workflow
    assert 'id="forecast-title"' in page
    assert 'state.status?.forecast' in app
    assert "forecast.backlog_change_per_day == null" in app


def test_status_carries_the_recipe_snapshot_report(tmp_path):
    crawl = tmp_path / "crawl.json"
    crawl.write_text(json.dumps({"status": "success", "coverage_kind": "partial", "sources": {}}))
    recipes = tmp_path / "cpp.json"
    recipes.write_text(json.dumps({"status": "success", "coverage_kind": "partial", "sources": {
        "vcpkg": {"coverage_kind": "partial", "records": 917,
                  "indexes": [{"packages": 2862, "declaring_packages": 278}]},
        "xmake": {"coverage_kind": "partial", "records": 114,
                  "indexes": [{"packages": 2004, "declaring_packages": 114}]},
    }}))
    output = tmp_path / "site"
    status = json.loads(_build(output, crawl, recipes) .read_text())

    assert status["recipe_report"]["sources"]["vcpkg"]["records"] == 917
    assert status["recipe_report"]["sources"]["xmake"]["records"] == 114
    # A recipe repository is read whole every run, so it never reports a cursor.
    assert "cursor" not in status["recipe_report"]["sources"]["vcpkg"]


def test_status_reports_an_uncollected_recipe_repository_rather_than_omitting_it(tmp_path):
    crawl = tmp_path / "crawl.json"
    crawl.write_text(json.dumps({"status": "success", "coverage_kind": "partial", "sources": {}}))
    output = tmp_path / "site"
    status = json.loads(_build(output, crawl, tmp_path / "missing.json").read_text())

    assert status["recipe_report"] == {"status": "unavailable", "coverage_kind": "partial", "sources": {}}


def test_playground_renders_recipe_snapshots_without_a_cursor():
    app = (ROOT / "playground/app.js").read_text()
    page = (ROOT / "playground/index.html").read_text()

    assert 'id="ecosystem-progress"' in page
    assert "status.recipe_report" in app
    assert 'return "recipes"' in app
    assert "packages declare a command" in app


def test_work_ledger_section_is_absent_without_valid_ledger_files(tmp_path):
    crawl = tmp_path / "crawl.json"
    crawl.write_text(json.dumps({"status": "success", "coverage_kind": "partial", "sources": {}}))
    recipes = tmp_path / "recipes.json"
    empty_ledgers = tmp_path / "empty-ledgers"
    empty_ledgers.mkdir()

    without_option = tmp_path / "without-option"
    _build(without_option, crawl, recipes)
    with_empty_directory = tmp_path / "with-empty-directory"
    _build(with_empty_directory, crawl, recipes, empty_ledgers)

    source_page = (ROOT / "playground/index.html").read_bytes()
    assert (without_option / "index.html").read_bytes() == source_page
    assert (with_empty_directory / "index.html").read_bytes() == source_page


def test_work_ledger_section_renders_live_status_and_skips_malformed_files(tmp_path):
    crawl = tmp_path / "crawl.json"
    crawl.write_text(json.dumps({"status": "success", "coverage_kind": "partial", "sources": {}}))
    ledgers = tmp_path / "work-ledger"
    ledgers.mkdir()
    sizes = {work_ledger.unit_id(bucket): 0 for bucket in range(256)}
    sizes["00"] = 2
    document = work_ledger.ensure_catalog(
        work_ledger.empty_document("pypi"),
        "pypi",
        {"digest": "sha256:" + "a" * 64, "size": 2, "source": "fixture"},
        sizes,
        {unit: 0 for unit in sizes},
    )
    observed_at = datetime.now(timezone.utc)
    document, reservation = work_ledger.claim(document, "hayabusa", now=observed_at)
    document["reservations"]["expired"] = {
        "units": ["00"],
        "catalog_digest": document["catalog"]["digest"],
        "heartbeat": "2020-01-01T00:00:00Z",
        "ttl_hours": 1,
        "started_at": "2020-01-01T00:00:00Z",
    }
    (ledgers / "pypi.json").write_text(json.dumps(document), encoding="utf-8")
    retry_document = work_ledger.ensure_catalog(
        work_ledger.empty_document("rubygems"),
        "rubygems",
        {"digest": "sha256:" + "c" * 64, "size": 2, "source": "fixture"},
        sizes,
        {unit: 0 for unit in sizes},
    )
    retry_document, retry_reservation = work_ledger.claim(
        retry_document, "retry-worker", now=observed_at,
    )
    retry_document = work_ledger.checkpoint(
        retry_document,
        "retry-worker",
        retry_reservation["units"][0],
        2,
        failures=1,
        complete=False,
        result_commit="d" * 40,
        now=observed_at,
    )
    (ledgers / "rubygems.json").write_text(json.dumps(retry_document), encoding="utf-8")
    (ledgers / "malformed.json").write_text("{not json", encoding="utf-8")
    (ledgers / "invalid-version.json").write_text(json.dumps({
        "version": 999,
        "source": "invalid-version",
        "catalog": {"digest": "sha256:" + "b" * 64, "size": 0},
        "units": {},
        "reservations": {},
        "history": [],
    }), encoding="utf-8")

    output = tmp_path / "site"
    _build(output, crawl, tmp_path / "missing-recipes.json", ledgers)
    page = (output / "index.html").read_text(encoding="utf-8")

    assert "Work ledger" in page
    assert "pypi" in page
    assert "rubygems" in page
    assert "Catalog size 2" in page
    assert "255 / 256 units completed" in page
    assert "2 packages remaining" in page
    assert "0 packages remaining" in page
    assert "hayabusa · 1 unit" in page
    assert reservation["heartbeat"] in page
    assert "expired" not in page
    assert "malformed" not in page
    assert "invalid-version" not in page
