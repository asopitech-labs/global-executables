# Package universe: release dates and dependency edges

Issue [#191](https://github.com/asopitech-labs/global-executables/issues/191)
tracks this work. This document defines the package metadata contract and the
bounded production collection added in Phase 2. It does not authorize a
full-registry crawl.

## Purpose and identity

The visual model calls an ecosystem a **galaxy**, a provider package a **star**,
direct dependency edges **constellations**, and an executable/CLI a **quasar**.
The data model keeps the less poetic identities explicit:

```text
command -> provider(ecosystem, package) -> package-universe record
                                      \-> direct dependency package names
```

`ecosystem + package` is the package foreign key. The same package reached by
two install routes is one star, not a collision. Executable collisions remain
claims by different provider packages to the same command name; this phase does
not change that policy.

Birth is the earliest known first-version publication/registration timestamp in
the registry's release history. npm is more explicit: its birth is the full
packument's `time.created`, paired with the earliest dated version identity.
The last-version timestamp is the most recent
publication time in that history, not the crawl time and not the project-page
modification time. A later visualization may decay brightness from that
last-version timestamp, but canonical data stores facts rather than a
score.

## Canonical record and dictionary layout

[`schema/package-metadata.schema.json`](../schema/package-metadata.schema.json)
is the strict contract. Unknown releases are `null`; missing dependency metadata
uses `dependency_status: unavailable`, while a known empty dependency set uses
`known` plus `[]`. Each release carries the exact metadata URL that established
it, and each acquisition carries source URL, UTC collection time, and method.

Records are deterministic two-space JSON at:

```text
data/packages/{ecosystem}/{package-shard}/{safe-package-filename}.json
```

The existing provider's `ecosystem` and `package` fields resolve this path.
Scoped npm names and other path-unsafe package names use the same SHA-256-safe
filename rules as executable records. `Dataset.get_package()` works for both a
local dictionary checkout and the existing remote on-demand reader.

Dependency edges describe declarations of `dependency_version`, normally the
registry-selected current stable version. They are
not a solved lock graph. The record preserves the declared requirement, kind,
optional flag, and target expression where the registry supplies them.

## Phase 1 collectors

| Ecosystem | Version dates | Dependencies | Acquisition |
| --- | --- | --- | --- |
| PyPI | Earliest and most recent file upload across releases | `info.requires_dist` for `info.version` | One project-level JSON response |
| npm | `time.created` and the most recent version entry in full packument `time` | Runtime, development, peer, optional, and accepted maps for `dist-tags.latest` | One full packument |
| crates.io | Earliest and most recent `versions.csv.created_at`, including a later yanked publication as history | `dependencies.csv` joined to the latest non-yanked selected version and target crate | One official daily database dump, no per-crate API sweep |
| RubyGems | Earliest and most recent `created_at` in the versions API | Runtime and development dependencies for current gem `version` | Two API reads per gem, paced below the published 10 requests/second limit |

The bounded crates.io pilot may use two official API reads per named crate so a
2.47 GB daily dump is not downloaded merely to test five names. That pilot path
is paced at one request/second. Registry-scale collection must use the database
dump collector in the preceding row.

The collectors preserve an unknown instead of borrowing project creation dates,
repository commit dates, package archive mtimes, or semantic-version ordering as
a timestamp. PyPI release time is the earliest upload for that release because a
release can contain several files uploaded seconds apart. The crates.io bulk
collector uses SemVer only to choose the dependency-bearing version; publication
timestamps independently establish the first and last release facts.

## Bounded queue, politeness, and recovery

The HTTP pilot accepts a fixed package-name file, hashes the ecosystem plus
sorted population, and refuses to reuse a checkpoint with a different queue.
It checkpoints every package verdict atomically. Successful names are skipped
on restart; failed names remain pending with bounded diagnostic text. The caller
sets a package budget per pass.

The Phase 2 daily job derives the four provider-package queues from the current
`dictionary` branch and owns them under one non-cancelling Actions concurrency
group. Each package receives at most one verdict per refresh cycle. A cycle may
therefore advance after recording failures; a permanently removed provider does
not freeze successful package records at their previous collection time. Queue
changes retain verdicts only for package keys still referenced by the dictionary.

The default bound is 100 provider packages per ecosystem per daily pass. PyPI,
npm, and RubyGems use the Phase 1 HTTP collectors. The crates.io job remains a
bounded provider subset and uses the one-request-per-second API path; a future
full-registry crates collection must use the official database dump. The job
publishes validated `data/packages/**` records to `dictionary` first, then writes
its per-ecosystem checkpoint and yield report to `artifact-data`. That order can
repeat work after a checkpoint publication failure, but it cannot advance a
checkpoint past an unpublished dictionary record.

Requests reuse the registry crawler's identifying User-Agent, bounded retries,
`Retry-After` handling, timeouts, and per-host token buckets. RubyGems is paced
at no more than 10 API requests/second. The full-registry crates collector uses
the bulk dump recommended by crates.io instead of a package loop. A later
distributed rollout must assign queue/hash ranges through the existing work ledger
so CI and boosters cannot own the same unit.

## Bounded pilot

The first PR ran a small, named-package pilot at 2026-12-11 17:10 JST
(collection timestamp `2026-12-11T08:10:00Z`). The sample deliberately uses
well-known packages to exercise non-empty history and dependency shapes; it is
not a registry-wide yield estimate.

| Source | Named packages | Endpoint requests | Records with both dates | Direct dependency edges | Final failures | Final 429 / timeout failures | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| PyPI (`black`, `pip`, `poetry`, `pytest`, `requests`) | 5 | 5 | 5 | 60 | 0 | 0 / 0 | 0.930 s |
| npm (`commander`, `eslint`, `prettier`, `typescript`, `vite`) | 5 | 5 | 5 | 194 | 0 | 0 / 0 | 5.027 s |
| RubyGems (`bundler`, `rails`, `rake`, `rspec`, `rubocop`) | 5 | 10 | 5 | 26 | 0 | 0 / 0 | 2.083 s |
| crates.io API pilot (`bat`, `cargo-edit`, `ripgrep`, `serde`, `tokio`) | 5 | 10 | 5 | 131 | 0 | 0 / 0 | 10.680 s |

The four runs collected 20/20 dated package records and 411 direct dependency
edges in 30 endpoint requests. The elapsed figures are wall-clock observations
from this single run, not throughput promises. No package records or queue state
from the pilot are committed to `main`. A HEAD request measured the 2026-12-11
official crates.io dump at 2,473,759,697 bytes, so the five-crate pilot used the
paced API path rather than transferring the full bulk snapshot.

## Phase 2 bounded provider run

Phase 2 exercised the scheduled code path at `2026-12-11T10:25:43Z` with five
provider keys per ecosystem selected from the `dictionary` branch. This run used
fresh temporary checkpoints and did not publish its records. The population is a
functional sample, not an estimate of the full provider catalogue's yield.

| Source | Provider packages | Requests | Records with both dates | Direct dependency edges | Run failures | Final 429 / timeout failures | Elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| PyPI (`flake8`, `isort`, `mypy`, `tox`, `twine`) | 5 | 5 | 5 | 42 | 0 | 0 / 0 | 1.285 s |
| npm (`npm`, `rollup`, `ts-node`, `webpack`, `yarn`) | 5 | 5 | 5 | 371 | 0 | 0 / 0 | 4.210 s |
| RubyGems (`capistrano`, `cocoapods`, `jekyll`, `pry`, `thor`) | 5 | 10 | 5 | 45 | 0 | 0 / 0 | 4.975 s |
| crates.io API (`fd-find`, `hyperfine`, `just`, `starship`, `wasm-pack`) | 5 | 10 | 5 | 176 | 0 | 0 / 0 | 9.836 s |

The run collected 20/20 dated records and 634 direct dependency edges in 30
endpoint requests over 20.306 source-seconds. All 20 generated records passed the
package metadata schema. The elapsed sum is not wall-clock throughput guidance;
the production workflow runs the four sources sequentially and also pays checkout,
catalogue, validation, commit, and publication costs.

## Universe collection boost research and design

This section records the 2026-12-12 investigation for issue #191. The research
question was: **which official acquisition path can bring executable-provider
packages, then the public registry population, into the package universe in days
rather than years without exceeding a registry's published access policy?**

The population unit is one registry project/package/crate/gem name. `T0` is a
provider package that claims a command also claimed by a different
`(ecosystem, package)` identity; `T1` is every provider package referenced by the
dictionary; `T2` is every name in the registry's public index. Deleted names that
are absent from the live public index are excluded. Registry aliases and renamed
projects are not deduplicated across ecosystems. Live endpoint sizes and counts
below are one observation, with no outlier exclusion and no estimate of temporal
variation. The production timing is also one workflow run, so it is evidence about
that run rather than a throughput guarantee.

The working hypothesis was that a bulk snapshot or replication feed can make npm,
RubyGems, and crates.io `T2` coverage a one-day ingestion problem, while PyPI needs
a paced multi-day lane. A falsifying result would be an official source without the
dates or dependency declarations required by the canonical record, or a measured
transfer/parse/publication time longer than the proposed window. One counterexample
was observed: the npm custom replication endpoint returned HTTP 400 for
`_changes?...&include_docs=true`. Production therefore consumes only IDs from
`_changes` and reads each changed package's full packument from
`registry.npmjs.org`; it does not claim that the current replication host serves
embedded documents.

### Measured denominators and current production rate

The public counts came from the official [PyPI Simple API](https://docs.pypi.org/api/index-api/),
[npm replication database](https://docs.npmjs.com/cli/v10/using-npm/registry/),
[RubyGems names endpoint](https://rubygems.org/names), and
[crates.io API](https://crates.io/api/v1/crates?page=1&per_page=1). The `T1`
counts and timing came from the first successful scheduled production
[run 48905694732](https://github.com/asopitech-labs/global-executables/actions/runs/48905694732).

| Source | Live `T2` names | Measured index/snapshot size | Run `T1` names | Current 100/day `T1` ETA | Current 100/day `T2` ETA |
| --- | ---: | ---: | ---: | ---: | ---: |
| PyPI | 964,627 | `/simple/` JSON: 47,365,867 bytes | 287,401 | 2,875 days | 9,647 days |
| npm | 4,718,048 | `_changes` 100-ID sample: 10,415 bytes | 71,487 | 715 days | 47,181 days |
| RubyGems | 199,802 | `/versions`: 24,520,441 bytes; public PostgreSQL dump: 711,645,696 bytes | 39,433 | 395 days | 1,999 days |
| crates.io | 406,551 | daily database dump: 2,481,345,943 bytes | 91,756 | 918 days | 4,066 days |

The production run processed 100 packages per source without a final failure,
HTTP 429, or timeout. PyPI used 100 requests in 6.775 seconds, npm 100 in 17.667
seconds, RubyGems 200 in 32.593 seconds, and crates.io 200 in 199.060 seconds.
The four collectors yielded 400 dated records and 1,590 direct dependency edges.
The workflow spent 4 minutes 23 seconds collecting, but approximately 14 minutes
in dictionary restore, validation, and publication. Running the four current
collectors concurrently would therefore save only about 57 seconds at the present
budget (`sum(source elapsed) - max(source elapsed)`); larger batches are necessary
to amortize the single-writer publication cost.

### Official bulk paths and rollout gates

| Source | Preferred acquisition path | Published policy / observed constraint | Decision and gate |
| --- | --- | --- | --- |
| PyPI | Use `/simple/` to enumerate names and the existing per-project JSON API for release times and current dependency metadata. Evaluate the public BigQuery `distribution_metadata` table as the only documented bulk metadata source. | PyPI asks clients to cache, identify themselves, avoid thousands of requests in minutes, and prefer serial access over a longer period; it publishes no fixed edge rate limit. The [BigQuery dataset](https://docs.pypi.org/api/bigquery/) contains metadata from every release, including deleted releases. | Keep paced HTTP for `T0/T1`. Do not adopt BigQuery until a proof validates its schema against the canonical dependency/date fields, live-name denominator, query bytes, billing, and deleted-release handling. |
| npm | Priority packuments followed by the CouchDB ID-only changes feed. | npm's current custom replication host rejects `include_docs=true`; full packuments remain available through the Public Registry API. | Start at the measured sequence 151,964,976, retain failed IDs in a bounded pending checkpoint, and never advance the durable checkpoint before dictionary publication. |
| RubyGems | Weekly sanitized PostgreSQL dump for `T2`; compact index `/versions` plus `/info/{gem}` for fresher `T0/T1` deltas. | RubyGems explicitly recommends [public data dumps](https://rubygems.org/pages/data) for collecting all gem information. The [compact index](https://guides.rubygems.org/rubygems-org-compact-index-api/) supports Range/ETag and dependencies; v2 entries add `created_at`, while older historical entries can lack timestamps. The [API limit](https://guides.rubygems.org/rubygems-org-rate-limits/) is 10 requests/second. | Validate dump columns against the record schema and retain the compact index/API lane for changes newer than the weekly dump. Never exceed a shared 10-request/second token bucket. |
| crates.io | Official daily database dump, which the existing normalizer already understands. | crates.io directs bulk users to its [database dumps](https://crates.io/data-access); the named-crate API fallback remains one request/second with an identifying User-Agent. | Wire a download/parse benchmark before changing production. Use API calls only for the bounded priority queue until CI transfer, parse, output, and publication costs are measured. |

Rights and terms remain those recorded in `docs/DATA_SOURCES.md`. A new host,
credential, paid BigQuery query, or changed request ceiling requires that review to
be updated before production use.

### Priority, parallelization, and ETA

The collector processes `T0` first, then orders the remaining `T1` packages by the
number of commands they provide, with package name as a deterministic tie-breaker.
Multiple install routes for the same package do not create a collision. An
order-sensitive checkpoint digest moves the cursor to a newly promoted package;
an unchanged order retains cursor rotation so one failed high-priority package
cannot consume every pass. This priority change is the implementation in this PR.

Acquisition may later run as four independent, host-scoped jobs, but one final job
must validate and publish the combined records so the dictionary remains a single
writer. Within a source, parallel workers may only fill that source's shared token
bucket: PyPI's four workers fill one shared 10-request/second gate, crates.io
remains serial, RubyGems stays at or below 10 requests/second, and npm replication
owns its own concurrency and checkpoint. The workflow must not publish a checkpoint
before its records.

The following targets are planning estimates, not measured commitments. `T1` is
the first meaningful-coverage milestone because it covers every package that can
currently answer an executable query; `T0` arrives before the rest of `T1` because
of the implemented priority order. All lanes can run in parallel, so the proposed
conditional overall `T1` ETA is 15 days and the `T2` ETA is 49 days, both
dominated by PyPI. Those overall figures apply only if each source-specific proof
passes its gate; the fallback ETAs remain visible in the table.

| Source | Proposed bounded lane | `T1` ETA | `T2` ETA | Required evidence before raising the bound |
| --- | --- | ---: | ---: | --- |
| PyPI | 50,000 projects/run, four runs/day, four workers behind one shared 10-request/second gate | about 1.5 days for the earlier 287,401-name T1 snapshot | 4.837 days for the 2026-12-15 live T2 population | The authentication-free probe below supersedes the earlier one-request/second planning assumption. |
| npm | 10,000 changed packuments/run, four runs/day, eight workers; 2,500 collision providers/run | `ceil(32,201 / 2,500) = 13` runs, or 3.25 scheduled days | sequence backlog divided by 40,000 attempted changes/day after priority seeding | The durable pending set is capped at 10,000; each run reports failures, current sequence, pending changes, bytes and disk headroom. |
| RubyGems | Weekly dump plus compact-index delta; fallback 10,000 gems/day | estimated 1 processing day; fallback 4 days | estimated 1 processing day with up to 7 days snapshot lag; fallback 20 days | Benchmark dump parse/publication and verify dates/dependencies; the fallback uses at most 20,000 requests/day. |
| crates.io | Daily database dump; fallback 2,000 crates/day at one request/second | estimated 1 processing day; fallback 46 days | estimated 1 processing day; fallback 204 days | Measure the 2.48 GB transfer, parse, generated record volume, validation, and publication in a non-publishing run. |

The dump-based one-day estimates initially excluded parsing and publication.
The measurements below supplied that missing evidence. Production scheduling is
enabled for the measured bulk sources and the separately measured authentication-free
PyPI lane; npm retains its separate gate.

## Bulk acquisition start measurements

The 2026-12-12 implementation adds
`tools/package_metadata_bulk.py` for official crates.io and RubyGems snapshots.
The table's benchmark parsed every package and selected-version dependency
without publishing package records. A separate temporary-worktree publication
trial follows below. Neither run changed production branches or checkpoints.
Download and parse elapsed values are single wall-clock observations on the same
host.

| Source | Compressed bytes | Download elapsed | Parse elapsed | Records with both dates | Selected-version dependency edges |
| --- | ---: | ---: | ---: | ---: | ---: |
| crates.io daily DB dump (2026-12-12) | 2,481,345,943 | 155.794 s | 242.505 s | 397,527 | 3,256,531 |
| RubyGems weekly PostgreSQL dump (2026-12-07) | 711,645,696 | 62.944 s | 309.727 s | 197,149 | 752,283 |
| RubyGems compact `/versions` | 24,523,869 | 1.665 s | 0.229 s | 199,797 checksum entries | n/a |

The crates parser found no invalid SemVer values. It selected the maximum stable
non-yanked SemVer and used a prerelease only for the 11,686 crates with no stable
non-yanked version. Publication time, rather than SemVer, still establishes the
first and last release facts. The RubyGems parser used the dump's official
`latest` flag without a fallback for all 197,149 selected records. It unioned
runtime/development dependencies across platform rows of the same canonical
version for 957 records. The compact-index baseline stores the last `/info`
checksum for each gem; later runs fetch only changed `/info/<gem>` objects. Compact
info supplies runtime dependencies only, so the next weekly dump re-establishes
the complete runtime/development union. A failed compact fetch exits nonzero and
reports the failed names; the caller must not advance the checksum state until all
changed names succeed. A live compact ingestion of `rake` completed 1/1 request
with 0 current dependency edges and 0 failures in 0.164 seconds.

A T1 publication trial used the 91,756 crates and 39,433 RubyGems provider names
from the dictionary branch. The current snapshots contained and atomically wrote
91,734 crates records in 408.138 seconds (parse plus publication) and 38,979
RubyGems records in 328.933 seconds. The resulting JSON content totalled
188,039,504 and 60,367,379 bytes respectively. The trial changed only a temporary
dictionary worktree; it did not publish a branch or advance a production state.

The production workflow uses the same `dictionary` branch and
`data/packages/<ecosystem>/...` layout as Phase 2. At `23 5 * * *` it replaces
the crates population from the daily dump and applies the RubyGems compact-index
delta. At `53 5 * * 1` it replaces the RubyGems population from the weekly dump,
then reapplies every compact-index change since the preceding weekly baseline.
The separate daily and weekly compact checkpoints prevent a weekly snapshot from
rolling back newer daily delta records. A manual dispatch can run all lanes or
one named lane.

Both full replacements are generated in staging directories. The workflow
refuses an empty population and refuses a lower record count unless a manual
dispatch supplies `allow_shrink_reason`. It validates the complete dictionary,
then publishes the records in one Git commit/ref update. Only after that push
succeeds does it publish compact checkpoints and reports to `artifact-data`.
Failed or timed-out runs open or update the same kind of durable GitHub issue
alert as the generated-dataset refresh. A compact name removed from `/versions`
is reported but retained until the authoritative weekly replacement passes the
population guard.

Measured full-run estimates for the acquisition and record-writing portion are:

| Source | Estimate | Arithmetic |
| --- | ---: | --- |
| crates.io full daily run | 1,116.065 s (18.60 min) | 155.794 s download + 242.505 s parse + `(408.138 - 242.505) * 397,527 / 91,734` s scaled record writing |
| RubyGems full weekly run | 471.706 s (7.86 min), plus changed compact objects | 62.944 s download + 309.727 s parse + `(328.933 - 309.727) * 197,149 / 38,979` s scaled record writing + 1.665 s compact download + 0.229 s compact plan |

The one live compact sample adds 0.164 seconds per changed gem if extrapolated,
but one sample is not a stable throughput estimate. Both full-run estimates also
exclude complete-dictionary validation and Git fetch/push time because those
steps were not isolated in the measurements.

The current npm feed probe observed `https://replicate.npmjs.com/` with 4,718,255
documents and update sequence 151,964,976. A 100-change page was 10,297 bytes and
took 0.260 seconds. Both `_changes?include_docs=true` and
`_all_docs?include_docs=true` returned HTTP 400 with a 13-byte body. The supported
workaround is therefore change IDs plus direct
`https://registry.npmjs.org/<package>` packuments, as npm's
[replication migration notice](https://github.com/orgs/community/discussions/152515)
specifies.

The npm size probe fetched gzip packuments for 50 distinct names from the latest
100 changes. All 50 succeeded in 23.958 source-seconds. Compressed transfer was
2,039,704 bytes total: mean 40,794 bytes, median 8,328 bytes, and p95 340,038
bytes; the uncompressed total was 14,168,122 bytes. Multiplying the update-biased
sample mean by the document count gives an estimated initial 192,476,871,930
compressed bytes. The same sequential sample rate gives 2,260,775 seconds
(26.17 days); one request per second would take 4,718,255 seconds (54.61 days).
These are estimates from an update-biased sample, not a placement decision or a
promise of full-population throughput. The removed full-document replication
surface means npm's older 1--2 hour replication statement is not an observed
current-host result.

The production rollout on 2026-12-18 uses the GitHub-hosted package-universe
single writer rather than a persistent replica on alice-smile. The writer already
has the authenticated dictionary/checkpoint publication path; the npm lane adds
no unbounded cache or full registry snapshot. The dictionary snapshot used for
the rollout contains 75,308 distinct npm provider packages and 89,553 npm command
claims, while only 100 npm package-universe records existed before rollout. The
priority scope is the 32,201 distinct npm packages involved in 36,259 claims on
commands that also have another provider identity. The lane attempts that entire
collision population before it reads `_changes`, then processes at most
10,000 changed IDs with eight workers per run. It runs four times daily, so the
configured ceiling is 40,000 attempted changed packages/day. The durable pending
list is capped at 10,000 IDs, downloaded response bodies at 2 GiB/run, and
published npm package records at 4 GiB. Each run records `/tmp` free bytes before
and after the npm stage and removes its generated npm priority catalog before the
post-stage measurement.

A live pre-production pilot took the first 50 packages in that exact priority
order and used the production concurrency of eight. It completed 50/50 full
packuments with zero final failures, HTTP 429 responses, or timeouts in 7.123
seconds (7.020 packages/second), transferred 33,612,830 bytes, wrote 436,660
bytes of normalized records, and retained 1,595 direct dependency edges. The
priority-biased transfer mean was 672,257 bytes/package, much larger than the
earlier update-biased sample. The 2,500/run priority bound projects 1.68 GB/run
at that observed mean, leaving margin below the 2 GiB hard transfer cap. Pure
request time for 32,201 packages is `32,201 / 7.020 = 4,586 seconds` (1.27
hours), while the four-times-daily bound controls calendar arrival at 13 runs,
or 3.25 days. These calculations use one 50-package observation and are not a
throughput guarantee.

At the same observation, the replication root reported 4,743,754 documents and
update sequence 153,653,439. The rollout baseline is 151,964,976, a sequence
distance of 1,688,463. At 40,000 changed packages/day the arithmetic catch-up
projection is 42.21 days after priority seeding, or roughly 45.5 days total
(2027-02-02 if the head stopped moving). A CouchDB sequence distance is not an
exact count of distinct live packages, and the head continues to move, so the
workflow reports the actual cursor each run rather than presenting that date as
a commitment. The full live document denominator is 4,743,754 packages; the
rollout does not perform a 4.7-million-packument historical sweep. Provider
packages outside the collision seed enter through changes after the fixed
baseline; this lane does not claim historical coverage for an unchanged package
outside that seed.

The first durable cursor starts at the measured update sequence 151,964,976,
even if an initial run fails before publishing state. This fixed baseline avoids
choosing a newer sequence on retry and losing intervening changes. Each changes
page advances only the local candidate state; non-terminal packument failures stay
in the pending list. The workflow validates and publishes dictionary records
before it publishes that candidate state to `artifact-data`, so a durable cursor
cannot move past an unpublished successful record. A deletion removes an existing
npm package record, while transient failures remain retryable.

PyPI remains dry-run-only. `tools/pypi_distribution_metadata.sql` projects only
`name`, `version`, `upload_time`, and `requires_dist`; the importer must apply PEP
440 ordering locally and intersect names with the live Simple API before
publication. The dry run must use GCP project number `477960187501`, report bytes
processed and list-price cost at $6.25/TiB, and must not execute a production query
when the scan exceeds the expected 1 TiB free-tier allowance.

## Go module phase

The first remaining-ecosystem phase adds Go provider modules without changing the
crates.io or RubyGems bulk lanes. A Go star is one exact module path. A `/vN`
module and a nested module with its own `go.mod` are separate identities, even when
they share a source repository. Package paths inside a module do not create more
stars.

The record semantics are deliberately narrower than the word "release" may imply.
The official [Go module services page](https://index.golang.org/) defines each index
`Timestamp` as the time proxy.golang.org first cached that version, not the author's
release time or the repository creation time:

- **Birth** is the first chronological index event for the exact module path.
- **Last release** is the last chronological index event for that path. In this
  dataset the field therefore means "last first-seen by the public proxy index";
  consumers must not interpret it as an upstream tag or commit time.
- **Selected version** is the version carried by that last index event. It is not
  the proxy's `@latest` version query and it does not apply retractions. Choosing it
  makes the dependency snapshot agree with the recorded last first-seen event while
  avoiding another per-module metadata request.
- **Dependencies** are every `require` edge in the selected version's `.mod`
  file. Its requirement is a minimum module version, not a solved lock graph and
  not proof of a direct source-code import. `// indirect` requirements remain
  graph edges. A dependency module's `replace` and `exclude` directives are not
  applied by consumers, so the collector does not rewrite these edges. A `tool`
  directive contributes through its corresponding `require`, if present.

The collector streams `https://index.golang.org/index` as newline-delimited JSON in
2,000-event pages. Each production run reads at most 500 pages serially; the four
daily runs publish a partial backfill checkpoint without starting module requests,
then switch to incremental reads after reaching the current end. Its gzip checkpoint
stores the inclusive `since` cursor, the
path/version keys already consumed at that boundary, and only the first/last event
accumulated for modules encountered in any provider catalog. A changed catalog updates
the checkpoint's catalog digest without resetting its cursor or retained histories;
publication filters those histories and derives records against the current catalog.
Newly added catalog modules accumulate events only as the feed passes them after the
saved cursor. If their earlier events predate that cursor, their birth history is
partial and the true first-cache event remains unknown rather than triggering an
unbounded rescan. Subsequent runs read only events after the saved cursor. The
dependency phase uses `https://proxy.golang.org/cached-only`,
the endpoint the Go service recommends for bulk analysis, with the identifying
User-Agent, bounded retries, and `Retry-After` handling. It uses 32 workers and costs
exactly one selected `.mod` request per attempted module; network work is concurrent,
while record writes and queue checkpoints remain serialized.

The 2026-12-12 dictionary contains 552,498 Go T1 provider modules. The production
queue reuses the implemented T0-first, command-coverage-second order and publishes
records under `data/packages/go/`. The workflow prunes providers that leave the
current dictionary but refuses a lower Go record count without a manual
`allow_shrink_reason`. It validates and publishes the dictionary before advancing
the queue and index checkpoints on `artifact-data`; a failed or cancelled run opens
or updates the durable package-universe alert. This publish ordering means a cursor
cannot claim records that the dictionary push did not make visible.

A 2026-12-13 non-publishing dependency pilot used the first 2,000 modules in that
priority order. To isolate the `.mod` workload before the historical index backfill
was complete, the pilot selected each module's highest dictionary-observed
`latest_version`; production instead selects the last complete index event described
above. The pilot made exactly 2,000 logical HTTP requests and 2,000 network attempts
in 21.146 seconds with 32 workers: 1,987 succeeded, 13 failed, 157,725 dependency
edges were parsed, and there were zero HTTP 429 responses and zero timeouts. Thus the
measured dependency throughput was 94.581 attempted modules/second. This measurement
does not establish upstream release times or measure complete-workflow Git and
validation time.

Production runs the Go lane four times per day with a default 25,000-module budget.
The direct linear projection of the measured dependency phase is
`25,000 / 94.581 = 264.3 seconds` (4.41 minutes) per run. The four runs provide a
100,000-module daily budget, so the 552,498-module T1 queue's initial pass takes
`ceil(552,498 / 100,000) = 6 days` after index backfill. Durable failures remain
pending for later passes; the pilot's 13 failures therefore prevent a claim that
every selected version will succeed on its first attempt. The first backfill advances
by at most 500 index pages, or 1,000,000 feed events, per run and publishes that
partial cursor after the unchanged dictionary publication step. Four runs therefore
budget up to 4,000,000 feed events per day (25 days per 100,000,000 events), keeping
even a large initial scan in a days-to-weeks operating range without claiming an
unpublished total feed size. Catalog derivation,
index acquisition, complete dictionary validation, Git commit/rebase/push, and
run-to-run variance consume the rest of the 180-minute timeout margin; the 4.41-minute
dependency projection is not presented as an end-to-end runtime.

## Packagist and NuGet provider phase

The 2026-12-13 dictionary snapshot contains 11,375 Packagist and 9,161 NuGet
provider packages. The production lanes use those exact T1 foreign keys; they do
not mistake the 458,432-name Packagist public catalogue or NuGet's complete
package population for executable providers.

Packagist records use the official Composer v2 P2 object at
`https://repo.packagist.org/p2/<vendor>/<package>.json`. The collector expands
Composer's `composer/2.0` minified inheritance before interpreting a release.

- **Birth** is the earliest registry `published-time` among versions, falling
  back to that version's `time` only when Packagist omits `published-time`.
- **Last release** is the most recent of the same version-record timestamps.
- **Selected version** is the first non-development release in Packagist's P2
  order, falling back to the first entry only when every entry is a development
  version. This follows the repository's ordered Composer metadata instead of
  sorting version strings locally.
- **Dependencies** are `require` (runtime) and `require-dev` (development) from
  the fully expanded selected version. Platform requirements such as `php` and
  `ext-*` remain dependency names; `suggest`, `provide`, `replace`, and
  `conflict` are not direct dependency edges.

NuGet records use the official SemVer 2 registration base
`https://api.nuget.org/v3/registration5-gz-semver2/<lower-id>/index.json` and
follow any registration page links. The client decodes the endpoint's gzip
representation before JSON parsing.

- **Birth** is the earliest valid registration `catalogEntry.published` value.
- **Last release** is the most recent valid value. NuGet's documented
  `1900-01-01` sentinel for an unlisted version is unknown, not a real date. If
  any registration version has that sentinel, both history boundaries remain
  unknown rather than presenting a partial timeline as the package's birth/last.
- **Selected version** is the highest listed stable normalized NuGet version;
  if none exists, the collector falls back to the highest listed prerelease,
  then the highest remaining version. Build metadata does not affect precedence.
- **Dependencies** are every selected-version `dependencyGroups[].dependencies`
  edge. The requirement range is retained and the target framework remains the
  dependency `target`; framework groups are not flattened into an unqualified
  edge.

The non-publishing pilot plan fixed the primary metric as attempted provider
packages per elapsed second, used the first 20 priority-ordered providers, ran
each source three times in interleaved order with its production worker count,
and excluded no successful observation. The raw runs and the failed gzip
preflight are in `reports/package-universe-phase3b-pilot.json`.

| Source | Workers | Three elapsed observations | Median throughput | Requests / dated / edges per run | Failures / 429 / timeouts |
| --- | ---: | --- | ---: | --- | --- |
| Packagist P2 | 20 | 0.570, 0.293, 0.334 s | 59.880 packages/s | 20 / 20 / 150 | 0 / 0 / 0 |
| NuGet registration | 32 | 0.946, 0.924, 1.040 s | 21.142 packages/s | 22 / 20 / 0 | 0 / 0 / 0 |

The 20-package samples measure the acquisition/parser path, not the complete
workflow's validation and Git publication. Packagist's slowest observed run still
projects `11,375 / 35.088 = 324.2 seconds` (5.40 minutes) for the current T1
population; the configured once-daily 20,000-package budget completes its initial
pass in `ceil(11,375 / 20,000) = 1 day`. NuGet's median projects
`2,000 / 21.142 = 94.6 seconds` (1.58 minutes) of request work per daily run; its
2,000-package daily budget completes the 9,161-package initial pass in
`ceil(9,161 / 2,000) = 5 days`. These are initial-pass ETAs, not promises that a
failed package will succeed immediately.

Both lanes share the existing non-cancelling single-writer job. They publish under
`data/packages/packagist/` and `data/packages/nuget/`, reject unexplained record
shrinkage, validate and push the dictionary before publishing `packagist.json` or
`nuget.json` checkpoints, and reuse the durable failure/cancellation alert. The
Packagist lane requires `REGISTRY_CONTACT` and uses 20 workers, the documented
static-file concurrency ceiling. No production workflow was dispatched for this
phase.

### Conan exclusion

ConanCenter is deliberately not assigned package-universe records in this phase.
The official `conan-center-index` snapshot is a valid bulk recipe catalogue, but
its `config.yml` and `conanfile.py` files do not carry version publication times.
Git commit time describes a recipe-repository edit, not a package release, and
Conan documents that recipe revisions can change dependency resolution for the
same version. The center2 revision API is used by the executable crawler but is
not a documented bulk history that combines version registration timestamps with
the option/settings-dependent direct dependency graph. Substituting either Git
time or crawl time would violate the package-universe date contract.

The dictionary has 337 Conan provider packages. Three index-only probes each
enumerated 1,982 current recipes from a 4,530,623-byte snapshot in 2.200, 2.211,
and 2.566 seconds. Those runs produced zero eligible package-universe records
because the required release dates are absent. Consequently Conan has no honest
completion-rate or ETA arithmetic in this phase: `337 / 0 eligible records per
run` is undefined. The workflow contains no Conan package-universe lane.

## Homebrew, Scoop, and winget provider phase

The 2026-12-13 dictionary snapshot contains 7,166 Homebrew, 4,220 Scoop, and
1,900 winget provider packages. The population unit is the dictionary provider,
not every package published by each upstream. The implementation consumes only
official bulk artifacts: complete Scoop bucket Git histories, the official
winget source MSIX, and a snapshot of the official `microsoft/winget-pkgs`
repository. It does not loop over package detail APIs.

Scoop bucket Git is the publication history. The official
[manifest documentation](https://github.com/ScoopInstaller/Scoop/wiki/App-Manifests)
defines `version` and `depends`, while Scoop updates buckets through Git. The
collector uses these meanings:

- **Birth** is the commit time of the new-file diff that first registered a
  version-bearing manifest for that app.
- **Last release** is the commit time of the diff that introduced the selected
  manifest's exact `version` value. A checksum-only or other generic file edit
  is not a release event.
- **Selected version** and **dependencies** come from the current manifest. If a
  dictionary provider was removed from every current bucket, they come from its
  last available historical manifest instead of dropping the provider. Bucket
  selectors such as `main/runtime` normalize to the package foreign key
  `runtime`; Scoop does not attach a version constraint to `depends`.

The implementation streams one version-bearing Git patch history per bucket and
scans up to four buckets concurrently. It does not run one Git history request
per provider. The production lane clones the ten dictionary bucket sources with
full history because a partial clone made the bounded pilot issue repeated lazy
object requests.

winget separates selection from manifest facts. The official source MSIX
establishes which versions are currently indexed. The collector chooses the
maximum indexed version using the numeric-part and case-folded-suffix ordering
implemented by Windows Package Manager's
[`Utility::Version`](https://github.com/microsoft/winget-cli/blob/master/src/AppInstallerSharedLib/Public/AppInstallerVersions.h),
not SQLite row order or lexical string order. The official
[`winget-pkgs`](https://github.com/microsoft/winget-pkgs) snapshot supplies
`ReleaseDate` and `PackageDependencies`:

- **Birth** and **last release** are the earliest and latest declared
  `ReleaseDate` values across the versions present in the source index.
  `ReleaseDate` is optional. If even one indexed version lacks it, both bounds
  are `null` rather than a partial history or an invented date.
- **Selected version** is the source-index maximum described above.
- **Dependencies** are the union of package dependencies declared at the
  manifest and installer scopes for that selected version. `MinimumVersion` is
  retained as the requirement.
- A provider absent from the source index, or whose selected manifest is absent
  from the repository snapshot, still receives a record with unknown dates and
  `dependency_status: unavailable`. Snapshot skew is not presented as a failed
  full-population collection.

### Homebrew exclusion

Homebrew is deliberately excluded from package-universe publication in this
phase. The official [formula API](https://formulae.brew.sh/docs/api/) supplies
current stable versions and dependencies, but its `generated_date` is the API
generation time rather than a formula release event. The public
[`formula-history/history.json`](https://formulae.brew.sh/api/analytics/formula-history/history.json)
is an annual install-count aggregate and was marked incomplete when inspected;
it is not a package-level version-event stream. A generic `homebrew-core` file
commit can also be a bottle, checksum, patch, or formula-maintenance edit, so the
collector cannot equate the last file touch with the last release.

The eligible rate is therefore zero and the current provider ETA is honestly
undefined: `7,166 / 0 eligible records per run`. The workflow contains no
Homebrew package-universe lane. Reconsideration requires an official bulk
package-level version-event source or a stable event contract from Homebrew's
official history generator; crawl time, API generation time, and generic Git
touch time remain prohibited substitutes.

### Pace measurements, ETA, and production wiring

The non-publishing plan fixed attempted dictionary providers per collector
second as the primary metric. It used the first 20 priority-ordered providers,
three interleaved repetitions per implemented source, and no outlier exclusion.
The raw observations, acquisition sizes, discarded preflight, and arithmetic are
in `reports/package-universe-phase3c-pilot.json`.

| Source | Three elapsed observations | Median throughput | Records / dated / edges per run | Failures |
| --- | --- | ---: | --- | ---: |
| Scoop Git history | 39.215, 38.199, 38.353 s | 0.521 providers/s | 20 / 20 / 0 | 0 |
| winget source + manifests | 40.876, 39.789, 39.997 s | 0.500 providers/s | 20 / 7 / 1 | 0 |

Repository scans have large fixed costs, so one full-population observation is
reported separately rather than extrapolating only the 20-provider samples.
Scoop wrote 4,220/4,220 records, including eight historical-only providers,
with 4,220 dated records, 105 dependency edges, and zero failures in a
conservative 4,629.339 seconds (77.16 minutes). Its ten full clones occupied
283,860,896 bytes and took 62.371 seconds in one acquisition observation.
winget wrote 1,900/1,900 records, 1,056 with complete dates, 347 dependency
edges, and 18 unavailable records with zero failures in 194.610 seconds
(3.24 minutes). Its repository archive was 153,744,077 bytes and downloaded in
26.693 seconds; the 23,462,079-byte MSIX download was successful but its
transfer-only elapsed time was not isolated. These are single-host collection
observations, not end-to-end workflow promises; full dictionary validation and
Git publication are additional costs and full-run variance is not estimated.

The production workflow runs Scoop and winget daily at `37 3 * * *` and through
the manual `desktop-manifests` lane. Each collector writes a staged complete
`data/packages/<ecosystem>/` population. The workflow refuses an empty or
smaller replacement without `allow_shrink_reason`, validates the complete
dictionary, and pushes the dictionary before copying the next source-revision
checkpoint and report to `artifact-data`. A failed or timed-out run reuses the
durable package-universe alert. No production workflow was dispatched for this
phase.

## OS repositories and vcpkg provider phase

The Phase 3d question was whether each existing dictionary provider can obtain
first registration, last registry release, selected version, and selected direct
dependencies from an official bulk or streaming source. The unit is one distinct
`(ecosystem, package)` dictionary provider. Generic file time, crawl time, build
start time, and a source-package upload are not substituted for a binary-package
publication.

### Evidence-backed exclusions

The 2026-12-13 dictionary contains 11,885 Debian, 15,232 Ubuntu, 6,940 Arch, and
464 MSYS2 provider identities. None is published to `data/packages/**` in this
phase:

- Debian's official [`Packages` control records](https://manpages.debian.org/trixie/dpkg-dev/deb-control.5.en.html)
  and [UDD schema](https://udd.debian.org/schema/udd.html) provide current binary
  version, architecture, `Pre-Depends`, and `Depends`. UDD's dated
  `upload_history`, however, is keyed by source package and version. A source can
  add a new binary later, so source upload time is not binary birth. The Snapshot
  [Service](https://snapshot.debian.org/) exposes accurate per-package/version
  queries, not an approved bulk binary-publication history stream.
- Ubuntu archive indexes likewise provide selected binary facts. Launchpad's
  [web service](https://ubuntu.com/docs/launchpad/user/explanation/launchpad-api/launchpad-web-service/)
  `getPublishedBinaries` collection has binary `date_published`, but Launchpad's
  own [large-collection guidance](https://ubuntu.com/docs/launchpad/user/explanation/launchpad-api/launchpadlib/)
  warns that unbounded iteration may continue until the client is banned. A
  bounded three-page probe returned 225 publication entries in 6.902 seconds
  (median page throughput 33.346 entries/second), but the collection-size query
  timed out and therefore supplied neither a denominator nor a safe full-stream
  ETA. A provider-by-provider query would violate the bulk-only requirement, and
  the [Ubuntu Snapshot Service](https://snapshot.ubuntu.com/) begins in 2023, so
  neither route establishes full birth history at a measured acceptable bulk pace.
- Arch's official [ALPM repository description](https://man.archlinux.org/man/extra/alpm-repo-db/alpm-repo-desc.5.en)
  defines `BUILDDATE` as package build start, not repository publication. The
  [Arch Linux Archive](https://wiki.archlinux.org/title/Arch_Linux_Archive)'s
  full version-name index contains no publication dates,
  and its historical offload does not retain repository snapshots that prove
  birth. The current dictionary keys also retain versioned `.files` member
  directory names, for example `netpbm-10.86.50-2`, rather than stable ALPM
  `%NAME%` identities; silently guessing that join would corrupt foreign keys.
- MSYS2's official [package repositories](https://www.msys2.org/docs/package-management/)
  use ALPM databases with the same build-time limitation. Its official
  [MINGW-packages workflow](https://github.com/msys2/MINGW-packages) and
  [build queue](https://packages.msys2.org/queue) show that merged recipes are
  built, signed, and uploaded later, so recipe Git time is not package publication
  time. Current dictionary keys have the same versioned-member identity problem
  as Arch.

For Debian, Arch, and MSYS2, the source-contract audit found no eligible strict
record stream, so their ETAs are undefined rather than multi-year promises:
Debian `11,885 / 0`, Arch `6,940 / 0`, and MSYS2 `464 / 0`. Ubuntu's bounded
Launchpad probe measured entry throughput but could not measure the publication
collection's total population, so the 15,232 dictionary providers cannot be used
as that denominator and a full-stream ETA remains uncomputable. Current
version/dependency facts alone do not justify records that imply the requested
release-history contract.

The `macos`, `windows`, and `shell` routes are also excluded. Their populations
are one installed macOS base system, two Windows container images, and six shell
implementations. They are command-observation routes, not package registries, so
their `1 / 0`, `2 / 0`, and `6 / 0` strict-record ETAs are undefined.

xmake is a real package ecosystem with an [official repository](https://github.com/xmake-io/xmake-repo),
but its official [package specification](https://xmake.io/guide/best-practices/package-spec.html)
and [dependency API](https://xmake.io/api/description/package-dependencies)
permit dependencies to be added dynamically in `on_load`
according to version, platform, architecture, and configuration. Executing
repository Lua in production or publishing literal-only `add_deps` matches as a
complete graph would both violate this phase's safety/accuracy boundary. Its 106
providers consequently have an undefined `106 / 0` ETA until an official static
resolver output or a sandboxed, explicitly matrixed evaluator contract exists.

### vcpkg semantics

vcpkg is implemented because Microsoft's official
[Git registry contract](https://learn.microsoft.com/vcpkg/concepts/registries)
supplies immutable version registration and retrieval objects:

- **Birth** is the committer time of the commit that first adds the port's
  `versions/<prefix>/<port>.json`. The version is recorded only when that add
  event contains exactly one registered version; simultaneous multi-version
  imports and untraceable current-path history leave birth `null` rather than
  relying on array order.
- **Last release** is the committer time of the newest first-registration event
  among every retained version `git-tree`, independently of the selected
  baseline. This means registry registration, not the upstream project's release
  date, a re-add of an old tree, or a generic port-file touch.
- **Selected version** is the current `versions/baseline.json` default entry,
  including `#port-version` when nonzero. A retained versions file does not prove
  a current selection: the one dictionary provider absent from the current
  baseline is explicitly excluded instead of choosing an arbitrary retained entry.
- **Dependencies** come from `vcpkg.json` at the selected immutable `git-tree`,
  with legacy `CONTROL` `Build-Depends` as a fallback. Minimum versions,
  platform expressions, host/build edges, requested features, disabled default
  features, and dependencies of default features are retained in the normalized
  requirement/kind/target fields.

The collector makes one small-blob complete-history partial clone of the official
repository, streams all 301 target version-file patches through one Git process,
and batch-reads version and manifest objects. It does not call a package detail
API. A fresh clone observed 125,047,505 bytes of repository disk use and 10.23
seconds once; repository disk use is not transferred-byte accounting and clone
variance is not estimated.

Three complete, non-publishing collector runs into empty output roots took
16.396, 15.475, and 15.038 seconds. Every run attempted all 301 providers, wrote
300 byte-identical records and 1,658 dependency edges with zero failures, and
explicitly excluded `rohit-singh-gautam-serializer` because it has no current
default baseline. Of the 300 records, 172 had both dates; the others retain an
unknown birth rather than inventing one for a multi-version initial import.
Median throughput was 19.450 attempted providers/second, so the provider-only ETA
is `301 / 19.450 = 15.475 seconds`; the observed cold clone plus median collector
is 25.705 seconds. The 300 JSON files total 527,771 bytes and passed the package
schema. Raw observations and excluded-population arithmetic are in
`reports/package-universe-phase3d-pilot.json`.

The single-writer workflow runs this full replacement weekly at `7 4 * * 0` and
through manual `vcpkg-registry` and `all` dispatch lanes. It stages
`data/packages/vcpkg/**`, refuses an empty or unexplained smaller replacement,
validates the complete dictionary, and pushes the dictionary before publishing
`vcpkg.json` checkpoint/report state to `artifact-data`. The shared durable alert
handles failure or cancellation. This phase did not dispatch production.

## Remaining official registries phase

Phase 3e implements Hackage, pub.dev, Julia General, CPAN, and Hex from their
official bulk or registry streams. SwiftPM is an evidence-backed exclusion. The
implemented unit is a package in the official registry, except Hackage, where
the unit remains one distinct provider package already referenced by the
dictionary. No collector executes a package build or manifest program.

### Hackage semantics

Hackage's official [security index](https://github.com/haskell/hackage-security)
contains every package version and the Cabal manifest used by the solver. A
version can have later Cabal revisions, represented by repeated index members.

- **Birth** is the earliest first-member time across retained versions. **Last
  release** is the latest first-member time across retained versions. Later
  revisions do not become new releases.
- **Selected version** is the numerically greatest retained package version.
- **Dependencies** are the union of `build-depends` declarations in the final
  Cabal revision for that selected version. The collector does not run Cabal.

The workflow intersects the complete index with the current dictionary's 4,840
distinct Hackage provider packages. It still streams the index once, rather
than issuing one request per package.

### pub.dev semantics

The official [Hosted Pub Repository Specification
v2](https://github.com/dart-lang/pub/blob/main/doc/repository-spec-v2.md)
defines the complete version response, its `published` timestamps, selected
`latest` object, and selected pubspec.

- **Birth** and **last release** are the earliest and latest
  `versions[].published` events.
- **Selected version** is `latest.version`.
- **Dependencies** are the selected pubspec's `dependencies` and
  `dev_dependencies`, retaining structured hosted, SDK, path, and Git
  requirements as deterministic JSON instead of discarding them.

The public `package-names` feed supplies the complete registry queue. Collection
uses the shared identifying client, retry and `Retry-After` handling, a durable
budgeted queue, and 32 bounded workers.

### Julia General semantics

Julia's official [registry format](https://pkgdocs.julialang.org/v1/registries/)
defines `Package.toml`, `Versions.toml`, `Deps.toml`, and `Compat.toml`. The
official [General registry](https://github.com/JuliaRegistries/General) is also
the registration event stream.

- **Birth** is the committer time of the first General commit that adds a
  package version. **Last release** is the newest such first-registration time.
  These are registry registration times, not upstream repository release times.
- **Selected version** is the highest non-yanked SemVer, including General's
  nested `jll/<letter>/<package>/` population.
- **Dependencies** are the matching selected-version entries from `Deps.toml`;
  matching `Compat.toml` requirements are retained. Registry files are parsed as
  TOML and package source or build scripts are not executed.

### CPAN semantics

The official [MetaCPAN API](https://github.com/metacpan/metacpan-api/blob/master/docs/API-docs.md)
exposes an Elasticsearch release stream with distribution, version, date,
status, and prerequisite declarations.

- The population is the exact number of `status:latest` distributions. The
  history stream includes only `authorized:true`, `maturity:released` documents.
- **Birth** and **last release** are the earliest and latest release `date` per
  distribution. **Selected version** is the official `status:latest` release,
  falling back only when an upstream history has no such marker.
- **Dependencies** are selected-release `relationship:requires` prerequisites.
  MetaCPAN names these by Perl module, not distribution. Records preserve that
  upstream identifier with `target: cpan-module`; the collector does not invent
  a module-to-distribution join.

Production scrolls the complete official search in 5,000-document pages. The
`--max-documents` option exists only to cap local pilots; the workflow leaves it
at zero.

### Hex semantics

Hex's official [endpoint specification](https://github.com/hexpm/specifications/blob/main/endpoints.md)
defines signed protobuf `/names` and `/packages/{package}` resources. The
official [package schema](https://github.com/hexpm/hex_core/blob/main/proto/hex_pb_package.proto)
defines release publication timestamps and direct dependencies.

- **Birth** and **last release** are the earliest and latest protobuf
  `published_at` values, retaining retired releases as history.
- **Selected version** is the highest stable non-retired SemVer, or the highest
  non-retired prerelease when no stable release exists.
- **Dependencies** are the selected release's package, requirement, optional
  flag, OTP application name, and alternate repository.

The signed `/names` object supplies the complete public queue. The same bounded,
resumable HTTP path used by pub.dev handles package objects.

### SwiftPM exclusion

SwiftPM is deliberately excluded. The official [Swift Package Registry Service
Specification](https://github.com/swiftlang/swift-package-manager/blob/main/Documentation/PackageRegistry/Registry.md)
has endpoints for a *known* scope and package, release, manifest, archive, and a
source-URL identifier lookup; it has no endpoint that enumerates a registry's
complete package population. SwiftPM's own [registry usage
documentation](https://github.com/swiftlang/swift-package-manager/blob/main/Documentation/PackageRegistry/PackageRegistryUsage.md)
requires fetching versioned manifests to compute dependencies.

The third-party [Swift Package Index canonical
list](https://github.com/SwiftPackageIndex/PackageList) contained 12,790
repositories when measured, but it is not an official Swift registry history.
Its inclusion contract requires `swift package dump-package`, which evaluates
the package's Swift manifest. Generic Git tag or commit time is not an official
registry publication event, and this phase forbids executing dynamic build
files merely to discover dependencies. The eligible strict-record rate is
therefore zero and the ETA is undefined: `12,790 / 0`. Reconsideration requires
an official enumerable registry stream containing publication events and a
non-executing selected-dependency representation.

### Bounded pilot, ETA, and production wiring

The 2026-12-14 local pilots capped generated records while still exercising
each complete bulk/index acquisition shape. All 3,035 generated records passed
the strict package schema. Raw observations, discarded preflight failures, disk
use, and exact arithmetic are in
`reports/package-universe-phase3e-pilot.json`.

| Source | Population and sample | Result | Measured pace | Source-only ETA |
| --- | --- | --- | ---: | ---: |
| Hackage | 4,840 dictionary providers; 20 records | 20 dated, 421 edges, 0 failures | 1.119 records/s | `4,840 / 1.119 + 8.490s download = 72.225 min` |
| pub.dev | 98,574 registry packages; 100 records | 100 dated, 686 edges, 0 failures/429s/timeouts | 56.529 records/s | `98,574 / 56.529 = 29.063 min` |
| Julia General | 15,015 active packages; 20 and 100 records | 100 dated, 773 edges, 0 failures in the larger run | 1.887 records/s, conservatively including the full-history fixed scan | `15,015 / 1.887 + 80.150s clone = 133.921 min` |
| CPAN | 42,643 distributions; 5,000 of 364,688 eligible release documents | 2,715 dated, 17,008 edges, 0 failures | 985.804 release documents/s | `max(document ETA, package ETA) = 6.166 min` |
| Hex | 23,819 registry packages; 100 records | 100 dated, 205 edges, 0 failures/429s/timeouts | 76.511 records/s | `23,819 / 76.511 = 5.189 min` |
| SwiftPM | no official registry population; 12,790 third-party index entries | excluded | 0 eligible records/run | undefined |

The conservative sequential sum is about 246.6 minutes before full dictionary
validation and Git publication, so the single-writer job timeout is 360 minutes.
The workflow runs Saturdays at `41 6 * * 6` and through manual
`remaining-registries` or `all` dispatch. It publishes staged
`data/packages/{hackage,julia,cpan}/**` replacements and resumable
`data/packages/{pub,hex}/**` queues, rejects empty or unexplained smaller
populations, validates the complete dictionary, pushes `dictionary`, and only
then advances source checkpoints on `artifact-data`. The shared durable failure
or cancellation alert remains active. This phase did not dispatch production.

## PyPI authentication-free production lane

The 2026-12-15 investigation replaced the authenticated BigQuery gate with an
official HTTP-only route. PyPI's Simple JSON index enumerated 967,371 live names
in one 10,537,474-byte transfer (47,503,220 decoded bytes) in 1.088 seconds. The
production collector then uses one `/pypi/<project>/json` request per name. That
response already carries upload times for birth/last release, `info.version` for
the selected version, and its current `requires_dist`; missing fields remain
unknown under the existing package schema.

The fixed-seed 40-package comparison used no outlier exclusion and at most 120
requests. PyPI JSON needed 40 requests, transferred 278,038 bytes, and supplied
birth/last for 36 packages, a selected version for 38, and direct-dependency
metadata for 24. Two Simple-index names returned project-JSON 404s. The serial
rate was 2.790 packages/second, a 4.013-day continuous projection. deps.dev used
76 requests, transferred 20,145 bytes, supplied the same four fields for
35/35/36/34 packages, and produced six HTTP failures at 1.409 packages/second,
a 7.948-day continuous projection. deps.dev also has no full-catalog HTTP method;
its bulk dataset requires a Google Cloud account and enabled BigQuery API, and
its generated data is CC BY 4.0. It is not a production source.

The production-shaped PyPI run used four workers behind one shared 100 ms host
floor. It attempted the same 40 packages in 4.224 seconds (9.47 packages/second):
38 succeeded, 36 carried both dates, 184 dependency edges were written, all 38
records passed the package schema, and no request returned 429 or timed out. The
two 404s remain checkpointed failures rather than fabricated records. A scheduled
run therefore budgets 50,000 packages (about 1.467 hours at the observed rate)
four times per day. The 200,000-package daily budget attempts the 967,371-name
population in 4.837 days; upstream failures remain pending, so this is not a
promise that every name produces a record on its first attempt.

`.github/workflows/package-universe.yml` restores and publishes
`data/production/package-universe-state/pypi.json`, refreshes the Simple catalog,
prunes names no longer in that live population, rejects an empty or unexplained
smaller `data/packages/pypi/` population, validates the whole dictionary, publishes
the dictionary first, and only then publishes the checkpoint/report to
`artifact-data`. Failed or cancelled runs use the existing durable package-universe
alert. The raw bounded measurements and license decision are in
`reports/package-universe-pypi-alt-probe.json`. No production workflow was
dispatched during this implementation.

## Remaining ecosystems

Each later phase must first document its ecosystem-specific meaning of birth,
latest release, selected version, and direct dependency; review rights and API
policy; then run a bounded pilot.

- Go is implemented in the preceding phase; its T2 expansion remains gated on a
  faster official-history acquisition path or a measured higher bounded budget.
- Packagist and NuGet are implemented in the preceding phase. Their full public
  T2 populations remain separate from the executable-provider T1 contract.
- Scoop and winget are implemented in the preceding phase. Homebrew remains an
  evidence-backed exclusion until an official package-level release-event source
  can satisfy the date contract.
- Conan remains excluded until an official source supplies version registration
  times and dependency declarations with enough context to normalize them without
  executing recipes or substituting repository commit time.
- Debian, Ubuntu, Arch, and MSYS2 retain the exclusions above until official
  binary-publication bulk histories and stable provider identities satisfy the
  contract. vcpkg is implemented. xmake retains its dynamic-evaluation gate.
- Hackage, pub.dev, Julia General, CPAN, and Hex are implemented above. SwiftPM
  retains the evidence-backed dynamic-manifest and enumeration exclusion above.
- Maven Central/Gradle and CRAN remain deferred for executable-name coverage, but
  package-universe support can be evaluated separately only after the star identity
  and direct-dependency contract are defined.

Phase 2 supplied the bounded single-writer publication path. The bulk rollout now
uses that path for the measured crates.io and RubyGems populations, and the PyPI
lane above uses the same publication ordering with an authentication-free paced
queue. npm remains gated on a placement decision and a viable current-host
acquisition path; its probe estimate is not production authorization. The workflow
contains no npm package-universe source.
Its per-ecosystem reports are the publication counts, and dictionary validation
gates every record publication. Distributed workers and work-ledger ownership
remain out of scope while this workflow is the sole owner; any later parallel
rollout must add package-universe ledger units before another worker can share
these queues.
