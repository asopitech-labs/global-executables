#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from global_executables import registry_ledger_worker as worker  # noqa: E402


def _stdin_json() -> object:
    body = sys.stdin.read()
    if not body.strip():
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepare and verify registry ledger work")
    parser.add_argument(
        "command", choices=["manifest", "ledger-mode", "claim-mode", "checkpoint-task"],
    )
    parser.add_argument("--source", required=True)
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--claim-status", type=int, default=0)
    parser.add_argument("--booster-exclusions", default="")
    parser.add_argument("--unit")
    parser.add_argument("--position", type=int)
    args = parser.parse_args()

    if args.command == "manifest":
        if args.catalog is None or args.state is None:
            parser.error("manifest needs --catalog and --state")
        print(worker.write_catalog_manifest(args.catalog, args.source, args.state))
        return 0
    if args.command == "ledger-mode":
        decision = worker.ledger_decision(_stdin_json(), args.source)
    elif args.command == "claim-mode":
        decision = worker.claim_decision(
            args.claim_status, _stdin_json(), args.booster_exclusions,
        )
    else:
        required = (
            args.catalog, args.manifest, args.state, args.cache,
            args.report, args.unit, args.position,
        )
        if any(value is None for value in required):
            parser.error(
                "checkpoint-task needs --catalog, --manifest, --state, --cache, "
                "--report, --unit, and --position",
            )
        task = worker.checkpoint_task(
            source=args.source, unit=args.unit, claim_position=args.position,
            catalog=args.catalog, manifest_path=args.manifest, state_path=args.state,
            cache_path=args.cache, report_path=args.report,
        )
        print(json.dumps(task, sort_keys=True))
        return 0
    print(json.dumps(decision.__dict__, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
