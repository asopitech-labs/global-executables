import gzip
import importlib.util
import io
import json
import tarfile
import urllib.error
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from global_executables.bulk_package_metadata import (
    ingest_crates_dump,
    ingest_rubygems_dump,
    rubygems_changed_checksums,
    rubygems_compact_checksums,
    rubygems_compact_info_record,
)


OBSERVED = "2026-12-12T00:00:00Z"
ROOT = Path(__file__).parents[1]
SCRIPT = Path(__file__).parents[1] / "tools/package_metadata_bulk.py"
SPEC = importlib.util.spec_from_file_location("package_metadata_bulk", SCRIPT)
assert SPEC and SPEC.loader
bulk_cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bulk_cli)


def _validate(record):
    schema = json.loads((ROOT / "schema/package-metadata.schema.json").read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(record)


def _tar(path, files, mode="w:gz"):
    with tarfile.open(path, mode=mode) as archive:
        for name, body in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(body)
            archive.addfile(info, io.BytesIO(body))


def _json_response(value):
    return io.BytesIO(json.dumps(value).encode())


def test_metacpan_scroll_retries_transient_server_error(monkeypatch):
    responses = [
        _json_response({"hits": {"total": {"value": 1}}}),
        _json_response({
            "_scroll_id": "scroll-1",
            "hits": {
                "total": {"value": 1},
                "hits": [{"_source": {"distribution": "Demo", "version": "1.0"}}],
            },
        }),
        urllib.error.HTTPError(
            "https://fastapi.metacpan.org/v1/_search/scroll?scroll=5m",
            500,
            "Internal Server Error",
            {},
            None,
        ),
        _json_response({
            "_scroll_id": "scroll-2",
            "hits": {"total": {"value": 1}, "hits": []},
        }),
    ]
    calls = []
    sleeps = []

    def fake_urlopen(request, timeout=None):
        calls.append((request.full_url, json.loads(request.data), timeout))
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(bulk_cli.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(bulk_cli.time, "sleep", sleeps.append)

    releases, report = bulk_cli._metacpan_releases()

    assert releases == [{"distribution": "Demo", "version": "1.0"}]
    assert report["requests"] == 3
    assert [url for url, _payload, _timeout in calls][-2:] == [
        "https://fastapi.metacpan.org/v1/_search/scroll?scroll=5m",
        "https://fastapi.metacpan.org/v1/_search/scroll?scroll=5m",
    ]
    assert [payload for _url, payload, _timeout in calls][-2:] == [
        {"scroll_id": "scroll-1"},
        {"scroll_id": "scroll-1"},
    ]
    assert all(timeout == 300 for _url, _payload, timeout in calls)
    assert sleeps == [2.0]


def test_bulk_download_retries_transient_server_error(tmp_path, monkeypatch):
    output = tmp_path / "index.tar.gz"
    responses = [
        urllib.error.HTTPError(
            "https://hackage.example/index.tar.gz",
            503,
            "Service Unavailable",
            {},
            None,
        ),
        io.BytesIO(b"archive"),
    ]
    sleeps = []

    def fake_urlopen(_request, timeout=None):
        assert timeout == 300
        response = responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(bulk_cli.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(bulk_cli.time, "sleep", sleeps.append)

    report = bulk_cli._download("https://hackage.example/index.tar.gz", output)

    assert output.read_bytes() == b"archive"
    assert report["bytes"] == len(b"archive")
    assert sleeps == [2.0]


@pytest.mark.parametrize(("status", "expected_attempts", "expected_sleeps"), [
    (500, 3, [2.0, 4.0]),
    (404, 1, []),
])
def test_http_retry_is_bounded_and_rejects_permanent_errors(
        monkeypatch, status, expected_attempts, expected_sleeps):
    attempts = []
    sleeps = []

    def fake_urlopen(request, timeout=None):
        attempts.append((request.full_url, timeout))
        raise urllib.error.HTTPError(
            request.full_url, status, "request failed", {}, None)

    monkeypatch.setattr(bulk_cli.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(bulk_cli.time, "sleep", sleeps.append)
    request = bulk_cli.urllib.request.Request("https://example.test/data")

    with pytest.raises(urllib.error.HTTPError):
        bulk_cli._urlopen_with_retry(request)

    assert len(attempts) == expected_attempts
    assert sleeps == expected_sleeps


def test_crates_bulk_dump_prefers_stable_semver_and_keeps_dependency_fields(tmp_path):
    archive = tmp_path / "crates.tar.gz"
    _tar(archive, {
        "dump/data/crates.csv": b"id,name\n1,demo\n2,runtime\n3,builder\n",
        "dump/data/versions.csv": (
            b"id,crate_id,num,created_at,yanked\n"
            b"10,1,1.0.0,2020-01-01 00:00:00+00,f\n"
            b"11,1,1.9.0,2024-01-01 00:00:00+00,f\n"
            b"12,1,2.0.0-beta.1,2025-01-01 00:00:00+00,f\n"
            b"13,1,3.0.0,2026-01-01 00:00:00+00,t\n"
            b"20,2,1.0.0,2019-01-01 00:00:00+00,f\n"
            b"30,3,1.0.0,2019-01-01 00:00:00+00,f\n"
        ),
        "dump/data/dependencies.csv": (
            b"crate_id,explicit_name,kind,optional,req,target,version_id\n"
            b"2,runtime-alias,0,f,^1,,11\n"
            b"3,,2,t,>=1,cfg(unix),11\n"
            b"2,,0,f,^2,,12\n"
        ),
    })
    records = []

    report = ingest_crates_dump(
        archive, "https://static.crates.io/db-dump.tar.gz", OBSERVED,
        record_sink=records.append,
    )

    demo = next(record for record in records if record["package"] == "demo")
    _validate(demo)
    assert demo["first_version"]["version"] == "1.0.0"
    assert demo["last_version"]["version"] == "3.0.0"
    assert demo["dependency_version"] == "1.9.0"
    assert demo["dependencies"] == [
        {"name": "builder", "requirement": ">=1", "kind": "build",
         "optional": True, "target": "cfg(unix)"},
        {"name": "runtime", "requirement": "^1", "kind": "runtime",
         "optional": False},
    ]
    assert report["records"] == 3
    assert report["dependency_edges"] == 2


def test_rubygems_dump_unions_platform_dependencies_and_preserves_scope(tmp_path):
    sql = """\
COPY public.dependencies (id, requirements, rubygem_id, version_id, scope, unresolved_name) FROM stdin;
1\t>= 3\t2\t11\truntime\t\\N
2\t~> 4\t3\t12\tdevelopment\t\\N
\\.
COPY public.rubygems (id, name, indexed) FROM stdin;
1\tdemo\tt
2\track\tt
3\trspec\tt
\\.
COPY public.versions (id, number, canonical_number, rubygem_id, created_at, indexed, prerelease, latest, yanked_at, platform, gem_platform) FROM stdin;
10\t1.0\t1.0\t1\t2020-01-01 00:00:00\tt\tf\tf\t\\N\truby\truby
11\t2.0\t2.0\t1\t2024-01-01 00:00:00\tt\tf\tt\t\\N\truby\truby
12\t2.0\t2.0\t1\t2024-01-01 00:00:01\tt\tf\tt\t\\N\tx86_64-linux\tx86_64-linux
13\t3.0.pre\t3.0.pre\t1\t2025-01-01 00:00:00\tt\tt\tf\t\\N\truby\truby
\\.
""".encode()
    compressed = gzip.compress(sql)
    archive = tmp_path / "rubygems.tar"
    _tar(archive, {"public_postgresql/databases/PostgreSQL.sql.gz": compressed}, mode="w")
    records = []

    report = ingest_rubygems_dump(
        archive, "https://example.test/public_postgresql.tar", OBSERVED,
        record_sink=records.append,
    )

    assert len(records) == 1
    record = records[0]
    _validate(record)
    assert record["package"] == "demo"
    assert record["first_version"]["version"] == "1.0"
    assert record["last_version"]["version"] == "3.0.pre"
    assert record["dependency_version"] == "2.0"
    assert {(item["name"], item["kind"]) for item in record["dependencies"]} == {
        ("rack", "runtime"), ("rspec", "development")}
    assert report["platform_union_records"] == 1
    assert report["dependency_edges"] == 2


def test_rubygems_compact_index_detects_latest_checksum_and_yank():
    previous = rubygems_compact_checksums(
        "created_at: before\n---\ndemo 1.0 aaa\nremoved 1.0 bbb\n")
    current = rubygems_compact_checksums(
        "created_at: now\n---\ndemo 1.0 aaa\ndemo 1.1 ccc\nremoved -1.0 ddd\n")

    assert current == {"demo": "ccc"}
    assert rubygems_changed_checksums(previous, current) == ["demo", "removed"]


def test_rubygems_compact_plan_reports_removal_without_fetching_missing_info(tmp_path):
    versions = tmp_path / "versions"
    previous = tmp_path / "previous.json"
    state = tmp_path / "state.json"
    changed = tmp_path / "changed.txt"
    removed = tmp_path / "removed.txt"
    report = tmp_path / "report.json"
    versions.write_text("created_at: now\n---\ndemo 1.1 ccc\n", encoding="utf-8")
    previous.write_text(json.dumps({"demo": "aaa", "gone": "bbb"}), encoding="utf-8")

    bulk_cli.main([
        "rubygems-compact-plan",
        "--versions", str(versions),
        "--previous-state", str(previous),
        "--state", str(state),
        "--changed", str(changed),
        "--removed", str(removed),
        "--report", str(report),
    ])

    assert changed.read_text(encoding="utf-8") == "demo\n"
    assert removed.read_text(encoding="utf-8") == "gone\n"
    assert json.loads(state.read_text(encoding="utf-8")) == {"demo": "ccc"}
    assert json.loads(report.read_text(encoding="utf-8"))["removed_gems"] == 1


def test_rubygems_compact_info_uses_latest_stable_and_unions_platforms():
    body = """\
---
1.0 rack:>= 2|checksum:a,created_at:2020-01-01T00:00:00Z
2.0-x86_64-linux native:~> 1|checksum:b,created_at:2024-01-01T00:00:00Z
2.0 rack:>= 3&< 4|checksum:c,created_at:2024-01-01T00:00:01Z
3.0.pre edge:>= 1|checksum:d,created_at:2025-01-01T00:00:00Z
"""

    record = rubygems_compact_info_record(
        "demo", body, "https://rubygems.org/info/demo", OBSERVED)

    _validate(record)
    assert record["dependency_version"] == "2.0"
    assert record["last_version"]["version"] == "3.0.pre"
    assert record["dependencies"] == [
        {"name": "native", "requirement": "~> 1", "kind": "runtime", "optional": False},
        {"name": "rack", "requirement": ">= 3, < 4", "kind": "runtime", "optional": False},
    ]


def test_rubygems_compact_run_reports_failure_and_exits_nonzero(tmp_path, monkeypatch):
    packages = tmp_path / "packages.txt"
    report_path = tmp_path / "report.json"
    packages.write_text("broken\n", encoding="utf-8")
    monkeypatch.setattr(bulk_cli, "fetch", lambda _url: (b"invalid", {}))

    with pytest.raises(SystemExit) as exit_info:
        bulk_cli.main([
            "rubygems-compact-run",
            "--packages", str(packages),
            "--root", str(tmp_path / "dictionary"),
            "--collected-at", OBSERVED,
            "--report", str(report_path),
        ])

    assert exit_info.value.code == 1
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["succeeded"] == 0
    assert report["failures"] == 1
    assert report["failed_packages"][0]["package"] == "broken"
