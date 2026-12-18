#!/usr/bin/env python3
"""Build provider catalogs and run bounded package-universe collection."""
from __future__ import annotations

import argparse
import gzip
import json
import os
import sys
import threading
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from global_executables.package_metadata import (  # noqa: E402
    GO_INDEX_PAGE_SIZE,
    NPM_INITIAL_SEQUENCE,
    PYPI_SIMPLE,
    load_go_index_history,
    pypi_project_names,
    provider_package_catalog_details,
    provider_package_versions,
    prune_package_records,
    refresh_go_index,
    run_go_mod_pilot,
    run_http_queue,
    run_npm_replication,
)
from global_executables.registry_artifact import RegistryRequestError, fetch  # noqa: E402
from global_executables.remaining_package_metadata import (  # noqa: E402
    HEX_REPOSITORY,
    PUB_API,
    hex_package_names,
)


class MeasuredFetcher:
    def __init__(self, ecosystem: str = "") -> None:
        self.ecosystem = ecosystem
        self._lock = threading.Lock()
        self.logical_requests = 0
        self.network_attempts = 0
        self.http_429_responses = 0
        self.downloaded_bytes = 0
        self.max_downloaded_bytes: int | None = None
        self.headers: dict[str, str] | None = None
        if ecosystem == "pub":
            # The Hosted Pub Repository API rejects clients that do not accept
            # gzip, including for the package-name index.
            self.headers = {"Accept-Encoding": "gzip"}
        elif ecosystem == "packagist":
            contact = os.environ.get("REGISTRY_CONTACT", "").strip()
            if not contact:
                raise ValueError("Packagist collection requires REGISTRY_CONTACT")
            self.headers = {"User-Agent": (
                "global-executables-package-universe/1.0 "
                f"(+https://github.com/asopitech-labs/global-executables; mailto={contact})"
            )}
        elif ecosystem == "pypi":
            self.headers = {"Accept-Encoding": "gzip"}
        elif ecosystem == "npm":
            configured_limit = os.environ.get("NPM_MAX_DOWNLOADED_BYTES", "").strip()
            if configured_limit:
                self.max_downloaded_bytes = int(configured_limit)
                if self.max_downloaded_bytes < 1:
                    raise ValueError("NPM_MAX_DOWNLOADED_BYTES must be positive")

    def bytes(self, url: str):
        with self._lock:
            if (self.max_downloaded_bytes is not None
                    and self.downloaded_bytes >= self.max_downloaded_bytes):
                raise ValueError("npm download budget reached NPM_MAX_DOWNLOADED_BYTES")
        headers = dict(self.headers or {})
        if self.ecosystem == "pypi" and url == PYPI_SIMPLE:
            headers["Accept"] = "application/vnd.pypi.simple.v1+json"
        try:
            body, transfer = fetch(url, headers=headers or None)
        except RegistryRequestError as error:
            statuses = error.response_statuses
            with self._lock:
                self.logical_requests += 1
                self.network_attempts += error.attempts
                self.http_429_responses += statuses.count(429)
            raise
        statuses = transfer.get("response_statuses", [])
        with self._lock:
            self.logical_requests += 1
            self.network_attempts += int(transfer.get("attempts", 1))
            self.http_429_responses += statuses.count(429)
            self.downloaded_bytes += int(transfer.get("downloaded_bytes", len(body)))
            if (self.max_downloaded_bytes is not None
                    and self.downloaded_bytes > self.max_downloaded_bytes):
                raise ValueError("npm download budget exceeded NPM_MAX_DOWNLOADED_BYTES")
        return body

    def json(self, url: str):
        body = self.bytes(url)
        if body.startswith(b"\x1f\x8b"):
            body = gzip.decompress(body)
        return json.loads(body)

    def report(self) -> dict[str, int]:
        with self._lock:
            return {
                "logical_http_requests": self.logical_requests,
                "network_attempts": self.network_attempts,
                "http_429_responses": self.http_429_responses,
                "downloaded_bytes": self.downloaded_bytes,
            }


ECOSYSTEMS = (
    "crates", "go", "hackage", "hex", "homebrew", "npm", "nuget",
    "packagist", "pub", "pypi", "rubygems", "scoop", "vcpkg", "winget",
)


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")

    catalog_parser = commands.add_parser("catalog", help="derive package queues from providers")
    catalog_parser.add_argument("--root", type=Path, required=True)
    catalog_parser.add_argument("--output-dir", type=Path, required=True)
    catalog_parser.add_argument("--report", type=Path)

    registry_catalog_parser = commands.add_parser(
        "registry-catalog", help="stream a complete official registry package population"
    )
    registry_catalog_parser.add_argument("ecosystem", choices=("pub", "hex", "pypi"))
    registry_catalog_parser.add_argument("--output", type=Path, required=True)
    registry_catalog_parser.add_argument("--report", type=Path)

    index_parser = commands.add_parser(
        "go-index", help="refresh target-module first/last events from index.golang.org"
    )
    index_parser.add_argument("--packages", type=Path, required=True)
    index_parser.add_argument("--state", type=Path, required=True)
    index_parser.add_argument("--report", type=Path)
    index_parser.add_argument("--page-size", type=int, default=GO_INDEX_PAGE_SIZE)
    index_parser.add_argument("--max-pages", type=int, default=500,
                              help="bounded index pages read in this run; zero is unbounded")
    index_parser.add_argument("--allow-incomplete", action="store_true")
    index_parser.add_argument("--collected-at",
                              default=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))

    pilot_parser = commands.add_parser(
        "go-mod-pilot", help="measure selected .mod acquisition for priority modules"
    )
    pilot_parser.add_argument("--root", type=Path, required=True)
    pilot_parser.add_argument("--packages", type=Path, required=True)
    pilot_parser.add_argument("--budget", type=int, default=2000)
    pilot_parser.add_argument("--workers", type=int, default=32)
    pilot_parser.add_argument("--report", type=Path)

    npm_parser = commands.add_parser(
        "npm-replication",
        help="seed priority npm providers and follow the bounded registry change feed",
    )
    npm_parser.add_argument("--packages", type=Path, required=True)
    npm_parser.add_argument("--state", type=Path, required=True)
    npm_parser.add_argument("--root", type=Path, required=True)
    npm_parser.add_argument("--report", type=Path)
    npm_parser.add_argument("--priority-budget", type=int, default=2_500)
    npm_parser.add_argument("--change-budget", type=int, default=10_000)
    npm_parser.add_argument("--workers", type=int, default=8)
    npm_parser.add_argument("--initial-sequence", default=str(NPM_INITIAL_SEQUENCE))
    npm_parser.add_argument("--pending-limit", type=int, default=10_000)
    npm_parser.add_argument(
        "--collected-at",
        default=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    )

    run_parser = commands.add_parser("run", help="run one bounded resumable queue")
    run_parser.add_argument("ecosystem", choices=ECOSYSTEMS)
    run_parser.add_argument("--packages", type=Path, required=True,
                            help="UTF-8 file with one registry package name per line")
    run_parser.add_argument("--state", type=Path, required=True)
    run_parser.add_argument("--root", type=Path, required=True,
                            help="dictionary worktree or pilot output root")
    run_parser.add_argument("--report", type=Path)
    run_parser.add_argument("--budget", type=int, default=100)
    run_parser.add_argument("--workers", type=int, default=1)
    run_parser.add_argument("--go-index-state", type=Path)
    run_parser.add_argument("--collected-at",
                            default=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
    run_parser.add_argument("--reconcile-queue", action="store_true")
    run_parser.add_argument("--refresh-complete", action="store_true")
    run_parser.add_argument("--prune", action="store_true")
    run_parser.add_argument("--fail-on-package-error", action="store_true")

    args = parser.parse_args(argv)
    if args.command == "catalog":
        catalog, details = provider_package_catalog_details(args.root, ECOSYSTEMS)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        for ecosystem, packages in catalog.items():
            (args.output_dir / f"{ecosystem}.txt").write_text(
                "".join(f"{package}\n" for package in packages), encoding="utf-8"
            )
            collision_count = details[ecosystem]["collision_packages"]
            (args.output_dir / f"{ecosystem}-collisions.txt").write_text(
                "".join(f"{package}\n" for package in packages[:collision_count]),
                encoding="utf-8",
            )
        summary = {"ecosystems": details}
        if args.report:
            _write_json(args.report, summary)
        print(json.dumps(summary, indent=2, sort_keys=True))
        return
    if args.command == "registry-catalog":
        measured = MeasuredFetcher(args.ecosystem)
        if args.ecosystem == "hex":
            source_url = f"{HEX_REPOSITORY}/names"
            packages = hex_package_names(measured.bytes(source_url))
        elif args.ecosystem == "pypi":
            source_url = PYPI_SIMPLE
            packages = pypi_project_names(measured.json(source_url))
        else:
            source_url = f"{PUB_API}/package-names"
            url: str | None = source_url
            packages = []
            while url is not None:
                value = measured.json(url)
                if not isinstance(value, dict) or not isinstance(value.get("packages"), list):
                    raise ValueError("pub.dev package-names page has no package array")
                packages.extend(
                    name for name in value["packages"] if isinstance(name, str) and name
                )
                next_url = value.get("nextUrl")
                if next_url is not None and (
                    not isinstance(next_url, str)
                    or not next_url.startswith(f"{PUB_API}/package-names")
                ):
                    raise ValueError("pub.dev package-names returned an unexpected nextUrl")
                url = next_url
            packages = sorted(set(packages))
        if not packages:
            raise ValueError(f"{args.ecosystem} registry catalog is empty")
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(
            "".join(f"{package}\n" for package in packages), encoding="utf-8"
        )
        report = {
            "ecosystem": args.ecosystem, "source_url": source_url,
            "registry_packages": len(packages), **measured.report(),
        }
        if args.report:
            _write_json(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return
    if args.command == "go-index":
        packages = args.packages.read_text(encoding="utf-8").splitlines()
        measured = MeasuredFetcher()
        report = refresh_go_index(
            packages, args.state, measured.bytes, args.collected_at,
            page_size=args.page_size, max_pages=args.max_pages,
        )
        report.update(measured.report())
        if args.report:
            _write_json(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        if not report["complete"] and not args.allow_incomplete:
            raise SystemExit(1)
        return
    if args.command == "go-mod-pilot":
        packages = args.packages.read_text(encoding="utf-8").splitlines()[:args.budget]
        versions = provider_package_versions(args.root, packages)
        missing = [package for package in packages if package not in versions]
        if missing:
            raise ValueError(
                f"{len(missing)} priority Go modules have no dictionary-observed version"
            )
        ordered = {package: versions[package] for package in packages}
        measured = MeasuredFetcher()
        report = run_go_mod_pilot(ordered, measured.bytes, workers=args.workers)
        report.update(measured.report())
        report["selection_source"] = "dictionary provider latest_version"
        if args.report:
            _write_json(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return
    if args.command == "npm-replication":
        packages = args.packages.read_text(encoding="utf-8").splitlines()
        measured = MeasuredFetcher("npm")
        initial_sequence: int | str = args.initial_sequence
        if args.initial_sequence.isdigit():
            initial_sequence = int(args.initial_sequence)
        report = run_npm_replication(
            packages,
            args.state,
            args.root,
            measured.json,
            args.collected_at,
            priority_budget=args.priority_budget,
            change_budget=args.change_budget,
            workers=args.workers,
            initial_sequence=initial_sequence,
            pending_limit=args.pending_limit,
        )
        report.update(measured.report())
        if args.report:
            _write_json(args.report, report)
        print(json.dumps(report, indent=2, sort_keys=True))
        return
    if args.command != "run":
        parser.error("a command is required")

    packages = args.packages.read_text(encoding="utf-8").splitlines()
    go_index = None
    if args.ecosystem == "go":
        if args.go_index_state is None:
            parser.error("run go requires --go-index-state")
        go_index = load_go_index_history(args.go_index_state, packages)
    measured = MeasuredFetcher(args.ecosystem)
    report = run_http_queue(
        args.ecosystem,
        packages,
        args.state,
        args.root,
        measured.bytes if args.ecosystem in {"go", "hex"} else measured.json,
        args.collected_at,
        args.budget,
        reconcile_queue=args.reconcile_queue,
        refresh_complete=args.refresh_complete,
        go_index=go_index,
        workers=args.workers,
    )
    report.update(measured.report())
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
