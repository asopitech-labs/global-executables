#!/usr/bin/env python3
"""Revalidate a rebased dictionary only when the other writer's paths require it."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from global_executables.dictionary_publish import run_publish_gate


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--schema-root", type=Path, default=Path.cwd())
    parser.add_argument("--writer", choices=("refresh", "package-universe"), required=True)
    parser.add_argument("--validated-base", required=True)
    parser.add_argument("--upstream", required=True)
    parser.add_argument("--workers", type=int, default=1)
    args = parser.parse_args()
    result = run_publish_gate(
        args.root.resolve(),
        args.schema_root.resolve(),
        args.writer,
        args.validated_base,
        args.upstream,
        workers=args.workers,
    )
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
