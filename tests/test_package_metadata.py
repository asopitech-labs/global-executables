import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from global_executables.package_metadata import (
    CRATES_DUMP,
    crates_api_package,
    crates_dump_records,
    npm_package,
    package_record_path,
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
        {"name": "serde_alias", "requirement": "^1", "kind": "runtime", "optional": False},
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
        "target": None,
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
    first = run_http_queue("npm", ["good", "broken"], state, tmp_path, fetch, OBSERVED, 2)
    assert first == {
        "ecosystem": "npm", "queue_digest": queue_digest("npm", ["good", "broken"]),
        "catalog_packages": 2, "processed": 2, "succeeded": 1, "requests": 2,
        "completed": 1, "pending": 1, "failures": 1, "complete": False,
    }
    assert Dataset(tmp_path).get_package("npm", "good") is not None
    calls.clear()
    second = run_http_queue("npm", ["broken", "good"], state, tmp_path, fetch, OBSERVED, 2)
    assert second["processed"] == 1 and calls == ["https://registry.npmjs.org/broken"]
    with pytest.raises(ValueError, match="queue changed"):
        run_http_queue("npm", ["good", "new"], state, tmp_path, fetch, OBSERVED, 2)


def test_unknown_dates_and_dependencies_are_not_invented():
    record = pypi_package({"info": {"name": "empty", "version": "1", "requires_dist": None},
                           "releases": {"1": []}},
                          "https://pypi.org/pypi/empty/json", OBSERVED)
    validate(record)
    assert record["first_version"] is None and record["last_version"] is None
    assert record["dependency_version"] == "1"
    assert record["dependency_status"] == "unavailable" and record["dependencies"] == []
