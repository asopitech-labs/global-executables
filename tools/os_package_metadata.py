#!/usr/bin/env python3
"""Collect package metadata from official desktop package-manager bulk sources."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from global_executables.os_package_metadata import (  # noqa: E402
    ScoopRepository,
    collect_scoop_repositories,
    collect_vcpkg_registry,
    collect_winget_snapshot,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _packages(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line]


def _repository(value: str) -> ScoopRepository:
    try:
        path, source_url = value.split("=", 1)
    except ValueError as error:
        raise argparse.ArgumentTypeError("repository must be PATH=SOURCE_URL") from error
    return ScoopRepository(Path(path), source_url)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    scoop = commands.add_parser("scoop")
    scoop.add_argument("--repository", action="append", type=_repository, required=True)
    scoop.add_argument("--packages", type=Path, required=True)
    scoop.add_argument("--root", type=Path, required=True)
    scoop.add_argument("--collected-at", default=_utc_now())
    scoop.add_argument("--report", type=Path)
    scoop.add_argument("--checkpoint-next", type=Path)

    winget = commands.add_parser("winget")
    winget.add_argument("--archive", type=Path, required=True)
    winget.add_argument("--source-msix", type=Path, required=True)
    winget.add_argument("--packages", type=Path, required=True)
    winget.add_argument("--root", type=Path, required=True)
    winget.add_argument("--collected-at", default=_utc_now())
    winget.add_argument("--report", type=Path)
    winget.add_argument("--checkpoint-next", type=Path)

    vcpkg = commands.add_parser("vcpkg")
    vcpkg.add_argument("--repository", type=Path, required=True)
    vcpkg.add_argument("--packages", type=Path, required=True)
    vcpkg.add_argument("--root", type=Path, required=True)
    vcpkg.add_argument("--collected-at", default=_utc_now())
    vcpkg.add_argument("--report", type=Path)
    vcpkg.add_argument("--checkpoint-next", type=Path)

    args = parser.parse_args(argv)
    if args.command == "scoop":
        report = collect_scoop_repositories(
            args.repository, _packages(args.packages), args.root, args.collected_at,
        )
        checkpoint = {
            "schema_version": 1,
            "ecosystem": "scoop",
            "collected_at": args.collected_at,
            "source_revisions": report["source_revisions"],
            "provider_population": report["provider_population"],
            "records": report["records"],
        }
    elif args.command == "winget":
        report = collect_winget_snapshot(
            args.archive, args.source_msix, _packages(args.packages),
            args.root, args.collected_at,
        )
        checkpoint = {
            "schema_version": 1,
            "ecosystem": "winget",
            "collected_at": args.collected_at,
            "provider_population": report["provider_population"],
            "records": report["records"],
        }
    else:
        report = collect_vcpkg_registry(
            args.repository, _packages(args.packages), args.root, args.collected_at,
        )
        checkpoint = {
            "schema_version": 1,
            "ecosystem": "vcpkg",
            "collected_at": args.collected_at,
            "source_revision": report["source_revision"],
            "provider_population": report["provider_population"],
            "records": report["records"],
        }
    if args.report:
        _write_json(args.report, report)
    if args.checkpoint_next:
        _write_json(args.checkpoint_next, checkpoint)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    if report["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
