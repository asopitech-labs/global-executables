# Implementation brief: PyPI booster coverage visibility & catalog freshness
Repo: asopitech-labs/global-executables (base: main @ 03cc4d6). Investigation 2026-11-28 JST.

## Background (verified facts)
- Actions DOES defer PyPI to the live booster lease: run 46069484358 (11/28 06:18 JST) logged
  "A local booster holds buckets 0-255 of pypi" and ran the crawler with --rotation-exclude 0-255 (downloaded=0, requests=0).
- reports/registry-artifact-crawl.json `sources.pypi.checked/outcomes` come from `len(snapshot.Checks)` /
  `checkOutcomes(snapshot.Checks)` (internal/gocrawl/compat.go:423,426) of the CI runner's *own* schedule cache
  (actions/cache, .github/workflows/registry-refresh.yml). The booster publishes no report
  (tools/crawl_parallel.sh:337) and its cache is never committed. The lease `progress` (tools/local_booster.sh:249-262)
  stores only {checked, cache, orphans, duplicates} and nothing reads it. So the report shows CI's stale 359,378 checked /
  49,653 has_commands while the booster's real coverage is has 240,457 / no 590,575 / unreadable 349 / unavailable 38,883 /
  unaccounted 0 of catalog 870,264 (`tools/booster.py coverage`).
- Dictionary DOES contain booster rows (267,896 distinct PyPI packages with commands, dictionary 3c5004ecb).
- Dictionary `coverage_kind: partial` for PyPI is a static value in data/production/coverage-map.json; tools/refresh.py:46-47
  only syncs npm. docs/OPERATIONS.md:86-87 wrongly says PyPI carries `exhaustive`.
- PyPI catalog data/production/pypi-projects.txt (870,264 names) unchanged since the 2026-10-20 import (artifact-data 57fa02e47).
  The Go PyPI adapter uses `staticCatalog` and no feed (cmd/go-registry-crawler/runner.go:397-403, 440-447).
  Live https://pypi.org/simple/ (JSON) = 951,489 projects on 11/28: 84,783 live names missing from the catalog, 3,558 catalog
  names gone. feed_cursor stuck at 44231554 (live serial 44,281,061); feed_pending 8,019 never drained.
  24,270 packages in published pypi observations are not in the catalog, so nobody rechecks them.

## PR1 — branch codex/booster-report-coverage: publish booster coverage into the report (do first)
Files: tools/local_booster.sh (progress_json), tools/booster.py (if a helper is needed), tools/merge_registry_publication.py
(merge_report / new overlay), src/global_executables/booster.py (if helper fits there), tests/ (new or existing booster/merge tests),
docs/OPERATIONS.md short note.
Change:
1. Booster lease `progress` gains the output of `booster.coverage()` for the booster dir: catalog_size, has_commands, no_commands,
   unreadable, unavailable, unaccounted, rotation_cursor, checked_outside_catalog, plus computed_at (UTC ISO). Keep existing keys
   (checked, cache, orphans, duplicates). Compute it at publish/heartbeat time only (cache read is ~6 s; fine every 6 h); a failure
   to compute must not stop the heartbeat (fall back to the old keys).
2. When the Actions refresh publishes the report (merge_registry_publication.py, merge_report ~line 213, called with
   --published-report from crawl_parallel.sh), overlay a live lease from the artifact-data lease file
   data/production/booster/<source>.json onto report.sources[<source>] as a new key:
   `booster: {owner, ranges, heartbeat, catalog_size, outcomes:{has_commands,no_commands,unreadable}, unavailable, unaccounted,
   rotation_cursor, computed_at}`. Live = heartbeat + ttl_hours > now (reuse booster.py's liveness logic; inject clock for tests).
   Expired/absent lease => no `booster` key (remove a stale one).
3. Do NOT change existing `checked`, `outcomes`, `coverage_kind`, `complete`, `status` or aggregate_report semantics.
   `would_regress()` and the outcome() comparison must ignore the `booster` key (a booster-only change must not count as a
   regression; decide and document whether a booster-only change alone triggers a commit — it should, at most once per heartbeat).
Tests (pytest, no network, no real clock):
- live lease with coverage progress => report.sources.pypi.booster populated with exact numbers; other fields byte-identical.
- expired lease => no booster key; a previously published booster key is removed.
- lease with old-format progress (no coverage keys) => booster block with only owner/ranges/heartbeat, no crash.
- would_regress / outcome unaffected by booster key.
- progress_json emits coverage keys from a fixture cache+catalog; a broken cache still yields old keys.
Acceptance: pytest -q and go test ./... pass; after merge the next registry-refresh run shows
sources.pypi.booster.outcomes.has_commands ≈ 240k; dictionary coverage and workflow behaviour unchanged.

## PR2 — branch codex/pypi-catalog-refresh: keep the PyPI catalog current (needs design)
Goal: new PyPI projects get checked.
- Fetch https://pypi.org/simple/ with `Accept: application/vnd.pypi.simple.v1+json` at most once a day in CI, conditional
  (ETag / If-None-Match; store the ETag in registry-state). No XML-RPC (PyPI deprecation, #112). Respect REGISTRY_CONTACT UA.
- Append-only: new names appended at the end of pypi-projects.txt; names that disappeared are not removed immediately (record
  count of missing names in the report). Reject a fetched list that would shrink the catalog by more than a small threshold
  or is malformed (fail safe: keep old catalog). Update catalog_size; cursor semantics must keep "cursor >= catalog_size"
  eligibility sane (new tail names are pending work).
- Booster sync: while a lease owns 0-255, CI will not check the new names, so the booster must import the appended tail from
  artifact-data at the start of each loop (only if published catalog is a strict append of its own). Verify store.SyncCatalog
  handles appends; keep `booster.py owners` / catalogs_match consistent.
- Decide what to do with legacy feed_pending (8,019) / feed_cursor for pypi (dead since the Go adapter has no PyPI feed);
  if a real design decision is needed, stop and report.
Tests: append-only merge; 304 => no write; shrink rejected; malformed rejected; booster imports only strict-append catalogs;
existing cursor/cache intact. Acceptance: catalog approaches live count (~951k) after first run; new names enter checks within days.

## PR3 — branch codex/pypi-coverage-docs: wording/metadata consistency (small)
- docs/OPERATIONS.md:86-87: PyPI stays `partial`; state the catalog snapshot date/size and that new projects are not covered until PR2.
- data/production/coverage-map.json: give "pypi" an object like npm's ({coverage_kind:"partial", catalog_snapshot, catalog_packages,
  scope}) — ensure pipeline/refresh and validate_dictionary accept it; keep coverage_kind partial (do NOT mark exhaustive).
Tests: existing schema/validation tests pass; add one asserting pypi stays partial with the scope fields.

## Risk note: lease expiry / CI cache
Lease TTL 12 h, renewed on each 6-h booster publish. If the booster stops and the lease expires, CI takes the whole rotation
with its schedule cache holding only ~359k checks vs the booster's ~833k: ~470k packages look "due" and CI would re-download
heavily (byte budget 8 GB/run caps it, but it wastes PyPI bandwidth). Consider (separately) a cache hand-off: booster publishes
its compact cache (pypi.cache.gz ~6 MB) to artifact-data or an Actions artifact on release/expiry, and CI seeds from it when newer.
