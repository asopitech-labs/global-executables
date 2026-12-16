You are implementing one change in the repository at the current directory (asopitech-labs/global-executables, a clone of main @ 03cc4d6).
Read AGENTS.md first and follow it.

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


Scope and rules:
- Work only on a new branch named exactly `codex/booster-report-coverage` created from main. Create no other branches, worktrees, tags or stray report/lock files.
- Change only the files named in PR1 (plus tests and a short docs/OPERATIONS.md note). If another file truly must change, do it and explain why in the PR description.
- Do not touch /home/roomtv/global-executables-booster or any running container. Do not run the booster or contact registries.
- Environment notes: host python3 is 3.9 and host Go is 1.20, too old. Run Python tests with `uv run --python 3.12 --with-editable '.[test]' pytest -q` (or create a 3.12 venv with uv under /tmp, not inside the repo). Run Go tests with Docker:
  `docker run --rm -v "$PWD":/src -w /src golang:1.26.11-bookworm go test ./...` (only if you changed Go code or to confirm nothing broke; Go is optional if no Go files changed).
- Tests must exercise behaviour (inject the clock; no network, no real time).
- When tests pass: commit with a clear message, `git push -u origin codex/booster-report-coverage`, then open a PR to main with `gh pr create --base main --head codex/booster-report-coverage` and a clear description (problem with evidence, change, tests, what is intentionally unchanged: checked/outcomes/coverage_kind/complete/would_regress).
- Do NOT merge. Do not comment on other PRs/issues. Stop after the PR is open and print the PR URL and the test commands/results.
