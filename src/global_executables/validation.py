"""Validation for a materialized published dictionary."""
from __future__ import annotations

import hashlib
import json
import math
from collections import Counter, defaultdict
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry, Resource

from .model import filename, shard
from .package_metadata import package_record_path


def _json(path: Path):
    return json.loads(path.read_text())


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

    executable_validator = None
    metadata_validator = None
    aggregates_validator = None
    package_validator = None
    if validate_schema:
        provider_schema = _json(schema_root / "schema/provider.schema.json")
        executable_schema = _json(schema_root / "schema/executable.schema.json")
        metadata_schema = _json(schema_root / "schema/metadata.schema.json")
        aggregates_schema = _json(schema_root / "schema/aggregates.schema.json")
        package_schema = _json(schema_root / "schema/package-metadata.schema.json")
        registry = Registry().with_resource(
            provider_schema["$id"], Resource.from_contents(provider_schema)
        )
        executable_validator = Draft202012Validator(
            executable_schema, registry=registry, format_checker=FormatChecker()
        )
        metadata_validator = Draft202012Validator(
            metadata_schema, format_checker=FormatChecker()
        )
        aggregates_validator = Draft202012Validator(
            aggregates_schema, format_checker=FormatChecker()
        )
        package_validator = Draft202012Validator(
            package_schema, format_checker=FormatChecker()
        )

    metadata = _json(metadata_path)
    if metadata_validator is not None:
        metadata_validator.validate(metadata)
    aggregates = _json(aggregates_path) if aggregates_path.is_file() else None
    if aggregates_validator is not None:
        aggregates_validator.validate(aggregates)
    history = _json(history_path)
    if not isinstance(history, dict):
        raise ValueError("data/history.json must be a JSON object")

    commands: set[str] = set()
    expected_shard_counts: Counter[str] = Counter()
    expected_shard_length_moments: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    expected_length_counts: Counter[str] = Counter()
    expected_length_total = 0
    expected_length_squared_total = 0
    expected_length_by_ecosystem: dict[str, Counter[str]] = defaultdict(Counter)
    expected_ecosystem_counts: Counter[str] = Counter()
    expected_provider_counts = {"1": 0, "2": 0, "3+": 0}
    executable_paths = sorted(executables.glob("**/*.json"))
    for path in executable_paths:
        record = _json(path)
        if executable_validator is not None:
            executable_validator.validate(record)
        command = record["command"]
        expected = executables / shard(command) / filename(command)
        if path != expected:
            raise ValueError(
                f"canonical path mismatch for {command!r}: {path.relative_to(root)}"
            )
        if command in commands:
            raise ValueError(f"duplicate canonical command: {command}")
        commands.add(command)
        command_shard = shard(command)
        command_length = len(command)
        expected_shard_counts[command_shard] += 1
        shard_moments = expected_shard_length_moments[command_shard]
        shard_moments[0] += command_length
        shard_moments[1] += command_length ** 2
        expected_length_counts[str(command_length)] += 1
        expected_length_total += command_length
        expected_length_squared_total += command_length ** 2
        for ecosystem in {provider["ecosystem"] for provider in record["providers"]}:
            expected_length_by_ecosystem[ecosystem][str(command_length)] += 1
            expected_ecosystem_counts[ecosystem] += 1
        provider_count = len(record["providers"])
        expected_provider_counts["3+" if provider_count >= 3 else str(provider_count)] += 1

    if not commands:
        raise ValueError("published dictionary must contain at least one executable")
    if metadata["unique_executables"] != len(commands):
        raise ValueError(
            "metadata unique_executables does not match canonical file count: "
            f"{metadata['unique_executables']} != {len(commands)}"
        )

    package_keys: set[tuple[str, str]] = set()
    package_paths = sorted((data / "packages").glob("**/*.json"))
    for path in package_paths:
        record = _json(path)
        if package_validator is not None:
            package_validator.validate(record)
        key = (record["ecosystem"], record["package"])
        expected = root / package_record_path(*key)
        if path != expected:
            raise ValueError(
                f"package metadata path mismatch for {key[0]}/{key[1]}: {path.relative_to(root)}"
            )
        if key in package_keys:
            raise ValueError(f"duplicate package metadata record: {key[0]}/{key[1]}")
        package_keys.add(key)

    if aggregates is not None:
        if aggregates["snapshot"] != metadata["snapshot"]:
            raise ValueError("aggregates snapshot does not match metadata snapshot")
        if aggregates["unique_executables"] != metadata["unique_executables"]:
            raise ValueError("aggregates unique_executables does not match metadata")
        expected_shard_length_stats = {}
        for key, count in sorted(expected_shard_counts.items()):
            total, squared_total = expected_shard_length_moments[key]
            mean = total / count
            variance = max(0.0, squared_total / count - mean ** 2)
            expected_shard_length_stats[key] = [
                count, round(mean, 2), round(math.sqrt(variance), 2),
            ]
        length_mean = expected_length_total / len(commands)
        length_variance = max(
            0.0, expected_length_squared_total / len(commands) - length_mean ** 2
        )
        expected = {
            "shard_counts": dict(sorted(expected_shard_counts.items())),
            "shard_length_stats": expected_shard_length_stats,
            "length_counts": dict(sorted(
                expected_length_counts.items(), key=lambda item: int(item[0])
            )),
            "length_mean": round(length_mean, 2),
            "length_sd": round(math.sqrt(length_variance), 2),
            "length_by_ecosystem": {
                ecosystem: dict(sorted(lengths.items(), key=lambda item: int(item[0])))
                for ecosystem, lengths in sorted(expected_length_by_ecosystem.items())
            },
            "ecosystem_counts": dict(sorted(expected_ecosystem_counts.items())),
            "commands_by_provider_count": expected_provider_counts,
        }
        optional_fields = {
            "shard_length_stats", "length_counts", "length_mean", "length_sd",
        }
        for field, expected_value in expected.items():
            if field in optional_fields and field not in aggregates:
                continue
            if aggregates[field] != expected_value:
                raise ValueError(f"aggregates {field} does not match canonical records")

    manifest = metadata["index_manifest"]
    index_paths = sorted(indexes.glob("**/*.json"))
    relative_indexes = {path.relative_to(data).as_posix() for path in index_paths}
    if set(manifest) != relative_indexes:
        missing = sorted(set(manifest) - relative_indexes)
        extra = sorted(relative_indexes - set(manifest))
        raise ValueError(f"index manifest mismatch; missing={missing}, extra={extra}")
    for path in index_paths:
        relative = path.relative_to(data).as_posix()
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != manifest[relative]:
            raise ValueError(f"index digest mismatch: {relative}")

    return {
        "executables": len(commands),
        "packages": len(package_keys),
        "indexes": len(index_paths),
        "aggregates": 1 if aggregates is not None else 0,
    }
