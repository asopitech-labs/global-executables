#!/usr/bin/env python3
"""Download, benchmark, and ingest official package-universe bulk sources."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from global_executables.bulk_package_metadata import (  # noqa: E402
    RUBYGEMS_COMPACT_INFO,
    RUBYGEMS_COMPACT_VERSIONS,
    RUBYGEMS_DUMP_LIST,
    ingest_crates_dump,
    ingest_rubygems_dump,
    rubygems_changed_checksums,
    rubygems_compact_checksums,
    rubygems_compact_info_record,
)
from global_executables.package_metadata import CRATES_DUMP, publish_package_records  # noqa: E402
from global_executables.os_package_metadata import (  # noqa: E402
    WINGET_REPOSITORY_ARCHIVE,
    WINGET_SOURCE_MSIX,
)
from global_executables.registry_artifact import USER_AGENT, fetch  # noqa: E402


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_packages(path: Path | None) -> list[str] | None:
    return path.read_text(encoding="utf-8").splitlines() if path else None


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def _latest_rubygems_dump() -> tuple[str, int]:
    body, _ = fetch(RUBYGEMS_DUMP_LIST)
    root = ET.fromstring(body)
    namespace = {"s3": "http://s3.amazonaws.com/doc/2006-03-01/"}
    objects = []
    for item in root.findall("s3:Contents", namespace):
        key = item.findtext("s3:Key", namespaces=namespace)
        size = item.findtext("s3:Size", namespaces=namespace)
        storage = item.findtext("s3:StorageClass", namespaces=namespace)
        if key and size and storage == "STANDARD":
            objects.append((key, int(size)))
    if not objects:
        raise ValueError("RubyGems dump listing has no STANDARD public PostgreSQL dump")
    key, size = max(objects)
    return "https://s3-us-west-2.amazonaws.com/rubygems-dumps/" + urllib.parse.quote(
        key, safe="/"), size


def _download(url: str, output: Path) -> dict[str, object]:
    started = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(f".{output.name}.partial")
    with urllib.request.urlopen(request, timeout=300) as response, temporary.open("wb") as target:
        shutil.copyfileobj(response, target, length=1024 * 1024)
    temporary.replace(output)
    elapsed = time.monotonic() - started
    size = output.stat().st_size
    return {"source_url": url, "output": str(output), "bytes": size,
            "elapsed_seconds": round(elapsed, 3),
            "bytes_per_second": round(size / elapsed) if elapsed else None}


def _bulk_parser(commands: argparse._SubParsersAction, name: str) -> None:
    parser = commands.add_parser(name)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--collected-at", default=_utc_now())
    parser.add_argument("--root", type=Path)
    parser.add_argument("--packages", type=Path)
    parser.add_argument("--report", type=Path)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    download = commands.add_parser("download")
    download.add_argument(
        "source",
        choices=(
            "crates", "rubygems", "rubygems-compact",
            "winget-repository", "winget-source",
        ),
    )
    download.add_argument("--output", type=Path, required=True)
    download.add_argument("--report", type=Path)

    _bulk_parser(commands, "crates")
    _bulk_parser(commands, "rubygems-dump")

    compact = commands.add_parser("rubygems-compact-plan")
    compact.add_argument("--versions", type=Path, required=True)
    compact.add_argument("--previous-state", type=Path)
    compact.add_argument("--state", type=Path, required=True)
    compact.add_argument("--changed", type=Path, required=True)
    compact.add_argument("--removed", type=Path)
    compact.add_argument("--report", type=Path)

    compact_run = commands.add_parser("rubygems-compact-run")
    compact_run.add_argument("--packages", type=Path, required=True)
    compact_run.add_argument("--root", type=Path, required=True)
    compact_run.add_argument("--collected-at", default=_utc_now())
    compact_run.add_argument("--report", type=Path)

    args = parser.parse_args(argv)
    if args.command == "download":
        if args.source == "crates":
            url, advertised_size = CRATES_DUMP, None
        elif args.source == "rubygems":
            url, advertised_size = _latest_rubygems_dump()
        elif args.source == "rubygems-compact":
            url, advertised_size = RUBYGEMS_COMPACT_VERSIONS, None
        elif args.source == "winget-repository":
            url, advertised_size = WINGET_REPOSITORY_ARCHIVE, None
        else:
            url, advertised_size = WINGET_SOURCE_MSIX, None
        report = _download(url, args.output)
        report.update({"source": args.source, "advertised_bytes": advertised_size})
    elif args.command in {"crates", "rubygems-dump"}:
        function = ingest_crates_dump if args.command == "crates" else ingest_rubygems_dump
        report = function(
            args.archive, args.source_url, args.collected_at,
            root=args.root, packages=_read_packages(args.packages),
        )
    elif args.command == "rubygems-compact-plan":
        started = time.monotonic()
        body = args.versions.read_text(encoding="utf-8")
        current = rubygems_compact_checksums(body)
        previous: dict[str, str] = {}
        if args.previous_state and args.previous_state.is_file():
            previous = json.loads(args.previous_state.read_text(encoding="utf-8"))
            changed = rubygems_changed_checksums(previous, current)
            baseline = False
        else:
            changed = []
            baseline = True
        removed = sorted(set(previous) - set(current))
        # A removed compact-index name has no /info object to ingest. Keep its
        # published record until the next authoritative weekly dump replacement;
        # that replacement is guarded against unexplained population shrinkage.
        changed = [name for name in changed if name in current]
        _write_json(args.state, current)
        args.changed.parent.mkdir(parents=True, exist_ok=True)
        args.changed.write_text("".join(f"{name}\n" for name in changed), encoding="utf-8")
        if args.removed:
            args.removed.parent.mkdir(parents=True, exist_ok=True)
            args.removed.write_text("".join(f"{name}\n" for name in removed), encoding="utf-8")
        report = {"ecosystem": "rubygems", "source_url": RUBYGEMS_COMPACT_VERSIONS,
                  "index_bytes": len(body.encode()), "gems": len(current),
                  "changed_gems": len(changed), "baseline": baseline,
                  "removed_gems": len(removed),
                  "elapsed_seconds": round(time.monotonic() - started, 3)}
    else:
        started = time.monotonic()
        succeeded = dependency_edges = 0
        failed_packages: list[dict[str, str]] = []
        names = _read_packages(args.packages) or []
        for package in names:
            url = f"{RUBYGEMS_COMPACT_INFO}/{urllib.parse.quote(package, safe='')}"
            try:
                body, _ = fetch(url)
                record = rubygems_compact_info_record(
                    package, body.decode("utf-8"), url, args.collected_at)
                publish_package_records(args.root, [record])
                succeeded += 1
                dependency_edges += len(record["dependencies"])
            except Exception as error:
                failed_packages.append({
                    "package": package,
                    "error": f"{type(error).__name__}: {error}",
                })
        report = {"ecosystem": "rubygems", "packages": len(names),
                  "requests": len(names), "succeeded": succeeded,
                  "failures": len(failed_packages),
                  "failed_packages": failed_packages,
                  "dependency_edges": dependency_edges,
                  "elapsed_seconds": round(time.monotonic() - started, 3)}

    if getattr(args, "report", None):
        _write_json(args.report, report)
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    if args.command == "rubygems-compact-run" and report["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
