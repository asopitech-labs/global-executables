#!/usr/bin/env bash
set -euo pipefail

script_dir="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
remote=${DATA_BRANCH_CONFIG_REMOTE:-origin}
work_root=${DATA_BRANCH_CONFIG_WORK_ROOT:-${RUNNER_TEMP:-${TMPDIR:-/tmp}}}
target=

cleanup() {
  if test -n "$target"; then
    git worktree remove --force "$target" 2>/dev/null || true
    rm -rf "$target"
  fi
}
trap cleanup EXIT

mkdir -p "$work_root"
for branch in dictionary artifact-data freshness-data; do
  published=false
  target="$work_root/data-branch-config-$branch-$$"
  for attempt in 1 2 3; do
    cleanup
    git fetch --no-tags --depth=1 --filter=blob:none "$remote" "$branch"
    git worktree add --no-checkout --detach "$target" FETCH_HEAD
    git -C "$target" sparse-checkout set --no-cone /vercel.json
    git -C "$target" checkout
    bash "$script_dir/stage_data_branch_vercel_config.sh" "$target"

    if git -C "$target" diff --cached --quiet; then
      published=true
    else
      git -C "$target" config user.name github-actions[bot]
      git -C "$target" config user.email 41898282+github-actions[bot]@users.noreply.github.com
      git -C "$target" commit -m "Disable Vercel deployments on data branches"
      if git -C "$target" push "$remote" "HEAD:$branch"; then
        published=true
      fi
    fi
    if test "$published" = true; then
      break
    fi
    sleep 5
  done
  if test "$published" != true; then
    echo "Unable to publish Vercel configuration to $branch after three attempts" >&2
    exit 1
  fi
  cleanup
  target=
done
