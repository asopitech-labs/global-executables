#!/usr/bin/env python3
"""Run a bounded, resumable package-universe metadata pilot."""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from global_executables.package_metadata import run_http_queue  # noqa: E402
from global_executables.registry_artifact import fetch  # noqa: E402


def fetch_json(url: str):
    body, _ = fetch(url)
    return json.loads(body)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ecosystem", choices=["crates", "npm", "pypi", "rubygems"])
    parser.add_argument("--packages", type=Path, required=True,
                        help="UTF-8 file with one registry package name per line")
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True,
                        help="dictionary worktree or pilot output root")
    parser.add_argument("--budget", type=int, default=100)
    parser.add_argument("--collected-at",
                        default=datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"))
    args = parser.parse_args(argv)
    report = run_http_queue(args.ecosystem, args.packages.read_text().splitlines(),
                            args.state, args.root, fetch_json, args.collected_at, args.budget)
    print(json.dumps(report, indent=2, sort_keys=True))
    if report["failures"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
