# Go artifact-verification booster report

Date: 2026-12-01  
Branch: `feat/go-booster`

## Outcome

The existing booster design can safely support Go. Go observations use the same
registry-state and compatibility formats as the other crawler sources, while source
ownership remains isolated by the existing per-source, hash-bucket lease. The missing
piece was schedule-cache handover: observations are compatible, but they are not a
replacement for the crawler's `checks` map from which the report's `checked` count is
calculated. This change enables Go handover without changing the behavior of PyPI,
RubyGems, or Packagist.

No permanent Go container was left running. The existing PyPI booster was not stopped,
restarted, exec'd into, or otherwise changed.

## Phase 1: investigation

### Go state and `checked`

- The artifact-data branch stores Go's shared compatibility state under
  `data/production/registry-state/go/`. Its `source.json` owns the shared cursor,
  catalog metadata, retry/unavailable state, feed position, and
  `snapshot_generation`; the large maps are transported in shards. The catalog is the
  append-only `data/production/go-modules.txt` transport named by `modules_file`.
- `data/production/go-modules.cursor.json` is a legacy compatibility artifact still
  copied during seeding; current crawler code does not read it. The source state under
  `registry-state/go/` is the authoritative compatibility snapshot.
- The Go crawler imports the compatibility state, observations, and schedule cache into
  a source-local bbolt store. Within that store, catalog/check/retry/unavailable/
  observation updates and cursor advancement are transactional. Each changed batch
  advances the store generation; compatibility export publishes that generation as
  `snapshot_generation`.
- The Actions refresh invokes `go-registry-crawler` directly for Go; the Python
  `tools/registry_artifact_crawl.py` path is for other registry implementations. The Go
  report's `checked` value is the number of valid entries in
  the crawler snapshot's `checks` map; it is not the observation-row count. An
  observation records a command found in a package, while a check also records packages
  with no commands and the scheduling day/outcome.
- Shared observation rows are schema-compatible and can be merged between a local
  crawler and Actions. They are not interchangeable with the `checks` schedule. The
  sharded registry state deliberately does not carry that map. The existing cache
  handover mechanism added in #128 is therefore the correct bridge.
- A cold Actions cache can import handover checks but must start with handover cursor
  zero. The booster's append-only Go catalog may already extend beyond the published
  Actions catalog; importing the booster's numeric cursor could otherwise skip modules.
  A warm Actions cache continues to retain its own cursor while union-merging the newest
  check value per module.

At the start of this work, the published Go report had catalog size 2,209,349, cursor
2,176,475, snapshot generation 94, and `checked=426,035`.

### Existing PyPI booster flow

1. `tools/local_booster.sh` validates the source, obtains a per-source lease through
   `tools/booster.py`, and refuses a second local supervisor.
2. The lease file is `data/production/booster/<source>.json` on artifact-data. Each live
   entry contains an ID, inclusive hash ranges (`0-255` for all buckets), start and
   heartbeat timestamps, and TTL.
3. The booster seeds a private working tree from artifact-data, restores the sharded
   source state and observation rows, then starts the Go crawler binary in native or
   Docker mode with `--rotation-include` for its leased buckets and `--no-feed`.
4. Actions reads the same lease and supplies the complementary
   `--rotation-exclude`. This path is generic and already applies to Go, so no separate
   Go exclusion implementation was necessary. Feed ownership remains with Actions.
5. Periodic publication stops neither writer nor the source service. It computes a
   delta against the seed, takes the machine-wide publication lock, folds the delta onto
   current artifact-data, and pushes only changed state/observation shards. The schedule
   handover cache is published independently.
6. Normal supervisor shutdown stops the crawler first, forces one final publication,
   and only then releases the lease. This ordering prevents publication from racing a
   still-writing crawler.

The production PyPI instance uses container `ge-booster-pypi`, ID
`hayabusa-owen`, contact `busy-owen@mail.grokbot.com`, 8 workers, and a 5,000,000
bytes/second cap. It was healthy with restart count zero before and after the Go smoke.

### Required Go changes

- Accept `source=go` in the local supervisor and container entry point.
- Publish and merge Go schedule handovers. Keep cursor zero only for a cold Go booster.
- Resolve Go's catalog through `modules_file`, and compare ownership against the
  published prefix (`catalog_size`) of the locally restored append-only catalog.
- Add a separate Compose `go` profile, data volume, and git store. This prevents Go and
  PyPI local state from sharing a writable directory.
- Create a cold source directory before writing the supervisor PID.
- Bulk-import the million-row Go snapshot into bbolt in sorted key order. The first
  smoke attempt showed that random insertion could leave a cold import unfinished after
  approximately 59 minutes. Sorted retry, unavailable, observation, observation-index,
  and check writes preserve content and duplicate last-write-wins behavior while making
  the successful cold import complete in about one minute.
- Update operations documentation and tests for the new source and deployment profile.

No Actions lease-routing change was needed: the generic refresh already applies live
lease exclusions to every source, including Go.

## Phase 2: implementation

### Files changed

- `tools/local_booster.sh`: allow Go and create the source directory before recording
  supervisor state.
- `tools/cache_handover.py`: enable Go handover and protect a cold Go catalog with a
  zero cursor.
- `tools/booster.py` and `src/global_executables/booster.py`: restore the complete
  sharded state, understand Go's `modules_file` catalog, and calculate
  published-prefix ownership/coverage.
- `internal/gocrawl/store.go`: perform behavior-preserving ordered bulk import for cold
  snapshots.
- `deploy/booster/compose.yml`: add the optional `go` profile/service and independent
  volume.
- `Dockerfile.booster`: generalize booster image comments.
- `docs/OPERATIONS.md`: document Go lease, handover, cold cursor, commands, and
  coexistence limits.
- `tests/test_booster.py`, `tests/test_booster_container.py`,
  `tests/test_cache_handover.py`, and `internal/gocrawl/store_test.go`: cover Go wiring,
  cold startup, catalog ownership, handover semantics, Compose configuration, and
  duplicate observation import semantics.

### Verification

- Required Modern Go guideline list read in full for `internal/gocrawl/store.go`; Go
  version: 1.26.0 with toolchain 1.26.11.
- `./tools/go_container.sh ./tools/go_pipeline.sh modern`: passed.
- `./tools/go_container.sh ./tools/go_pipeline.sh check`: passed all normal and race
  tests, module verification, `govulncheck` (no vulnerabilities), and build.
- Python 3.12 full suite: **502 passed, 50 skipped, 3 deselected**.
- Earlier focused booster/cache suite: **21 passed**; related Python suite:
  **110 passed**.
- `bash -n tools/local_booster.sh tools/crawl_parallel.sh`: passed.
- Python compileall for `src`, `tools`, and `tests`: passed.
- `docker compose -f deploy/booster/compose.yml --profile go config -q`: passed.
- `git diff --check`: passed.

## Phase 3: bounded Docker smoke

### Configuration

The successful smoke used the same contact as the live PyPI booster and a dedicated
working directory/container:

```console
CONTACT=busy-owen@mail.grokbot.com \
BOOSTER_ID=hayabusa-go-smoke \
BASE=/tmp/ge-go-booster-smoke-fast \
MODE=docker PACKAGE_BUDGET=1000 WORKERS=4 \
MAX_BYTES_PER_SECOND=2500000 PUBLISH_INTERVAL=3600 \
HEARTBEAT_INTERVAL=300 WATCH_INTERVAL=10 PAUSE=120 \
LEASE_TTL_HOURS=12 \
PUBLISH_LOCK=/tmp/ge-go-booster-smoke-fast.publish.lock \
tools/local_booster.sh go run
```

### Results

- Window: 2026-12-01 02:22:22Z to 02:54:54Z.
- Status: success; interrupted: false; container restarts: 0.
- Packages processed: **1,000**.
- Report `checked`: **424,776** in the local snapshot.
- Catalog entries discovered locally: **659**; local cursor advanced by **1,000** to
  2,177,475. Delta publication intentionally left the Actions-owned published cursor at
  2,176,475.
- Commands found: 161 packages / 423 observation rows; no commands: 410 packages;
  unchanged: 1; retry failures: 17.
- Bytes downloaded: **109,492,448**.
- Report duration: **1,952.778531327 seconds** (32 minutes 32.8 seconds), including cold
  state import and export.
- Rate limiting, timeouts, and circuit opens: all zero.
- The lease appeared with all buckets, and an explicit renewal advanced its heartbeat
  from 02:20:17Z to **02:57:56Z**. Final shutdown stopped `ge-go`, published the delta,
  and released the lease. The current lease set is empty.
- Artifact-data commit `a0136fe534a1b7c389ebd97672d07a3f10be3b1e` recorded the Go
  delta: **161 changed packages and 423 applied rows**. Snapshot generation advanced
  from 94 to **95**. The Go handover contains **424,776 entries**.
- Before canonical Actions handover: published report `checked=426,035`.
- After canonical Actions handover: **426,606**, an increase of **571** accepted checks.
  Feature-branch workflow run
  [46567052617](https://github.com/asopitech-labs/global-executables/actions/runs/46567052617)
  succeeded at commit `546e19b635412ad4d0062bb99a1d51ece7da300f`. Its merge log recorded
  `base_entries=426035`, `handover_entries=424776`,
  `taken_from_handover=424534`, and `total=426606`; its bounded crawl processed one
  additional package and published artifact-data commit
  `faa546bc16d18b2327fe4059c5b97cc623f72372`.
- `ge-go` is stopped (`Exited (130)`). No permanent Go booster is running.
- `ge-booster-pypi` remained healthy, with restart count zero and its original start
  time `2026-11-28T15:25:42.529301591Z`.

The 1,000 processed packages do not all become `checked`: permanent unavailable modules
do not receive a reusable schedule entry, and retries remain pending. The canonical
before/after delta is therefore expected to be below the raw package budget.

## Permanent deployment after review and merge

Do not run this before the PR is reviewed and merged. On this machine, update the
existing deployment checkout, retain the current `deploy/booster/booster.env` and token
secret, then start only the new service:

```console
cd ~/global-executables-booster
git fetch origin
git switch main
git pull --ff-only
cd deploy/booster
GO_WORKERS=4 GO_MAX_BYTES_PER_SECOND=2500000 \
  docker compose --profile go up -d --build go
```

The existing `booster.env` supplies the same `CONTACT`, lease TTL, heartbeat, publish
interval, and host-specific `BOOSTER_ID`; the Go lease is source-local, so the same host
ID is safe across the separate PyPI and Go lease files. The `go` service fixes
`BOOSTER_SOURCE=go`, stores crawler data in `booster-go-data`, and stores its artifact
git worktree under that volume. It shares only the read-only GitHub token secret with
PyPI.

The proposed Go defaults are 4 workers and 2.5 MB/s. With the current PyPI settings (8
workers and 5 MB/s), the configured aggregate ceilings are 12 workers and 7.5 MB/s.
The host should be watched during the first cold start: the smoke briefly used about
3.9 GiB while importing and settled near 0.45 GiB during crawling. If the two services
compete for CPU or bandwidth, lower `GO_WORKERS` and
`GO_MAX_BYTES_PER_SECOND` first. Recreate only Go with the same command; do not use
`docker compose down`, because that would also affect the PyPI service. Stop only Go
with:

```console
docker compose --profile go stop go
```

