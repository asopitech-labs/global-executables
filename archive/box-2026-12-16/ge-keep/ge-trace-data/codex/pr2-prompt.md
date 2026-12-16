You are implementing one change in the repository at the current directory (asopitech-labs/global-executables).
First: `git checkout main && git pull --ff-only origin main`. Read AGENTS.md and follow it.
Related open PR (not merged yet, do not modify it): #125 codex/booster-report-coverage (booster coverage overlay in the report).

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


Design requirements (must hold; investigate the code before deciding the details):
- Where it runs: the PyPI catalog refresh runs in CI (the "Refresh completed registry indexes" workflow, pypi matrix leg, or a step it already has), at most once per ~24 h, before the crawl. It must work whether or not a booster lease is live.
- Source: GET https://pypi.org/simple/ with `Accept: application/vnd.pypi.simple.v1+json`, conditional request with the stored ETag (If-None-Match); 304 => change nothing. Use the existing User-Agent/contact conventions (REGISTRY_CONTACT) and the existing HTTP client patterns. Never XML-RPC.
- Append-only merge into data/production/pypi-projects.txt (and whatever companion files the crawler requires, e.g. the .index/.gz if they are part of the published catalog; check crawl_parallel.sh catalog_for and the Go SyncCatalog). Existing order and positions must not change (cursor and owner buckets depend on them). New names are appended in a deterministic order (sorted). Disappeared names are kept; record a count (e.g. catalog_missing) in state/report.
- Safety: reject (keep the old catalog, report an error field, do not fail the whole job) a response that is malformed, has fewer than ~95% of the current catalog's names, or would add an implausible number (> 50% growth) in one go. Names must be compared using the same normalisation the catalog already uses (check existing names; do not mix normalised and raw forms).
- State: store etag, fetched_at and the live serial (meta._last-serial) in the pypi registry-state source entry; update catalog_size. Make sure the eligibility check in registry-refresh.yml (cursor >= catalog_size) and the Go crawler's catalog walk then pick the new tail up (new names are unchecked work), and that nothing regresses for other sources.
- Booster sync: while a booster lease owns 0-255, Actions excludes the rotation of all buckets, so the booster must learn the appended names. Make the booster (tools/local_booster.sh / tools/booster_container.sh / crawl_parallel.sh seeding — find the right place) import the published catalog at the start of each crawl loop only when it is a strict append of its local catalog (local is a prefix); otherwise keep the local one and log it. Keep `tools/booster.py owners` (catalogs_match) consistent. Verify the Go store's SyncCatalog handles an appended catalog with an existing cursor and cache (add a Go test if needed).
- Legacy pypi feed_cursor / feed_pending (8,019 entries) in registry-state: the Go PyPI adapter has no feed. Do not delete data in this PR; if the right handling is unclear, describe it in the PR description as an open question.
- If a real product decision is needed that you cannot settle from the code/docs (not mere implementation choices), do NOT push: write the question and options to stdout and stop.

Tests (no network, no real clock): append-only merge keeps existing order; 304 => no write; shrink rejected; malformed rejected; growth cap; etag/serial stored; booster imports only strict-append catalogs and keeps local otherwise; existing cursor/cache intact (Go test for SyncCatalog append if Go code is touched).

Scope and rules:
- Branch exactly `codex/pypi-catalog-refresh` from main. No other branches, worktrees, tags, or stray files. Do not touch /home/roomtv/global-executables-booster or any container; do not run the booster; do not call pypi.org except at most one manual HEAD/GET to confirm headers if needed.
- Add a DATA_SOURCES.md/docs note only if the endpoint is not already listed (tests check hosts).
- Environment: host python3 3.9 and Go 1.20 are too old. Python tests: `uv run --isolated --no-project --python 3.12 --with-editable '.[test]' pytest -q`. Go tests: `docker run --rm -v "$PWD":/src -w /src golang:1.26.11-bookworm go test ./...`.
- When all tests pass: commit, `git push -u origin codex/pypi-catalog-refresh`, `gh pr create --base main --head codex/pypi-catalog-refresh` with a clear description (problem with evidence, design, safety limits, tests, open questions, post-merge steps such as rebuilding the booster container — which a human will do). Do NOT merge. Stop and print the PR URL and test results.
