#!/usr/bin/env python3
"""Build provider catalogs and run bounded package-universe collection."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from global_executables.package_metadata import (  # noqa: E402
    provider_package_catalog,
    prune_package_records,
    run_http_queue,
)
from global_executables.registry_artifact import fetch  # noqa: E402


def fetch_json(url: str):
    body, _ = fetch(url)
    return json.loads(body)


def fetch_bytes(url: str):
    body, _ = fetch(url)
    return body


ECOSYSTEMS = ("crates", "go", "npm", "pypi", "rubygems")


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")

    catalog_parser = commands.add_parser("catalog", help="derive package queues from providers")
    catalog_parser.add_argument("--root", type=Path, required=True)
    catalog_parser.add_argument("--output-dir", type=Path, required=True)

    run_parser = commands.add_parser("run", help="run one bounded resumable queue")
    run_parser.add_argument("ecosystem", choices=ECOSYSTEMS)
    run_parser.add_argument("--packages", type=Path, required=True,
                            help="UTF-8 file with one registry package name per line")
    run_parser.add_argument("--state", type=Path, required=True)
    run_parser.add_argument("--root", type=Path, required=True,
                            help="dictionary worktree or pilot output root")
    run_parser.add_argument("--report", type=Path)
    run_parser.add_argument("--budget", type=int, default=100)
    run_parser.add_argument("--collected-at",
                            default=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
    run_parser.add_argument("--reconcile-queue", action="store_true")
    run_parser.add_argument("--refresh-complete", action="store_true")
    run_parser.add_argument("--prune", action="store_true")
    run_parser.add_argument("--fail-on-package-error", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "catalog":
        catalog = provider_package_catalog(args.root, ECOSYSTEMS)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for ecosystem, packages in catalog.items():
            (args.output_dir / f"{ecosystem}.txt").write_text(
                "".join(f"{package}\n" for package in packages), encoding="utf-8"
            )
        summary = {"ecosystems": {key: len(value) for key, value in catalog.items()}}
        print(json.dumps(summary, indent=2, sort_keys=True))
        return
    if args.command != "run":
        parser.error("a command is required")

    packages = args.packages.read_text(encoding="utf-8").splitlines()
    report = run_http_queue(
        args.ecosystem,
        packages,
        args.state,
        args.root,
        fetch_bytes if args.ecosystem == "go" else fetch_json,
        args.collected_at,
        args.budget,
        reconcile_queue=args.reconcile_queue,
        refresh_complete=args.refresh_complete,
    )
    if args.prune:
        report["pruned_records"] = prune_package_records(
            args.root, args.ecosystem, packages
        )
    if args.report:
        _write_json(args.report, report)
    print(json.dumps(report, indent=2, sort_keys=True))
    if args.fail_on_package_error and report["run_failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
