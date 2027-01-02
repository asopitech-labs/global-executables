# Usage measurement

This repository records only the aggregate signals needed to judge whether the
existing CLI-name collision check is being used. It does not add a paid data route
or change the check itself.

## Metric contract

| Metric | Definition | Source and window |
|---|---|---|
| Name-check executions | Count of accepted first-party submissions, one per name checked | First-party counter, one UTC day |
| Queried names | Aggregate number of names checked; currently equal to name-check executions | First-party counter, one UTC day |
| Collisions / unknowns / clear / errors | Counters grouped by the allow-listed result value | First-party counter, one UTC day |
| Inflow sources | Counts by allow-listed campaign bucket | First-party counter, one UTC day |
| PyPI downloads | `last_week`, which excludes known mirrors | PyPI Stats, rolling 7 days |
| GitHub views / clones / referrers | Repository traffic totals and daily rows | GitHub traffic API, rolling 14 days |

The queried name value is never sent to Vercel. The browser sends only the result
class and campaign bucket. Batch Playground checks emit one aggregate event per name, without the name.
Consequently, the number of distinct queried names is deliberately unmeasurable.
The aggregate queried-name event count is the alternative indicator.

The production browser posts a fixed result category and campaign bucket to a same-origin
function, with cookies and referrer omitted. The function increments one D1 row
atomically. D1 stores the UTC day, the category, the campaign bucket, and the count. Writes and the
scheduled collector prune dates older than the 90 completed UTC days. Browser
delivery is best effort, so counts measure accepted submissions.

The CLI and MCP server run on users' machines. PyPI downloads remain the
adoption indicator for those surfaces.

## Public and debug outputs

The scheduled workflow writes sanitized reports to the generated `usage-data`
branch:

- `reports/usage/daily/YYYY-MM-DD.json`
- `reports/usage/latest-daily.json`
- `reports/usage/weekly/YYYY-MM-DD.json`
- `reports/usage/latest-weekly.json`

Raw API responses have a different purpose: troubleshooting the collector. The
workflow writes them under the runner temporary directory, caps the combined
debug files at 1 MiB and deletes them at the end of the job. Debug files are
neither uploaded nor copied to the public branch.

The browser maps `utm_campaign` to `launch`, `weekly`, `other` (unrecognized)
or `untagged` (absent). Only the bucket is sent. Attribution uses the current
page URL. Weekly GitHub referrers measure repository traffic separately.
Site referrer URLs are not collected. At most 16 rows per day are stored.

The public branch retains at most 90 daily files from the most recent 90 days and
26 weekly files from the most recent 182 days, plus the two `latest` aliases. The
workflow caps the complete retained public report directory at 10 MiB. These count,
age, and size bounds apply on every publication, so old snapshots do not accumulate
without limit.

Each individual JSON file is capped at 512 KiB by the collector. `.usage-debug/` is
ignored for local troubleshooting, but operators should prefer a temporary path.

## Scheduled collection

`.github/workflows/usage-measurement.yml` runs the daily lane at 05:37 UTC and the
weekly lane each Monday at 06:07 UTC.

1. Create a dedicated D1 database on Cloudflare Workers Free and apply
   `deploy/usage/name-check.sql` using the D1 console or Wrangler. Enable only
   the free plan. The free quota is 100,000 rows written and 5 million rows read
   per day. Cloudflare rejects queries above quota.
2. Set `USAGE_D1_ACCOUNT_ID`, `USAGE_D1_DATABASE_ID`, and `USAGE_D1_TOKEN` in
   the production Vercel project. Use a Cloudflare API token with D1 Edit access
   limited to the owning account.
3. Set the same account and database IDs as GitHub Actions variables and
   `USAGE_D1_TOKEN` as an Actions secret. The collector needs D1 Edit for pruning.
4. After deploying the probes branch, perform a normal name check in the
   browser and confirm that its result-only POST returns 204 and increments the
   matching D1 row. Set `USAGE_COUNTER_START_DATE` to the first full UTC date
   with the counter live. Dispatch the daily lane after that day closes.
5. Confirm the dated report on `usage-data`. Check count, result totals and
   `source: first_party_name_check_counter`. The collector rejects days before
   activation, partial days and dates outside the retention window.

The weekly lane still uses `TRAFFIC_GITHUB_TOKEN` with repository Administration
read access. Report retention limits apply to the branch tip. Git history can
retain earlier aggregate reports.

### Vercel incident

Run [50710706091](https://github.com/asopitech-labs/global-executables/actions/runs/50710706091)
failed with HTTP 402 on the first custom-event aggregation request. The
[reference](https://vercel.com/docs/rest-api/web-analytics/aggregates-custom-events)
documents that endpoint, result grouping and OData filtering. It does not
describe the specific 402 entitlement condition. The production analytics script
returned HTTP 200, while the owning team's plan and API entitlement remain
unverified. [Vercel pricing](https://vercel.com/docs/analytics/limits-and-pricing)
lists custom events on Pro and Enterprise and UTM reporting on Plus and
Enterprise. Plus costs $10 per Pro team per month, and Pro analytics events
cost $0.03 per 1,000 subject to usage credit. The first failing query grouped
by result, before the UTM query.

## First observation

The first read was made at `2026-12-15T02:10:09Z`. Periods differ by source and
must not be added or compared as if they were one week.

| Signal | First value | Observation window / status |
|---|---:|---|
| Site name checks | — | Unmeasured for the original observation |
| Distinct queried names | — | Intentionally not collected; aggregate name-check events are the alternative |
| PyPI downloads | 22 | Rolling 7 days, PyPI Stats |
| GitHub views | 459 (29 unique) | Rolling 14 days, 2026-11-30 through 2026-12-13 |
| GitHub clones | 8,887 (2,200 unique) | Rolling 14 days, 2026-11-30 through 2026-12-13 |
| GitHub referrers | `l.meta.ai` 4 (1 unique); `dashboard.gitguardian.com` 1 (1); `vercel.com` 1 (1) | Rolling 14 days |

These are one observation per source. They do not estimate variance or establish a
trend. Weekly snapshots are required before a change over time can be judged.
