import json
import os
import sqlite3
import subprocess
import tarfile
import zipfile
from io import BytesIO
from pathlib import Path

import jsonschema

from global_executables.os_package_metadata import (
    ScoopRepository,
    _winget_index,
    collect_scoop_repositories,
    collect_winget_snapshot,
)


ROOT = Path(__file__).parents[1]
OBSERVED = "2026-12-13T00:00:00Z"


def _validate(record):
    schema = json.loads((ROOT / "schema/package-metadata.schema.json").read_text())
    jsonschema.Draft202012Validator(schema, format_checker=jsonschema.FormatChecker()).validate(record)


def _commit(repository, message, timestamp):
    environment = dict(os.environ, GIT_AUTHOR_DATE=timestamp, GIT_COMMITTER_DATE=timestamp)
    subprocess.run(["git", "-C", str(repository), "add", "-A"], check=True, env=environment)
    subprocess.run(
        ["git", "-C", str(repository), "commit", "-m", message],
        check=True, env=environment, stdout=subprocess.PIPE,
    )


def test_scoop_uses_manifest_registration_history_and_current_dependencies(tmp_path):
    repository = tmp_path / "main"
    (repository / "bucket").mkdir(parents=True)
    subprocess.run(["git", "init", str(repository)], check=True, stdout=subprocess.PIPE)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "test@example.test"],
        check=True,
    )
    manifest = repository / "bucket/demo.json"
    manifest.write_text(json.dumps({"version": "1.0", "bin": "demo.exe"}))
    _commit(repository, "demo: Add version 1.0", "2020-01-02T03:04:05Z")
    manifest.write_text(json.dumps({
        "version": "2.0", "bin": "demo.exe",
        "depends": ["main/runtime", "extras/helper"],
    }))
    _commit(repository, "demo: Update to version 2.0", "2021-02-03T04:05:06Z")
    manifest.unlink()
    _commit(repository, "demo: Remove manifest", "2022-03-04T05:06:07Z")
    manifest.write_text(json.dumps({
        "version": "2.0", "bin": "demo.exe",
        "depends": ["main/runtime", "extras/helper"],
    }))
    _commit(repository, "demo: Restore version 2.0", "2023-04-05T06:07:08Z")

    output = tmp_path / "output"
    report = collect_scoop_repositories(
        [ScoopRepository(repository, "https://github.com/ScoopInstaller/Main")],
        ["demo"], output, OBSERVED,
    )
    record = json.loads(next((output / "data/packages/scoop").glob("**/*.json")).read_text())
    _validate(record)
    assert record["first_version"] == {
        "version": "1.0", "published_at": "2020-01-02T03:04:05Z",
        "source_url": "https://github.com/ScoopInstaller/Main/commit/" +
        subprocess.check_output(
            ["git", "-C", str(repository), "rev-list", "--max-parents=0", "HEAD"], text=True
        ).strip(),
    }
    assert record["last_version"]["version"] == "2.0"
    assert record["last_version"]["published_at"] == "2023-04-05T06:07:08Z"
    assert record["dependency_version"] == "2.0"
    assert [item["name"] for item in record["dependencies"]] == ["helper", "runtime"]
    assert report["provider_population"] == report["records"] == report["dated_records"] == 1


def test_scoop_uses_last_historical_manifest_for_removed_provider(tmp_path):
    repository = tmp_path / "main"
    (repository / "bucket").mkdir(parents=True)
    subprocess.run(["git", "init", str(repository)], check=True, stdout=subprocess.PIPE)
    subprocess.run(["git", "-C", str(repository), "config", "user.name", "Test"], check=True)
    subprocess.run(
        ["git", "-C", str(repository), "config", "user.email", "test@example.test"],
        check=True,
    )
    manifest = repository / "bucket/removed.json"
    manifest.write_text(json.dumps({"version": "1.0", "depends": "main/runtime"}))
    _commit(repository, "removed: Add version 1.0", "2020-01-02T03:04:05Z")
    manifest.unlink()
    _commit(repository, "removed: Remove manifest", "2022-03-04T05:06:07Z")

    output = tmp_path / "output"
    report = collect_scoop_repositories(
        [ScoopRepository(repository, "https://github.com/ScoopInstaller/Main")],
        ["removed"], output, OBSERVED,
    )
    record = json.loads(next((output / "data/packages/scoop").glob("**/*.json")).read_text())
    _validate(record)
    assert record["dependency_version"] == "1.0"
    assert record["first_version"]["published_at"] == "2020-01-02T03:04:05Z"
    assert record["last_version"]["published_at"] == "2020-01-02T03:04:05Z"
    assert report["historical_only_records"] == report["dated_records"] == 1


def _winget_msix(path, versions):
    database = path.with_suffix(".db")
    connection = sqlite3.connect(database)
    connection.executescript(
        "create table ids(rowid integer primary key, id text not null);"
        "create table versions(rowid integer primary key, version text not null);"
        "create table manifest(rowid integer primary key, id integer not null, version integer not null);"
    )
    connection.execute("insert into ids(rowid, id) values(1, 'Publisher.Demo')")
    for index, version in enumerate(versions, 1):
        connection.execute("insert into versions(rowid, version) values(?, ?)", (index, version))
        connection.execute(
            "insert into manifest(rowid, id, version) values(?, 1, ?)", (index, index)
        )
    connection.commit()
    connection.close()
    with zipfile.ZipFile(path, "w") as archive:
        archive.write(database, "Public/index.db")


def _winget_archive(path, include_first_date=True):
    manifests = {
        "winget-pkgs-master/manifests/p/Publisher/Demo/1.0/Publisher.Demo.installer.yaml": (
            "PackageIdentifier: Publisher.Demo\nPackageVersion: '1.0'\n"
            + ("ReleaseDate: 2020-01-02\n" if include_first_date else "")
            + "ManifestType: installer\nManifestVersion: 1.10.0\n"
        ),
        "winget-pkgs-master/manifests/p/Publisher/Demo/2.0/Publisher.Demo.installer.yaml": (
            "PackageIdentifier: Publisher.Demo\nPackageVersion: '2.0'\n"
            "ReleaseDate: 2021-02-03\nDependencies:\n  PackageDependencies:\n"
            "    - PackageIdentifier: Runtime.Core\n      MinimumVersion: '3.0'\n"
            "Installers: []\nManifestType: installer\nManifestVersion: 1.10.0\n"
        ),
    }
    with tarfile.open(path, "w:gz") as archive:
        for name, body in manifests.items():
            payload = body.encode()
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, BytesIO(payload))


def test_winget_uses_source_selection_release_dates_and_selected_dependencies(tmp_path):
    msix = tmp_path / "source.msix"
    archive = tmp_path / "winget.tar.gz"
    _winget_msix(msix, ["1.0", "2.0"])
    _winget_archive(archive)
    output = tmp_path / "output"

    report = collect_winget_snapshot(
        archive, msix, ["Publisher.Demo"], output, OBSERVED,
        source_url="https://github.com/microsoft/winget-pkgs/archive/test.tar.gz",
    )
    record = json.loads(next((output / "data/packages/winget").glob("**/*.json")).read_text())
    _validate(record)
    assert record["first_version"]["version"] == "1.0"
    assert record["first_version"]["published_at"] == "2020-01-02T00:00:00Z"
    assert record["last_version"]["version"] == record["dependency_version"] == "2.0"
    assert record["dependencies"] == [{
        "kind": "runtime", "name": "Runtime.Core", "optional": False,
        "requirement": "3.0",
    }]
    assert report["dated_records"] == 1 and report["dependency_edges"] == 1


def test_winget_keeps_partial_release_date_history_unknown(tmp_path):
    msix = tmp_path / "source.msix"
    archive = tmp_path / "winget.tar.gz"
    _winget_msix(msix, ["1.0", "2.0"])
    _winget_archive(archive, include_first_date=False)
    output = tmp_path / "output"

    collect_winget_snapshot(archive, msix, ["Publisher.Demo"], output, OBSERVED)
    record = json.loads(next((output / "data/packages/winget").glob("**/*.json")).read_text())
    assert record["first_version"] is None and record["last_version"] is None


def test_winget_source_selection_uses_client_version_order_not_database_rowid(tmp_path):
    msix = tmp_path / "source.msix"
    _winget_msix(msix, ["10.0", "2.0"])

    selected, versions = _winget_index(msix, {"publisher.demo"})

    assert selected == {"publisher.demo": "10.0"}
    assert versions == {"publisher.demo": ["10.0", "2.0"]}


def test_winget_preserves_provider_with_no_official_source_entry(tmp_path):
    msix = tmp_path / "source.msix"
    archive = tmp_path / "winget.tar.gz"
    _winget_msix(msix, ["1.0", "2.0"])
    _winget_archive(archive)
    output = tmp_path / "output"

    report = collect_winget_snapshot(
        archive, msix, ["Missing.Package"], output, OBSERVED,
    )
    record = json.loads(next((output / "data/packages/winget").glob("**/*.json")).read_text())
    _validate(record)
    assert record["dependency_version"] is None
    assert record["dependency_status"] == "unavailable"
    assert record["first_version"] is None and record["last_version"] is None
    assert report["records"] == report["unavailable_records"] == 1
    assert report["failures"] == 0
