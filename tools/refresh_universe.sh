#!/usr/bin/env bash
set -euo pipefail

stage_dir="$1"
repo_url="$2"
work_dir="$(mktemp -d "${RUNNER_TEMP:-/tmp}/ge-universe.XXXXXXXX")"
trap 'rm -rf -- "$work_dir"' EXIT

available=$(df --output=avail -B1 "$work_dir" | tail -1)
if (( available < 2147483648 )); then
  echo "::warning::Universe refresh requires 2 GiB free."
  exit 2
fi

# Each download is bounded and the isolated object store is removed on exit.
(
  ulimit -f 131072
  status=$(timeout 30 curl --silent --show-error --max-filesize 1048576 \
    --write-out "%{http_code}" -o "$work_dir/previous.json" \
    "https://raw.githubusercontent.com/$GITHUB_REPOSITORY/probes-deploy/universe/snapshot.json") || exit 2
  case "$status" in
    404) ;;
    200)
      python - "$work_dir/previous.json" "$stage_dir/universe/snapshot.json" <<'PYCODE' || exit 2
import json
from pathlib import Path
import sys

previous, staged = map(Path, sys.argv[1:])
payload = previous.read_bytes()
snapshot = json.loads(payload)
fallback = json.loads(staged.read_bytes())
if (snapshot["version"] != 1 or len(snapshot["galaxies"]) != 26
        or not any(galaxy["stars"] for galaxy in snapshot["galaxies"])):
    raise ValueError("Invalid deployed universe snapshot")
if snapshot["snapshot"] >= fallback["snapshot"]:
    staged.write_bytes(payload)
PYCODE
      ;;
    *) exit 2 ;;
  esac
  git init -q "$work_dir/dictionary"
  git -C "$work_dir/dictionary" remote add origin "$repo_url"
  git -C "$work_dir/dictionary" config remote.origin.promisor true
  git -C "$work_dir/dictionary" config remote.origin.partialclonefilter blob:none
  timeout 120 git -C "$work_dir/dictionary" -c gc.auto=0 fetch \
    --depth=1 --filter=blob:none --no-tags origin refs/heads/dictionary
  timeout 180 python tools/build_universe.py \
    "$work_dir/dictionary" FETCH_HEAD "$work_dir/snapshot.json" \
    --raw-url "https://raw.githubusercontent.com/$GITHUB_REPOSITORY"
  python - "$work_dir/snapshot.json" "$stage_dir/universe/snapshot.json" <<'PY'
import json
from pathlib import Path
import sys

candidate, staged = map(Path, sys.argv[1:])
payload = candidate.read_bytes()
if json.loads(payload)["snapshot"] >= json.loads(staged.read_bytes())["snapshot"]:
    staged.write_bytes(payload)
PY
)
