"""Validation for a materialized published dictionary.

``metadata.unique_executables`` and every field of ``data/aggregates.json`` are
reduced from executable records only. Package records are a separate writer's
tree and are not inputs to those totals. ``package_changes_affect_aggregates_or_metadata``
is the switch the publish gate calls; it stays false unless that reduction changes.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Iterable

from jsonschema import Draft202012Validator, FormatChecker, ValidationError
from referencing import Registry, Resource

from .model import filename, shard
from .package_metadata import package_record_path


WRITER_REFRESH = "refresh"
WRITER_PACKAGE_UNIVERSE = "package-universe"
WRITERS = (WRITER_REFRESH, WRITER_PACKAGE_UNIVERSE)

# Git-relative prefix whose records feed aggregates and metadata totals.
EXECUTABLE_AGGREGATE_PREFIX = "data/executables/"
PACKAGE_RECORD_PREFIX = "data/packages/"

_SCOPE_ORDER = (
    "schema",
    "executables",
    "aggregates",
    "metadata",
    "indexes",
    "history",
    "packages",
)
_REFRESH_SCOPES = ("executables", "aggregates", "metadata", "indexes", "history")
_PACKAGE_SCOPES = ("packages",)
_OPTIONAL_AGGREGATE_FIELDS = {
    "shard_length_stats",
    "length_counts",
    "length_mean",
    "length_sd",
}
_STAT_FIELDS = (
    "shard_counts",
    "shard_length_stats",
    "length_counts",
    "length_mean",
    "length_sd",
    "length_by_ecosystem",
    "ecosystem_counts",
    "commands_by_provider_count",
)


def aggregates_and_metadata_inputs() -> tuple[str, ...]:
    """Paths that feed metadata totals and aggregates. Package records are absent."""
    return (EXECUTABLE_AGGREGATE_PREFIX,)


def package_changes_affect_aggregates_or_metadata() -> bool:
    """Return whether a ``data/packages`` edit can change aggregates or metadata.

    It cannot. The publish gate calls this so a package-only dictionary commit
    does not reopen the executable reduction.
    """
    return False


def path_area(path: str) -> str:
    """Classify one git path as a dictionary validation area."""
    normalized = path.replace("\\", "/").lstrip("./")
    if normalized.startswith("schema/") or "/schema/" in f"/{normalized}":
        if normalized.startswith("schema/") or normalized.startswith("src/"):
            return "schema"
    if normalized == "data/packages" or normalized.startswith(PACKAGE_RECORD_PREFIX):
        return "packages"
    if normalized == "data/executables" or normalized.startswith(EXECUTABLE_AGGREGATE_PREFIX):
        return "executables"
    if normalized == "data/indexes" or normalized.startswith("data/indexes/"):
        return "indexes"
    if normalized == "data/metadata.json":
        return "metadata"
    if normalized == "data/aggregates.json":
        return "aggregates"
    if normalized == "data/history.json":
        return "history"
    if normalized.startswith("reports/"):
        return "reports"
    if normalized.startswith("data/"):
        return "other-data"
    return "unrelated"


def revalidation_scopes(writer: str, incoming_paths: Iterable[str]) -> tuple[str, ...]:
    """Scopes to revalidate after rebase. Empty means push the already validated tree.

    ``incoming_paths`` are paths the other dictionary writer introduced between
    the commit that was validated and the upstream the rebase landed on.
    """
    if writer not in WRITERS:
        raise ValueError(f"unknown dictionary writer: {writer}")
    areas = {path_area(path) for path in incoming_paths}
    selected: set[str] = set()
    if "schema" in areas:
        selected.add("schema")
    if writer == WRITER_REFRESH:
        if "executables" in areas:
            selected.update({"executables", "aggregates", "metadata"})
        if "indexes" in areas:
            selected.add("indexes")
        if "metadata" in areas:
            selected.add("metadata")
        if "aggregates" in areas:
            selected.add("aggregates")
        if "history" in areas:
            selected.add("history")
        if "other-data" in areas:
            selected.update({"executables", "aggregates", "metadata", "indexes", "history"})
        # Package commits are the other writer's tree. They do not feed totals.
        if "packages" in areas and package_changes_affect_aggregates_or_metadata():
            selected.update({"aggregates", "metadata"})
    elif "packages" in areas or "other-data" in areas or "schema" in areas:
        selected.add("packages")
    return tuple(scope for scope in _SCOPE_ORDER if scope in selected)


def _normalize(path: str) -> str:
    return path.replace("\\", "/").lstrip("./")


def _json(path: Path):
    return json.loads(path.read_text())


def _new_totals() -> dict:
    return {
        "commands": set(),
        "shard_counts": Counter(),
        "shard_moments": defaultdict(lambda: [0, 0]),
        "length_counts": Counter(),
        "length_total": 0,
        "length_squared_total": 0,
        "length_by_ecosystem": defaultdict(Counter),
        "ecosystem_counts": Counter(),
        "provider_counts": {"1": 0, "2": 0, "3+": 0},
    }


def _fold_executable(record: dict, totals: dict) -> None:
    """Fold one executable into totals. Callers enforce command uniqueness."""
    command = record["command"]
    command_shard = shard(command)
    command_length = len(command)
    totals["shard_counts"][command_shard] += 1
    moments = totals["shard_moments"][command_shard]
    moments[0] += command_length
    moments[1] += command_length ** 2
    totals["length_counts"][str(command_length)] += 1
    totals["length_total"] += command_length
    totals["length_squared_total"] += command_length ** 2
    for ecosystem in {provider["ecosystem"] for provider in record["providers"]}:
        totals["length_by_ecosystem"][ecosystem][str(command_length)] += 1
        totals["ecosystem_counts"][ecosystem] += 1
    provider_count = len(record["providers"])
    bucket = "3+" if provider_count >= 3 else str(provider_count)
    totals["provider_counts"][bucket] += 1


def _expected_aggregates(totals: dict) -> dict:
    """Build the aggregate document from executable totals only."""
    commands = totals["commands"]
    if not commands:
        raise ValueError("published dictionary must contain at least one executable")
    expected_shard_length_stats = {}
    for key, count in sorted(totals["shard_counts"].items()):
        total, squared_total = totals["shard_moments"][key]
        mean = total / count
        variance = max(0.0, squared_total / count - mean ** 2)
        expected_shard_length_stats[key] = [
            count, round(mean, 2), round(math.sqrt(variance), 2),
        ]
    length_mean = totals["length_total"] / len(commands)
    length_variance = max(
        0.0, totals["length_squared_total"] / len(commands) - length_mean ** 2
    )
    return {
        "shard_counts": dict(sorted(totals["shard_counts"].items())),
        "shard_length_stats": expected_shard_length_stats,
        "length_counts": dict(sorted(
            totals["length_counts"].items(), key=lambda item: int(item[0])
        )),
        "length_mean": round(length_mean, 2),
        "length_sd": round(math.sqrt(length_variance), 2),
        "length_by_ecosystem": {
            ecosystem: dict(sorted(lengths.items(), key=lambda item: int(item[0])))
            for ecosystem, lengths in sorted(totals["length_by_ecosystem"].items())
        },
        "ecosystem_counts": dict(sorted(totals["ecosystem_counts"].items())),
        "commands_by_provider_count": totals["provider_counts"],
    }


def _assert_aggregate_fields(aggregates: dict, expected: dict) -> None:
    for field, expected_value in expected.items():
        if field in _OPTIONAL_AGGREGATE_FIELDS and field not in aggregates:
            continue
        if aggregates[field] != expected_value:
            raise ValueError(f"aggregates {field} does not match canonical records")


def _assert_aggregate_identity(aggregates: dict, metadata: dict) -> None:
    if aggregates["snapshot"] != metadata["snapshot"]:
        raise ValueError("aggregates snapshot does not match metadata snapshot")
    if aggregates["unique_executables"] != metadata["unique_executables"]:
        raise ValueError("aggregates unique_executables does not match metadata")


def _validators(schema_root: Path) -> dict[str, Draft202012Validator]:
    provider_schema = _json(schema_root / "schema/provider.schema.json")
    executable_schema = _json(schema_root / "schema/executable.schema.json")
    metadata_schema = _json(schema_root / "schema/metadata.schema.json")
    aggregates_schema = _json(schema_root / "schema/aggregates.schema.json")
    package_schema = _json(schema_root / "schema/package-metadata.schema.json")
    registry = Registry().with_resource(
        provider_schema["$id"], Resource.from_contents(provider_schema)
    )
    checker = FormatChecker()
    return {
        "executable": Draft202012Validator(
            executable_schema, registry=registry, format_checker=checker
        ),
        "metadata": Draft202012Validator(metadata_schema, format_checker=checker),
        "aggregates": Draft202012Validator(aggregates_schema, format_checker=checker),
        "package": Draft202012Validator(package_schema, format_checker=checker),
    }


def _schema_validate(validator: Draft202012Validator, record: dict, relative: str) -> None:
    try:
        validator.validate(record)
    except ValidationError as exc:
        raise ValueError(f"schema mismatch: {relative}: {exc.message}") from exc


def _check_indexes(
    root: Path,
    metadata: dict,
    *,
    hash_paths: set[str] | None,
    baseline_manifest: dict | None,
) -> int:
    data = root / "data"
    manifest = metadata["index_manifest"]
    index_paths = sorted((data / "indexes").glob("**/*.json"))
    relative_indexes = {path.relative_to(data).as_posix() for path in index_paths}
    if set(manifest) != relative_indexes:
        missing = sorted(set(manifest) - relative_indexes)
        extra = sorted(relative_indexes - set(manifest))
        raise ValueError(f"index manifest mismatch; missing={missing}, extra={extra}")
    for path in index_paths:
        relative = path.relative_to(data).as_posix()
        git_relative = f"data/{relative}"
        if (
            hash_paths is not None
            and git_relative not in hash_paths
            and baseline_manifest is not None
        ):
            if baseline_manifest.get(relative) != manifest[relative]:
                raise ValueError(f"index digest mismatch: {relative}")
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != manifest[relative]:
            raise ValueError(f"index digest mismatch: {relative}")
    return len(index_paths)


def _reduce_one_tree(payload: tuple) -> dict:
    """Parse one chunk of executable records. Schema-check the requested paths."""
    root_text, relatives, schema_members, schema_root_text, validate_schema = payload
    root = Path(root_text)
    schema_paths = None if schema_members is None else set(schema_members)
    validators = None
    if validate_schema and (schema_paths is None or schema_paths):
        validators = _validators(Path(schema_root_text))
    totals = _new_totals()
    for relative in relatives:
        path = root / relative
        try:
            record = _json(path)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON: {relative}: {exc}") from exc
        if validators is not None and (schema_paths is None or relative in schema_paths):
            _schema_validate(validators["executable"], record, relative)
        try:
            command = record["command"]
        except (KeyError, TypeError) as exc:
            raise ValueError(f"invalid executable record: {relative}: {exc}") from exc
        expected = root / "data" / "executables" / shard(command) / filename(command)
        if path != expected:
            raise ValueError(
                f"canonical path mismatch for {command!r}: {path.relative_to(root)}"
            )
        if command in totals["commands"]:
            raise ValueError(f"duplicate canonical command: {command}")
        totals["commands"].add(command)
        try:
            _fold_executable(record, totals)
        except (KeyError, TypeError) as exc:
            raise ValueError(f"invalid executable record: {relative}: {exc}") from exc
    return {
        "commands": sorted(totals["commands"]),
        "shard_counts": dict(totals["shard_counts"]),
        "shard_moments": {key: list(value) for key, value in totals["shard_moments"].items()},
        "length_counts": dict(totals["length_counts"]),
        "length_total": totals["length_total"],
        "length_squared_total": totals["length_squared_total"],
        "length_by_ecosystem": {
            ecosystem: dict(lengths)
            for ecosystem, lengths in totals["length_by_ecosystem"].items()
        },
        "ecosystem_counts": dict(totals["ecosystem_counts"]),
        "provider_counts": dict(totals["provider_counts"]),
    }


def _merge_partials(parts: list[dict]) -> dict:
    totals = _new_totals()
    seen: set[str] = set()
    for part in parts:
        overlap = seen.intersection(part["commands"])
        if overlap:
            raise ValueError(f"duplicate canonical command: {sorted(overlap)[0]}")
        seen.update(part["commands"])
        totals["commands"].update(part["commands"])
        for key, count in part["shard_counts"].items():
            totals["shard_counts"][key] += count
        for key, moments in part["shard_moments"].items():
            slot = totals["shard_moments"][key]
            slot[0] += moments[0]
            slot[1] += moments[1]
        for key, count in part["length_counts"].items():
            totals["length_counts"][key] += count
        totals["length_total"] += part["length_total"]
        totals["length_squared_total"] += part["length_squared_total"]
        for ecosystem, lengths in part["length_by_ecosystem"].items():
            for length, count in lengths.items():
                totals["length_by_ecosystem"][ecosystem][length] += count
        for ecosystem, count in part["ecosystem_counts"].items():
            totals["ecosystem_counts"][ecosystem] += count
        for bucket, count in part["provider_counts"].items():
            totals["provider_counts"][bucket] = totals["provider_counts"].get(bucket, 0) + count
    return totals


def _reduce_executables(
    root: Path,
    relatives: list[str],
    *,
    schema_paths: set[str] | None,
    schema_root: Path,
    validate_schema: bool,
    workers: int,
) -> dict:
    """Reduce executable records. ``schema_paths is None`` schema-checks every file."""
    # A large changed-set is cheaper to treat as "schema-check every record" than
    # to pickle hundreds of thousands of paths into every worker.
    if validate_schema and schema_paths is not None and (
        len(schema_paths) > 10000 or len(schema_paths) * 2 >= max(len(relatives), 1)
    ):
        schema_paths = None
    schema_members = None if schema_paths is None else sorted(schema_paths)
    if workers <= 1 or len(relatives) < 2:
        parts = [_reduce_one_tree((
            str(root), relatives, schema_members, str(schema_root), validate_schema,
        ))]
    else:
        chunk_size = 2000 if len(relatives) >= 2000 else max(1, len(relatives) // workers)
        chunks = [relatives[index:index + chunk_size] for index in range(0, len(relatives), chunk_size)]
        payloads = [
            (str(root), chunk, schema_members, str(schema_root), validate_schema)
            for chunk in chunks
        ]
        with ProcessPoolExecutor(max_workers=workers) as pool:
            parts = list(pool.map(_reduce_one_tree, payloads))
    return _merge_partials(parts)


def _executable_relatives(root: Path) -> list[str]:
    executables = root / "data" / "executables"
    return sorted(path.relative_to(root).as_posix() for path in executables.glob("**/*.json"))


def _finish_executable_totals(root: Path, totals: dict, metadata: dict, aggregates: dict | None) -> int:
    commands = totals["commands"]
    if not commands:
        raise ValueError("published dictionary must contain at least one executable")
    if metadata["unique_executables"] != len(commands):
        raise ValueError(
            "metadata unique_executables does not match canonical file count: "
            f"{metadata['unique_executables']} != {len(commands)}"
        )
    if aggregates is not None:
        _assert_aggregate_identity(aggregates, metadata)
        _assert_aggregate_fields(aggregates, _expected_aggregates(totals))
    return len(commands)


def validate_dictionary(
    root: Path,
    schema_root: Path,
    *,
    validate_schema: bool = True,
) -> dict[str, int]:
    data = root / "data"
    metadata_path = data / "metadata.json"
    aggregates_path = data / "aggregates.json"
    history_path = data / "history.json"
    executables = data / "executables"
    indexes = data / "indexes"
    required_paths = [metadata_path, history_path, executables, indexes]
    if validate_schema:
        required_paths.append(aggregates_path)
    for required in required_paths:
        if not required.exists():
            raise ValueError(f"published dictionary is missing {required.relative_to(root)}")

    validators = _validators(schema_root) if validate_schema else None
    metadata = _json(metadata_path)
    if validators is not None:
        _schema_validate(validators["metadata"], metadata, "data/metadata.json")
    aggregates = _json(aggregates_path) if aggregates_path.is_file() else None
    if validators is not None:
        _schema_validate(validators["aggregates"], aggregates, "data/aggregates.json")
    history = _json(history_path)
    if not isinstance(history, dict):
        raise ValueError("data/history.json must be a JSON object")

    relatives = _executable_relatives(root)
    totals = _reduce_executables(
        root, relatives,
        schema_paths=None, schema_root=schema_root,
        validate_schema=validate_schema, workers=1,
    )
    executable_count = _finish_executable_totals(root, totals, metadata, aggregates)

    package_keys: set[tuple[str, str]] = set()
    package_validator = validators["package"] if validators is not None else None
    for path in sorted((data / "packages").glob("**/*.json")):
        record = _json(path)
        relative = path.relative_to(root).as_posix()
        if package_validator is not None:
            _schema_validate(package_validator, record, relative)
        key = (record["ecosystem"], record["package"])
        expected = root / package_record_path(*key)
        if path != expected:
            raise ValueError(
                f"package metadata path mismatch for {key[0]}/{key[1]}: {path.relative_to(root)}"
            )
        if key in package_keys:
            raise ValueError(f"duplicate package metadata record: {key[0]}/{key[1]}")
        package_keys.add(key)

    index_count = _check_indexes(root, metadata, hash_paths=None, baseline_manifest=None)
    return {
        "executables": executable_count,
        "packages": len(package_keys),
        "indexes": index_count,
        "aggregates": 1 if aggregates is not None else 0,
    }


def _owned_scopes(writer: str) -> tuple[str, ...]:
    if writer == WRITER_REFRESH:
        return _REFRESH_SCOPES
    if writer == WRITER_PACKAGE_UNIVERSE:
        return _PACKAGE_SCOPES
    raise ValueError(f"unknown dictionary writer: {writer}")


def _assert_stats_match_baseline(aggregates: dict, baseline_aggregates: dict) -> None:
    for field in _STAT_FIELDS:
        if field in _OPTIONAL_AGGREGATE_FIELDS and field not in aggregates:
            continue
        if aggregates.get(field) != baseline_aggregates.get(field):
            raise ValueError(f"aggregates {field} does not match canonical records")


def _check_package_paths(
    root: Path,
    schema_root: Path,
    relatives: list[str],
    *,
    schema_all: bool,
) -> int:
    if schema_all:
        relatives = sorted(
            path.relative_to(root).as_posix()
            for path in (root / "data" / "packages").glob("**/*.json")
        )
    validator = _validators(schema_root)["package"] if relatives else None
    seen: set[tuple[str, str]] = set()
    checked = 0
    for relative in relatives:
        if path_area(relative) != "packages":
            continue
        path = root / relative
        if not path.is_file():
            continue
        try:
            record = _json(path)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON: {relative}: {exc}") from exc
        if validator is not None:
            _schema_validate(validator, record, relative)
        key = (record["ecosystem"], record["package"])
        expected = root / package_record_path(*key)
        if path != expected:
            raise ValueError(
                f"package metadata path mismatch for {key[0]}/{key[1]}: {path.relative_to(root)}"
            )
        if key in seen:
            raise ValueError(f"duplicate package metadata record: {key[0]}/{key[1]}")
        seen.add(key)
        checked += 1
    return checked


def validate_writer_delta(
    root: Path,
    schema_root: Path,
    *,
    writer: str,
    changed_paths: Iterable[str],
    scopes: Iterable[str] | None = None,
    baseline_metadata: dict | None = None,
    baseline_aggregates: dict | None = None,
    workers: int = 1,
) -> dict[str, int]:
    """Validate one writer's staged dictionary without scanning the other writer.

    Schema checks cover changed records. When executable records change, aggregates
    are recomputed from every current executable. When they do not, aggregate
    statistics must still equal ``baseline_aggregates``: package edits and a new
    snapshot date are not executable inputs.
    """
    if writer not in WRITERS:
        raise ValueError(f"unknown dictionary writer: {writer}")
    changed = {_normalize(path) for path in changed_paths}
    scope_set = set(_owned_scopes(writer) if scopes is None else scopes)
    schema_all = "schema" in scope_set
    result = {"executables": 0, "packages": 0, "indexes": 0, "aggregates": 0}
    data = root / "data"

    if writer == WRITER_PACKAGE_UNIVERSE:
        result["packages"] = _check_package_paths(
            root, schema_root, sorted(changed), schema_all=schema_all,
        )
        return result

    if writer != WRITER_REFRESH:
        return result

    executable_changes = {path for path in changed if path_area(path) == "executables"}
    index_changes = {path for path in changed if path_area(path) == "indexes"}
    metadata_changed = "data/metadata.json" in changed
    aggregates_changed = "data/aggregates.json" in changed
    history_changed = "data/history.json" in changed
    metadata = _json(data / "metadata.json") if (data / "metadata.json").is_file() else None
    aggregates = _json(data / "aggregates.json") if (data / "aggregates.json").is_file() else None
    validators = None

    def validators_for() -> dict[str, Draft202012Validator]:
        nonlocal validators
        if validators is None:
            validators = _validators(schema_root)
        return validators

    need_reduce = schema_all or bool(executable_changes)
    if need_reduce and ("executables" in scope_set or schema_all):
        if not (data / "executables").is_dir():
            raise ValueError(f"published dictionary is missing {Path('data/executables')}")
        relatives = _executable_relatives(root)
        schema_paths = None if schema_all else executable_changes
        totals = _reduce_executables(
            root, relatives,
            schema_paths=schema_paths, schema_root=schema_root,
            validate_schema=True, workers=workers,
        )
        if metadata is None:
            raise ValueError("published dictionary is missing data/metadata.json")
        _schema_validate(validators_for()["metadata"], metadata, "data/metadata.json")
        if aggregates is not None:
            _schema_validate(validators_for()["aggregates"], aggregates, "data/aggregates.json")
        result["executables"] = _finish_executable_totals(root, totals, metadata, aggregates)
        result["aggregates"] = 1 if aggregates is not None else 0
    elif (
        ("metadata" in scope_set and metadata_changed)
        or ("aggregates" in scope_set and aggregates_changed)
    ):
        # No executable record changed, so totals must match the validated baseline.
        if metadata is None:
            raise ValueError("published dictionary is missing data/metadata.json")
        if metadata_changed:
            _schema_validate(validators_for()["metadata"], metadata, "data/metadata.json")
            if baseline_metadata is not None:
                if metadata["unique_executables"] != baseline_metadata["unique_executables"]:
                    raise ValueError(
                        "metadata unique_executables does not match canonical file count: "
                        f"{metadata['unique_executables']} != {baseline_metadata['unique_executables']}"
                    )
            else:
                file_count = len(_executable_relatives(root))
                if metadata["unique_executables"] != file_count:
                    raise ValueError(
                        "metadata unique_executables does not match canonical file count: "
                        f"{metadata['unique_executables']} != {file_count}"
                    )
        if aggregates is not None and (aggregates_changed or metadata_changed):
            _schema_validate(validators_for()["aggregates"], aggregates, "data/aggregates.json")
            _assert_aggregate_identity(aggregates, metadata)
            if baseline_aggregates is None:
                relatives = _executable_relatives(root)
                totals = _reduce_executables(
                    root, relatives, schema_paths=set(), schema_root=schema_root,
                    validate_schema=True, workers=workers,
                )
                _assert_aggregate_fields(aggregates, _expected_aggregates(totals))
                result["executables"] = len(totals["commands"])
            else:
                _assert_stats_match_baseline(aggregates, baseline_aggregates)
            result["aggregates"] = 1

    if "indexes" in scope_set and (index_changes or metadata_changed or schema_all):
        if metadata is None:
            raise ValueError("published dictionary is missing data/metadata.json")
        baseline_manifest = None if baseline_metadata is None else baseline_metadata.get("index_manifest")
        result["indexes"] = _check_indexes(
            root, metadata,
            hash_paths=None if schema_all else index_changes,
            baseline_manifest=baseline_manifest,
        )
    if "history" in scope_set and (history_changed or schema_all):
        history_path = data / "history.json"
        if not history_path.is_file():
            raise ValueError("published dictionary is missing data/history.json")
        history = _json(history_path)
        if not isinstance(history, dict):
            raise ValueError("data/history.json must be a JSON object")
    return result
