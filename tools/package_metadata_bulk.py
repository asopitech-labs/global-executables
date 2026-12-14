#!/usr/bin/env python3
"""Download, benchmark, and ingest official package-universe bulk sources."""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
import urllib.error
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
from global_executables.remaining_package_metadata import (  # noqa: E402
    HACKAGE_INDEX,
    JULIA_GENERAL,
    METACPAN_SEARCH,
    cpan_records,
    ingest_hackage_index,
    ingest_julia_general,
)


REQUEST_ATTEMPTS = 3
TRANSIENT_HTTP_CODES = frozenset({500, 502, 503, 504})
RETRY_BACKOFF_CAP_SECONDS = 8.0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _read_packages(path: Path | None) -> list[str] | None:
    return path.read_text(encoding="utf-8").splitlines() if path else None


def _write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def _urlopen_with_retry(request: urllib.request.Request, timeout: int = 300):
    """Open one HTTP request, absorbing a bounded transient server failure."""
    for attempt in range(1, REQUEST_ATTEMPTS + 1):
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as error:
            if error.code not in TRANSIENT_HTTP_CODES or attempt == REQUEST_ATTEMPTS:
                raise
            error.close()
            time.sleep(min(2.0 ** attempt, RETRY_BACKOFF_CAP_SECONDS))
    raise RuntimeError("unreachable HTTP retry loop")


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
    with _urlopen_with_retry(request) as response, temporary.open("wb") as target:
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
    parser.add_argument("--checkpoint-next", type=Path)


def _metacpan_releases(max_documents: int = 0) -> tuple[
        list[dict[str, object]], dict[str, object]]:
    started = time.monotonic()
    count_query = json.dumps({
        "size": 0,
        "track_total_hits": True,
        "query": {"term": {"status": "latest"}},
    }).encode()
    count_request = urllib.request.Request(
        METACPAN_SEARCH, data=count_query,
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        method="POST",
    )
    with _urlopen_with_retry(count_request) as response:
        count_body = response.read()
    count_value = json.loads(count_body)
    count_total = count_value.get("hits", {}).get("total")
    registry_packages = count_total.get("value") if isinstance(count_total, dict) else count_total
    if not isinstance(registry_packages, int) or registry_packages <= 0:
        raise ValueError("MetaCPAN latest-release count is unavailable")

    page_size = min(5000, max_documents) if max_documents > 0 else 5000
    url = f"{METACPAN_SEARCH}?scroll=5m&size={page_size}"
    query = json.dumps({
        "query": {"bool": {"filter": [
            {"term": {"authorized": True}},
            {"term": {"maturity": "released"}},
        ]}},
        "track_total_hits": True,
        "sort": ["_doc"],
        "_source": ["distribution", "version", "date", "dependency", "status"],
    }).encode()
    releases: list[dict[str, object]] = []
    requests = 1
    downloaded_bytes = len(count_body)
    scroll_id: str | None = None
    truncated = False
    release_documents_available: int | None = None
    while True:
        request_url = (
            url if scroll_id is None
            else "https://fastapi.metacpan.org/v1/_search/scroll?scroll=5m"
        )
        payload = query if scroll_id is None else json.dumps(
            {"scroll_id": scroll_id}).encode()
        request = urllib.request.Request(
            request_url, data=payload,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            method="POST",
        )
        with _urlopen_with_retry(request) as response:
            body = response.read()
        requests += 1
        downloaded_bytes += len(body)
        value = json.loads(body)
        if release_documents_available is None:
            release_total = value.get("hits", {}).get("total")
            release_documents_available = (
                release_total.get("value") if isinstance(release_total, dict)
                else release_total
            )
            if not isinstance(release_documents_available, int):
                raise ValueError("MetaCPAN release document count is unavailable")
        scroll_id = value.get("_scroll_id")
        hits = value.get("hits", {}).get("hits", [])
        if not isinstance(hits, list):
            raise ValueError("MetaCPAN scroll response has no hits array")
        if not hits:
            break
        releases.extend(hit["_source"] for hit in hits
                         if isinstance(hit, dict) and isinstance(hit.get("_source"), dict))
        if max_documents > 0 and len(releases) >= max_documents:
            releases = releases[:max_documents]
            truncated = True
            break
        if not isinstance(scroll_id, str) or not scroll_id:
            raise ValueError("MetaCPAN search response has no scroll identifier")
    return releases, {
        "source_url": METACPAN_SEARCH,
        "registry_packages": registry_packages,
        "requests": requests,
        "downloaded_bytes": downloaded_bytes,
        "release_documents": len(releases),
        "release_documents_available": release_documents_available,
        "truncated": truncated,
        "elapsed_seconds": round(time.monotonic() - started, 3),
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    download = commands.add_parser("download")
    download.add_argument(
        "source",
        choices=(
            "crates", "rubygems", "rubygems-compact",
            "winget-repository", "winget-source", "hackage",
        ),
    )
    download.add_argument("--output", type=Path, required=True)
    download.add_argument("--report", type=Path)

    _bulk_parser(commands, "crates")
    _bulk_parser(commands, "rubygems-dump")
    _bulk_parser(commands, "hackage")

    julia = commands.add_parser("julia")
    julia.add_argument("--repository", type=Path, required=True)
    julia.add_argument("--source-url", default=JULIA_GENERAL)
    julia.add_argument("--collected-at", default=_utc_now())
    julia.add_argument("--root", type=Path, required=True)
    julia.add_argument("--packages", type=Path)
    julia.add_argument("--report", type=Path)
    julia.add_argument("--checkpoint-next", type=Path)

    cpan = commands.add_parser("cpan")
    cpan.add_argument("--root", type=Path, required=True)
    cpan.add_argument("--collected-at", default=_utc_now())
    cpan.add_argument("--report", type=Path)
    cpan.add_argument("--checkpoint-next", type=Path)
    cpan.add_argument(
        "--max-documents", type=int, default=0,
        help="pilot-only release document cap; zero streams the complete registry",
    )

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
        elif args.source == "hackage":
            url, advertised_size = HACKAGE_INDEX, None
        elif args.source == "winget-repository":
            url, advertised_size = WINGET_REPOSITORY_ARCHIVE, None
        else:
            url, advertised_size = WINGET_SOURCE_MSIX, None
        report = _download(url, args.output)
        report.update({"source": args.source, "advertised_bytes": advertised_size})
    elif args.command in {"crates", "rubygems-dump", "hackage"}:
        function = {
            "crates": ingest_crates_dump,
            "rubygems-dump": ingest_rubygems_dump,
            "hackage": ingest_hackage_index,
        }[args.command]
        report = function(
            args.archive, args.source_url, args.collected_at,
            root=args.root, packages=_read_packages(args.packages),
        )
    elif args.command == "julia":
        report = ingest_julia_general(
            args.repository, args.source_url, args.collected_at, root=args.root,
            packages=_read_packages(args.packages),
        )
    elif args.command == "cpan":
        releases, transfer = _metacpan_releases(args.max_documents)
        records = cpan_records(releases, METACPAN_SEARCH, args.collected_at)
        publish_package_records(args.root, records)
        report = {
            "ecosystem": "cpan", "selected_packages": len(records),
            "dated_records": sum(record["first_version"] is not None and
                                 record["last_version"] is not None for record in records),
            "dependency_edges": sum(len(record["dependencies"]) for record in records),
            **transfer,
        }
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
    if getattr(args, "checkpoint_next", None):
        _write_json(args.checkpoint_next, {
            "version": 1, "ecosystem": report["ecosystem"],
            "collected_at": getattr(args, "collected_at", _utc_now()),
            "report": report,
        })
    print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
    if args.command == "rubygems-compact-run" and report["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
