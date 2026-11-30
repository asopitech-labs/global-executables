#!/usr/bin/env python3
"""Build an npm-native high-value package catalog.

The catalog comes only from npm's public registry search API. The tool sends
the broad ``a*`` search with popularity weight 1 and quality/maintenance
weights 0, pages in a fixed order, and stops after it has enough unique names
for the 2,500-package cap. Within the fetched response set, duplicate names
keep their highest npm popularity score; selection is by score descending
and package name ascending. The selected names are written in ascending order.

This is a finite, reproducible high-value seed, not npm's complete package-name
catalog. The broader catalog remains separate work tracked by issue #54.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SEARCH_ENDPOINT = "https://registry.npmjs.org/-/v1/search"
SEARCH_TEXT = "a*"
PAGE_SIZE = 250
PACKAGE_CAP = 2500
MINIMUM_PACKAGES = 1000
USER_AGENT = "global-executables/1.0 (+https://github.com/asopitech-labs/global-executables)"


def _search_url(offset: int, size: int) -> str:
    query = urlencode({
        "text": SEARCH_TEXT,
        "size": size,
        "from": offset,
        "quality": 0,
        "popularity": 1,
        "maintenance": 0,
    })
    return f"{SEARCH_ENDPOINT}?{query}"


def fetch_page(offset: int, size: int = PAGE_SIZE) -> tuple[list[tuple[str, float]], int]:
    """Fetch and validate one npm search result page."""
    request = Request(_search_url(offset, size), headers={"User-Agent": USER_AGENT})
    with urlopen(request, timeout=120) as response:
        payload = json.loads(response.read())

    objects = payload.get("objects")
    total = payload.get("total")
    if not isinstance(objects, list) or isinstance(total, bool) or not isinstance(total, int):
        raise RuntimeError("npm search response is missing objects or total")

    entries: list[tuple[str, float]] = []
    for item in objects:
        try:
            name = item["package"]["name"]
            score = item["score"]["detail"]["popularity"]
        except (KeyError, TypeError) as error:
            raise RuntimeError("npm search result is missing package name or score") from error
        if not isinstance(name, str) or not name:
            raise RuntimeError("npm search result has an invalid package name")
        if isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score):
            raise RuntimeError(f"npm search result has an invalid score for {name}")
        entries.append((name, float(score)))
    return entries, total


def select_packages(entries: list[tuple[str, float]], cap: int = PACKAGE_CAP) -> list[str]:
    """Select the deterministic top ``cap`` names and return them alphabetically."""
    best_by_name: dict[str, float] = {}
    for name, score in entries:
        best_by_name[name] = max(score, best_by_name.get(name, -math.inf))
    ranked = sorted(best_by_name.items(), key=lambda item: (-item[1], item[0]))
    return sorted(name for name, _score in ranked[:cap])


def fetch_catalog(cap: int = PACKAGE_CAP, page_size: int = PAGE_SIZE) -> tuple[list[str], int]:
    """Page through npm search until ``cap`` unique package names are available."""
    if cap < 1 or page_size < 1:
        raise ValueError("cap and page size must be positive")

    entries: list[tuple[str, float]] = []
    unique_names: set[str] = set()
    offset = 0
    pages = 0
    while len(unique_names) < cap:
        page, total = fetch_page(offset, page_size)
        pages += 1
        if not page:
            raise RuntimeError(f"npm search ended after {len(unique_names)} unique packages; need {cap}")
        entries.extend(page)
        unique_names.update(name for name, _score in page)
        offset += len(page)
        if offset >= total and len(unique_names) < cap:
            raise RuntimeError(
                f"npm search yielded {len(unique_names)} unique packages from {total} results; need {cap}"
            )
    return select_packages(entries, cap), pages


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
    parser.add_argument("--output", type=Path, default=Path("data/production/npm-critical-packages.txt"))
    parser.add_argument("--minimum", type=int, default=MINIMUM_PACKAGES)
    args = parser.parse_args()
    names, pages = fetch_catalog()
    write_catalog(args.output, names, args.minimum)
    print(f"packages={len(names)} pages={pages} output={args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
