from __future__ import annotations

import hashlib
import json
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import work_ledger
from .booster import owner_bucket, parse_ranges
from .refresh_policy import read_cache
from .registry_state import load_state


CATALOGS = {
    "pypi": "pypi-projects.txt",
    "rubygems": "rubygems-names.txt",
    "packagist": "packagist-packages.txt",
}
CATALOG_SOURCES = {
    "pypi": "https://pypi.org/simple/",
    "rubygems": "https://rubygems.org/names",
    "packagist": "https://repo.packagist.org/packages/list.json",
}
CATALOG_SCOPES = {
    "pypi": "PyPI Simple API project-name index",
    "rubygems": "RubyGems compact package-name index",
    "packagist": "Packagist package-name index",
}
RETRY_FIELDS = {
    "pypi": "retry_projects",
    "rubygems": "retry_gems",
    "packagist": "retry_packagist",
}


@dataclass(frozen=True)
class WorkerDecision:
    mode: str
    reason: str
    release: bool = False
    unit: str | None = None
    position: int | None = None


def _snapshot(entry: dict[str, Any], digest: str) -> str:
    value = entry.get("catalog_snapshot")
    if isinstance(value, str) and value:
        return value
    fetched = entry.get("catalog_fetched_at")
    if isinstance(fetched, str):
        try:
            return datetime.fromisoformat(fetched.replace("Z", "+00:00")).date().isoformat()
        except ValueError:
            pass
    return digest


def catalog_manifest(catalog: Path, source: str, state_path: Path) -> dict[str, Any]:
    if source not in CATALOGS:
        raise ValueError(f"unsupported ledger source {source!r}")
    body = catalog.read_bytes()
    try:
        names = body.decode("utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise ValueError(f"catalog {catalog} is not UTF-8") from error
    if any(not name for name in names):
        raise ValueError(f"catalog {catalog} contains an empty package name")
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    state = load_state(state_path).get("sources", {}).get(source, {})
    entry = state if isinstance(state, dict) else {}
    return {
        "catalog_bytes": len(body),
        "catalog_complete": True,
        "catalog_digest": digest,
        "catalog_scope": CATALOG_SCOPES[source],
        "catalog_size": len(names),
        "catalog_snapshot": _snapshot(entry, digest),
        "catalog_source": CATALOG_SOURCES[source],
    }


def write_catalog_manifest(catalog: Path, source: str, state_path: Path) -> Path:
    manifest = catalog.with_suffix(catalog.suffix + ".manifest.json")
    _write_json(manifest, catalog_manifest(catalog, source, state_path))
    return manifest


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent,
    )
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(value, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def ledger_decision(document: Any, source: str) -> WorkerDecision:
    if not isinstance(document, dict):
        return WorkerDecision("legacy", "ledger absent")
    if document.get("version") != work_ledger.VERSION or document.get("source") != source:
        return WorkerDecision("legacy", "ledger absent or incompatible")
    if not isinstance(document.get("catalog"), dict) or not document.get("units"):
        return WorkerDecision("legacy", "ledger is empty")
    return WorkerDecision("ledger", "ledger available")


def claim_decision(status: int, claim: Any, booster_exclusions: str) -> WorkerDecision:
    if status == 3:
        return WorkerDecision("legacy", "all ledger units are complete")
    if status != 0:
        return WorkerDecision("legacy", f"ledger claim failed with exit {status}")
    if not isinstance(claim, dict) or claim.get("status") != "claimed":
        return WorkerDecision("legacy", "ledger claim returned no reservation")
    units = claim.get("units")
    positions = claim.get("positions")
    if not isinstance(units, list) or len(units) != 1 or not isinstance(positions, dict):
        return WorkerDecision("legacy", "ledger claim did not contain exactly one unit")
    unit = units[0]
    position = positions.get(unit)
    try:
        bucket = int(unit, 16)
        normalized = work_ledger.unit_id(bucket)
    except (TypeError, ValueError):
        return WorkerDecision("legacy", "ledger claim contains an invalid unit", release=True)
    if type(position) is not int or position < 0 or normalized != unit:
        return WorkerDecision("legacy", "ledger claim contains an invalid position", release=True)
    if bucket in parse_ranges(booster_exclusions):
        return WorkerDecision(
            "legacy", "claimed unit intersects a live booster lease",
            release=True, unit=unit, position=position,
        )
    return WorkerDecision("ledger", "unit claimed", unit=unit, position=position)


def _catalog_names(catalog: Path) -> list[str]:
    names = catalog.read_text(encoding="utf-8").splitlines()
    if any(not name for name in names):
        raise ValueError(f"catalog {catalog} contains an empty package name")
    return names


def _claimed_catalog_names(catalog: Path, manifest_path: Path) -> list[str]:
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot load claimed catalog manifest {manifest_path}") from error
    if not isinstance(manifest, dict):
        raise ValueError("claimed catalog manifest must be an object")
    catalog_bytes = manifest.get("catalog_bytes")
    catalog_size = manifest.get("catalog_size")
    catalog_digest = manifest.get("catalog_digest")
    if type(catalog_bytes) is not int or catalog_bytes < 0:
        raise ValueError("claimed catalog byte size must be a non-negative integer")
    if type(catalog_size) is not int or catalog_size < 0:
        raise ValueError("claimed catalog size must be a non-negative integer")
    body = catalog.read_bytes()
    if len(body) < catalog_bytes:
        raise ValueError("catalog is shorter than the claimed generation")
    claimed = body[:catalog_bytes]
    digest = "sha256:" + hashlib.sha256(claimed).hexdigest()
    if digest != catalog_digest:
        raise ValueError("catalog prefix differs from the claimed generation")
    try:
        names = claimed.decode("utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise ValueError(f"catalog {catalog} is not UTF-8") from error
    if any(not name for name in names) or len(names) != catalog_size:
        raise ValueError("claimed catalog prefix has a different package count")
    return names


def checkpoint_task(
    *, source: str, unit: str, claim_position: int, catalog: Path,
    manifest_path: Path, state_path: Path, cache_path: Path, report_path: Path,
) -> dict[str, Any]:
    if source not in CATALOGS:
        raise ValueError(f"unsupported ledger source {source!r}")
    bucket = int(unit, 16)
    if work_ledger.unit_id(bucket) != unit:
        raise ValueError(f"invalid ledger unit {unit!r}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    source_report = report.get("sources", {}).get(source, {})
    if (
        report.get("status") != "success"
        or report.get("interrupted") is True
        or not isinstance(source_report, dict)
        or source_report.get("status") != "success"
    ):
        raise ValueError(f"crawl report does not prove a successful {source} pass")

    names = _catalog_names(catalog)
    claimed_names = _claimed_catalog_names(catalog, manifest_path)
    owned = [name for name in claimed_names if owner_bucket(name) == bucket]
    owned_names = set(owned)
    state = load_state(state_path).get("sources", {}).get(source, {})
    if not isinstance(state, dict):
        raise ValueError(f"registry state has no {source} object")
    cursor = state.get("cursor", 0)
    catalog_size = state.get("catalog_size")
    if type(catalog_size) is not int or not len(claimed_names) <= catalog_size <= len(names):
        raise ValueError("crawl evidence uses a different catalog size")
    if type(cursor) is not int or not 0 <= cursor <= catalog_size:
        raise ValueError("registry state cursor is outside the catalog")
    if source_report.get("catalog_size") != catalog_size:
        raise ValueError("crawl evidence uses a different catalog size")
    if not 0 <= claim_position <= len(owned):
        raise ValueError("claimed position is outside the unit")

    # Bucket workers advance the global cursor across unowned names, so only
    # package-level verdict evidence may advance a claimed unit.
    position = claim_position
    checks, _refresh_cursor, _found = read_cache(cache_path)
    failures = state.get("failures", {})
    unavailable = state.get("unavailable", {})
    failure_names = set(failures) if isinstance(failures, dict) else set()
    retry_names = state.get(RETRY_FIELDS[source], [])
    if isinstance(retry_names, list):
        failure_names.update(name for name in retry_names if isinstance(name, str))
    proven = set(checks)
    if isinstance(unavailable, dict):
        proven.update(unavailable)
    proven.update(failure_names)
    while position < len(owned) and owned[position] in proven:
        position += 1
    unit_failures = len(failure_names & owned_names)
    task = {
        "complete": position == len(owned) and unit_failures == 0,
        "failures": unit_failures,
        "position": position,
        "size": len(owned),
        "unit": unit,
    }
    source_report["task"] = task
    _write_json(report_path, report)
    return task
