"""Package-universe collectors for the remaining official registries."""
from __future__ import annotations

import gzip
import json
import re
import subprocess
import tarfile
import time
import tomllib
from collections.abc import Iterable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .package_metadata import (
    _dependency,
    _record,
    _release,
    _timestamp,
    publish_package_records,
)

HACKAGE_INDEX = "https://hackage.haskell.org/01-index.tar.gz"
PUB_API = "https://pub.dev/api"
JULIA_GENERAL = "https://github.com/JuliaRegistries/General.git"
METACPAN_SEARCH = "https://fastapi.metacpan.org/v1/release/_search"
HEX_REPOSITORY = "https://repo.hex.pm"


def _semver_key(value: str) -> tuple[tuple[int, ...], int, tuple[tuple[int, str], ...]]:
    """Return a deterministic SemVer-compatible key for registry selections."""
    public = value.lstrip("v").split("+", 1)[0]
    core, _, prerelease = public.partition("-")
    if not all(item.isdigit() for item in core.split(".")):
        return (), 0, ((1, value.casefold()),)
    numbers = tuple(int(item) for item in core.split("."))
    if not prerelease:
        return numbers, 1, ()
    identifiers = tuple(
        (0, f"{int(item):020d}") if item.isdigit() else (1, item.casefold())
        for item in prerelease.split(".")
    )
    return numbers, 0, identifiers


def pub_package(value: dict[str, Any], source_url: str,
                collected_at: str) -> dict[str, Any]:
    """Normalize one official Hosted Pub Repository package response."""
    package = value.get("name")
    versions = value.get("versions")
    latest = value.get("latest")
    if not isinstance(package, str) or not package or not isinstance(versions, list):
        raise ValueError("pub.dev metadata has no package history")
    dated = sorted(
        (timestamp, str(item.get("version")))
        for item in versions if isinstance(item, dict) and item.get("version") is not None
        if (timestamp := _timestamp(item.get("published"))) is not None
    )
    if not isinstance(latest, dict) or not isinstance(latest.get("version"), str):
        raise ValueError("pub.dev metadata has no selected latest release")
    pubspec = latest.get("pubspec")
    dependencies: list[dict[str, Any] | None] = []
    if isinstance(pubspec, dict):
        for field, kind in (("dependencies", "runtime"),
                            ("dev_dependencies", "development")):
            values = pubspec.get(field)
            if not isinstance(values, dict):
                continue
            for name, requirement in values.items():
                if isinstance(requirement, str):
                    normalized = requirement
                elif requirement is None:
                    normalized = None
                else:
                    normalized = json.dumps(
                        requirement, ensure_ascii=False, sort_keys=True,
                        separators=(",", ":"),
                    )
                dependencies.append(_dependency(name, normalized, kind))
    return _record(
        "pub", package,
        _release(dated[0][1], dated[0][0], source_url) if dated else None,
        _release(dated[-1][1], dated[-1][0], source_url) if dated else None,
        latest["version"], dependencies,
        [("versions-and-dependencies", source_url, "hosted-pub-repository-v2")],
        collected_at,
        dependency_status="known" if isinstance(pubspec, dict) else "unavailable",
    )


def _varint(data: bytes, offset: int) -> tuple[int, int]:
    value = shift = 0
    while offset < len(data):
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7f) << shift
        if byte < 0x80:
            return value, offset
        shift += 7
        if shift > 70:
            break
    raise ValueError("invalid protobuf varint")


def _protobuf_fields(data: bytes) -> Iterator[tuple[int, int, int | bytes]]:
    offset = 0
    while offset < len(data):
        tag, offset = _varint(data, offset)
        number, wire = tag >> 3, tag & 7
        if number == 0:
            raise ValueError("protobuf field zero is invalid")
        if wire == 0:
            value, offset = _varint(data, offset)
            yield number, wire, value
        elif wire == 2:
            size, offset = _varint(data, offset)
            end = offset + size
            if end > len(data):
                raise ValueError("truncated protobuf field")
            yield number, wire, data[offset:end]
            offset = end
        elif wire == 1:
            end = offset + 8
            if end > len(data):
                raise ValueError("truncated fixed64 protobuf field")
            yield number, wire, data[offset:end]
            offset = end
        elif wire == 5:
            end = offset + 4
            if end > len(data):
                raise ValueError("truncated fixed32 protobuf field")
            yield number, wire, data[offset:end]
            offset = end
        else:
            raise ValueError(f"unsupported protobuf wire type: {wire}")


def _protobuf_strings(data: bytes, number: int) -> list[str]:
    return [
        bytes(value).decode("utf-8") for field, wire, value in _protobuf_fields(data)
        if field == number and wire == 2
    ]


def _signed_payload(body: bytes) -> bytes:
    decoded = gzip.decompress(body) if body.startswith(b"\x1f\x8b") else body
    payloads = [bytes(value) for number, wire, value in _protobuf_fields(decoded)
                if number == 1 and wire == 2]
    if len(payloads) != 1:
        raise ValueError("Hex signed registry object has no unique payload")
    return payloads[0]


def hex_package_names(body: bytes) -> list[str]:
    """Decode the official signed Hex `/names` registry index."""
    payload = _signed_payload(body)
    names: list[str] = []
    repository = None
    for number, wire, value in _protobuf_fields(payload):
        if number == 1 and wire == 2:
            package_names = _protobuf_strings(bytes(value), 1)
            if len(package_names) != 1:
                raise ValueError("Hex names entry has no unique name")
            names.append(package_names[0])
        elif number == 2 and wire == 2:
            repository = bytes(value).decode("utf-8")
    if repository != "hexpm" or not names:
        raise ValueError("Hex names index is empty or belongs to another repository")
    return sorted(set(names))


def _hex_timestamp(data: bytes) -> str | None:
    seconds = nanos = None
    for number, wire, value in _protobuf_fields(data):
        if number == 1 and wire == 0:
            seconds = int(value)
        elif number == 2 and wire == 0:
            nanos = int(value)
    if seconds is None:
        return None
    value = datetime.fromtimestamp(seconds, timezone.utc)
    if nanos:
        value = value.replace(microsecond=nanos // 1000)
    return value.isoformat().replace("+00:00", "Z")


def _hex_dependency(data: bytes) -> dict[str, Any] | None:
    values: dict[int, Any] = {}
    for number, wire, value in _protobuf_fields(data):
        if wire == 2:
            values[number] = bytes(value).decode("utf-8")
        elif wire == 0:
            values[number] = int(value)
    target = values.get(5)
    if values.get(4) and values.get(4) != values.get(1):
        target = f"app:{values[4]}" + (f";repository:{target}" if target else "")
    elif target:
        target = f"repository:{target}"
    return _dependency(
        values.get(1), values.get(2), "runtime",
        optional=values.get(3) == 1, target=target,
    )


def hex_package(body: bytes, package: str, source_url: str,
                collected_at: str) -> dict[str, Any]:
    """Normalize one signed Hex registry-v2 package stream."""
    payload = _signed_payload(body)
    name = repository = None
    releases: list[dict[str, Any]] = []
    for number, wire, value in _protobuf_fields(payload):
        if number == 1 and wire == 2:
            release: dict[str, Any] = {
                "dependencies": [], "published_at": None, "retired": False,
            }
            for field, child_wire, child in _protobuf_fields(bytes(value)):
                if field == 1 and child_wire == 2:
                    release["version"] = bytes(child).decode("utf-8")
                elif field == 3 and child_wire == 2:
                    release["dependencies"].append(_hex_dependency(bytes(child)))
                elif field == 4 and child_wire == 2:
                    release["retired"] = True
                elif field == 7 and child_wire == 2:
                    release["published_at"] = _hex_timestamp(bytes(child))
            if isinstance(release.get("version"), str):
                releases.append(release)
        elif number == 2 and wire == 2:
            name = bytes(value).decode("utf-8")
        elif number == 3 and wire == 2:
            repository = bytes(value).decode("utf-8")
    if name != package or repository != "hexpm" or not releases:
        raise ValueError("Hex package registry identity or history is invalid")
    dated = sorted(
        (item["published_at"], item["version"]) for item in releases
        if item.get("published_at") is not None
    )
    available = [item for item in releases if not item["retired"]]
    if not available:
        raise ValueError("Hex package has no non-retired release")
    stable = [item for item in available if "-" not in item["version"]]
    selected = max(stable or available, key=lambda item: _semver_key(item["version"]))
    return _record(
        "hex", package,
        _release(dated[0][1], dated[0][0], source_url) if dated else None,
        _release(dated[-1][1], dated[-1][0], source_url) if dated else None,
        selected["version"], selected["dependencies"],
        [("versions-and-dependencies", source_url, "hex-registry-v2-protobuf")],
        collected_at,
    )


_HACKAGE_CABAL_PATH = re.compile(
    r"(?P<package>[^/]+)/(?P<version>[0-9]+(?:\.[0-9]+)*)/(?P=package)\.cabal\Z"
)


def _cabal_dependencies(text: str) -> list[dict[str, Any] | None]:
    """Conservatively union build-depends fields from the selected Cabal file."""
    fields: list[str] = []
    current: list[str] | None = None
    for line in text.splitlines():
        match = re.match(r"^\s*build-depends\s*:\s*(.*)$", line, re.IGNORECASE)
        if match:
            current = [match.group(1)]
            fields.append(current[0])
            continue
        if current is not None and re.match(r"^\s+", line):
            fields[-1] += " " + line.strip()
        else:
            current = None
    dependencies: list[dict[str, Any] | None] = []
    for field in fields:
        for raw in re.split(r",(?![^()]*\))", field):
            item = raw.strip()
            name_match = re.match(r"^([A-Za-z0-9][A-Za-z0-9-]*)", item)
            if name_match:
                requirement = item[name_match.end():].strip() or None
                dependencies.append(_dependency(name_match.group(1), requirement))
    return dependencies


def ingest_hackage_index(archive_path: Path, source_url: str, collected_at: str,
                         *, root: Path | None = None,
                         packages: Iterable[str] | None = None) -> dict[str, Any]:
    """Stream the official Hackage security index and publish provider records."""
    started = time.monotonic()
    wanted = set(packages) if packages is not None else None
    history: dict[str, dict[str, Any]] = {}
    with tarfile.open(archive_path, mode="r|gz") as archive:
        for member in archive:
            match = _HACKAGE_CABAL_PATH.fullmatch(member.name)
            if not member.isfile() or match is None:
                continue
            package, version = match.group("package"), match.group("version")
            state = history.setdefault(package, {"versions": {}, "selected": None})
            timestamp = datetime.fromtimestamp(member.mtime, timezone.utc).isoformat().replace(
                "+00:00", "Z") if member.mtime > 0 else None
            version_state = state["versions"].setdefault(
                version, {"published_at": timestamp, "manifest": b""})
            if version_state["published_at"] is None and timestamp is not None:
                version_state["published_at"] = timestamp
            handle = archive.extractfile(member)
            if handle is None:
                raise ValueError(f"unreadable Hackage index member: {member.name}")
            version_state["manifest"] = handle.read()
    records: list[dict[str, Any]] = []
    dated_records = dependency_edges = excluded = 0
    for package, state in sorted(history.items()):
        if wanted is not None and package not in wanted:
            continue
        versions = state["versions"]
        selected_version = max(versions, key=lambda value: tuple(map(int, value.split("."))))
        selected = versions[selected_version]
        dated = sorted(
            (item["published_at"], version) for version, item in versions.items()
            if item["published_at"] is not None
        )
        try:
            manifest = selected["manifest"].decode("utf-8")
        except UnicodeDecodeError:
            excluded += 1
            continue
        record = _record(
            "hackage", package,
            _release(dated[0][1], dated[0][0], source_url) if dated else None,
            _release(dated[-1][1], dated[-1][0], source_url) if dated else None,
            selected_version, _cabal_dependencies(manifest),
            [("versions-and-dependencies", source_url, "hackage-security-index")],
            collected_at,
        )
        records.append(record)
        dated_records += int(bool(dated))
        dependency_edges += len(record["dependencies"])
    if root is not None:
        publish_package_records(root, records)
    return {
        "ecosystem": "hackage", "archive_bytes": archive_path.stat().st_size,
        "registry_packages": len(history), "selected_packages": len(records),
        "dated_records": dated_records, "dependency_edges": dependency_edges,
        "excluded_invalid_utf8": excluded,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def _julia_version_ranges(value: str, selected: str) -> bool:
    """Match General registry range keys closely enough for Deps/Compat lookup."""
    selected_public = selected.split("+", 1)[0].split("-", 1)[0]
    selected_parts = tuple(int(item) for item in selected_public.split("."))
    for alternative in value.split(","):
        start, separator, end = alternative.strip().partition("-")
        start, end = start.strip(), end.strip()
        start_parts = tuple(int(item) for item in start.split(".")) if start else ()
        end_parts = tuple(int(item) for item in end.split(".")) if separator and end else start_parts
        width = max(len(selected_parts), len(start_parts), len(end_parts))
        candidate = selected_parts + (0,) * (width - len(selected_parts))
        lower = start_parts + (0,) * (width - len(start_parts))
        upper = end_parts + (999999,) * (width - len(end_parts))
        if lower <= candidate <= upper:
            return True
    return False


def julia_registration_history(repository: Path) -> dict[tuple[str, str], str]:
    """Read version registration commits from the official General Git stream."""
    command = [
        "git", "-C", str(repository), "log", "--reverse", "--format=@@%cI",
        "--unified=0", "--", ":(glob)**/Versions.toml",
    ]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, encoding="utf-8")
    if process.stdout is None:
        raise RuntimeError("unable to read Julia General Git history")
    timestamp = package = None
    registrations: dict[tuple[str, str], str] = {}
    path_pattern = re.compile(r"^\+\+\+ b/(?:.*/)?([^/]+)/Versions\.toml$")
    version_pattern = re.compile(r'^\+\["([^"]+)"\]$')
    for raw in process.stdout:
        line = raw.rstrip("\n")
        if line.startswith("@@") and not line.startswith("@@ -"):
            timestamp = _timestamp(line[2:])
        elif match := path_pattern.match(line):
            package = match.group(1)
        elif package and timestamp and (match := version_pattern.match(line)):
            registrations.setdefault((package, match.group(1)), timestamp)
    if process.wait() != 0:
        raise subprocess.CalledProcessError(process.returncode, command)
    return registrations


def ingest_julia_general(repository: Path, source_url: str, collected_at: str,
                         *, root: Path | None = None,
                         packages: Iterable[str] | None = None) -> dict[str, Any]:
    """Parse the complete official General registry and its registration stream."""
    started = time.monotonic()
    registrations = julia_registration_history(repository)
    wanted = set(packages) if packages is not None else None
    records: list[dict[str, Any]] = []
    registry_packages = dated_records = dependency_edges = 0
    for versions_path in sorted(repository.glob("**/Versions.toml")):
        package_path = versions_path.with_name("Package.toml")
        if not package_path.is_file():
            continue
        package_metadata = tomllib.loads(package_path.read_text(encoding="utf-8"))
        package = package_metadata.get("name")
        if not isinstance(package, str) or not package:
            continue
        versions = tomllib.loads(versions_path.read_text(encoding="utf-8"))
        active = [version for version, info in versions.items()
                  if not isinstance(info, dict) or info.get("yanked") is not True]
        if not active:
            continue
        registry_packages += 1
        if wanted is not None and package not in wanted:
            continue
        selected = max(active, key=_semver_key)
        dated = sorted((timestamp, version) for version in versions
                       if (timestamp := registrations.get((package, version))) is not None)
        deps_path = versions_path.with_name("Deps.toml")
        compat_path = versions_path.with_name("Compat.toml")
        dep_names: dict[str, str] = {}
        compat: dict[str, str] = {}
        if deps_path.is_file():
            for version_range, values in tomllib.loads(
                    deps_path.read_text(encoding="utf-8")).items():
                if _julia_version_ranges(version_range, selected) and isinstance(values, dict):
                    dep_names.update({str(name): str(uuid) for name, uuid in values.items()})
        if compat_path.is_file():
            for version_range, values in tomllib.loads(
                    compat_path.read_text(encoding="utf-8")).items():
                if _julia_version_ranges(version_range, selected) and isinstance(values, dict):
                    compat.update({str(name): str(req) for name, req in values.items()})
        dependencies = [_dependency(name, compat.get(name)) for name in dep_names]
        record = _record(
            "julia", package,
            _release(dated[0][1], dated[0][0], source_url) if dated else None,
            _release(dated[-1][1], dated[-1][0], source_url) if dated else None,
            selected, dependencies,
            [("versions-and-dependencies", source_url, "julia-general-git-registry")],
            collected_at,
        )
        records.append(record)
        dated_records += int(bool(dated))
        dependency_edges += len(record["dependencies"])
    if root is not None:
        publish_package_records(root, records)
    return {
        "ecosystem": "julia", "registry_packages": registry_packages,
        "selected_packages": len(records),
        "dated_records": dated_records, "dependency_edges": dependency_edges,
        "registration_events": len(registrations),
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def cpan_records(releases: Iterable[dict[str, Any]], source_url: str,
                 collected_at: str) -> list[dict[str, Any]]:
    """Normalize a streamed MetaCPAN release population by distribution."""
    histories: dict[str, list[dict[str, Any]]] = {}
    for release in releases:
        distribution = release.get("distribution")
        version = release.get("version")
        timestamp = _timestamp(release.get("date"))
        if isinstance(distribution, str) and distribution and version is not None and timestamp:
            histories.setdefault(distribution, []).append({**release, "timestamp": timestamp})
    records: list[dict[str, Any]] = []
    for package, history in sorted(histories.items()):
        history.sort(key=lambda item: (item["timestamp"], str(item["version"])))
        latest = [item for item in history if item.get("status") == "latest"]
        current = [item for item in history if item.get("status") != "backpan"]
        selected = (latest or current or history)[-1]
        dependencies = []
        for raw in selected.get("dependency") or []:
            if not isinstance(raw, dict) or raw.get("relationship") != "requires":
                continue
            kind = {"runtime": "runtime", "build": "build", "configure": "build",
                    "test": "development", "develop": "development"}.get(
                        raw.get("phase"), "unknown")
            dependencies.append(_dependency(
                raw.get("module"), raw.get("version"), kind, target="cpan-module",
            ))
        records.append(_record(
            "cpan", package,
            _release(str(history[0]["version"]), history[0]["timestamp"], source_url),
            _release(str(history[-1]["version"]), history[-1]["timestamp"], source_url),
            str(selected["version"]), dependencies,
            [("versions-and-dependencies", source_url, "metacpan-release-scroll")],
            collected_at,
        ))
    return records

