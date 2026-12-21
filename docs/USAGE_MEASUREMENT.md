# Usage measurement

This repository records only the aggregate signals needed to judge whether the
existing CLI-name collision check is being used. It does not add a paid data route
or change the check itself.

## Metric contract

| Metric | Definition | Source and window |
|---|---|---|
| Name-check executions | Count of `name_check` custom events; one event is emitted for each name checked | Vercel Web Analytics, one UTC day |
| Queried names | Aggregate number of names checked; currently equal to name-check executions | Vercel Web Analytics, one UTC day |
| Collisions / unknowns / clear / errors | `name_check` events grouped by the allow-listed `result` value | Vercel Web Analytics, one UTC day |
| Inflow sources | `utm_campaign` and hostname-level referrers attached to `name_check` events | Vercel Web Analytics, one UTC day |
| PyPI downloads | `last_week`, which excludes known mirrors | PyPI Stats, rolling 7 days |
| GitHub views / clones / referrers | Repository traffic totals and daily rows | GitHub traffic API, rolling 14 days |

The queried name value is never sent to Vercel. The browser sends only the result
class. Batch Playground checks emit one aggregate event per name, without the name.
Consequently, the number of distinct queried names is deliberately unmeasurable.
The aggregate queried-name event count is the alternative indicator.

Vercel Analytics is an existing third-party aggregate. The collector queries its
aggregate API; it does not enable a raw-event drain or another paid route. The CLI
and MCP server run on users' machines, so their executions cannot be centrally
counted without adding telemetry. PyPI downloads are the alternative adoption
indicator for those surfaces.

## Public and debug outputs

The scheduled workflow writes sanitized reports to the generated `usage-data`
branch:

- `reports/usage/daily/YYYY-MM-DD.json`
- `reports/usage/latest-daily.json`
- `reports/usage/weekly/YYYY-MM-DD.json`
- `reports/usage/latest-weekly.json`

Raw API responses have a different purpose: troubleshooting the collector. The
workflow writes them under the runner temporary directory, caps the combined debug
artifact at 1 MiB, retains the artifact for seven days, and deletes the local copy
after upload. Debug files are never copied to `usage-data`. The API queries are
aggregate queries and do not request queried names.

The public branch retains at most 90 daily files from the most recent 90 days and
26 weekly files from the most recent 182 days, plus the two `latest` aliases. The
workflow caps the complete retained public report directory at 10 MiB. These count,
age, and size bounds apply on every publication, so old snapshots do not accumulate
without limit.

Each individual JSON file is capped at 512 KiB by the collector. `.usage-debug/` is
ignored for local troubleshooting, but operators should prefer a temporary path.

## Scheduled collection

`.github/workflows/usage-measurement.yml` runs the daily lane at 05:37 UTC and the
weekly lane each Monday at 06:07 UTC. It requires these repository secrets:

- `VERCEL_TOKEN`: a token able to read Web Analytics for the existing project.
- `VERCEL_PROJECT_ID`: the existing executables.asopi.tech Vercel project ID.
- `VERCEL_TEAM_ID`: the owning team ID when the project belongs to a team; leave it
  unset for a personal project.
- `TRAFFIC_GITHUB_TOKEN`: a fine-grained token with read access to repository
  Administration, which GitHub requires for traffic endpoints.

The workflow fails instead of publishing zero when credentials or an upstream
response are unavailable. A zero therefore means an observed zero.

The repository currently has no Actions secrets for either route. Until the
credentials above are provisioned, scheduled collection intentionally fails and
opens or updates the repository's usage-measurement failure issue. The existing
local GitHub credential can read traffic for an operator's one-time verification,
but workflows cannot inherit that credential. GitHub's built-in workflow token does
not expose the required repository Administration read permission.

A first-party counter would require a durable store and authenticated writes. The
current static Vercel project has neither. Provisioning Vercel Blob or another
managed store would add a new authenticated service and potentially billable usage,
so this change does not silently create one. Vercel's existing aggregate API remains
the no-new-store route once its read credential is supplied.

Local reproduction, with public and debug destinations kept separate:

```console
VERCEL_TOKEN=... VERCEL_PROJECT_ID=... \
  python tools/usage_measurement.py daily \
  --date 2026-12-14 \
  --output /tmp/ge-usage-public/daily.json \
  --debug-dir /tmp/ge-usage-debug/daily

TRAFFIC_GITHUB_TOKEN=... \
  python tools/usage_measurement.py weekly \
  --output /tmp/ge-usage-public/weekly.json \
  --debug-dir /tmp/ge-usage-debug/weekly
```

## First observation

The first read was made at `2026-12-15T02:10:09Z`. Periods differ by source and
must not be added or compared as if they were one week.

| Signal | First value | Observation window / status |
|---|---:|---|
| Site name checks | — | Unmeasured: Vercel credentials were not present locally; the daily route is the alternative collection path |
| Distinct queried names | — | Intentionally not collected; aggregate name-check events are the alternative |
| PyPI downloads | 22 | Rolling 7 days, PyPI Stats |
| GitHub views | 459 (29 unique) | Rolling 14 days, 2026-11-30 through 2026-12-13 |
| GitHub clones | 8,887 (2,200 unique) | Rolling 14 days, 2026-11-30 through 2026-12-13 |
| GitHub referrers | `l.meta.ai` 4 (1 unique); `dashboard.gitguardian.com` 1 (1); `vercel.com` 1 (1) | Rolling 14 days |

These are one observation per source. They do not estimate variance or establish a
trend. Weekly snapshots are required before a change over time can be judged.
