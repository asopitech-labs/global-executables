import gzip
import importlib.util
import json
import threading
import time
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from global_executables.package_metadata import (
    CRATES_DUMP,
    GO_INDEX_URL,
    collect_http_package,
    crates_api_package,
    crates_dump_records,
    go_mod_dependencies,
    go_module_package,
    load_go_index_history,
    npm_change_page,
    npm_package,
    nuget_registration_package,
    package_record_path,
    packagist_package,
    provider_package_catalog,
    provider_package_catalog_details,
    provider_package_versions,
    prune_package_records,
    publish_package_records,
    pypi_package,
    pypi_project_names,
    queue_digest,
    refresh_go_index,
    rubygems_package,
    run_go_mod_pilot,
    run_http_queue,
    run_npm_replication,
)
from global_executables.search import Dataset

ROOT = Path(__file__).parents[1]
OBSERVED = "2026-12-11T08:00:00Z"
CRAWL_SCRIPT = ROOT / "tools/package_metadata_crawl.py"
CRAWL_SPEC = importlib.util.spec_from_file_location("package_metadata_crawl", CRAWL_SCRIPT)
assert CRAWL_SPEC and CRAWL_SPEC.loader
crawl_cli = importlib.util.module_from_spec(CRAWL_SPEC)
CRAWL_SPEC.loader.exec_module(crawl_cli)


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


def test_pypi_simple_json_defines_the_live_catalog_and_rejects_bad_entries():
    assert pypi_project_names({"projects": [
        {"name": "Alpha", "_last-serial": 1}, {"name": "beta"},
    ]}) == ["Alpha", "beta"]
    with pytest.raises(ValueError, match="without a name"):
        pypi_project_names({"projects": [{"name": "alpha"}, {}]})
    with pytest.raises(ValueError, match="duplicate"):
        pypi_project_names({"projects": [{"name": "alpha"}, {"name": "alpha"}]})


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
    assert record["first_version"] == {
        "version": "1.0.0", "published_at": "2019-01-01T00:00:00Z",
        "source_url": url,
    }
    assert record["last_version"]["version"] == record["dependency_version"] == "2.0.0"
    assert {(item["name"], item["kind"], item["optional"]) for item in record["dependencies"]} == {
        ("alpha", "optional", True), ("native", "optional", True),
        ("host", "peer", True), ("test-only", "development", False),
    }


def test_npm_change_page_keeps_ids_and_opaque_sequence_without_embedded_docs():
    entries, sequence, pending = npm_change_page({
        "results": [
            {"seq": 11, "id": "alpha", "changes": [{"rev": "1-a"}]},
            {"seq": 12, "id": "gone", "deleted": True},
            {"seq": 13, "id": "_design/app"},
        ],
        "last_seq": "13-g1AAAA",
        "pending": 7,
    })

    assert entries == [
        {"package": "alpha", "deleted": False},
        {"package": "gone", "deleted": True},
    ]
    assert sequence == "13-g1AAAA" and pending == 7


def test_npm_replication_seeds_priority_before_following_changes(tmp_path):
    calls = []

    def packument(name):
        return {
            "name": name,
            "time": {
                "created": "2019-01-01T00:00:00Z",
                "1.0.0": "2020-01-01T00:00:00Z",
            },
            "dist-tags": {"latest": "1.0.0"},
            "versions": {"1.0.0": {"dependencies": {"dep": "^1"}}},
        }

    def fetch(url):
        calls.append(url)
        if url == "https://replicate.npmjs.com/":
            return {"doc_count": 4_700_000, "update_seq": 120}
        if "/_changes?" in url:
            return {
                "results": [
                    {"seq": 101, "id": "changed"},
                    {"seq": 102, "id": "gone", "deleted": True},
                ],
                "last_seq": 102,
                "pending": 18,
            }
        return packument(url.rsplit("/", 1)[-1])

    stale = npm_package(
        packument("gone"), "https://registry.npmjs.org/gone", OBSERVED
    )
    publish_package_records(tmp_path, [stale])
    state = tmp_path / "state.json"
    first = run_npm_replication(
        ["priority-a", "priority-b"], state, tmp_path, fetch, OBSERVED,
        priority_budget=1, change_budget=10, workers=2, initial_sequence=100,
        clock=iter([10.0, 11.0]).__next__,
    )
    assert first["priority_attempted"] == 1
    assert first["feed_requests"] == 0
    assert not any("_changes" in url for url in calls)

    calls.clear()
    second = run_npm_replication(
        ["priority-a", "priority-b"], state, tmp_path, fetch, OBSERVED,
        priority_budget=1, change_budget=10, workers=2, initial_sequence=100,
        clock=iter([20.0, 21.0]).__next__,
    )
    assert second["priority_attempted"] == second["priority_packages"] == 2
    assert second["feed_requests"] == 1 and second["since"] == 102
    assert second["changes_received"] == 2 and second["change_processed"] == 2
    assert second["removed_records"] == 1
    assert Dataset(tmp_path).get_package("npm", "changed")["dependency_version"] == "1.0.0"
    assert Dataset(tmp_path).get_package("npm", "gone") is None
    assert json.loads(state.read_text())["pending_changes"] == []


def test_npm_replication_retains_failed_change_after_advancing_feed(tmp_path):
    failed = True

    def fetch(url):
        nonlocal failed
        if url == "https://replicate.npmjs.com/":
            return {"doc_count": 4_700_000, "update_seq": 201}
        if "/_changes?" in url:
            return {
                "results": [{"seq": 201, "id": "flaky"}],
                "last_seq": 201,
                "pending": 0,
            }
        if failed:
            failed = False
            raise TimeoutError("fixture timeout")
        return {
            "name": "flaky",
            "time": {"created": "2020-01-01T00:00:00Z",
                     "1.0.0": "2020-01-01T00:00:01Z"},
            "dist-tags": {"latest": "1.0.0"},
            "versions": {"1.0.0": {}},
        }

    state = tmp_path / "state.json"
    report = run_npm_replication(
        [], state, tmp_path, fetch, OBSERVED,
        priority_budget=0, change_budget=1, initial_sequence=200,
        clock=iter([1.0, 2.0]).__next__,
    )
    assert report["since"] == 201 and report["pending_changes"] == 1
    assert json.loads(state.read_text())["pending_changes"] == [
        {"package": "flaky", "deleted": False}
    ]

    report = run_npm_replication(
        [], state, tmp_path, fetch, OBSERVED,
        priority_budget=0, change_budget=1, initial_sequence=200,
        clock=iter([3.0, 4.0]).__next__,
    )
    assert report["pending_changes"] == 0
    assert Dataset(tmp_path).get_package("npm", "flaky") is not None


def test_go_module_uses_proxy_times_and_selected_mod_requirements():
    mod_url = "https://proxy.golang.org/cached-only/example.com/demo/@v/v1.2.0.mod"
    record = go_module_package(
        "example.com/demo",
        {"first": {"version": "v1.0.0", "timestamp": "2020-01-01T00:00:00Z"},
         "last": {"version": "v1.2.0", "timestamp": "2024-01-01T00:00:00Z"}},
        """module example.com/demo

require example.com/direct v1.2.3
require (
    example.com/indirect v0.4.0 // indirect
    `example.com/raw` "v2.0.0"
)
replace example.com/direct => example.com/fork v1.2.4
exclude example.com/indirect v0.3.0
""",
        mod_url, OBSERVED,
    )

    validate(record)
    assert record["first_version"] == {
        "version": "v1.0.0", "published_at": "2020-01-01T00:00:00Z",
        "source_url": GO_INDEX_URL,
    }
    assert record["last_version"]["version"] == record["dependency_version"] == "v1.2.0"
    assert record["dependencies"] == [
        {"name": "example.com/direct", "requirement": "v1.2.3",
         "kind": "runtime", "optional": False},
        {"name": "example.com/indirect", "requirement": "v0.4.0",
         "kind": "runtime", "optional": False},
        {"name": "example.com/raw", "requirement": "v2.0.0",
         "kind": "runtime", "optional": False},
    ]


def test_packagist_expands_minified_versions_and_uses_registry_publication_time():
    url = "https://repo.packagist.org/p2/acme/demo.json"
    record = packagist_package({
        "minified": "composer/2.0",
        "packages": {"acme/demo": [
            {
                "name": "acme/demo", "version": "2.0.0",
                "version_normalized": "2.0.0.0",
                "time": "2024-01-01T00:00:00+00:00",
                "published-time": "2024-01-01T00:05:00+00:00",
                "require": {"php": "^8.2", "acme/runtime": "^2"},
                "require-dev": {"phpunit/phpunit": "^11"},
            },
            {
                "version": "1.0.0", "version_normalized": "1.0.0.0",
                "time": "2020-01-01T00:00:00+00:00",
                "published-time": "2020-01-01T00:03:00+00:00",
                "require-dev": "__unset",
            },
        ]},
    }, "acme/demo", url, OBSERVED)

    validate(record)
    assert record["first_version"] == {
        "version": "1.0.0", "published_at": "2020-01-01T00:03:00Z", "source_url": url,
    }
    assert record["last_version"]["version"] == record["dependency_version"] == "2.0.0"
    assert record["dependencies"] == [
        {"name": "acme/runtime", "requirement": "^2", "kind": "runtime", "optional": False},
        {"name": "php", "requirement": "^8.2", "kind": "runtime", "optional": False},
        {"name": "phpunit/phpunit", "requirement": "^11", "kind": "development",
         "optional": False},
    ]


def test_nuget_registration_selects_highest_stable_and_unions_target_dependencies():
    url = "https://api.nuget.org/v3/registration5-gz-semver2/acme.tool/index.json"
    page_url = url + "#page"
    pages = {
        page_url: {"items": [
            {"catalogEntry": {
                "@id": "https://api.nuget.org/v3/catalog0/acme.tool.1.0.0.json",
                "id": "Acme.Tool", "version": "1.0.0", "listed": True,
                "published": "2020-01-01T00:00:00Z",
            }},
            {"catalogEntry": {
                "@id": "https://api.nuget.org/v3/catalog0/acme.tool.2.0.0-beta.1.json",
                "id": "Acme.Tool", "version": "2.0.0-beta.1", "listed": True,
                "published": "2024-02-01T00:00:00Z",
            }},
            {"catalogEntry": {
                "@id": "https://api.nuget.org/v3/catalog0/acme.tool.1.5.0.json",
                "id": "Acme.Tool", "version": "1.5.0", "listed": True,
                "published": "2024-01-01T00:00:00Z",
                "dependencyGroups": [
                    {"targetFramework": "net8.0", "dependencies": [
                        {"id": "Runtime", "range": "[2.0.0, )"},
                    ]},
                    {"targetFramework": "netstandard2.0", "dependencies": [
                        {"id": "Runtime", "range": "[1.0.0, )"},
                    ]},
                ],
            }},
        ]},
    }
    record = nuget_registration_package(
        {"items": [{"@id": page_url}]}, "Acme.Tool", url, OBSERVED,
        lambda request_url: pages[request_url],
    )

    validate(record)
    assert record["first_version"]["version"] == "1.0.0"
    assert record["last_version"]["version"] == "2.0.0-beta.1"
    assert record["dependency_version"] == "1.5.0"
    assert record["dependencies"] == [
        {"name": "Runtime", "requirement": "[1.0.0, )", "kind": "runtime",
         "optional": False, "target": "netstandard2.0"},
        {"name": "Runtime", "requirement": "[2.0.0, )", "kind": "runtime",
         "optional": False, "target": "net8.0"},
    ]


def test_nuget_does_not_turn_unlisting_sentinel_into_partial_history_dates():
    url = "https://api.nuget.org/v3/registration5-gz-semver2/acme.tool/index.json"
    record = nuget_registration_package({"items": [{"items": [
        {"catalogEntry": {"id": "Acme.Tool", "version": "1.0.0", "listed": False,
                          "published": "1900-01-01T00:00:00Z"}},
        {"catalogEntry": {"id": "Acme.Tool", "version": "2.0.0", "listed": True,
                          "published": "2024-01-01T00:00:00Z"}},
    ]}]}, "Acme.Tool", url, OBSERVED, lambda _url: None)

    validate(record)
    assert record["first_version"] is None and record["last_version"] is None
    assert record["dependency_version"] == "2.0.0"
    assert record["dependency_status"] == "known"


def test_measured_fetcher_decodes_nuget_registration_gzip(monkeypatch):
    transfer = {"attempts": 1, "response_statuses": [200], "downloaded_bytes": 17}
    monkeypatch.setattr(
        crawl_cli, "fetch",
        lambda _url, headers=None: (gzip.compress(b'{"items": []}'), transfer),
    )

    measured = crawl_cli.MeasuredFetcher("nuget")
    assert measured.json("https://api.nuget.org/registration") == {"items": []}
    assert measured.report() == {
        "logical_http_requests": 1, "network_attempts": 1, "http_429_responses": 0,
        "downloaded_bytes": 17,
    }


def test_packagist_fetcher_requires_and_sends_contact(monkeypatch):
    monkeypatch.delenv("REGISTRY_CONTACT", raising=False)
    with pytest.raises(ValueError, match="REGISTRY_CONTACT"):
        crawl_cli.MeasuredFetcher("packagist")

    seen = {}
    monkeypatch.setenv("REGISTRY_CONTACT", "registry@example.test")

    def fake_fetch(_url, headers=None):
        seen.update(headers or {})
        return b"{}", {"attempts": 1, "response_statuses": [200]}

    monkeypatch.setattr(crawl_cli, "fetch", fake_fetch)
    assert crawl_cli.MeasuredFetcher("packagist").json("https://repo.packagist.org/p2/x/y.json") == {}
    assert "mailto=registry@example.test" in seen["User-Agent"]


def test_pypi_fetcher_requests_the_simple_json_media_type(monkeypatch):
    seen = {}

    def fake_fetch(_url, headers=None):
        seen.update(headers or {})
        return b'{"projects": []}', {"attempts": 1, "response_statuses": [200]}

    monkeypatch.setattr(crawl_cli, "fetch", fake_fetch)
    assert crawl_cli.MeasuredFetcher("pypi").json("https://pypi.org/simple/") == {
        "projects": []
    }
    assert seen["Accept"] == "application/vnd.pypi.simple.v1+json"
    assert seen["Accept-Encoding"] == "gzip"

    seen.clear()
    crawl_cli.MeasuredFetcher("pypi").json("https://pypi.org/pypi/demo/json")
    assert "Accept" not in seen
    assert seen["Accept-Encoding"] == "gzip"


def test_npm_fetcher_stops_before_another_request_after_download_cap(monkeypatch):
    calls = 0
    monkeypatch.setenv("NPM_MAX_DOWNLOADED_BYTES", "2")

    def fake_fetch(_url, headers=None):
        nonlocal calls
        calls += 1
        return b"{}", {"attempts": 1, "response_statuses": [200], "downloaded_bytes": 2}

    monkeypatch.setattr(crawl_cli, "fetch", fake_fetch)
    measured = crawl_cli.MeasuredFetcher("npm")
    assert measured.json("https://registry.npmjs.org/one") == {}
    with pytest.raises(ValueError, match="download budget reached"):
        measured.json("https://registry.npmjs.org/two")
    assert calls == 1


def test_go_mod_parser_rejects_incomplete_require_blocks():
    with pytest.raises(ValueError, match="not closed"):
        go_mod_dependencies("require (\nexample.com/demo v1.0.0\n")


def test_go_collection_escapes_module_path_and_fetches_only_selected_mod():
    base = "https://proxy.golang.org/cached-only/example.com/!owner/!tool/v2"
    responses = {
        f"{base}/@v/v2.1.0.mod": b"module example.com/Owner/Tool/v2\nrequire example.com/dep v1.0.0\n",
    }
    calls = []

    def fetch(url):
        calls.append(url)
        return responses[url]

    record, requests = collect_http_package(
        "go", "example.com/Owner/Tool/v2", fetch, OBSERVED,
        go_index={"example.com/Owner/Tool/v2": {
            "first": {"version": "v2.0.0", "timestamp": "2020-01-01T00:00:00Z"},
            "last": {"version": "v2.1.0", "timestamp": "2024-01-01T00:00:00Z"},
        }},
    )

    validate(record)
    assert requests == len(calls) == 1
    assert record["first_version"]["version"] == "v2.0.0"
    assert record["last_version"]["version"] == "v2.1.0"


def test_go_index_refresh_resumes_inclusive_boundary_and_filters_targets(tmp_path):
    pages = [
        (
            '{"Path":"example.com/demo","Version":"v1.0.0",'
            '"Timestamp":"2020-01-01T00:00:00Z"}\n'
            '{"Path":"example.com/other","Version":"v1.0.0",'
            '"Timestamp":"2020-01-02T00:00:00Z"}\n'
        ).encode(),
        (
            '{"Path":"example.com/other","Version":"v1.0.0",'
            '"Timestamp":"2020-01-02T00:00:00Z"}\n'
            '{"Path":"example.com/demo","Version":"v1.1.0",'
            '"Timestamp":"2020-01-03T00:00:00Z"}\n'
        ).encode(),
        (
            '{"Path":"example.com/demo","Version":"v1.1.0",'
            '"Timestamp":"2020-01-03T00:00:00Z"}\n'
        ).encode(),
    ]
    calls = []

    def fetch(url):
        calls.append(url)
        return pages[len(calls) - 1]

    state = tmp_path / "go-index.json.gz"
    clock = iter([10.0, 11.5])
    report = refresh_go_index(
        ["example.com/demo"], state, fetch, OBSERVED, page_size=2,
        clock=lambda: next(clock),
    )

    assert report["complete"] is True
    assert report["pages"] == report["requests"] == 3
    assert report["new_entries"] == 3 and report["matched_events"] == 2
    history = load_go_index_history(state, ["example.com/demo"])
    assert history == {"example.com/demo": {
        "first": {"version": "v1.0.0", "timestamp": "2020-01-01T00:00:00Z"},
        "last": {"version": "v1.1.0", "timestamp": "2020-01-03T00:00:00Z"},
    }}
    assert "since=2020-01-02T00%3A00%3A00Z" in calls[1]
    assert "since=2020-01-03T00%3A00%3A00Z" in calls[2]


def test_go_index_catalog_change_preserves_cursor_and_histories(tmp_path):
    state = tmp_path / "go-index.json.gz"
    first_pages = [(
        '{"Path":"example.com/demo","Version":"v1.0.0",'
        '"Timestamp":"2020-01-01T00:00:00Z"}\n'
        '{"Path":"example.com/demo","Version":"v1.1.0",'
        '"Timestamp":"2020-01-02T00:00:00Z"}\n'
        '{"Path":"example.com/retired","Version":"v1.0.0",'
        '"Timestamp":"2020-01-02T00:00:00Z"}\n'
    ).encode()]

    first_report = refresh_go_index(
        ["example.com/demo", "example.com/retired"], state,
        lambda _url: first_pages.pop(0), OBSERVED, page_size=3, max_pages=1,
    )
    assert first_report["complete"] is False
    assert first_report["cursor"] == "2020-01-02T00:00:00Z"

    calls = []
    resumed_pages = [
        (
            '{"Path":"example.com/demo","Version":"v1.1.0",'
            '"Timestamp":"2020-01-02T00:00:00Z"}\n'
            '{"Path":"example.com/retired","Version":"v1.0.0",'
            '"Timestamp":"2020-01-02T00:00:00Z"}\n'
            '{"Path":"example.com/new","Version":"v1.0.0",'
            '"Timestamp":"2020-01-03T00:00:00Z"}\n'
        ).encode(),
        (
            '{"Path":"example.com/new","Version":"v1.0.0",'
            '"Timestamp":"2020-01-03T00:00:00Z"}\n'
        ).encode(),
    ]

    def fetch(url):
        calls.append(url)
        return resumed_pages.pop(0)

    report = refresh_go_index(
        ["example.com/demo", "example.com/new"], state, fetch, OBSERVED,
        page_size=3,
    )

    assert report["catalog_changed"] is True
    assert report["state_reset"] is False
    assert report["complete"] is True
    assert report["histories"] == 3
    assert "since=2020-01-02T00%3A00%3A00Z" in calls[0]
    assert load_go_index_history(
        state, ["example.com/demo", "example.com/new"]
    ) == {
        "example.com/demo": {
            "first": {"version": "v1.0.0", "timestamp": "2020-01-01T00:00:00Z"},
            "last": {"version": "v1.1.0", "timestamp": "2020-01-02T00:00:00Z"},
        },
        "example.com/new": {
            "first": {"version": "v1.0.0", "timestamp": "2020-01-03T00:00:00Z"},
            "last": {"version": "v1.0.0", "timestamp": "2020-01-03T00:00:00Z"},
        },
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
        "throughput_modules_per_second": 1.6, "workers": 1,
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


def test_go_queue_bounds_parallel_mod_fetches_and_serializes_publication(tmp_path):
    packages = [f"example.com/mod-{index}" for index in range(8)]
    histories = {
        package: {
            "first": {"version": "v1.0.0", "timestamp": "2020-01-01T00:00:00Z"},
            "last": {"version": "v1.0.0", "timestamp": "2020-01-01T00:00:00Z"},
        }
        for package in packages
    }
    lock = threading.Lock()
    active = maximum = 0

    def fetch(_url):
        nonlocal active, maximum
        with lock:
            active += 1
            maximum = max(maximum, active)
        time.sleep(0.01)
        with lock:
            active -= 1
        return b"module example.com/demo\n"

    report = run_http_queue(
        "go", packages, tmp_path / "state.json", tmp_path, fetch, OBSERVED, 8,
        go_index=histories, workers=4,
    )

    assert report["succeeded"] == report["requests"] == 8
    assert report["workers"] == 4 and 1 < maximum <= 4
    assert len(list((tmp_path / "data/packages/go").glob("**/*.json"))) == 8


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
    _, details = provider_package_catalog_details(tmp_path, ["npm", "pypi"])
    assert details == {
        "npm": {
            "provider_packages": 3, "collision_packages": 1,
            "collision_claims": 1, "provided_commands": 4,
        },
        "pypi": {
            "provider_packages": 1, "collision_packages": 1,
            "collision_claims": 1, "provided_commands": 1,
        },
    }

    output = tmp_path / "catalogs"
    report = tmp_path / "catalog-report.json"
    crawl_cli.main([
        "catalog", "--root", str(tmp_path), "--output-dir", str(output),
        "--report", str(report),
    ])
    assert (output / "npm-collisions.txt").read_text() == "collision-npm\n"
    assert json.loads(report.read_text())["ecosystems"]["npm"] == details["npm"]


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


def test_go_mod_pilot_uses_dictionary_versions_and_one_request_per_module(tmp_path):
    for index in range(4):
        path = tmp_path / "data/executables" / f"m{index}" / "command.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"providers": [{
            "ecosystem": "go", "package": f"example.com/mod-{index}",
            "version": "v0.9.0", "latest_version": "v1.0.0",
        }]}))
    newer = tmp_path / "data/executables/zz/command.json"
    newer.parent.mkdir(parents=True, exist_ok=True)
    newer.write_text(json.dumps({"providers": [{
        "ecosystem": "go", "package": "example.com/mod-0",
        "version": "v1.10.0", "latest_version": "v1.10.0",
    }]}))
    packages = [f"example.com/mod-{index}" for index in range(4)]
    versions = provider_package_versions(tmp_path, packages)
    calls = []

    def fetch(url):
        calls.append(url)
        return b"module example.com/demo\nrequire example.com/dep v1.2.3\n"

    clock = iter([10.0, 12.0])
    report = run_go_mod_pilot(
        versions, fetch, workers=2, clock=lambda: next(clock),
    )

    assert len(calls) == report["requests"] == report["succeeded"] == 4
    assert sum(url.endswith("/@v/v1.0.0.mod") for url in calls) == 3
    assert sum(url.endswith("/@v/v1.10.0.mod") for url in calls) == 1
    assert report["dependency_edges"] == 4
    assert report["throughput_modules_per_second"] == 2.0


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
