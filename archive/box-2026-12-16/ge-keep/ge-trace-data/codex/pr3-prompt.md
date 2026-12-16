You are implementing one small change in the repository at the current directory (asopitech-labs/global-executables, clone of main). Read AGENTS.md and follow it.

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


## PR3 — branch codex/pypi-coverage-docs: wording/metadata consistency (small)
- docs/OPERATIONS.md:86-87: PyPI stays `partial`; state the catalog snapshot date/size and that new projects are not covered until PR2.
- data/production/coverage-map.json: give "pypi" an object like npm's ({coverage_kind:"partial", catalog_snapshot, catalog_packages,
  scope}) — ensure pipeline/refresh and validate_dictionary accept it; keep coverage_kind partial (do NOT mark exhaustive).
Tests: existing schema/validation tests pass; add one asserting pypi stays partial with the scope fields.


Coordination: open PR #125 (codex/booster-report-coverage) already rewrites docs/OPERATIONS.md lines ~84-87 and the PyPI row of the coverage table (~line 185) to say PyPI is `partial`. Do NOT edit those lines (avoid merge conflicts). Focus on data/production/coverage-map.json and the code/tests that consume it.
Requirements:
- Change "pypi" in data/production/coverage-map.json from the string "partial" to an object in the same shape style as "npm": coverage_kind "partial", catalog_packages 870264, catalog_snapshot "2026-10-20", catalog_source "https://pypi.org/simple/", scope (one sentence: static snapshot of PyPI's simple index; projects created later are not covered until the catalog refresh lands).
- Verify every consumer accepts an object for pypi (tools/refresh.py, src/global_executables/pipeline.py rebuild/coverage descriptor handling, src/global_executables/coverage.py, tools/validate_dictionary.py, schema/, the MCP server and playground if they read metadata coverage). Only the metadata descriptor fields should change; negative_lookup/exhaustive logic must not change. If a consumer needs a code change, keep it minimal and explain it.
- Tests: add a test asserting PyPI stays partial and carries catalog_packages/catalog_snapshot/scope through rebuild into metadata coverage; run the full suite.
- Optionally one sentence in docs/OPERATIONS.md elsewhere (not the lines above) documenting the scope fields.
Scope and rules:
- Branch exactly `codex/pypi-coverage-docs` from main. No other branches, worktrees, tags, or stray files. Do not touch /home/roomtv/global-executables-booster or containers. No network calls besides git/gh.
- Python tests: `uv run --isolated --no-project --python 3.12 --with-editable '.[test]' pytest -q`. Go: only if Go code changes, `docker run --rm -v "$PWD":/src -w /src golang:1.26.11-bookworm go test ./...`.
- When tests pass: commit, `git push -u origin codex/pypi-coverage-docs`, `gh pr create --base main --head codex/pypi-coverage-docs` with a clear description. Do NOT merge. Stop and print the PR URL and test results.
