import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from global_executables.package_metadata import (
    CRATES_DUMP,
    collect_http_package,
    crates_api_package,
    crates_dump_records,
    npm_package,
    package_record_path,
    provider_package_catalog,
    prune_package_records,
    publish_package_records,
    pypi_package,
    queue_digest,
    rubygems_package,
    run_http_queue,
)
from global_executables.search import Dataset

ROOT = Path(__file__).parents[1]
OBSERVED = "2026-12-11T08:00:00Z"


def validate(record):
    schema = json.loads((ROOT / "schema/package-metadata.schema.json").read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(record)


def test_pypi_uses_release_uploads_and_preserves_requirement_markers():
    url = "https://pypi.org/pypi/demo/json"
    value = {
        "info": {"name": "demo", "version": "2.0", "requires_dist": [
            "requests[security] >=2 ; python_version >= '3.11'", "pluggy",
            "coverage ; extra == 'test'",
        ]},
        "releases": {
            "1.0": [{"upload_time_iso_8601": "2020-01-02T03:04:06Z"},
                    {"upload_time_iso_8601": "2020-01-02T03:04:05Z"}],
            "2.0": [{"upload_time_iso_8601": "2024-05-06T07:08:09Z"}],
            "undated": [],
        },
    }
    record = pypi_package(value, url, OBSERVED)
    validate(record)
    assert record["first_version"] == {
        "version": "1.0", "published_at": "2020-01-02T03:04:05Z", "source_url": url}
    assert record["last_version"]["published_at"] == "2024-05-06T07:08:09Z"
    assert record["dependency_version"] == "2.0"
    assert record["dependencies"] == [
        {"name": "coverage", "requirement": "; extra == 'test'", "kind": "optional", "optional": True},
        {"name": "pluggy", "requirement": None, "kind": "runtime", "optional": False},
        {"name": "requests", "requirement": ">=2 ; python_version >= '3.11'",
         "kind": "runtime", "optional": False},
    ]


def test_npm_uses_latest_tag_and_keeps_dependency_kinds():
    url = "https://registry.npmjs.org/@scope%2Fdemo"
    record = npm_package({
        "name": "@scope/demo",
        "time": {"created": "2019-01-01T00:00:00Z", "1.0.0": "2020-01-01T00:00:00Z",
                 "2.0.0": "2024-01-01T00:00:00Z", "modified": "2026-01-01T00:00:00Z"},
        "dist-tags": {"latest": "2.0.0"},
        "versions": {"2.0.0": {
            "dependencies": {"alpha": "^1"},
            "optionalDependencies": {"alpha": "^2", "native": "~3"},
            "peerDependencies": {"host": ">=4"},
            "peerDependenciesMeta": {"host": {"optional": True}},
            "devDependencies": {"test-only": "1"},
        }},
    }, url, OBSERVED)
    validate(record)
    assert record["first_version"]["version"] == "1.0.0"
    assert record["last_version"]["version"] == record["dependency_version"] == "2.0.0"
    assert {(item["name"], item["kind"], item["optional"]) for item in record["dependencies"]} == {
        ("alpha", "optional", True), ("native", "optional", True),
        ("host", "peer", True), ("test-only", "development", False),
    }


def test_rubygems_joins_history_to_current_dependencies():
    versions_url = "https://rubygems.org/api/v1/versions/demo.json"
    latest_url = "https://rubygems.org/api/v1/gems/demo.json"
    record = rubygems_package(
        [{"number": "2.0", "created_at": "2024-02-01T00:00:00Z"},
         {"number": "1.0", "created_at": "2020-02-01T00:00:00Z"}],
        {"name": "demo", "version": "2.0", "dependencies": {
            "runtime": [{"name": "rack", "requirements": ">= 3"}],
            "development": [{"name": "rspec", "requirements": "~> 4"}],
        }}, versions_url, latest_url, OBSERVED)
    validate(record)
    assert record["first_version"]["version"] == "1.0"
    assert record["last_version"]["source_url"] == versions_url
    assert [item["role"] for item in record["provenance"]] == ["versions", "dependencies"]


def test_crates_dump_joins_latest_non_yanked_version_and_dependencies():
    tables = {
        "crates.csv": b"id,name\n1,demo\n2,serde\n3,tempfile\n",
        "versions.csv": (
            b"id,crate_id,num,created_at,yanked\n"
            b"10,1,1.0.0,2020-01-01 00:00:00+00,f\n"
            b"11,1,2.0.0,2024-01-01 00:00:00+00,f\n"
            b"12,1,3.0.0,2025-01-01 00:00:00+00,t\n"
            b"20,2,1.0.0,2019-01-01 00:00:00+00,f\n"
            b"30,3,1.0.0,2019-01-01 00:00:00+00,f\n"),
        "dependencies.csv": (
            b"id,version_id,crate_id,req,kind,optional,target,explicit_name\n"
            b"1,11,2,^1,0,f,,serde_alias\n"
            b"2,11,3,>=3,1,t,cfg(unix),\n"),
    }
    records = crates_dump_records(tables, CRATES_DUMP, OBSERVED)
    demo = next(record for record in records if record["package"] == "demo")
    validate(demo)
    assert demo["first_version"]["version"] == "1.0.0"
    assert demo["last_version"]["version"] == "3.0.0"
    assert demo["dependency_version"] == "2.0.0"
    assert demo["dependencies"] == [
        {"name": "serde", "requirement": "^1", "kind": "runtime", "optional": False},
        {"name": "tempfile", "requirement": ">=3", "kind": "development", "optional": True,
         "target": "cfg(unix)"},
    ]


def test_bounded_crates_api_pilot_has_the_same_record_contract():
    versions_url = "https://crates.io/api/v1/crates/demo"
    dependencies_url = "https://crates.io/api/v1/crates/demo/2.0.0/dependencies"
    record = crates_api_package({
        "crate": {"name": "demo", "default_version": "2.0.0"},
        "versions": [
            {"num": "2.0.0", "created_at": "2024-01-01T00:00:00Z"},
            {"num": "1.0.0", "created_at": "2020-01-01T00:00:00Z"},
        ],
    }, {"dependencies": [{
        "crate_id": "serde", "req": "^1", "kind": "normal", "optional": False,
        "target": None, "explicit_name": "serde_alias",
    }]}, versions_url, dependencies_url, OBSERVED)
    validate(record)
    assert record["first_version"]["version"] == "1.0.0"
    assert record["last_version"]["version"] == record["dependency_version"] == "2.0.0"
    assert record["dependencies"] == [
        {"name": "serde", "requirement": "^1", "kind": "runtime", "optional": False}]


def test_dictionary_foreign_key_handles_scoped_names_and_remote_reader_shape(tmp_path):
    record = npm_package({
        "name": "@scope/demo", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
        "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
    }, "https://registry.npmjs.org/@scope%2Fdemo", OBSERVED)
    assert publish_package_records(tmp_path, [record]) == 1
    relative = package_record_path("npm", "@scope/demo")
    assert "/@scope/demo" not in relative
    assert json.loads((tmp_path / relative).read_text()) == record
    assert Dataset(tmp_path).get_package("npm", "@scope/demo") == record
    assert Dataset(tmp_path).get_package("pypi", "@scope/demo") is None
    assert Dataset(tmp_path).get_package("../private", "demo") is None
    with pytest.raises(ValueError, match="invalid package ecosystem"):
        package_record_path("../private", "demo")


def test_pypi_collection_preserves_the_provider_foreign_key():
    def equivalent(_url):
        return {"info": {"name": "Some_Project", "version": "1.0"}, "releases": {
            "1.0": [{"upload_time_iso_8601": "2020-01-01T00:00:00Z"}],
        }}

    record, requests = collect_http_package(
        "pypi", "some-project", equivalent, OBSERVED
    )
    assert requests == 1
    assert record["package"] == "some-project"

    with pytest.raises(ValueError, match="does not match provider"):
        collect_http_package(
            "pypi", "different", equivalent, OBSERVED
        )


def test_queue_checkpoints_success_and_retries_only_failure(tmp_path):
    calls = []

    def fetch(url):
        calls.append(url)
        name = url.rsplit("/", 1)[-1]
        if name == "broken":
            raise TimeoutError("fixture timeout")
        return {"name": name, "time": {"1.0.0": "2020-01-01T00:00:00Z"},
                "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}}}

    state = tmp_path / "state.json"
    first_clock = iter([10.0, 11.25])
    first = run_http_queue(
        "npm", ["good", "broken"], state, tmp_path, fetch, OBSERVED, 2,
        clock=lambda: next(first_clock),
    )
    assert first == {
        "ecosystem": "npm", "queue_digest": queue_digest("npm", ["good", "broken"]),
        "catalog_packages": 2, "processed": 2, "succeeded": 1, "run_failures": 1,
        "requests": 2, "dated_records": 1, "dependency_edges": 0,
        "final_429_failures": 0, "timeout_failures": 1, "elapsed_seconds": 1.25,
        "cycle": 1, "attempted": 2, "cycle_complete": True,
        "completed": 1, "pending": 1, "failures": 1, "complete": False,
    }
    assert Dataset(tmp_path).get_package("npm", "good") is not None
    calls.clear()
    second_clock = iter([20.0, 21.0])
    second = run_http_queue(
        "npm", ["broken", "good"], state, tmp_path, fetch, OBSERVED, 2,
        clock=lambda: next(second_clock),
    )
    assert second["processed"] == 1 and calls == ["https://registry.npmjs.org/broken"]
    with pytest.raises(ValueError, match="queue changed"):
        run_http_queue("npm", ["good", "new"], state, tmp_path, fetch, OBSERVED, 2)


def test_scheduled_queue_rotates_past_failure_reconciles_and_refreshes(tmp_path):
    calls = []

    def fetch(url):
        name = url.rsplit("/", 1)[-1]
        calls.append(name)
        if name == "a-broken":
            raise TimeoutError("fixture timeout")
        return {"name": name, "time": {"1.0.0": "2020-01-01T00:00:00Z"},
                "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}}}

    state = tmp_path / "state.json"
    run_http_queue("npm", ["a-broken", "b-good"], state, tmp_path, fetch, OBSERVED, 1)
    run_http_queue("npm", ["a-broken", "b-good"], state, tmp_path, fetch, OBSERVED, 1)
    assert calls == ["a-broken", "b-good"]

    calls.clear()
    report = run_http_queue(
        "npm", ["b-good", "c-new"], state, tmp_path, fetch, OBSERVED, 2,
        reconcile_queue=True, refresh_complete=True,
    )
    assert calls == ["c-new"]
    assert report["complete"] is True and report["completed"] == 2

    calls.clear()
    next_cycle = run_http_queue(
        "npm", ["b-good", "c-new"], state, tmp_path, fetch, OBSERVED, 1,
        reconcile_queue=True, refresh_complete=True,
    )
    assert calls == ["b-good"]
    assert next_cycle["cycle"] == 2 and next_cycle["complete"] is False


def test_scheduled_queue_starts_next_cycle_after_failures(tmp_path):
    calls = []

    def fetch(url):
        name = url.rsplit("/", 1)[-1]
        calls.append(name)
        if name == "a-missing":
            raise TimeoutError("fixture timeout")
        return {"name": name, "time": {"1.0.0": "2020-01-01T00:00:00Z"},
                "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}}}

    state = tmp_path / "state.json"
    first = run_http_queue(
        "npm", ["a-missing", "b-good"], state, tmp_path, fetch, OBSERVED, 2,
        refresh_complete=True,
    )
    assert first["cycle_complete"] is True
    assert first["complete"] is False

    second = run_http_queue(
        "npm", ["a-missing", "b-good"], state, tmp_path, fetch, OBSERVED, 1,
        refresh_complete=True,
    )
    third = run_http_queue(
        "npm", ["a-missing", "b-good"], state, tmp_path, fetch, OBSERVED, 1,
        refresh_complete=True,
    )
    assert calls == ["a-missing", "b-good", "a-missing", "b-good"]
    assert second["cycle"] == third["cycle"] == 2
    assert third["cycle_complete"] is True
    assert third["completed"] == 1 and third["failures"] == 1


def test_provider_catalog_and_pruning_follow_dictionary_foreign_keys(tmp_path):
    executable = tmp_path / "data/executables/de/demo.json"
    executable.parent.mkdir(parents=True)
    executable.write_text(json.dumps({
        "command": "demo",
        "providers": [
            {"ecosystem": "npm", "package": "demo"},
            {"ecosystem": "npm", "package": "demo"},
            {"ecosystem": "pypi", "package": "demo-py"},
            {"ecosystem": "go", "package": "example.test/demo"},
        ],
    }))
    assert provider_package_catalog(tmp_path, ["npm", "pypi", "rubygems"]) == {
        "npm": ["demo"], "pypi": ["demo-py"], "rubygems": [],
    }

    keep = npm_package({
        "name": "demo", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
        "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
    }, "https://registry.npmjs.org/demo", OBSERVED)
    stale = npm_package({
        "name": "stale", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
        "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
    }, "https://registry.npmjs.org/stale", OBSERVED)
    publish_package_records(tmp_path, [keep, stale])
    assert prune_package_records(tmp_path, "npm", ["demo"]) == 1
    assert Dataset(tmp_path).get_package("npm", "demo") == keep
    assert Dataset(tmp_path).get_package("npm", "stale") is None
    with pytest.raises(ValueError, match="refusing to prune"):
        prune_package_records(tmp_path, "npm", [])


def test_provider_catalog_prioritizes_collisions_then_command_coverage(tmp_path):
    records = {
        "collision": [
            {"ecosystem": "npm", "package": "collision-npm"},
            {"ecosystem": "pypi", "package": "collision-py"},
        ],
        "wide-a": [{"ecosystem": "npm", "package": "wide"}],
        "wide-b": [{"ecosystem": "npm", "package": "wide"}],
        "solo": [{"ecosystem": "npm", "package": "aaa-solo"}],
    }
    for command, providers in records.items():
        path = tmp_path / "data/executables" / command[:2] / f"{command}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"command": command, "providers": providers}))

    assert provider_package_catalog(tmp_path, ["npm", "pypi"]) == {
        "npm": ["collision-npm", "wide", "aaa-solo"],
        "pypi": ["collision-py"],
    }


def test_provider_catalog_does_not_treat_duplicate_routes_as_collisions(tmp_path):
    records = {
        "duplicate-route": [
            {"ecosystem": "npm", "package": "z-duplicate"},
            {"ecosystem": "npm", "package": "z-duplicate"},
        ],
        "wide-a": [{"ecosystem": "npm", "package": "wide"}],
        "wide-b": [{"ecosystem": "npm", "package": "wide"}],
    }
    for command, providers in records.items():
        path = tmp_path / "data/executables" / command[:2] / f"{command}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"command": command, "providers": providers}))

    assert provider_package_catalog(tmp_path, ["npm"]) == {
        "npm": ["wide", "z-duplicate"],
    }


def test_queue_uses_supplied_priority_order_and_resumes_at_first_unvisited(tmp_path):
    calls = []

    def fetch(url):
        name = url.rsplit("/", 1)[-1]
        calls.append(name)
        return {"name": name, "time": {"1.0.0": "2020-01-01T00:00:00Z"},
                "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}}}

    state = tmp_path / "state.json"
    run_http_queue("npm", ["priority", "alphabetical"], state, tmp_path,
                   fetch, OBSERVED, 1)
    run_http_queue("npm", ["priority", "alphabetical"], state, tmp_path,
                   fetch, OBSERVED, 1)

    assert calls == ["priority", "alphabetical"]


@pytest.mark.parametrize("fail_first", [False, True])
def test_queue_reorder_resets_cursor_to_new_priority(tmp_path, fail_first):
    calls = []

    def fetch(url):
        name = url.rsplit("/", 1)[-1]
        calls.append(name)
        if fail_first and name == "a":
            raise TimeoutError("fixture timeout")
        return {"name": name, "time": {"1.0.0": "2020-01-01T00:00:00Z"},
                "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}}}

    state = tmp_path / "state.json"
    run_http_queue("npm", ["a", "b", "c"], state, tmp_path,
                   fetch, OBSERVED, 1)
    run_http_queue("npm", ["c", "b", "a"], state, tmp_path,
                   fetch, OBSERVED, 1)

    assert calls == ["a", "c"]


def test_unknown_dates_and_dependencies_are_not_invented():
    record = pypi_package({"info": {"name": "empty", "version": "1", "requires_dist": None},
                           "releases": {"1": []}},
                          "https://pypi.org/pypi/empty/json", OBSERVED)
    validate(record)
    assert record["first_version"] is None and record["last_version"] is None
    assert record["dependency_version"] == "1"
    assert record["dependency_status"] == "unavailable" and record["dependencies"] == []
