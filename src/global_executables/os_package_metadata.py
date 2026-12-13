"""Package-universe collectors for manifest-based desktop package managers.

The collectors in this module consume repository snapshots or Git histories in
bulk.  They never substitute crawl time, archive mtime, or a generic file-touch
time for a registry release event.
"""
from __future__ import annotations

import json
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime
from functools import cmp_to_key
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

import yaml

from .package_metadata import _dependency, _record, _release, publish_package_records

WINGET_SOURCE_MSIX = "https://cdn.winget.microsoft.com/cache/source.msix"
WINGET_REPOSITORY_ARCHIVE = (
    "https://codeload.github.com/microsoft/winget-pkgs/tar.gz/refs/heads/master"
)


@dataclass(frozen=True)
class ScoopRepository:
    """One bucket checkout and the canonical repository URL that supplied it."""

    path: Path
    source_url: str


def _git(repository: Path, *arguments: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    return completed.stdout.strip()


def _commit_url(source_url: str, revision: str) -> str:
    return f"{source_url.removesuffix('.git')}/commit/{revision}"


def _scoop_dependencies(value: dict[str, Any]) -> list[dict[str, Any] | None]:
    raw = value.get("depends")
    if isinstance(raw, str):
        values = [raw]
    elif isinstance(raw, list):
        values = raw
    else:
        values = []
    dependencies = []
    for item in values:
        if not isinstance(item, str) or not item.strip():
            continue
        # Scoop accepts bucket/app selectors.  The package-universe foreign key
        # is the app manifest name, so retain only that identity component.
        name = item.strip().replace("\\", "/").rsplit("/", 1)[-1]
        dependencies.append(_dependency(name, None, "runtime"))
    return dependencies


def scoop_manifest_record(package: str, value: dict[str, Any], source_url: str,
                           collected_at: str, *,
                           first: dict[str, str] | None,
                           last: dict[str, str] | None) -> dict[str, Any]:
    """Normalize one current Scoop manifest plus its Git registration events."""
    selected = value.get("version")
    if not isinstance(selected, str) or not selected.strip():
        raise ValueError(f"Scoop manifest has no version for {package}")
    return _record(
        "scoop", package, first, last, selected.strip(), _scoop_dependencies(value),
        [("versions-and-dependencies", source_url,
          "scoop-bucket-git-history-and-current-manifest")],
        collected_at,
    )


def _scoop_current_manifests(repository: Path) -> dict[str, Path]:
    bucket = repository / "bucket"
    if not bucket.is_dir():
        return {}
    return {
        path.stem.casefold(): path
        for path in sorted(bucket.glob("*.json"))
        if path.is_file()
    }


def _historical_scoop_manifest(repository: ScoopRepository, package: str) -> tuple[
        dict[str, Any], str, dict[str, str] | None, dict[str, str] | None] | None:
    relative = f"bucket/{package}.json"
    rows = _git(
        repository.path, "log", "--all", "-n", "1", "--format=%H", "--", relative,
    ).splitlines()
    if not rows:
        return None
    revision = rows[0]
    value: dict[str, Any] | None = None
    for specifier in (f"{revision}:{relative}", f"{revision}^:{relative}"):
        try:
            candidate = json.loads(_git(repository.path, "show", specifier))
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        if isinstance(candidate, dict):
            value = candidate
            break
    if value is None:
        return None
    selected = value.get("version")
    if not isinstance(selected, str) or not selected.strip():
        return None
    first = _birth_manifest(
        repository.path, relative, package, repository.source_url)
    last = _selected_manifest_event(
        repository.path, relative, selected.strip(), repository.source_url)
    return value, _commit_url(repository.source_url, revision), first, last


def _birth_manifest(repository: Path, relative_path: str, package: str,
                    source_url: str) -> dict[str, str] | None:
    rows = _git(
        repository, "log", "--follow", "--diff-filter=A",
        "--format=%H%x09%cI", "--", relative_path,
    ).splitlines()
    if not rows:
        return None
    # Git log is newest first.  A removed and later re-added manifest may have
    # multiple add events; birth is the oldest registration.
    revision, timestamp = rows[-1].split("\t", 1)
    candidate_paths = [relative_path]
    changes = _git(
        repository, "diff-tree", "--root", "--no-commit-id", "--name-status",
        "-r", "-M", revision,
    ).splitlines()
    for change in changes:
        fields = change.split("\t")
        if fields and fields[0].startswith("A") and len(fields) >= 2:
            if PurePosixPath(fields[-1]).stem.casefold() == package.casefold():
                candidate_paths.insert(0, fields[-1])
    for candidate in candidate_paths:
        try:
            body = _git(repository, "show", f"{revision}:{candidate}")
            value = json.loads(body)
        except (subprocess.CalledProcessError, json.JSONDecodeError):
            continue
        version = value.get("version") if isinstance(value, dict) else None
        event = _release(version, timestamp, _commit_url(source_url, revision))
        if event is not None:
            return event
    return None


def _selected_manifest_event(repository: Path, relative_path: str, selected: str,
                             source_url: str) -> dict[str, str] | None:
    # Inspect additions rather than Pickaxe hits: deleting a manifest removes
    # the same version string but is not a release of that version.
    output = _git(
        repository, "log", "--follow", "--format=@@@COMMIT %H%x09%cI",
        "--patch", "--unified=0", "-G", '"version"', "--", relative_path,
    )
    revision = timestamp = ""
    for line in output.splitlines():
        if line.startswith("@@@COMMIT "):
            revision, timestamp = line[10:].split("\t", 1)
        elif (match := _SCOOP_VERSION_LINE.match(line)) and match.group(1) == selected:
            return _release(selected, timestamp, _commit_url(source_url, revision))
    return None


_SCOOP_VERSION_LINE = re.compile(r'^\+.*?"version"\s*:\s*"([^"]+)"')


def _scoop_history_events(repository: Path, source_url: str,
                          selected_versions: dict[str, str],
                          relative_paths: Iterable[str]) -> dict[
                              str, tuple[dict[str, str] | None, dict[str, str] | None]]:
    """Stream all version-bearing bucket diffs once and extract target events.

    One Git process per bucket is the bulk route.  Running ``git log`` once per
    provider makes partial clones issue thousands of lazy object requests and is
    intentionally avoided here.
    """
    process = subprocess.Popen(
        [
            "git", "-C", str(repository), "log", "--format=@@@COMMIT %H%x09%cI",
            "--patch", "--unified=0", "--no-renames", "-G", '"version"',
            "--", *relative_paths,
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )
    assert process.stdout is not None
    revision = timestamp = ""
    package: str | None = None
    new_file = False
    first: dict[str, dict[str, str]] = {}
    last: dict[str, dict[str, str]] = {}
    for line in process.stdout:
        if line.startswith("@@@COMMIT "):
            revision, timestamp = line[10:].rstrip("\n").split("\t", 1)
            package = None
            new_file = False
        elif line.startswith("diff --git "):
            package = None
            new_file = False
        elif line.startswith("new file mode "):
            new_file = True
        elif line.startswith("+++ b/bucket/"):
            package = PurePosixPath(line[6:].strip()).stem.casefold()
            if package not in selected_versions:
                package = None
        elif package is not None and (match := _SCOOP_VERSION_LINE.match(line)):
            version = match.group(1)
            if version == selected_versions[package] and package not in last:
                last[package] = _release(
                    version, timestamp, _commit_url(source_url, revision)
                )  # type: ignore[assignment]
            if new_file:
                # The stream is newest first, so later assignments retain the
                # oldest registration when a manifest was removed and re-added.
                first[package] = _release(
                    version, timestamp, _commit_url(source_url, revision)
                )  # type: ignore[assignment]
    returncode = process.wait()
    if returncode:
        raise subprocess.CalledProcessError(returncode, process.args)
    return {
        package: (first.get(package), last.get(package))
        for package in selected_versions
    }


def collect_scoop_repositories(repositories: Iterable[ScoopRepository],
                               packages: Iterable[str], root: Path,
                               collected_at: str) -> dict[str, Any]:
    """Collect provider Scoop manifests in deterministic repository order."""
    started = time.monotonic()
    repositories = list(repositories)
    requested = list(dict.fromkeys(package for package in packages if package))
    remaining = {package.casefold(): package for package in requested}
    records: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    revisions: dict[str, str] = {}
    prepared: list[tuple[
        ScoopRepository, str, dict[str, tuple[str, Path, dict[str, Any]]]
    ]] = []
    for repository in repositories:
        revision = _git(repository.path, "rev-parse", "HEAD")
        revisions[repository.source_url] = revision
        manifests = _scoop_current_manifests(repository.path)
        matches = sorted(set(remaining) & set(manifests))
        parsed: dict[str, tuple[str, Path, dict[str, Any]]] = {}
        for folded in matches:
            package = remaining.pop(folded)
            path = manifests[folded]
            try:
                value = json.loads(path.read_text(encoding="utf-8-sig"))
                if not isinstance(value, dict):
                    raise ValueError("manifest root is not an object")
                selected = value.get("version")
                if not isinstance(selected, str) or not selected.strip():
                    raise ValueError("manifest has no version")
                parsed[folded] = (package, path, value)
            except Exception as error:  # keep a per-package operational report
                failures.append({
                    "package": package,
                    "error": f"{type(error).__name__}: {error}",
                })
        if parsed:
            prepared.append((repository, revision, parsed))

    def history(item):
        repository, _, parsed = item
        return _scoop_history_events(
            repository.path, repository.source_url,
            {folded: value[2]["version"].strip() for folded, value in parsed.items()},
            [value[1].relative_to(repository.path).as_posix() for value in parsed.values()],
        )

    with ThreadPoolExecutor(max_workers=min(4, len(prepared) or 1)) as executor:
        histories = list(executor.map(history, prepared))
    for (repository, revision, parsed), events in zip(prepared, histories):
        for folded, (package, path, value) in parsed.items():
            try:
                first, last = events[folded]
                relative = path.relative_to(repository.path).as_posix()
                records.append(scoop_manifest_record(
                    package, value,
                    f"{repository.source_url.removesuffix('.git')}/tree/{revision}/{relative}",
                    collected_at, first=first, last=last,
                ))
            except Exception as error:  # keep a per-package operational report
                failures.append({
                    "package": package,
                    "error": f"{type(error).__name__}: {error}",
                })
    historical_only = 0
    for folded, package in list(remaining.items()):
        for repository in repositories:
            try:
                historical = _historical_scoop_manifest(repository, package)
            except subprocess.CalledProcessError:
                historical = None
            if historical is None:
                continue
            value, source_url, first, last = historical
            records.append(scoop_manifest_record(
                package, value, source_url, collected_at, first=first, last=last,
            ))
            remaining.pop(folded)
            historical_only += 1
            break
    failures.extend(
        {"package": package, "error": "manifest not found in configured bucket snapshots"}
        for package in sorted(remaining.values(), key=lambda value: (value.casefold(), value))
    )
    publish_package_records(root, records)
    elapsed = time.monotonic() - started
    dated = sum(
        record["first_version"] is not None and record["last_version"] is not None
        for record in records
    )
    return {
        "ecosystem": "scoop",
        "provider_population": len(requested),
        "records": len(records),
        "dated_records": dated,
        "historical_only_records": historical_only,
        "dependency_edges": sum(len(record["dependencies"]) for record in records),
        "failures": len(failures),
        "failed_packages": failures,
        "source_revisions": revisions,
        "elapsed_seconds": round(elapsed, 3),
        "packages_per_second": round(len(requested) / elapsed, 3) if elapsed else None,
    }


def _winget_index(msix_path: Path, requested: set[str]) -> tuple[
        dict[str, str], dict[str, list[str]]]:
    with zipfile.ZipFile(msix_path) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith("index.db")]
        if len(members) != 1:
            raise ValueError("winget source MSIX must contain exactly one index.db")
        database = archive.read(members[0])
    with tempfile.NamedTemporaryFile(suffix=".db") as handle:
        handle.write(database)
        handle.flush()
        connection = sqlite3.connect(handle.name)
        try:
            rows = connection.execute(
                "select ids.id, versions.version, manifest.rowid from manifest "
                "join ids on ids.rowid = manifest.id "
                "join versions on versions.rowid = manifest.version "
                "order by manifest.rowid"
            )
            versions: dict[str, list[tuple[str, str]]] = {}
            for identifier, version, _rowid in rows:
                folded = str(identifier).casefold()
                if folded in requested:
                    versions.setdefault(folded, []).append(
                        (str(identifier), str(version)))
        finally:
            connection.close()
    selected = {
        key: max(
            (value[1] for value in values),
            key=cmp_to_key(_compare_winget_versions),
        )
        for key, values in versions.items()
    }
    all_versions = {
        key: list(dict.fromkeys(value[1] for value in values))
        for key, values in versions.items()
    }
    return selected, all_versions


def _winget_version_parts(version: str) -> list[tuple[int, str]]:
    """Parse a version like App Installer's ``Utility::Version`` does."""
    value = version.strip()
    digit = next((index for index, character in enumerate(value)
                  if character.isascii() and character.isdigit()), None)
    split = value.find(".")
    if digit is not None and (split == -1 or digit < split):
        value = value[digit:]
    parts: list[tuple[int, str]] = []
    for part in value.split(".") if value else []:
        match = re.match(r"[0-9]+", part.strip())
        if match is None:
            parts.append((0, part.strip().casefold()))
            continue
        integer_text = match.group(0)
        integer = int(integer_text)
        if integer > 2**64 - 1:
            parts.append((0, part.strip().casefold()))
        else:
            parts.append((integer, part.strip()[len(integer_text):].casefold()))
    while parts and parts[-1] == (0, ""):
        parts.pop()
    return parts


def _compare_winget_versions(left: str, right: str) -> int:
    """Compare source versions with winget's official client ordering."""
    left_parts = _winget_version_parts(left)
    right_parts = _winget_version_parts(right)

    def sentinel(parts: list[tuple[int, str]], name: str) -> bool:
        return len(parts) == 1 and parts[0] == (0, name)

    left_latest = sentinel(left_parts, "latest")
    right_latest = sentinel(right_parts, "latest")
    if left_latest != right_latest:
        return 1 if left_latest else -1
    left_unknown = sentinel(left_parts, "unknown")
    right_unknown = sentinel(right_parts, "unknown")
    if left_unknown != right_unknown:
        return -1 if left_unknown else 1

    empty = (0, "")
    for index in range(max(len(left_parts), len(right_parts))):
        left_part = left_parts[index] if index < len(left_parts) else empty
        right_part = right_parts[index] if index < len(right_parts) else empty
        if left_part[0] != right_part[0]:
            return -1 if left_part[0] < right_part[0] else 1
        if left_part[1] == right_part[1]:
            continue
        # For equal integers, an empty suffix sorts above a non-empty suffix.
        if not left_part[1]:
            return 1
        if not right_part[1]:
            return -1
        return -1 if left_part[1] < right_part[1] else 1
    return 0


def _yaml_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat() + "T00:00:00Z"
    if isinstance(value, date):
        return value.isoformat() + "T00:00:00Z"
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        return value.strip() + "T00:00:00Z"
    return None


def _winget_dependencies(value: dict[str, Any]) -> list[dict[str, Any] | None]:
    scopes: list[Any] = [value.get("Dependencies")]
    installers = value.get("Installers")
    if isinstance(installers, list):
        scopes.extend(
            installer.get("Dependencies") for installer in installers
            if isinstance(installer, dict)
        )
    dependencies = []
    for scope in scopes:
        if not isinstance(scope, dict):
            continue
        packages = scope.get("PackageDependencies")
        if not isinstance(packages, list):
            continue
        for package in packages:
            if isinstance(package, dict):
                dependencies.append(_dependency(
                    package.get("PackageIdentifier"), package.get("MinimumVersion"),
                    "runtime",
                ))
    return dependencies


def _winget_manifest_identity(member: str) -> tuple[str, str] | None:
    parts = PurePosixPath(member).parts
    try:
        marker = parts.index("manifests")
    except ValueError:
        return None
    tail = parts[marker + 1:]
    if len(tail) < 4 or not member.lower().endswith(('.yaml', '.yml')):
        return None
    # manifests/<partition>/<identifier segments>/<version>/<file>
    return ".".join(tail[1:-2]), tail[-2]


def collect_winget_snapshot(archive_path: Path, msix_path: Path,
                            packages: Iterable[str], root: Path,
                            collected_at: str,
                            source_url: str = WINGET_REPOSITORY_ARCHIVE) -> dict[str, Any]:
    """Collect provider records from the official source index and manifest repo."""
    started = time.monotonic()
    requested_names = list(dict.fromkeys(package for package in packages if package))
    requested = {package.casefold(): package for package in requested_names}
    selected, index_versions = _winget_index(msix_path, set(requested))
    manifests: dict[str, dict[str, dict[str, Any]]] = {}
    with tarfile.open(archive_path, mode="r:gz") as archive:
        for member in archive:
            identity = _winget_manifest_identity(member.name)
            if identity is None:
                continue
            identifier, path_version = identity
            folded = identifier.casefold()
            if folded not in requested:
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            try:
                value = yaml.safe_load(handle.read().decode("utf-8-sig"))
            except (UnicodeDecodeError, yaml.YAMLError):
                continue
            if not isinstance(value, dict):
                continue
            version = str(value.get("PackageVersion") or path_version)
            state = manifests.setdefault(folded, {}).setdefault(version, {
                "dates": set(), "dependencies": [], "files": 0,
            })
            state["files"] += 1
            for raw_date in [value.get("ReleaseDate"), *(
                    installer.get("ReleaseDate") for installer in value.get("Installers", [])
                    if isinstance(installer, dict))]:
                if parsed := _yaml_date(raw_date):
                    state["dates"].add(parsed)
            state["dependencies"].extend(_winget_dependencies(value))

    records: list[dict[str, Any]] = []
    failures: list[dict[str, str]] = []
    unavailable = 0
    for folded, package in requested.items():
        selected_version = selected.get(folded)
        package_versions = manifests.get(folded, {})
        if selected_version is None:
            records.append(_record(
                "winget", package, None, None, None, [],
                [("versions", WINGET_SOURCE_MSIX, "winget-source-index-absence")],
                collected_at, dependency_status="unavailable",
            ))
            unavailable += 1
            continue
        selected_state = package_versions.get(selected_version)
        if selected_state is None:
            records.append(_record(
                "winget", package, None, None, selected_version, [],
                [("versions", WINGET_SOURCE_MSIX, "winget-source-index"),
                 ("dependencies", source_url, "winget-manifest-snapshot-version-absence")],
                collected_at, dependency_status="unavailable",
            ))
            unavailable += 1
            continue
        dated: list[tuple[str, str]] = []
        complete_history = True
        for version in index_versions.get(folded, []):
            dates = package_versions.get(version, {}).get("dates", set())
            if not dates:
                complete_history = False
                break
            dated.append((min(dates), version))
        dated.sort()
        first = _release(dated[0][1], dated[0][0], source_url) if complete_history and dated else None
        last = _release(dated[-1][1], dated[-1][0], source_url) if complete_history and dated else None
        records.append(_record(
            "winget", package, first, last, selected_version,
            selected_state["dependencies"],
            [("versions", WINGET_SOURCE_MSIX, "winget-source-index"),
             ("versions-and-dependencies", source_url, "winget-community-manifest-snapshot")],
            collected_at,
        ))
    publish_package_records(root, records)
    elapsed = time.monotonic() - started
    return {
        "ecosystem": "winget",
        "provider_population": len(requested_names),
        "records": len(records),
        "dated_records": sum(
            record["first_version"] is not None and record["last_version"] is not None
            for record in records
        ),
        "dependency_edges": sum(len(record["dependencies"]) for record in records),
        "unavailable_records": unavailable,
        "failures": len(failures),
        "failed_packages": failures,
        "elapsed_seconds": round(elapsed, 3),
        "packages_per_second": round(len(requested_names) / elapsed, 3) if elapsed else None,
    }
