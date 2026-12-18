#!/usr/bin/env bash
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
GCLOUD=${GCLOUD:-$HOME/.local/bin/gcloud}
BQ=${BQ:-$HOME/.local/opt/gcloud/google-cloud-sdk/bin/bq}
PYTHON=${PYTHON:-$ROOT/.venv/bin/python}
CURL=${CURL:-curl}
ADC_CREDENTIALS=${GOOGLE_APPLICATION_CREDENTIALS:-$HOME/.config/gcloud/application_default_credentials.json}
PROJECT_NUMBER=477960187501
LOCATION=US
DATASET=global_executables_pypi
TABLE=distribution_metadata_projection
MAXIMUM_BYTES_BILLED=107374182400  # 100 GiB, fixed safety ceiling
FREE_TIER_BYTES=1099511627776       # 1 TiB/month
LIST_PRICE_PER_TIB=6.25
PAGE_ROWS=${PAGE_ROWS:-500000}
PARALLEL_PAGES=${PARALLEL_PAGES:-8}
SQL=$ROOT/tools/pypi_distribution_metadata.sql
REUSE_EXISTING_TABLE=${REUSE_EXISTING_TABLE:-false}

test -x "$GCLOUD"
test -x "$BQ"
test -x "$PYTHON"
test -s "$SQL"
test -s "$ADC_CREDENTIALS"
command -v "$CURL" >/dev/null

WORK=$(mktemp -d /tmp/ge-pypi-bigquery.XXXXXX)
SUCCESS=false
cleanup() {
  for child_pid in $(jobs -pr); do
    kill "$child_pid" >/dev/null 2>&1 || true
  done
  wait >/dev/null 2>&1 || true
  if test "$SUCCESS" != true; then
    printf 'preserved failed-run artifacts: %s\n' "$WORK" >&2
    return
  fi
  if test -d "$WORK/dictionary"; then
    git -C "$ROOT" worktree remove --force "$WORK/dictionary" >/dev/null 2>&1 || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

# The user authenticated Application Default Credentials (ADC), not a gcloud
# active account. Resolve the project through Cloud Resource Manager with an ADC
# token and give google-auth an explicit quota project without rewriting ADC.
ACCESS_TOKEN=$($GCLOUD auth application-default print-access-token)
$CURL -fsS -H "Authorization: Bearer $ACCESS_TOKEN" \
  "https://cloudresourcemanager.googleapis.com/v1/projects/$PROJECT_NUMBER" \
  -o "$WORK/project.json"
PROJECT_ID=$($PYTHON - "$WORK/project.json" "$PROJECT_NUMBER" <<'PY'
import json, sys
project = json.load(open(sys.argv[1], encoding="utf-8"))
if str(project.get("projectNumber")) != sys.argv[2]:
    raise SystemExit("Cloud Resource Manager returned the wrong project")
if project.get("lifecycleState") != "ACTIVE":
    raise SystemExit("Google Cloud project is not active")
print(project["projectId"])
PY
)
test -n "$PROJECT_ID"
export GOOGLE_CLOUD_QUOTA_PROJECT=$PROJECT_ID
export CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE=$ADC_CREDENTIALS
export CLOUDSDK_CORE_PROJECT=$PROJECT_ID
unset ACCESS_TOKEN

DRY_RUN=$WORK/dry-run.json
$BQ --project_id="$PROJECT_ID" --location="$LOCATION" query \
  --use_legacy_sql=false --dry_run --format=json < "$SQL" > "$DRY_RUN"

SCAN_BYTES=$($PYTHON - "$DRY_RUN" <<'PY'
import json, sys
job = json.load(open(sys.argv[1], encoding="utf-8"))
print(job["statistics"]["query"]["totalBytesProcessed"])
PY
)
if test "$SCAN_BYTES" -gt "$MAXIMUM_BYTES_BILLED"; then
  printf 'dry-run: %d bytes; fixed 100 GiB ceiling exceeded; production query not run\n' \
    "$SCAN_BYTES" >&2
  exit 2
fi

MONTH_SQL="SELECT COALESCE(SUM(total_bytes_billed), 0) AS billed FROM \`region-us\`.INFORMATION_SCHEMA.JOBS_BY_PROJECT WHERE creation_time >= TIMESTAMP_TRUNC(CURRENT_TIMESTAMP(), MONTH) AND job_type = 'QUERY'"
MONTH_FILE=$WORK/month.csv
MONTH_BYTES=unknown
if $BQ --project_id="$PROJECT_ID" --location="$LOCATION" query \
  --use_legacy_sql=false --format=csv --max_rows=1 \
  --maximum_bytes_billed=1073741824 "$MONTH_SQL" > "$MONTH_FILE" 2>/dev/null; then
  MONTH_BYTES=$(tail -n 1 "$MONTH_FILE" | tr -d '\r')
fi

$PYTHON - "$SCAN_BYTES" "$MONTH_BYTES" "$FREE_TIER_BYTES" "$LIST_PRICE_PER_TIB" \
  "$WORK/cost-gate" <<'PY'
import sys
from pathlib import Path

scan, monthly, free, rate = int(sys.argv[1]), sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
gate = Path(sys.argv[5])
print(f"dry-run scan: {scan:,} bytes ({scan / 2**30:.3f} GiB)")
if monthly.isdigit():
    projected = int(monthly) + scan
    print(f"month-to-date billed bytes: {int(monthly):,}")
    print(f"projected monthly processed bytes: {projected:,}")
    excess = max(0, projected - free)
    if excess:
        print(f"estimated on-demand charge beyond 1 TiB free tier: ${excess / 2**40 * rate:.2f}")
        gate.write_text("stop\n", encoding="utf-8")
    else:
        print("estimated on-demand charge beyond 1 TiB free tier: $0.00")
        gate.write_text("run\n", encoding="utf-8")
else:
    print("monthly usage: unavailable; production query will not run")
    gate.write_text("stop\n", encoding="utf-8")
PY
if test "$(cat "$WORK/cost-gate")" != run; then
  printf 'free-tier safety gate stopped the production query\n' >&2
  exit 3
fi

DESTINATION=$PROJECT_ID:$DATASET.$TABLE
if test "$REUSE_EXISTING_TABLE" = true; then
  printf 'reusing existing BigQuery destination table: %s\n' "$DESTINATION"
else
  if ! $BQ --project_id="$PROJECT_ID" --location="$LOCATION" show \
    --dataset "$PROJECT_ID:$DATASET" >/dev/null 2>&1; then
    $BQ --project_id="$PROJECT_ID" --location="$LOCATION" mk --dataset \
      "$PROJECT_ID:$DATASET"
  fi
  $BQ --project_id="$PROJECT_ID" --location="$LOCATION" query \
    --use_legacy_sql=false --maximum_bytes_billed="$MAXIMUM_BYTES_BILLED" \
    --destination_table="$DESTINATION" --replace --batch=false < "$SQL" >/dev/null
fi

$BQ --project_id="$PROJECT_ID" --location="$LOCATION" show \
  --format=json "$DESTINATION" > "$WORK/table.json"
ROW_COUNT=$($PYTHON - "$WORK/table.json" <<'PY'
import json, sys
print(json.load(open(sys.argv[1], encoding="utf-8"))["numRows"])
PY
)

$CURL -fsSL -H 'Accept: application/vnd.pypi.simple.v1+json' \
  https://pypi.org/simple/ -o "$WORK/simple.json"
$PYTHON "$ROOT/tools/pypi_bigquery_import.py" init \
  --database "$WORK/pypi.sqlite3" --simple-json "$WORK/simple.json" >/dev/null

offset=0
next_report=1000000
while test "$offset" -lt "$ROW_COUNT"; do
  page_files=()
  page_pids=()
  expected_counts=()
  batch_offset=$offset
  slot=0
  while test "$slot" -lt "$PARALLEL_PAGES" && test "$batch_offset" -lt "$ROW_COUNT"; do
    page_file=$WORK/page-$slot.json
    expected=$((ROW_COUNT - batch_offset))
    if test "$expected" -gt "$PAGE_ROWS"; then
      expected=$PAGE_ROWS
    fi
    $BQ --project_id="$PROJECT_ID" --location="$LOCATION" head \
      --format=json --start_row="$batch_offset" --max_rows="$expected" \
      "$DESTINATION" > "$page_file" &
    page_files[$slot]=$page_file
    page_pids[$slot]=$!
    expected_counts[$slot]=$expected
    batch_offset=$((batch_offset + expected))
    slot=$((slot + 1))
  done
  for page_pid in "${page_pids[@]}"; do
    wait "$page_pid"
  done
  for slot in "${!page_files[@]}"; do
    page_file=${page_files[$slot]}
    PAGE_COUNT=$($PYTHON - "$page_file" <<'PY'
import json, sys
rows = json.load(open(sys.argv[1], encoding="utf-8"))
if not isinstance(rows, list):
    raise SystemExit("BigQuery page is not a JSON array")
print(len(rows))
PY
    )
    if test "$PAGE_COUNT" -ne "${expected_counts[$slot]}"; then
      printf 'BigQuery page at offset %d returned %d rows; expected %d\n' \
        "$offset" "$PAGE_COUNT" "${expected_counts[$slot]}" >&2
      exit 4
    fi
    $PYTHON "$ROOT/tools/pypi_bigquery_import.py" add-page \
      --database "$WORK/pypi.sqlite3" --page "$page_file" >/dev/null
    offset=$((offset + PAGE_COUNT))
    rm -f "$page_file"
    if test "$offset" -ge "$next_report" || test "$offset" -ge "$ROW_COUNT"; then
      printf 'BigQuery rows imported: %d / %d\n' "$offset" "$ROW_COUNT"
      next_report=$((((offset / 1000000) + 1) * 1000000))
    fi
  done
done

COLLECTED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ)
$PYTHON "$ROOT/tools/pypi_bigquery_import.py" finalize \
  --database "$WORK/pypi.sqlite3" --output-root "$WORK/stage" \
  --collected-at "$COLLECTED_AT" | tee "$WORK/import-report.json"
ATTRIBUTION="$WORK/stage/data/packages/pypi/ATTRIBUTION.md"
printf '%s\n' \
  '# PyPI BigQuery attribution' \
  '' \
  'The records whose provenance method is `pypi-bigquery-distribution-metadata`' \
  'are derived from the PyPI `bigquery-public-data.pypi.distribution_metadata`' \
  'table, licensed under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).' \
  '' \
  "Changes made at $COLLECTED_AT: intersected names with the live PyPI Simple" \
  'index, normalized project names, selected dependency versions with PEP 440,' \
  'and transformed release rows into the Global Executables package schema.' \
  > "$ATTRIBUTION"

git -C "$ROOT" fetch --depth=1 origin dictionary
git -C "$ROOT" worktree add --detach "$WORK/dictionary" origin/dictionary
if test -d "$WORK/dictionary/data/packages/pypi"; then
  mv "$WORK/dictionary/data/packages/pypi" "$WORK/pypi.previous"
fi
mkdir -p "$WORK/dictionary/data/packages"
mv "$WORK/stage/data/packages/pypi" "$WORK/dictionary/data/packages/pypi"
$PYTHON "$ROOT/tools/validate_dictionary.py" --root "$WORK/dictionary" \
  --schema-root "$ROOT"

git -C "$WORK/dictionary" config user.name github-actions[bot]
git -C "$WORK/dictionary" config user.email 41898282+github-actions[bot]@users.noreply.github.com
git -C "$WORK/dictionary" add -A data/packages/pypi
if ! git -C "$WORK/dictionary" diff --cached --quiet; then
  git -C "$WORK/dictionary" commit --quiet \
    -m "Seed PyPI package metadata from BigQuery"
  for attempt in 1 2 3; do
    git -C "$WORK/dictionary" fetch origin dictionary
    git -C "$WORK/dictionary" rebase origin/dictionary
    if git -C "$WORK/dictionary" push origin HEAD:dictionary; then
      break
    fi
    test "$attempt" -lt 3
  done
fi

# Current main already owns recurring PyPI updates through the official HTTP lane.
# Refuse to claim completion if that safe handoff has disappeared.
grep -q 'Refresh the live PyPI package population' \
  "$ROOT/.github/workflows/package-universe.yml"
printf 'dictionary landing complete; recurring PyPI lane is present on main\n'
SUCCESS=true
