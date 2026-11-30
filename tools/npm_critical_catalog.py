#!/usr/bin/env python3
"""Build a deterministic npm-native high-value package catalog.

Stage A discovers names and attached monthly download counts with fixed npm
registry search segments. Stage B follows dependencies from popular packages
for two rounds and obtains npm's monthly download counts for dependency names
that recur across packages. The final 2,500 names are selected by monthly
downloads and written alphabetically.

Only npm-operated endpoints are used. This remains a finite high-value seed,
not npm's complete package-name catalog; broader coverage is tracked by #54.
"""
from __future__ import annotations

import argparse
import json
import math
import string
import sys
import time
from collections import Counter
from collections.abc import Iterable, Mapping
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

SEARCH_ENDPOINT = "https://registry.npmjs.org/-/v1/search"
REGISTRY_ENDPOINT = "https://registry.npmjs.org"
DOWNLOADS_ENDPOINT = "https://api.npmjs.org/downloads/point/last-month"
SEARCH_SEGMENTS = tuple(string.ascii_lowercase + string.digits) + tuple(
    f"@{letter}" for letter in string.ascii_lowercase
)
SEARCH_OFFSETS = (0, 250, 500, 750)
PAGE_SIZE = 250
EXPANSION_ROUNDS = 2
EXPANSION_DOWNLOAD_THRESHOLD = 500_000
DEPENDENCY_FREQUENCY_THRESHOLD = 2
DOWNLOAD_BATCH_SIZE = 128
PACKAGE_CAP = 2500
MINIMUM_PACKAGES = 1000
MIN_REQUEST_INTERVAL = 0.25
MAX_ATTEMPTS = 8
USER_AGENT = "global-executables/1.0 (+https://github.com/asopitech-labs/global-executables)"
PACKUMENT_ACCEPT = "application/vnd.npm.install-v1+json"


def _progress(stage: str, fetcher: Any, pool_size: int) -> None:
    counts = getattr(fetcher, "request_counts", {})
    requests = sum(counts.values()) if isinstance(counts, Mapping) else 0
    print(
        f"npm catalog stage={stage} requests_made={requests} pool_size={pool_size}",
        file=sys.stderr,
        flush=True,
    )


class NpmFetcher:
    """Fetch JSON with per-host pacing and bounded transient-error retries."""

    def __init__(
        self,
        *,
        minimum_interval: float = MIN_REQUEST_INTERVAL,
        max_attempts: int = MAX_ATTEMPTS,
        clock=time.monotonic,
        sleep=time.sleep,
    ) -> None:
        if minimum_interval < 0 or max_attempts < 1:
            raise ValueError("minimum_interval must be non-negative and max_attempts positive")
        self.minimum_interval = minimum_interval
        self.max_attempts = max_attempts
        self._clock = clock
        self._sleep = sleep
        self._last_request: dict[str, float] = {}
        self._host_intervals: dict[str, float] = {}
        self.request_counts: dict[str, int] = {}

    def _pace(self, host: str) -> None:
        previous = self._last_request.get(host)
        if previous is not None:
            interval = self._host_intervals.get(host, self.minimum_interval)
            remaining = interval - (self._clock() - previous)
            if remaining > 0:
                self._sleep(remaining)
        self._last_request[host] = self._clock()

    @staticmethod
    def _retry_after(error: HTTPError) -> float:
        value = error.headers.get("Retry-After") if error.headers is not None else None
        if not value:
            return 0.0
        try:
            return max(0.0, float(value))
        except ValueError:
            try:
                retry_at = parsedate_to_datetime(value)
                return max(0.0, retry_at.timestamp() - time.time())
            except (TypeError, ValueError, OverflowError):
                return 0.0

    def get_json(
        self,
        url: str,
        *,
        stage: str,
        headers: Mapping[str, str] | None = None,
        allow_not_found: bool = False,
    ) -> Any:
        host = urlparse(url).netloc
        request_headers = {"User-Agent": USER_AGENT, **(headers or {})}
        for attempt in range(1, self.max_attempts + 1):
            self._pace(host)
            self.request_counts[stage] = self.request_counts.get(stage, 0) + 1
            request = Request(url, headers=request_headers)
            try:
                with urlopen(request, timeout=120) as response:
                    payload = json.loads(response.read())
                if host != "api.npmjs.org":
                    current = self._host_intervals.get(host, self.minimum_interval)
                    self._host_intervals[host] = max(self.minimum_interval, current / 2)
                return payload
            except HTTPError as error:
                if error.code == 404 and allow_not_found:
                    return None
                retryable = error.code == 429 or 500 <= error.code < 600
                if not retryable or attempt == self.max_attempts:
                    raise
                if error.code == 429:
                    current = self._host_intervals.get(host, self.minimum_interval)
                    self._host_intervals[host] = min(max(self.minimum_interval, current * 2), 1.0)
                delay = max(0.5 * 2 ** (attempt - 1), self._retry_after(error))
                print(
                    f"npm catalog stage={stage} host={host} status={error.code} "
                    f"retry={attempt}/{self.max_attempts} backoff_seconds={delay:g}",
                    file=sys.stderr,
                    flush=True,
                )
                self._sleep(delay)
            except URLError:
                if attempt == self.max_attempts:
                    raise
                delay = 0.5 * 2 ** (attempt - 1)
                print(
                    f"npm catalog stage={stage} host={host} network_error=1 "
                    f"retry={attempt}/{self.max_attempts} backoff_seconds={delay:g}",
                    file=sys.stderr,
                    flush=True,
                )
                self._sleep(delay)
        raise AssertionError("retry loop ended unexpectedly")


def _nonnegative_downloads(value: Any, *, package: str) -> int:
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise RuntimeError(f"npm downloads response has an invalid count for {package}")
    if value < 0 or int(value) != value:
        raise RuntimeError(f"npm downloads response has an invalid count for {package}")
    return int(value)


def _search_url(segment: str, offset: int, page_size: int = PAGE_SIZE) -> str:
    query = urlencode({"text": f"{segment}*", "size": page_size, "from": offset})
    return f"{SEARCH_ENDPOINT}?{query}"


def discover_packages(
    fetcher: Any,
    *,
    segments: Iterable[str] = SEARCH_SEGMENTS,
    offsets: Iterable[int] = SEARCH_OFFSETS,
    page_size: int = PAGE_SIZE,
) -> dict[str, int]:
    """Run the fixed search sweep and merge duplicate names deterministically."""
    if page_size < 1:
        raise ValueError("page_size must be positive")
    pool: dict[str, int] = {}
    for segment in segments:
        for offset in offsets:
            payload = fetcher.get_json(
                _search_url(segment, offset, page_size), stage="stage_a_search"
            )
            objects = payload.get("objects") if isinstance(payload, Mapping) else None
            if not isinstance(objects, list):
                raise TypeError("npm search response is missing objects")
            for item in objects:
                try:
                    name = item["package"]["name"]
                    monthly = item["downloads"]["monthly"]
                except (KeyError, TypeError) as error:
                    raise RuntimeError(
                        "npm search result is missing package name or monthly downloads"
                    ) from error
                if not isinstance(name, str) or not name:
                    raise RuntimeError("npm search result has an invalid package name")
                downloads = _nonnegative_downloads(monthly, package=name)
                pool[name] = max(downloads, pool.get(name, 0))
        _progress(f"stage_a_segment_{segment}", fetcher, len(pool))
    return pool


def _packument_dependencies(name: str, fetcher: Any) -> set[str]:
    url = f"{REGISTRY_ENDPOINT}/{quote(name, safe='')}"
    payload = fetcher.get_json(
        url,
        stage="stage_b_packument",
        headers={"Accept": PACKUMENT_ACCEPT},
        allow_not_found=True,
    )
    if payload is None:
        return set()
    try:
        latest = payload["dist-tags"]["latest"]
        version = payload["versions"][latest]
    except (KeyError, TypeError):
        return set()
    if not isinstance(version, Mapping):
        return set()
    dependencies: set[str] = set()
    for key in ("dependencies", "peerDependencies"):
        values = version.get(key, {})
        if values is None:
            continue
        if not isinstance(values, Mapping):
            raise TypeError(f"npm packument has invalid {key} for {name}")
        for dependency in values:
            if not isinstance(dependency, str) or not dependency:
                raise RuntimeError(f"npm packument has an invalid dependency name for {name}")
            dependencies.add(dependency)
    return dependencies


def _chunks(names: list[str], size: int) -> Iterable[list[str]]:
    for index in range(0, len(names), size):
        yield names[index:index + size]


def _single_download(payload: Any, name: str) -> int:
    if payload is None:
        return 0
    if not isinstance(payload, Mapping):
        raise TypeError(f"npm downloads response is invalid for {name}")
    return _nonnegative_downloads(payload.get("downloads"), package=name)


def fetch_download_counts(
    names: Iterable[str],
    fetcher: Any,
    *,
    batch_size: int = DOWNLOAD_BATCH_SIZE,
    progress_pool_size: int | None = None,
) -> dict[str, int]:
    """Fetch unscoped names in batches and scoped names one at a time."""
    if batch_size < 1 or batch_size > 128:
        raise ValueError("download batch size must be between 1 and 128")
    unique = sorted(set(names))
    unscoped = [name for name in unique if not name.startswith("@")]
    scoped = [name for name in unique if name.startswith("@")]
    counts: dict[str, int] = {}
    completed_requests = 0

    for batch in _chunks(unscoped, batch_size):
        encoded = ",".join(quote(name, safe="") for name in batch)
        payload = fetcher.get_json(
            f"{DOWNLOADS_ENDPOINT}/{encoded}",
            stage="stage_b_downloads",
            allow_not_found=True,
        )
        completed_requests += 1
        if len(batch) == 1:
            counts[batch[0]] = _single_download(payload, batch[0])
            continue
        if payload is None:
            counts.update((name, 0) for name in batch)
            continue
        if not isinstance(payload, Mapping):
            raise TypeError("npm bulk downloads response is invalid")
        for name in batch:
            item = payload.get(name)
            if item is None:
                counts[name] = 0
            elif not isinstance(item, Mapping):
                raise RuntimeError(f"npm downloads response is invalid for {name}")
            else:
                counts[name] = _nonnegative_downloads(item.get("downloads"), package=name)
        if completed_requests % 25 == 0:
            _progress("stage_b_downloads", fetcher, progress_pool_size or len(counts))

    for name in scoped:
        payload = fetcher.get_json(
            f"{DOWNLOADS_ENDPOINT}/{quote(name, safe='')}",
            stage="stage_b_downloads",
            allow_not_found=True,
        )
        counts[name] = _single_download(payload, name)
        completed_requests += 1
        if completed_requests % 25 == 0:
            _progress("stage_b_downloads", fetcher, progress_pool_size or len(counts))
    return counts


def expand_dependencies(
    initial_pool: Mapping[str, int | None],
    fetcher: Any,
    *,
    rounds: int = EXPANSION_ROUNDS,
    expansion_threshold: int = EXPANSION_DOWNLOAD_THRESHOLD,
    frequency_threshold: int = DEPENDENCY_FREQUENCY_THRESHOLD,
    round_stats: list[dict[str, int]] | None = None,
) -> dict[str, int | None]:
    """Expand recurring dependencies from popular packages in fixed rounds."""
    if rounds < 0 or expansion_threshold < 0 or frequency_threshold < 1:
        raise ValueError("invalid dependency expansion parameters")
    pool = dict(initial_pool)
    expanded: set[str] = set()
    for round_number in range(1, rounds + 1):
        eligible = sorted(
            name for name, monthly in pool.items()
            if monthly is not None and monthly >= expansion_threshold and name not in expanded
        )
        initial_names = set(pool)
        frequency: Counter[str] = Counter()
        packument_before = getattr(fetcher, "request_counts", {}).get("stage_b_packument", 0)
        downloads_before = getattr(fetcher, "request_counts", {}).get("stage_b_downloads", 0)
        for index, name in enumerate(eligible, 1):
            dependencies = _packument_dependencies(name, fetcher)
            expanded.add(name)
            for dependency in dependencies:
                if dependency not in initial_names:
                    frequency[dependency] += 1
            if index % 25 == 0:
                _progress(f"stage_b_round_{round_number}_packuments", fetcher, len(pool))

        for dependency in frequency:
            pool.setdefault(dependency, None)
        download_names = sorted(
            name for name, count in frequency.items()
            if count >= frequency_threshold and pool[name] is None
        )
        pool.update(
            fetch_download_counts(download_names, fetcher, progress_pool_size=len(pool))
        )
        packument_after = getattr(fetcher, "request_counts", {}).get("stage_b_packument", 0)
        downloads_after = getattr(fetcher, "request_counts", {}).get("stage_b_downloads", 0)
        if round_stats is not None:
            round_stats.append({
                "eligible_packages": len(eligible),
                "new_dependencies": len(frequency),
                "download_candidates": len(download_names),
                "packument_requests": packument_after - packument_before,
                "download_requests": downloads_after - downloads_before,
            })
        _progress(f"stage_b_round_{round_number}_complete", fetcher, len(pool))
    return pool


def select_packages(
    pool: Mapping[str, int | None], cap: int = PACKAGE_CAP
) -> list[str]:
    """Purely select by monthly downloads descending and name ascending."""
    if cap < 1:
        raise ValueError("cap must be positive")
    ranked = sorted(pool.items(), key=lambda item: (-(item[1] or 0), item[0]))
    return sorted(name for name, _monthly in ranked[:cap])


def fetch_catalog(
    *,
    fetcher: Any | None = None,
    segments: Iterable[str] = SEARCH_SEGMENTS,
    offsets: Iterable[int] = SEARCH_OFFSETS,
    page_size: int = PAGE_SIZE,
    cap: int = PACKAGE_CAP,
    rounds: int = EXPANSION_ROUNDS,
    expansion_threshold: int = EXPANSION_DOWNLOAD_THRESHOLD,
    frequency_threshold: int = DEPENDENCY_FREQUENCY_THRESHOLD,
) -> tuple[list[str], dict[str, Any]]:
    """Fetch both stages and return selected names plus request statistics."""
    fetcher = fetcher or NpmFetcher()
    stage_a_before = getattr(fetcher, "request_counts", {}).get("stage_a_search", 0)
    pool = discover_packages(
        fetcher, segments=segments, offsets=offsets, page_size=page_size
    )
    stage_a_after = getattr(fetcher, "request_counts", {}).get("stage_a_search", 0)
    round_stats: list[dict[str, int]] = []
    pool = expand_dependencies(
        pool,
        fetcher,
        rounds=rounds,
        expansion_threshold=expansion_threshold,
        frequency_threshold=frequency_threshold,
        round_stats=round_stats,
    )
    names = select_packages(pool, cap)
    stats = {
        "stage_a_requests": stage_a_after - stage_a_before,
        "stage_b_rounds": round_stats,
        "pool_size": len(pool),
        "request_counts": dict(getattr(fetcher, "request_counts", {})),
    }
    return names, stats


def write_catalog(path: Path, names: list[str], minimum: int = MINIMUM_PACKAGES) -> None:
    """Atomically write sorted unique names, refusing an unexpectedly small catalog."""
    ordered = sorted(set(names))
    if len(ordered) < minimum:
        raise RuntimeError(f"refusing unexpectedly small npm catalog: {len(ordered)} < {minimum}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text("\n".join(ordered) + "\n")
    temporary.replace(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--output", type=Path, default=Path("data/production/npm-critical-packages.txt")
    )
    parser.add_argument("--minimum", type=int, default=MINIMUM_PACKAGES)
    parser.add_argument(
        "--expansion-download-threshold",
        type=int,
        default=EXPANSION_DOWNLOAD_THRESHOLD,
    )
    parser.add_argument(
        "--frequency-threshold",
        type=int,
        default=DEPENDENCY_FREQUENCY_THRESHOLD,
    )
    args = parser.parse_args()
    names, stats = fetch_catalog(
        expansion_threshold=args.expansion_download_threshold,
        frequency_threshold=args.frequency_threshold,
    )
    write_catalog(args.output, names, args.minimum)
    print(
        f"packages={len(names)} output={args.output} "
        f"expansion_download_threshold={args.expansion_download_threshold} "
        f"frequency_threshold={args.frequency_threshold} "
        f"stats={json.dumps(stats, sort_keys=True, separators=(',', ':'))}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
