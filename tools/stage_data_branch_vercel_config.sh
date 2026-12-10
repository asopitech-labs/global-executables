#!/usr/bin/env bash
set -euo pipefail

if [ "$#" -ne 1 ] || [ ! -d "$1" ]; then
  echo "usage: $0 DATA_BRANCH_WORKTREE" >&2
  exit 2
fi

script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
root_dir="$(dirname -- "$script_dir")"
target=$1

cp "$root_dir/deploy/data-branch/vercel.json" "$target/vercel.json"
git -C "$target" add -f -- vercel.json
