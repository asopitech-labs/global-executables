import gzip
import json
import subprocess
import tarfile
from datetime import datetime, timezone
from io import BytesIO

from global_executables.remaining_package_metadata import (
    cpan_records,
    hex_package,
    hex_package_names,
    ingest_hackage_index,
    ingest_julia_general,
    pub_package,
)


def _varint(value):
    output = bytearray()
    while value >= 0x80:
        output.append((value & 0x7f) | 0x80)
        value >>= 7
    output.append(value)
    return bytes(output)


def _field(number, value):
    if isinstance(value, int):
        return _varint(number << 3) + _varint(value)
    return _varint(number << 3 | 2) + _varint(len(value)) + value


def _message(**fields):
    output = b""
    for number, values in sorted((int(key), value) for key, value in fields.items()):
        for value in values if isinstance(values, list) else [values]:
            output += _field(number, value)
    return output


def _signed(payload):
    return gzip.compress(_message(**{"1": payload, "2": b"signature"}))


def test_pub_uses_release_dates_and_selected_pubspec_dependencies():
    value = {
        "name": "demo",
        "latest": {"version": "2.0.0", "pubspec": {
            "dependencies": {"runtime": "^1.0.0", "sdk_dep": {"sdk": "flutter"}},
            "dev_dependencies": {"test": "any"},
        }},
        "versions": [
            {"version": "1.0.0", "published": "2020-01-01T00:00:00Z"},
            {"version": "2.0.0", "published": "2021-02-03T04:05:06Z"},
        ],
    }

    record = pub_package(value, "https://pub.dev/api/packages/demo", "2026-01-01T00:00:00Z")

    assert record["first_version"]["version"] == "1.0.0"
    assert record["last_version"]["version"] == record["dependency_version"] == "2.0.0"
    assert [(item["name"], item["kind"], item["requirement"])
            for item in record["dependencies"]] == [
        ("runtime", "runtime", "^1.0.0"),
        ("sdk_dep", "runtime", '{"sdk":"flutter"}'),
        ("test", "development", "any"),
    ]


def test_hex_decodes_signed_registry_names_dates_and_dependencies():
    timestamp_1 = _message(**{"1": 1_600_000_000, "2": 0})
    timestamp_2 = _message(**{"1": 1_700_000_000, "2": 123_000_000})
    dependency = _message(**{
        "1": b"dep", "2": b"~> 1.0", "3": 1, "4": b"dep_app", "5": b"hexpm",
    })
    release_1 = _message(**{"1": b"1.0.0", "2": b"checksum", "7": timestamp_1})
    release_2 = _message(**{
        "1": b"2.0.0", "2": b"checksum", "3": dependency, "7": timestamp_2,
    })
    retired = _message(**{"1": 0})
    release_3 = _message(**{
        "1": b"3.0.0", "2": b"checksum", "4": retired,
        "7": _message(**{"1": 1_710_000_000, "2": 0}),
    })
    package_payload = _message(**{
        "1": [release_1, release_2, release_3], "2": b"demo", "3": b"hexpm",
    })
    name_entry = _message(**{"1": b"demo", "3": timestamp_2})
    names_payload = _message(**{"1": name_entry, "2": b"hexpm"})

    assert hex_package_names(_signed(names_payload)) == ["demo"]
    record = hex_package(
        _signed(package_payload), "demo", "https://repo.hex.pm/packages/demo",
        "2026-01-01T00:00:00Z",
    )

    assert record["dependency_version"] == "2.0.0"
    assert record["first_version"]["published_at"] == "2020-09-13T12:26:40Z"
    assert record["last_version"]["version"] == "3.0.0"
    assert record["dependencies"] == [{
        "kind": "runtime", "name": "dep", "optional": True,
        "requirement": "~> 1.0", "target": "app:dep_app;repository:hexpm",
    }]


def _tar_member(archive, name, payload, timestamp):
    info = tarfile.TarInfo(name)
    info.size = len(payload)
    info.mtime = timestamp
    archive.addfile(info, BytesIO(payload))


def test_hackage_uses_first_upload_time_latest_release_and_final_revision(tmp_path):
    archive_path = tmp_path / "01-index.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        _tar_member(archive, "demo/1.0/demo.cabal",
                    b"name: demo\nversion: 1.0\nbuild-depends: base >= 4\n", 1_600_000_000)
        _tar_member(archive, "demo/2.0/demo.cabal",
                    b"name: demo\nversion: 2.0\nbuild-depends: base >= 4, text ^>= 2\n",
                    1_700_000_000)
        _tar_member(archive, "demo/2.0/demo.cabal",
                    b"name: demo\nversion: 2.0\nbuild-depends: base >= 4, bytestring\n",
                    1_700_000_100)

    root = tmp_path / "out"
    report = ingest_hackage_index(
        archive_path, "https://hackage.haskell.org/01-index.tar.gz",
        "2026-01-01T00:00:00Z", root=root, packages=["demo"],
    )
    record_path = next((root / "data/packages/hackage").glob("*/*.json"))
    record = json.loads(record_path.read_text())

    assert report["registry_packages"] == report["selected_packages"] == 1
    assert record["first_version"]["version"] == "1.0"
    assert record["last_version"]["version"] == "2.0"
    assert [item["name"] for item in record["dependencies"]] == ["base", "bytestring"]


def _git(repository, *arguments, date=None):
    environment = None
    if date:
        import os
        environment = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    subprocess.run(["git", "-C", str(repository), *arguments], check=True,
                   capture_output=True, env=environment)


def test_julia_general_uses_registration_commits_and_selected_registry_deps(tmp_path):
    repository = tmp_path / "General"
    repository.mkdir()
    _git(repository, "init", "-q")
    _git(repository, "config", "user.name", "Test")
    _git(repository, "config", "user.email", "test@example.invalid")
    package = repository / "A/Alpha"
    package.mkdir(parents=True)
    (package / "Versions.toml").write_text('["1.0.0"]\ngit-tree-sha1 = "one"\n')
    (package / "Deps.toml").write_text('["1-2"]\nBase = "uuid"\n')
    (package / "Compat.toml").write_text('["1-2"]\nBase = "1"\n')
    (package / "Package.toml").write_text('name = "Alpha"\nuuid = "uuid"\n')
    _git(repository, "add", ".")
    _git(repository, "commit", "-qm", "register Alpha", date="2020-01-01T00:00:00Z")
    (package / "Versions.toml").write_text(
        '["1.0.0"]\ngit-tree-sha1 = "one"\n\n["2.0.0"]\ngit-tree-sha1 = "two"\n')
    _git(repository, "add", ".")
    _git(repository, "commit", "-qm", "Alpha 2", date="2021-02-03T04:05:06Z")

    nested = repository / "jll/A/Alpha_jll"
    nested.mkdir(parents=True)
    (nested / "Versions.toml").write_text(
        '["3.0.0+0"]\ngit-tree-sha1 = "three"\n'
    )
    (nested / "Deps.toml").write_text('["3"]\nArtifacts = "stdlib-uuid"\n')
    (nested / "Compat.toml").write_text('["3"]\nArtifacts = "1"\n')
    (nested / "Package.toml").write_text(
        'name = "Alpha_jll"\nuuid = "jll-uuid"\n'
    )
    _git(repository, "add", ".")
    _git(repository, "commit", "-qm", "register nested JLL",
         date="2022-03-04T05:06:07Z")

    root = tmp_path / "out"
    report = ingest_julia_general(
        repository, "https://github.com/JuliaRegistries/General.git",
        "2026-01-01T00:00:00Z", root=root,
    )
    records = {
        value["package"]: value
        for path in (root / "data/packages/julia").glob("*/*.json")
        if (value := json.loads(path.read_text()))
    }
    record = records["Alpha"]

    assert report["registry_packages"] == report["selected_packages"] == 2
    assert report["dated_records"] == 2
    assert records["Alpha_jll"]["first_version"]["published_at"] == (
        "2022-03-04T05:06:07Z"
    )
    assert records["Alpha_jll"]["dependencies"][0]["requirement"] == "1"
    assert record["first_version"]["published_at"] == "2020-01-01T00:00:00Z"
    assert record["last_version"]["published_at"] == "2021-02-03T04:05:06Z"
    assert record["dependency_version"] == "2.0.0"
    assert record["dependencies"][0]["requirement"] == "1"


def test_cpan_groups_release_stream_by_distribution_and_selected_release():
    records = cpan_records([
        {"distribution": "Demo-Dist", "version": "1.0", "date": "2020-01-01T00:00:00",
         "status": "backpan", "dependency": []},
        {"distribution": "Demo-Dist", "version": "2.0", "date": "2021-01-01T00:00:00",
         "status": "cpan", "dependency": [
             {"module": "Runtime::Dep", "version": "1.2", "phase": "runtime",
              "relationship": "requires"},
             {"module": "Suggested", "version": "0", "phase": "runtime",
              "relationship": "recommends"},
         ]},
    ], "https://fastapi.metacpan.org/v1/release/_search", "2026-01-01T00:00:00Z")

    assert len(records) == 1
    assert records[0]["dependency_version"] == "2.0"
    assert records[0]["first_version"]["version"] == "1.0"
    assert records[0]["last_version"]["version"] == "2.0"
    assert records[0]["dependencies"] == [{
        "kind": "runtime", "name": "Runtime::Dep", "optional": False,
        "requirement": "1.2", "target": "cpan-module",
    }]
