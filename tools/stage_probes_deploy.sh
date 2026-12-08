#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 ]]; then
  echo "usage: $0 STAGE_DIR" >&2
  exit 2
fi

stage_dir="$1"
mkdir -p "$stage_dir"
cp -a playground/probes/. "$stage_dir/"
cp deploy/probes/vercel.json "$stage_dir/vercel.json"
