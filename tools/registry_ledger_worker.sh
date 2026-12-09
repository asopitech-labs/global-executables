#!/usr/bin/env bash
# Claim, crawl, publish, and checkpoint one opted-in registry work unit through Git.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
SOURCE=""
STATE_BASE=""
PACKAGE_BUDGET=""
BYTE_BUDGET=""
ACTOR=""
BOOSTER_EXCLUSIONS=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --source) SOURCE="$2"; shift 2 ;;
    --state-base) STATE_BASE="$2"; shift 2 ;;
    --package-budget) PACKAGE_BUDGET="$2"; shift 2 ;;
    --byte-budget) BYTE_BUDGET="$2"; shift 2 ;;
    --actor) ACTOR="$2"; shift 2 ;;
    --booster-exclusions) BOOSTER_EXCLUSIONS="$2"; shift 2 ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if [ -z "${SOURCE}" ] || [ -z "${STATE_BASE}" ] || [ -z "${PACKAGE_BUDGET}" ] || \
   [ -z "${BYTE_BUDGET}" ] || [ -z "${ACTOR}" ]; then
  echo "usage: $0 --source SOURCE --state-base DIR --package-budget N --byte-budget N --actor ID [--booster-exclusions RANGES]" >&2
  exit 2
fi
case "${SOURCE}" in pypi|rubygems|packagist) ;; *) echo "unsupported source: ${SOURCE}" >&2; exit 2 ;; esac

ACTOR="$(printf '%s' "${ACTOR}" | tr -c 'A-Za-z0-9._-' '-' | cut -c1-128)"
WORK_DIR="${STATE_BASE}-${SOURCE}"
STATE="${WORK_DIR}/data/production/registry-state"
REPORT="${WORK_DIR}/reports/registry-artifact-crawl.json"
CACHE="${ROOT_DIR}/data/production/cache/${SOURCE}.cache.gz"
case "${SOURCE}" in
  pypi) CATALOG="${WORK_DIR}/data/production/pypi-projects.txt" ;;
  rubygems) CATALOG="${WORK_DIR}/data/production/rubygems-names.txt" ;;
  packagist) CATALOG="${WORK_DIR}/data/production/packagist-packages.txt" ;;
esac

claimed=0
checkpointed=0
cleanup() {
  status=$?
  if [ "${claimed}" = 1 ] && [ "${checkpointed}" != 1 ]; then
    "${PYTHON}" "${ROOT_DIR}/tools/work_ledger.py" release \
      --source "${SOURCE}" --id "${ACTOR}" >/dev/null 2>&1 || true
  fi
  trap - EXIT
  exit "${status}"
}
trap cleanup EXIT

cd "${ROOT_DIR}"
manifest="$(${PYTHON} tools/registry_ledger_worker.py manifest \
  --source "${SOURCE}" --catalog "${CATALOG}" --state "${STATE}")"
ledger="$(git show "origin/artifact-data:data/production/work-ledger/${SOURCE}.json" 2>/dev/null || true)"
ledger_decision="$(printf '%s' "${ledger}" | ${PYTHON} tools/registry_ledger_worker.py ledger-mode --source "${SOURCE}")"
ledger_mode="$(${PYTHON} -c 'import json,sys; print(json.load(sys.stdin)["mode"])' <<<"${ledger_decision}")"
if [ "${ledger_mode}" != ledger ]; then
  reason="$(${PYTHON} -c 'import json,sys; print(json.load(sys.stdin)["reason"])' <<<"${ledger_decision}")"
  echo "ledger fallback for ${SOURCE}: ${reason}"
  echo "mode=legacy"
  exit 0
fi

set +e
claim="$(${PYTHON} tools/work_ledger.py claim --source "${SOURCE}" --id "${ACTOR}" \
  --catalog "${CATALOG}" --manifest "${manifest}" --state "${STATE}" 2>&1)"
claim_status=$?
set -e
printf '%s\n' "${claim}"
claim_decision="$(printf '%s' "${claim}" | ${PYTHON} tools/registry_ledger_worker.py claim-mode \
  --source "${SOURCE}" --claim-status "${claim_status}" \
  --booster-exclusions "${BOOSTER_EXCLUSIONS}")"
claim_mode="$(${PYTHON} -c 'import json,sys; print(json.load(sys.stdin)["mode"])' <<<"${claim_decision}")"
release="$(${PYTHON} -c 'import json,sys; print(str(json.load(sys.stdin)["release"]).lower())' <<<"${claim_decision}")"
if [ "${claim_status}" -eq 0 ]; then claimed=1; fi
if [ "${claim_mode}" != ledger ]; then
  reason="$(${PYTHON} -c 'import json,sys; print(json.load(sys.stdin)["reason"])' <<<"${claim_decision}")"
  if [ "${release}" = true ]; then
    "${PYTHON}" tools/work_ledger.py release --source "${SOURCE}" --id "${ACTOR}" >/dev/null
    claimed=0
  fi
  echo "ledger fallback for ${SOURCE}: ${reason}"
  echo "mode=legacy"
  exit 0
fi
read -r unit position < <("${PYTHON}" -c \
  'import json,sys; v=json.load(sys.stdin); print(v["unit"], v["position"])' <<<"${claim_decision}")
bucket=$((16#${unit}))

docker build --file Dockerfile.go-crawler --target runtime \
  --tag global-executables-go-crawler:ci .
docker run --rm --init -v "${WORK_DIR}:/state" \
  -v "${ROOT_DIR}/data/production/cache:/cache" \
  ${GE_USER_AGENT:+-e GE_USER_AGENT} \
  global-executables-go-crawler:ci crawl --source "${SOURCE}" \
  --cache "/cache/${SOURCE}.cache.gz" --rotation-include "${bucket}" \
  --passes 1 --continuous --catalog-pages 10 \
  --package-budget "${PACKAGE_BUDGET}" --byte-budget "${BYTE_BUDGET}"

task="$(${PYTHON} tools/registry_ledger_worker.py checkpoint-task \
  --source "${SOURCE}" --catalog "${CATALOG}" --manifest "${manifest}" --state "${STATE}" \
  --cache "${CACHE}" --report "${REPORT}" --unit "${unit}" --position "${position}")"
printf '%s\n' "${task}"
publish_output="$(BASE="${STATE_BASE}" SOURCES="${SOURCE}" OBSERVATION_SOURCES=' ' \
  PUBLISH_MAX_ATTEMPTS=3 bash tools/crawl_parallel.sh publish)"
printf '%s\n' "${publish_output}"
result_commit="$(printf '%s\n' "${publish_output}" | awk '/^published commit / {print $3}' | tail -1)"
if [ -z "${result_commit}" ]; then
  result_commit="$(git ls-remote origin refs/heads/artifact-data | awk '{print $1}')"
fi
read -r next_position failures complete < <("${PYTHON}" -c \
  'import json,sys; t=json.load(sys.stdin); print(t["position"], t["failures"], str(t["complete"]).lower())' <<<"${task}")
complete_flag=()
if [ "${complete}" = true ]; then complete_flag=(--complete); fi
"${PYTHON}" tools/work_ledger.py checkpoint --source "${SOURCE}" --id "${ACTOR}" \
  --unit "${unit}" --position "${next_position}" --failures "${failures}" \
  --result-commit "${result_commit}" "${complete_flag[@]}"
checkpointed=1
echo "${SOURCE} unit ${unit} checkpointed at ${next_position}; result ${result_commit}"
echo "mode=ledger"
