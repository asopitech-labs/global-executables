#!/usr/bin/env python3
"""Validate one materialized published dictionary against the program contract."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from global_executables.dictionary_publish import git_json, staged_changes
from global_executables.validation import validate_dictionary, validate_writer_delta


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--schema-root", type=Path, default=Path.cwd())
    parser.add_argument(
        "--integrity-only",
        action="store_true",
        help="check published data integrity without applying this revision's schemas",
    )
    parser.add_argument(
        "--writer",
        choices=("refresh", "package-universe"),
        help="validate this writer's paths only; requires --baseline for a delta",
    )
    parser.add_argument(
        "--baseline",
        help="git revision of the dictionary tree before this writer's staged changes",
    )
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    root = args.root.resolve()
    schema_root = args.schema_root.resolve()
    if args.writer and args.baseline and not args.integrity_only:
        changed = staged_changes(root, args.baseline)
        result = validate_writer_delta(
            root, schema_root,
            writer=args.writer, changed_paths=changed,
            baseline_metadata=git_json(root, args.baseline, "data/metadata.json"),
            baseline_aggregates=git_json(root, args.baseline, "data/aggregates.json"),
            workers=args.workers,
        )
    else:
        result = validate_dictionary(
            root, schema_root, validate_schema=not args.integrity_only,
        )
    print(json.dumps({"status": "valid", **result}, sort_keys=True))


if __name__ == "__main__":
    main()
