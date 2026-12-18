#!/usr/bin/env python3
"""Stage PyPI package records from paged BigQuery JSON results.

The BigQuery table can contain deleted projects and many releases per project.
This importer keeps only names present in a captured PyPI Simple JSON index and
uses PEP 440 ordering to select the release whose ``requires_dist`` is retained.
"""
from __future__ import annotations

import argparse
import json
import re
import sqlite3
import sys
from itertools import groupby
from pathlib import Path
from typing import Any, Iterable

from packaging.version import InvalidVersion, Version

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from global_executables.package_metadata import (  # noqa: E402
    _PYPI_REQUIREMENT,
    _dependency,
    _record,
    _release,
    _timestamp,
    publish_package_records,
    pypi_project_names,
)

SOURCE_URL = (
    "https://console.cloud.google.com/bigquery?"
    "p=bigquery-public-data&d=pypi&t=distribution_metadata&page=table"
)


def normalized_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def connect(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(path)
    connection.execute("PRAGMA journal_mode=WAL")
    connection.execute("PRAGMA synchronous=NORMAL")
    return connection


def init_database(database: Path, simple_json: Path) -> None:
    database.parent.mkdir(parents=True, exist_ok=True)
    if database.exists():
        database.unlink()
    value = json.loads(simple_json.read_text(encoding="utf-8"))
    names = pypi_project_names(value)
    with connect(database) as connection:
        connection.executescript(
            """
            CREATE TABLE live_names (
              normalized TEXT PRIMARY KEY,
              package TEXT NOT NULL
            );
            CREATE TABLE releases (
              normalized TEXT NOT NULL,
              version TEXT NOT NULL,
              upload_time TEXT,
              requires_dist TEXT NOT NULL,
              UNIQUE(normalized, version, upload_time, requires_dist)
            );
            CREATE INDEX releases_by_name ON releases(normalized);
            """
        )
        connection.executemany(
            "INSERT INTO live_names(normalized, package) VALUES (?, ?)",
            ((normalized_name(name), name) for name in names),
        )


def _requires_dist(value: Any) -> list[str] | None:
    if value is None:
        return None
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return [value]
    if not isinstance(value, list):
        return None
    result = []
    for item in value:
        if isinstance(item, str):
            result.append(item)
        elif isinstance(item, dict) and isinstance(item.get("v"), str):
            result.append(item["v"])
    return result


def add_page(database: Path, page: Path) -> int:
    rows = json.loads(page.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("BigQuery page is not a JSON array")
    prepared = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        name, version = row.get("name"), row.get("version")
        if not isinstance(name, str) or not name or not isinstance(version, str) or not version:
            continue
        requirements = _requires_dist(row.get("requires_dist"))
        prepared.append((
            normalized_name(name), version,
            row.get("upload_time") if isinstance(row.get("upload_time"), str) else None,
            json.dumps(requirements, ensure_ascii=False, separators=(",", ":"))
            if requirements is not None else "",
        ))
    with connect(database) as connection:
        before = connection.total_changes
        connection.executemany(
            "INSERT OR IGNORE INTO releases"
            "(normalized, version, upload_time, requires_dist) VALUES (?, ?, ?, ?)",
            prepared,
        )
        return connection.total_changes - before


def _dependencies(raw: str | None) -> tuple[list[dict[str, Any]], str]:
    if not raw:
        return [], "unavailable"
    values = json.loads(raw)
    dependencies = []
    for requirement in values:
        if not isinstance(requirement, str):
            continue
        match = _PYPI_REQUIREMENT.match(requirement)
        if not match:
            continue
        suffix = match.group(2).strip() or None
        optional = bool(suffix and re.search(r"\bextra\s*==", suffix))
        dependencies.append(_dependency(
            match.group(1), suffix, "optional" if optional else "runtime",
            optional=optional,
        ))
    return dependencies, "known"


def _selected_version(rows: list[tuple[str, str | None, str | None]]) -> str | None:
    valid = []
    for version, _, _ in rows:
        try:
            valid.append((Version(version), version))
        except InvalidVersion:
            continue
    return max(valid)[1] if valid else None


def build_record(
    package: str,
    rows: list[tuple[str, str | None, str | None]],
    collected_at: str,
) -> dict[str, Any]:
    dated = sorted(
        (timestamp, version)
        for version, upload_time, _ in rows
        if (timestamp := _timestamp(upload_time)) is not None
    )
    selected = _selected_version(rows)
    selected_requirements = next(
        (raw for version, _, raw in rows if version == selected and raw),
        None,
    )
    dependencies, status = _dependencies(selected_requirements)
    return _record(
        "pypi", package,
        _release(dated[0][1], dated[0][0], SOURCE_URL) if dated else None,
        _release(dated[-1][1], dated[-1][0], SOURCE_URL) if dated else None,
        selected, dependencies,
        [("versions-and-dependencies", SOURCE_URL, "pypi-bigquery-distribution-metadata")],
        collected_at,
        dependency_status=status,
    )


def finalize(database: Path, output_root: Path, collected_at: str) -> dict[str, int]:
    query = """
      SELECT l.normalized, l.package, r.version, r.upload_time, r.requires_dist
      FROM live_names AS l
      JOIN releases AS r USING (normalized)
      ORDER BY l.normalized, r.version, r.upload_time
    """
    records = invalid_versions = releases = 0
    with connect(database) as connection:
        cursor = connection.execute(query)
        for _, group in groupby(cursor, key=lambda row: row[0]):
            group_rows = list(group)
            package = group_rows[0][1]
            values = [(row[2], row[3], row[4]) for row in group_rows]
            releases += len(values)
            invalid_versions += sum(
                1 for version, _, _ in values if _is_invalid_version(version)
            )
            publish_package_records(
                output_root, [build_record(package, values, collected_at)]
            )
            records += 1
    return {
        "published_records": records,
        "matched_release_rows": releases,
        "invalid_pep440_versions": invalid_versions,
    }


def _is_invalid_version(value: str) -> bool:
    try:
        Version(value)
    except InvalidVersion:
        return True
    return False


def main(argv: Iterable[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    initialize = commands.add_parser("init")
    initialize.add_argument("--database", type=Path, required=True)
    initialize.add_argument("--simple-json", type=Path, required=True)
    page = commands.add_parser("add-page")
    page.add_argument("--database", type=Path, required=True)
    page.add_argument("--page", type=Path, required=True)
    finish = commands.add_parser("finalize")
    finish.add_argument("--database", type=Path, required=True)
    finish.add_argument("--output-root", type=Path, required=True)
    finish.add_argument("--collected-at", required=True)
    args = parser.parse_args(argv)
    if args.command == "init":
        init_database(args.database, args.simple_json)
        result: object = {"database": str(args.database)}
    elif args.command == "add-page":
        result = {"inserted_rows": add_page(args.database, args.page)}
    else:
        result = finalize(args.database, args.output_root, args.collected_at)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
