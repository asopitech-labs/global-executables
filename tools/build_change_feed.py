#!/usr/bin/env python3
"""Build an append-only change feed entry from two dictionary snapshots.

The executable-name sets come from Git tree paths. ``data/history.json`` is used
only to reverse hashed paths and classify additions; executable blobs are never
opened. A disappearance means only that a name is absent from the later snapshot,
not that a registry deletion has been confirmed.

    python3 tools/build_change_feed.py \
      --from-commit HEAD~1 --to-commit HEAD \
      --output reports/change-feed/HEAD~1-to-HEAD.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from global_executables.model import filename, shard  # noqa: E402


ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Snapshot:
    commit: str
    snapshot_date: str
    unique_executables: int
    names: frozenset[str]


def git(repository: Path, *args: str, check: bool = True) -> bytes:
    return subprocess.run(
        ["git", *args], cwd=repository, check=check, capture_output=True
    ).stdout


def resolve_commit(repository: Path, ref: str) -> str:
    return git(repository, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def read_json(repository: Path, commit: str, path: str) -> Any:
    return json.loads(git(repository, "show", f"{commit}:{path}"))


def executable_paths(repository: Path, commit: str) -> set[str]:
    output = git(
        repository,
        "ls-tree",
        "-r",
        "-z",
        "--name-only",
        commit,
        "--",
        "data/executables",
    )
    return {entry.decode() for entry in output.split(b"\0") if entry}


def read_snapshot(repository: Path, commit: str) -> Snapshot:
    metadata = read_json(repository, commit, "data/metadata.json")
    snapshot_date = metadata.get("snapshot")
    unique_executables = metadata.get("unique_executables")
    if not isinstance(snapshot_date, str):
        raise ValueError(f"{commit}: metadata snapshot must be a date string")
    date.fromisoformat(snapshot_date)
    if not isinstance(unique_executables, int) or isinstance(unique_executables, bool):
        raise ValueError(f"{commit}: metadata unique_executables must be an integer")

    remaining_paths = executable_paths(repository, commit)
    tree_count = len(remaining_paths)
    history = read_json(repository, commit, "data/history.json")
    if not isinstance(history, dict):
        raise ValueError(f"{commit}: data/history.json must be an object")

    names: set[str] = set()
    for name in history:
        path = f"data/executables/{shard(name)}/{filename(name)}"
        if path in remaining_paths:
            remaining_paths.remove(path)
            names.add(name)

    if remaining_paths:
        examples = ", ".join(sorted(remaining_paths)[:3])
        raise ValueError(
            f"{commit}: {len(remaining_paths)} executable tree paths cannot be "
            f"resolved through history (examples: {examples})"
        )
    if len(names) != tree_count or len(names) != unique_executables:
        raise ValueError(
            f"{commit}: resolved names ({len(names)}), executable tree paths "
            f"({tree_count}), and metadata unique_executables "
            f"({unique_executables}) must match"
        )
    return Snapshot(commit, snapshot_date, unique_executables, frozenset(names))


def first_seen_for(
    repository: Path, commit: str, names: set[str]
) -> dict[str, str]:
    history = read_json(repository, commit, "data/history.json")
    result: dict[str, str] = {}
    for name in names:
        first_seen = history.get(name)
        if not isinstance(first_seen, str):
            raise ValueError(f"{commit}: history has no first_seen date for {name!r}")
        date.fromisoformat(first_seen)
        result[name] = first_seen
    return result


def stable_names(names: set[str]) -> list[str]:
    return sorted(names, key=lambda name: (name.casefold(), name))


def build_feed(
    repository: Path,
    from_ref: str,
    to_ref: str,
    generated_at: str,
) -> dict[str, Any]:
    from_commit = resolve_commit(repository, from_ref)
    to_commit = resolve_commit(repository, to_ref)
    if from_commit == to_commit:
        raise ValueError("from-commit and to-commit must be different commits")
    ancestry = subprocess.run(
        ["git", "merge-base", "--is-ancestor", from_commit, to_commit],
        cwd=repository,
        capture_output=True,
    )
    if ancestry.returncode != 0:
        raise ValueError("from-commit must be an ancestor of to-commit")

    parsed_generated_at = datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
    if parsed_generated_at.tzinfo is None:
        raise ValueError("generated-at must include a timezone")

    before = read_snapshot(repository, from_commit)
    after = read_snapshot(repository, to_commit)
    if before.snapshot_date > after.snapshot_date:
        raise ValueError("from snapshot date must not be after to snapshot date")

    added = set(after.names - before.names)
    disappeared = set(before.names - after.names)
    first_seen = first_seen_for(repository, to_commit, added)
    new_names = {name for name in added if first_seen[name] == after.snapshot_date}
    revived = {name for name in added if first_seen[name] < after.snapshot_date}
    future = {name for name in added if first_seen[name] > after.snapshot_date}
    if future:
        raise ValueError(
            f"{to_commit}: {len(future)} added names have first_seen after the "
            "to snapshot date"
        )
    if new_names | revived != added:
        raise ValueError("every added name must classify as new or revived")

    counts = {
        "new": len(new_names),
        "disappeared": len(disappeared),
        "revived": len(revived),
    }
    expected_delta = counts["new"] + counts["revived"] - counts["disappeared"]
    actual_delta = after.unique_executables - before.unique_executables
    if expected_delta != actual_delta:
        raise ValueError(
            f"classified count delta ({expected_delta}) does not match metadata "
            f"unique_executables delta ({actual_delta})"
        )

    return {
        "version": 1,
        "generated_at": generated_at,
        "observation_granularity": "day",
        "observation_kind": "sample",
        "coverage_kind": "partial",
        "comparison_scope": "two_dictionary_snapshots",
        "disappearance_definition": "absent_from_to_snapshot_not_confirmed_deleted",
        "from_commit": from_commit,
        "to_commit": to_commit,
        "from_snapshot_date": before.snapshot_date,
        "to_snapshot_date": after.snapshot_date,
        "counts": counts,
        "new": stable_names(new_names),
        "disappeared": stable_names(disappeared),
        "revived": stable_names(revived),
    }


def validate_feed(feed: dict[str, Any], schema_path: Path) -> None:
    schema = json.loads(schema_path.read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(feed)


def write_append_only(output: Path, feed: dict[str, Any]) -> None:
    def same_entry(existing: Any) -> bool:
        if not isinstance(existing, dict):
            return False
        comparable_existing = {
            key: value for key, value in existing.items() if key != "generated_at"
        }
        comparable_feed = {
            key: value for key, value in feed.items() if key != "generated_at"
        }
        return comparable_existing == comparable_feed

    if output.exists():
        existing = json.loads(output.read_text())
        if same_entry(existing):
            return
        raise FileExistsError(f"refusing to replace existing change feed entry: {output}")

    output.parent.mkdir(parents=True, exist_ok=True)
    content = json.dumps(feed, ensure_ascii=False, indent=2) + "\n"
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=output.parent,
            prefix=f".{output.name}.",
            delete=False,
        ) as handle:
            handle.write(content)
            temporary = Path(handle.name)
        try:
            os.link(temporary, output)
        except FileExistsError:
            # Another process won the race. Accept only the same immutable entry.
            if same_entry(json.loads(output.read_text())):
                return
            raise FileExistsError(
                f"refusing to replace existing change feed entry: {output}"
            ) from None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, default=Path.cwd())
    parser.add_argument("--from-commit", required=True)
    parser.add_argument("--to-commit", required=True)
    output = parser.add_mutually_exclusive_group(required=True)
    output.add_argument("--output", type=Path)
    output.add_argument(
        "--output-dir",
        type=Path,
        help="derive the append-only filename from the snapshot date and commit pair",
    )
    parser.add_argument(
        "--generated-at",
        default=None,
        help="feed generation time (ISO 8601; defaults to the current UTC time)",
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=ROOT / "schema/change-feed.schema.json",
    )
    args = parser.parse_args()
    generated_at = args.generated_at or datetime.now(timezone.utc).isoformat()
    try:
        from_commit = resolve_commit(args.repo, args.from_commit)
        to_commit = resolve_commit(args.repo, args.to_commit)
        if args.output_dir is not None and from_commit == to_commit:
            print("No dictionary change; skipping change feed")
            return 0
        feed = build_feed(args.repo, from_commit, to_commit, generated_at)
        validate_feed(feed, args.schema)
        output_path = args.output
        if args.output_dir is not None:
            output_path = args.output_dir / (
                f"{feed['to_snapshot_date']}-{from_commit[:8]}-{to_commit[:8]}.json"
            )
        assert output_path is not None
        write_append_only(output_path, feed)
    except (FileExistsError, OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    print(output_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
