"""Bulk package-universe parsers for official registry snapshots and indexes."""
from __future__ import annotations

import csv
import gzip
import re
import sys
import tarfile
import time
from functools import cmp_to_key
from io import RawIOBase, TextIOWrapper
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable

from .package_metadata import (
    CRATES_DUMP,
    _dependency,
    _record,
    _release,
    _timestamp,
    publish_package_records,
)

RUBYGEMS_DUMP_LIST = (
    "https://s3-us-west-2.amazonaws.com/rubygems-dumps/"
    "?prefix=production/public_postgresql"
)
RUBYGEMS_COMPACT_VERSIONS = "https://rubygems.org/versions"
RUBYGEMS_COMPACT_INFO = "https://rubygems.org/info"

RecordSink = Callable[[dict[str, Any]], None]


def _truthy(value: Any) -> bool:
    return str(value).lower() in {"t", "true", "1"}


def _update_history(state: dict[str, Any], version: str, raw_timestamp: str) -> None:
    timestamp = _timestamp(raw_timestamp)
    if timestamp is None:
        return
    release = (timestamp, version)
    if state.get("first") is None or release < state["first"]:
        state["first"] = release
    if state.get("last") is None or release > state["last"]:
        state["last"] = release


_SEMVER = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)


def _semver_parts(value: str) -> tuple[tuple[int, int, int], tuple[str, ...] | None] | None:
    match = _SEMVER.fullmatch(value)
    if match is None:
        return None
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))), prerelease


def _compare_semver(left: str, right: str) -> int:
    left_parts = _semver_parts(left)
    right_parts = _semver_parts(right)
    if left_parts is None or right_parts is None:
        return (left > right) - (left < right)
    if left_parts[0] != right_parts[0]:
        return (left_parts[0] > right_parts[0]) - (left_parts[0] < right_parts[0])
    left_pre, right_pre = left_parts[1], right_parts[1]
    if left_pre is None or right_pre is None:
        return (left_pre is None) - (right_pre is None)
    for left_item, right_item in zip(left_pre, right_pre):
        if left_item == right_item:
            continue
        left_numeric = left_item.isdigit()
        right_numeric = right_item.isdigit()
        if left_numeric and right_numeric:
            return (int(left_item) > int(right_item)) - (int(left_item) < int(right_item))
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return (left_item > right_item) - (left_item < right_item)
    return (len(left_pre) > len(right_pre)) - (len(left_pre) < len(right_pre))


def _prefer_crate_candidate(current: dict[str, str] | None,
                            candidate: dict[str, str]) -> dict[str, str]:
    if current is None or _compare_semver(candidate["version"], current["version"]) > 0:
        return candidate
    return current


class _UnseekableMember(RawIOBase):
    def __init__(self, handle: Any) -> None:
        self.handle = handle

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return False

    def readinto(self, buffer) -> int:  # type: ignore[override]
        chunk = self.handle.read(len(buffer))
        buffer[:len(chunk)] = chunk
        return len(chunk)


def _tar_csv_rows(archive: tarfile.TarFile, member: tarfile.TarInfo):
    handle = archive.extractfile(member)
    if handle is None:
        return
    csv.field_size_limit(min(sys.maxsize, 2 ** 31 - 1))
    yield from csv.DictReader(TextIOWrapper(
        _UnseekableMember(handle), encoding="utf-8-sig", newline=""))


def ingest_crates_dump(archive_path: Path, source_url: str, collected_at: str,
                       *, root: Path | None = None,
                       packages: Iterable[str] | None = None,
                       record_sink: RecordSink | None = None) -> dict[str, Any]:
    """Parse a crates.io dump and optionally publish a selected package population.

    A stable non-yanked SemVer wins. A prerelease is selected only when a crate
    has no stable non-yanked version. Build metadata does not affect precedence.
    """
    started = time.monotonic()
    package_filter = set(packages) if packages is not None else None
    crates: dict[str, str] = {}
    history: dict[str, dict[str, Any]] = {}
    dependencies: dict[str, list[dict[str, Any] | None]] = {}
    selected_by_version: dict[str, str] = {}
    invalid_semver_versions = 0
    dependency_rows_before_versions = False

    def finish_versions() -> None:
        if selected_by_version:
            return
        for crate_id, state in history.items():
            candidate = state.get("stable") or state.get("prerelease") or state.get("fallback")
            if candidate is not None:
                state["selected"] = candidate
                selected_by_version[candidate["id"]] = crate_id

    with tarfile.open(archive_path, mode="r|gz") as archive:
        for member in archive:
            name = PurePosixPath(member.name).name
            if name == "crates.csv":
                for row in _tar_csv_rows(archive, member):
                    crates[row["id"]] = row["name"]
            elif name == "versions.csv":
                for row in _tar_csv_rows(archive, member):
                    crate_id = row.get("crate_id", "")
                    version = row.get("num", "")
                    if not crate_id or not version:
                        continue
                    state = history.setdefault(crate_id, {
                        "first": None, "last": None, "stable": None,
                        "prerelease": None, "fallback": None,
                    })
                    _update_history(state, version, row.get("created_at", ""))
                    if _truthy(row.get("yanked")):
                        continue
                    candidate = {"id": row["id"], "version": version,
                                 "created_at": row.get("created_at", "")}
                    parts = _semver_parts(version)
                    if parts is None:
                        invalid_semver_versions += 1
                        fallback = state.get("fallback")
                        if fallback is None or candidate["created_at"] > fallback["created_at"]:
                            state["fallback"] = candidate
                    elif parts[1] is None:
                        state["stable"] = _prefer_crate_candidate(state.get("stable"), candidate)
                    else:
                        state["prerelease"] = _prefer_crate_candidate(
                            state.get("prerelease"), candidate)
                finish_versions()
            elif name == "dependencies.csv":
                if not selected_by_version:
                    dependency_rows_before_versions = True
                    continue
                for row in _tar_csv_rows(archive, member):
                    version_id = row.get("version_id", "")
                    if version_id not in selected_by_version:
                        continue
                    # ``crate_id`` identifies the actual package; ``explicit_name``
                    # is the Cargo.toml alias when the dependency was renamed.
                    target_name = crates.get(row.get("crate_id", "")) or row.get("explicit_name")
                    kind = {"0": "runtime", "1": "development", "2": "build"}.get(
                        row.get("kind", ""), "unknown")
                    dependencies.setdefault(version_id, []).append(_dependency(
                        target_name, row.get("req"), kind,
                        optional=_truthy(row.get("optional")), target=row.get("target")))

    if dependency_rows_before_versions:
        raise ValueError("crates.io dump placed dependencies before versions")
    if not crates or not history:
        raise ValueError("crates.io dump did not contain usable crates and versions tables")

    total_records = dated_records = dependency_edges = published_records = 0
    prerelease_fallbacks = 0
    for crate_id, state in sorted(history.items(), key=lambda item: crates.get(item[0], "")):
        package = crates.get(crate_id)
        selected = state.get("selected")
        if package is None or selected is None:
            continue
        first = state.get("first")
        last = state.get("last")
        record = _record(
            "crates", package,
            _release(first[1], first[0], source_url) if first else None,
            _release(last[1], last[0], source_url) if last else None,
            selected["version"], dependencies.get(selected["id"], []),
            [("versions-and-dependencies", source_url, "crates-io-database-dump")],
            collected_at,
        )
        total_records += 1
        dated_records += int(first is not None and last is not None)
        dependency_edges += len(record["dependencies"])
        prerelease_fallbacks += int(state.get("stable") is None and state.get("prerelease") is not None)
        if record_sink is not None:
            record_sink(record)
        if root is not None and (package_filter is None or package in package_filter):
            publish_package_records(root, [record])
            published_records += 1

    return {
        "ecosystem": "crates",
        "archive_bytes": archive_path.stat().st_size,
        "records": total_records,
        "dated_records": dated_records,
        "dependency_edges": dependency_edges,
        "published_records": published_records,
        "prerelease_fallbacks": prerelease_fallbacks,
        "invalid_semver_versions": invalid_semver_versions,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def _pg_copy_value(value: str) -> str | None:
    if value == r"\N":
        return None
    escapes = {"b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t", "v": "\v"}
    output: list[str] = []
    index = 0
    while index < len(value):
        if value[index] != "\\" or index + 1 >= len(value):
            output.append(value[index])
            index += 1
            continue
        index += 1
        if value[index] in "01234567":
            end = index
            while end < min(index + 3, len(value)) and value[end] in "01234567":
                end += 1
            output.append(chr(int(value[index:end], 8)))
            index = end
        else:
            output.append(escapes.get(value[index], value[index]))
            index += 1
    return "".join(output)


_COPY = re.compile(r'^COPY public\.([a-z_]+) \((.*)\) FROM stdin;$')


def _rubygems_sql_lines(archive_path: Path):
    with tarfile.open(archive_path, mode="r:") as archive:
        members = [member for member in archive.getmembers()
                   if PurePosixPath(member.name).name == "PostgreSQL.sql.gz"]
        if len(members) != 1:
            raise ValueError("RubyGems dump must contain one PostgreSQL.sql.gz")
        compressed = archive.extractfile(members[0])
        if compressed is None:
            raise ValueError("RubyGems dump SQL member is unreadable")
        with gzip.GzipFile(fileobj=compressed) as stream:
            yield from TextIOWrapper(stream, encoding="utf-8", newline="")


def _rubygems_copy_rows(archive_path: Path, selected_tables: set[str]):
    table: str | None = None
    columns: list[str] = []
    for raw_line in _rubygems_sql_lines(archive_path):
        line = raw_line.rstrip("\n")
        if table is None:
            match = _COPY.match(line)
            if match and match.group(1) in selected_tables:
                table = match.group(1)
                columns = [column.strip().strip('"') for column in match.group(2).split(",")]
            continue
        if line == r"\.":
            table = None
            columns = []
            continue
        values = line.split("\t")
        if len(values) != len(columns):
            raise ValueError(f"RubyGems {table} COPY row has {len(values)} fields, expected {len(columns)}")
        yield table, dict(zip(columns, (_pg_copy_value(value) for value in values)))


def _gem_segments(value: str) -> tuple[int | str, ...]:
    normalized = re.sub(r"-", ".pre.", value.lower())
    segments: list[int | str] = []
    for item in re.findall(r"[0-9]+|[a-z]+", normalized):
        segments.append(int(item) if item.isdigit() else item)
    while segments and segments[-1] == 0:
        segments.pop()
    return tuple(segments)


def _compare_gem_versions(left: str, right: str) -> int:
    left_segments = _gem_segments(left)
    right_segments = _gem_segments(right)
    for index in range(max(len(left_segments), len(right_segments))):
        left_item = left_segments[index] if index < len(left_segments) else 0
        right_item = right_segments[index] if index < len(right_segments) else 0
        if left_item == right_item:
            continue
        if isinstance(left_item, str) != isinstance(right_item, str):
            return -1 if isinstance(left_item, str) else 1
        return (left_item > right_item) - (left_item < right_item)
    return 0


def _prefer_gem_candidate(current: dict[str, Any] | None,
                          candidate: dict[str, Any]) -> dict[str, Any]:
    if current is None:
        return candidate
    comparison = _compare_gem_versions(candidate["version"], current["version"])
    if comparison > 0:
        return candidate
    if comparison == 0:
        current["ids"].append(candidate["ids"][0])
        current["platforms"].append(candidate["platforms"][0])
    return current


def ingest_rubygems_dump(archive_path: Path, source_url: str, collected_at: str,
                         *, root: Path | None = None,
                         packages: Iterable[str] | None = None,
                         record_sink: RecordSink | None = None) -> dict[str, Any]:
    """Parse the sanitized weekly RubyGems dump and optionally publish records.

    The official ``latest`` flag defines the dependency version. When the same
    canonical version has several platform rows, their scoped dependencies are
    unioned into the package record.
    """
    started = time.monotonic()
    package_filter = set(packages) if packages is not None else None
    gems: dict[str, dict[str, Any]] = {}
    history: dict[str, dict[str, Any]] = {}
    for table, row in _rubygems_copy_rows(archive_path, {"rubygems", "versions"}):
        if table == "rubygems":
            gems[str(row["id"])] = {"name": row["name"], "indexed": _truthy(row["indexed"])}
            continue
        gem_id = str(row.get("rubygem_id") or "")
        version = str(row.get("canonical_number") or row.get("number") or "")
        if not gem_id or not version:
            continue
        state = history.setdefault(gem_id, {"first": None, "last": None,
                                            "latest": None, "fallback": None})
        _update_history(state, version, str(row.get("created_at") or ""))
        if not _truthy(row.get("indexed")) or row.get("yanked_at") is not None:
            continue
        if _truthy(row.get("prerelease")):
            continue
        candidate = {"version": version, "ids": [str(row["id"])],
                     "platforms": [str(row.get("gem_platform") or row.get("platform") or "ruby")]}
        state["fallback"] = _prefer_gem_candidate(state.get("fallback"), candidate)
        if _truthy(row.get("latest")):
            latest_candidate = {"version": version, "ids": [str(row["id"])],
                                "platforms": list(candidate["platforms"])}
            state["latest"] = _prefer_gem_candidate(state.get("latest"), latest_candidate)

    selected_by_version: dict[str, str] = {}
    for gem_id, state in history.items():
        state["selected"] = state.get("latest") or state.get("fallback")
        if state["selected"] is not None:
            for version_id in state["selected"]["ids"]:
                selected_by_version[version_id] = gem_id

    dependencies: dict[str, list[dict[str, Any] | None]] = {}
    for _, row in _rubygems_copy_rows(archive_path, {"dependencies"}):
        version_id = str(row.get("version_id") or "")
        gem_id = selected_by_version.get(version_id)
        if gem_id is None:
            continue
        target = gems.get(str(row.get("rubygem_id") or ""), {}).get("name")
        name = target or row.get("unresolved_name")
        scope = str(row.get("scope") or "")
        kind = {"runtime": "runtime", "development": "development"}.get(scope, "unknown")
        dependencies.setdefault(gem_id, []).append(
            _dependency(name, row.get("requirements"), kind))

    total_records = dated_records = dependency_edges = published_records = 0
    platform_union_records = fallback_selections = 0
    ordered = sorted(history.items(), key=lambda item: gems.get(item[0], {}).get("name", ""))
    for gem_id, state in ordered:
        gem = gems.get(gem_id)
        selected = state.get("selected")
        if gem is None or not gem["indexed"] or selected is None:
            continue
        package = str(gem["name"])
        first = state.get("first")
        last = state.get("last")
        record = _record(
            "rubygems", package,
            _release(first[1], first[0], source_url) if first else None,
            _release(last[1], last[0], source_url) if last else None,
            selected["version"], dependencies.get(gem_id, []),
            [("versions-and-dependencies", source_url, "rubygems-weekly-postgresql-dump")],
            collected_at,
        )
        total_records += 1
        dated_records += int(first is not None and last is not None)
        dependency_edges += len(record["dependencies"])
        platform_union_records += int(len(set(selected["platforms"])) > 1)
        fallback_selections += int(state.get("latest") is None)
        if record_sink is not None:
            record_sink(record)
        if root is not None and (package_filter is None or package in package_filter):
            publish_package_records(root, [record])
            published_records += 1

    return {
        "ecosystem": "rubygems",
        "archive_bytes": archive_path.stat().st_size,
        "records": total_records,
        "dated_records": dated_records,
        "dependency_edges": dependency_edges,
        "published_records": published_records,
        "platform_union_records": platform_union_records,
        "fallback_selections": fallback_selections,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def rubygems_compact_checksums(body: str) -> dict[str, str]:
    """Return the last `/versions` info checksum for every current gem name."""
    checksums: dict[str, str] = {}
    data = False
    for line in body.splitlines():
        if not data:
            data = line == "---"
            continue
        if not line:
            continue
        parts = line.rsplit(" ", 2)
        if len(parts) != 3:
            raise ValueError(f"invalid RubyGems compact versions line: {line[:120]!r}")
        name, versions, checksum = parts
        if versions.startswith("-") and "," not in versions:
            checksums.pop(name, None)
        else:
            checksums[name] = checksum
    return checksums


def rubygems_changed_checksums(previous: dict[str, str], current: dict[str, str]) -> list[str]:
    """Return names whose compact-index info object changed, including removals."""
    return sorted(name for name in set(previous) | set(current)
                  if previous.get(name) != current.get(name))


def rubygems_compact_info_record(package: str, body: str, source_url: str,
                                  collected_at: str) -> dict[str, Any]:
    """Normalize one compact-index info object (runtime dependencies only)."""
    rows: list[dict[str, Any]] = []
    data = False
    for line in body.splitlines():
        if not data:
            data = line == "---"
            continue
        if not line:
            continue
        version_platform, remainder = line.split(" ", 1)
        version = version_platform.split("-", 1)[0]
        dependency_text, requirement_text = remainder.split("|", 1)
        metadata = dict(item.split(":", 1) for item in requirement_text.split(",") if ":" in item)
        timestamp = _timestamp(metadata.get("created_at"))
        if timestamp is None:
            continue
        dependencies = []
        for item in filter(None, dependency_text.split(",")):
            name, requirement = item.split(":", 1)
            dependencies.append(_dependency(name, requirement.replace("&", ", "), "runtime"))
        rows.append({"version": version, "published_at": timestamp,
                     "dependencies": dependencies})
    if not rows:
        raise ValueError(f"RubyGems compact info has no dated versions for {package}")
    rows.sort(key=lambda row: row["published_at"])
    stable = [row for row in rows if all(isinstance(item, int) for item in _gem_segments(row["version"]))]
    candidates = stable or rows
    selected_version = max((row["version"] for row in candidates), key=cmp_to_key(_compare_gem_versions))
    selected_rows = [row for row in candidates if row["version"] == selected_version]
    dependencies = [dependency for row in selected_rows for dependency in row["dependencies"]]
    return _record(
        "rubygems", package,
        _release(rows[0]["version"], rows[0]["published_at"], source_url),
        _release(rows[-1]["version"], rows[-1]["published_at"], source_url),
        selected_version, dependencies,
        [("versions-and-dependencies", source_url, "rubygems-compact-index-v2-runtime")],
        collected_at,
    )
