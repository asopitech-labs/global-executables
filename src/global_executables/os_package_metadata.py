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
VCPKG_REPOSITORY = "https://github.com/microsoft/vcpkg"
_VCPKG_VERSION_KEYS = ("version", "version-semver", "version-date", "version-string")


@dataclass(frozen=True)
class ScoopRepository:
    """One bucket checkout and the canonical repository URL that supplied it."""

    path: Path
    source_url: str


def _vcpkg_version(entry: dict[str, Any]) -> str | None:
    for key in _VCPKG_VERSION_KEYS:
        value = entry.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _vcpkg_display_version(version: str, port_version: Any) -> str:
    return f"{version}#{port_version}" if isinstance(port_version, int) and port_version else version


def _vcpkg_version_path(package: str) -> str:
    return f"versions/{package[0].casefold()}-/{package}.json"


def _git_json(repository: Path, specifier: str) -> dict[str, Any]:
    value = json.loads(_git(repository, "show", specifier))
    if not isinstance(value, dict):
        raise ValueError(f"Git object is not a JSON object: {specifier}")
    return value


def _git_batch(repository: Path, specifiers: Iterable[str]) -> dict[str, bytes | None]:
    """Read many Git objects through one local batch process."""
    ordered = list(specifiers)
    process = subprocess.Popen(
        ["git", "-C", str(repository), "cat-file", "--batch"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert process.stdin is not None and process.stdout is not None
    process.stdin.write("".join(f"{specifier}\n" for specifier in ordered).encode())
    process.stdin.close()
    values: dict[str, bytes | None] = {}
    for specifier in ordered:
        header = process.stdout.readline().decode("utf-8", "replace").rstrip("\n")
        if header.endswith(" missing"):
            values[specifier] = None
            continue
        fields = header.rsplit(" ", 2)
        if len(fields) != 3 or not fields[2].isdigit():
            process.kill()
            raise ValueError(f"unexpected git cat-file response: {header}")
        size = int(fields[2])
        values[specifier] = process.stdout.read(size)
        if process.stdout.read(1) != b"\n":
            process.kill()
            raise ValueError("git cat-file object was not newline terminated")
    returncode = process.wait()
    if returncode:
        raise subprocess.CalledProcessError(returncode, process.args)
    return values


def _vcpkg_feature_values(value: Any) -> list[tuple[str, str | None]]:
    if not isinstance(value, list):
        return []
    features = []
    for item in value:
        if isinstance(item, str) and item:
            features.append((item, None))
        elif isinstance(item, dict) and isinstance(item.get("name"), str):
            platform = item.get("platform")
            features.append((
                item["name"], platform.strip()
                if isinstance(platform, str) and platform.strip() else None,
            ))
    return features


def _vcpkg_dependencies(value: dict[str, Any], *, feature: str | None = None,
                         feature_platform: str | None = None) -> list[
                             dict[str, Any] | None]:
    dependencies: list[dict[str, Any] | None] = []
    raw_dependencies = value.get("dependencies")
    if not isinstance(raw_dependencies, list):
        return dependencies
    for raw in raw_dependencies:
        if isinstance(raw, str):
            name = raw
            requirement = None
            kind = "runtime"
            optional = False
            targets = []
        elif isinstance(raw, dict):
            name = raw.get("name")
            minimum = raw.get("version>=")
            requirement = f">={minimum}" if isinstance(minimum, str) and minimum else None
            kind = "build" if raw.get("host") is True else "runtime"
            optional = raw.get("optional") is True
            targets = []
            if isinstance(raw.get("platform"), str) and raw["platform"].strip():
                targets.append(f"platform={raw['platform'].strip()}")
            features = _vcpkg_feature_values(raw.get("features"))
            if features:
                targets.append("features=" + ",".join(name for name, _ in features))
                targets.extend(
                    f"feature-platform={name}:{platform}"
                    for name, platform in features if platform
                )
            if raw.get("default-features") is False:
                targets.append("default-features=false")
        else:
            continue
        if feature:
            targets.insert(0, f"feature={feature}")
        if feature_platform:
            targets.insert(1, f"feature-platform={feature}:{feature_platform}")
        dependencies.append(_dependency(
            name, requirement, kind, optional=optional,
            target=";".join(item for item in targets if item),
        ))
    return dependencies


def _vcpkg_manifest_dependencies(value: dict[str, Any]) -> list[dict[str, Any] | None]:
    dependencies = _vcpkg_dependencies(value)
    default_features = _vcpkg_feature_values(value.get("default-features"))
    features = value.get("features")
    if not default_features or not isinstance(features, dict):
        return dependencies
    for feature, platform in default_features:
        definition = features.get(feature)
        if isinstance(definition, dict):
            dependencies.extend(_vcpkg_dependencies(
                definition, feature=feature, feature_platform=platform))
    return dependencies


def _vcpkg_control_paragraph(body: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    current = ""
    for line in body.splitlines():
        if line[:1].isspace() and current:
            fields[current] += " " + line.strip()
        elif ":" in line:
            current, value = line.split(":", 1)
            current = current.strip()
            fields[current] = value.strip()
    return fields


def _vcpkg_control_dependency(raw: str, feature: str | None) -> dict[str, Any] | None:
    match = re.match(
        r"\s*([A-Za-z0-9][A-Za-z0-9._+-]*)(?:\[([^]]+)\])?(?:\s*\(([^)]+)\))?\s*$",
        raw,
    )
    if match is None:
        return None
    targets = []
    if feature:
        targets.append(f"feature={feature}")
    if match.group(2):
        targets.append(f"features={match.group(2).strip()}")
    if match.group(3):
        targets.append(f"platform={match.group(3).strip()}")
    return _dependency(match.group(1), None, "build", target=";".join(targets))


def _vcpkg_control_dependencies(body: str) -> list[dict[str, Any] | None]:
    paragraphs = [
        _vcpkg_control_paragraph(value)
        for value in re.split(r"\n\s*\n", body)
        if value.strip()
    ]
    core = next((value for value in paragraphs if "Feature" not in value), {})
    default_features = {
        item.strip() for item in core.get("Default-Features", "").split(",") if item.strip()
    }
    dependencies: list[dict[str, Any] | None] = []
    for paragraph in paragraphs:
        feature = paragraph.get("Feature")
        if feature and feature not in default_features:
            continue
        dependencies.extend(
            _vcpkg_control_dependency(raw, feature)
            for raw in paragraph.get("Build-Depends", "").split(",") if raw.strip()
        )
    return dependencies


def _vcpkg_history_events(repository: Path, packages: Iterable[str],
                           version_trees: dict[str, dict[str, str]]) -> tuple[
                               dict[str, tuple[str, str]],
                               dict[str, dict[str, tuple[str, str]]]]:
    """Read registry-add and every retained version event in one Git history stream."""
    paths = {_vcpkg_version_path(package): package for package in packages}
    process = subprocess.Popen(
        [
            "git", "-C", str(repository), "log", "--format=@@@COMMIT %H%x09%cI",
            "--patch", "--unified=0", "--no-renames", "--", *sorted(paths),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    assert process.stdout is not None
    revision = timestamp = ""
    package: str | None = None
    new_file = False
    births: dict[str, tuple[str, str]] = {}
    events: dict[str, dict[str, tuple[str, str]]] = {}
    tree_packages = {
        tree: package for package, trees in version_trees.items() for tree in trees
    }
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
        elif line.startswith("+++ b/"):
            package = paths.get(line[6:].strip())
        elif package is not None and line.startswith("+"):
            if new_file:
                # Git emits newest commits first.  Reassigning retains the oldest
                # add event if a versions file was ever removed and restored.
                births[package] = (revision, timestamp)
            for tree in re.findall(r"[0-9a-f]{40}", line):
                if tree_packages.get(tree) == package:
                    # The stream is newest first.  Reassignment retains the
                    # first registration if a tree was removed and re-added.
                    events.setdefault(package, {})[tree] = (revision, timestamp)
    returncode = process.wait()
    if returncode:
        stderr = process.stderr.read() if process.stderr is not None else ""
        raise subprocess.CalledProcessError(returncode, process.args, stderr=stderr)
    return births, events


def collect_vcpkg_registry(repository: Path, packages: Iterable[str], root: Path,
                            collected_at: str,
                            source_url: str = VCPKG_REPOSITORY) -> dict[str, Any]:
    """Collect official curated-registry versions and selected direct dependencies."""
    started = time.monotonic()
    requested = list(dict.fromkeys(package for package in packages if package))
    revision = _git(repository, "rev-parse", "HEAD")
    baseline = _git_json(repository, f"{revision}:versions/baseline.json").get("default")
    if not isinstance(baseline, dict):
        raise ValueError("vcpkg default baseline is missing")

    version_specs = {package: f"{revision}:{_vcpkg_version_path(package)}"
                     for package in requested}
    version_bodies = _git_batch(repository, version_specs.values())
    selected_entries: dict[str, dict[str, Any]] = {}
    version_entries: dict[str, list[dict[str, Any]]] = {}
    failures: list[dict[str, str]] = []
    exclusions: list[dict[str, str]] = []
    for package in requested:
        body = version_bodies[version_specs[package]]
        try:
            value = json.loads(body) if body is not None else None
            versions = value.get("versions") if isinstance(value, dict) else None
            if not isinstance(versions, list) or not versions:
                raise ValueError("official versions file is absent or empty")
            version_entries[package] = [entry for entry in versions if isinstance(entry, dict)]
            target = baseline.get(package)
            if isinstance(target, dict):
                target_version = target.get("baseline")
                target_port = target.get("port-version", 0)
                matches = [entry for entry in versions if isinstance(entry, dict)
                           and _vcpkg_version(entry) == target_version
                           and entry.get("port-version", 0) == target_port]
                if len(matches) != 1:
                    raise ValueError("default baseline does not resolve to one version entry")
                selected_entries[package] = matches[0]
            else:
                exclusions.append({
                    "package": package,
                    "reason": "provider has no current default baseline",
                })
        except Exception as error:
            failures.append({"package": package, "error": f"{type(error).__name__}: {error}"})

    selected_trees = {
        package: entry["git-tree"] for package, entry in selected_entries.items()
        if isinstance(entry.get("git-tree"), str) and entry["git-tree"]
    }
    for package in sorted(set(selected_entries) - set(selected_trees)):
        failures.append({"package": package, "error": "selected version has no git-tree"})
        selected_entries.pop(package)
    version_trees = {
        package: {
            entry["git-tree"]: _vcpkg_display_version(
                version, entry.get("port-version", 0))
            for entry in version_entries[package]
            if isinstance(entry.get("git-tree"), str)
            and (version := _vcpkg_version(entry)) is not None
        }
        for package in selected_entries
    }
    births, releases = _vcpkg_history_events(repository, selected_entries, version_trees)

    manifest_specs = [
        specifier for package, tree in selected_trees.items()
        for specifier in (f"{tree}:vcpkg.json", f"{tree}:CONTROL")
        if package in selected_entries
    ]
    manifest_bodies = _git_batch(repository, manifest_specs)
    birth_specs = {
        package: f"{event[0]}:{_vcpkg_version_path(package)}"
        for package, event in births.items() if package in selected_entries
    }
    birth_bodies = _git_batch(repository, birth_specs.values())
    birth_versions: dict[str, str] = {}
    for package, specifier in birth_specs.items():
        body = birth_bodies[specifier]
        if body is None:
            continue
        value = json.loads(body)
        versions = value.get("versions") if isinstance(value, dict) else None
        if not isinstance(versions, list):
            continue
        registered = [entry for entry in versions if isinstance(entry, dict)]
        if len(registered) == 1:
            birth_version = _vcpkg_version(registered[0])
            if birth_version is not None:
                birth_versions[package] = _vcpkg_display_version(
                    birth_version, registered[0].get("port-version", 0))
        for entry in registered:
            tree = entry.get("git-tree") if isinstance(entry, dict) else None
            if isinstance(tree, str) and tree in version_trees[package]:
                releases.setdefault(package, {}).setdefault(tree, births[package])
    records: list[dict[str, Any]] = []
    for package, entry in selected_entries.items():
        try:
            version = _vcpkg_version(entry)
            if version is None:
                raise ValueError("selected version entry has no version")
            selected_version = _vcpkg_display_version(version, entry.get("port-version", 0))
            tree = selected_trees[package]
            manifest_body = manifest_bodies[f"{tree}:vcpkg.json"]
            control_body = manifest_bodies[f"{tree}:CONTROL"]
            if manifest_body is not None:
                manifest = json.loads(manifest_body)
                if not isinstance(manifest, dict):
                    raise ValueError("selected vcpkg.json is not an object")
                dependencies = _vcpkg_manifest_dependencies(manifest)
            elif control_body is not None:
                dependencies = _vcpkg_control_dependencies(control_body.decode("utf-8"))
            else:
                raise ValueError("selected git-tree has neither vcpkg.json nor CONTROL")

            first = None
            birth_event = births.get(package)
            if birth_event and package in birth_versions:
                first = _release(
                    birth_versions[package], birth_event[1],
                    _commit_url(source_url, birth_event[0]))
            package_releases = releases.get(package, {})
            latest_tree, release_event = max(
                package_releases.items(),
                key=lambda item: (item[1][1], version_trees[package][item[0]]),
                default=(None, None),
            )
            last = _release(
                version_trees[package][latest_tree], release_event[1],
                _commit_url(source_url, release_event[0]),
            ) if release_event and latest_tree else None
            dependency_url = (
                "https://api.github.com/repos/microsoft/vcpkg/git/trees/" + tree
            )
            records.append(_record(
                "vcpkg", package, first, last, selected_version, dependencies,
                [
                    ("versions", f"{source_url}/blob/{revision}/"
                     f"{_vcpkg_version_path(package)}",
                     "vcpkg-git-registry-history-and-default-baseline"),
                    ("dependencies", dependency_url,
                     "vcpkg-selected-git-tree-manifest"),
                ],
                collected_at,
            ))
        except Exception as error:
            failures.append({"package": package, "error": f"{type(error).__name__}: {error}"})
    publish_package_records(root, records)
    elapsed = time.monotonic() - started
    return {
        "ecosystem": "vcpkg",
        "provider_population": len(requested),
        "records": len(records),
        "dated_records": sum(
            record["first_version"] is not None and record["last_version"] is not None
            for record in records
        ),
        "dependency_edges": sum(len(record["dependencies"]) for record in records),
        "exclusions": len(exclusions),
        "excluded_packages": exclusions,
        "failures": len(failures),
        "failed_packages": failures,
        "source_revision": revision,
        "elapsed_seconds": round(elapsed, 3),
        "packages_per_second": round(len(requested) / elapsed, 3) if elapsed else None,
    }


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
