You are implementing one focused change in the repository at the current directory (asopitech-labs/global-executables, clone of main). Read AGENTS.md and follow it.

# Implementation brief: keep dictionary PyPI coverage metadata in sync with the live catalog

Repo: asopitech-labs/global-executables (base: main @ c0aeaae344307e6e78d35c7790d2545e29b6d82a, which includes #126, #127, and #128). Investigation 2026-11-30 JST.

## Background (verified facts)

PR #126 (43ace3b, 2026-11-28 13:27 JST) changed `data/production/coverage-map.json` `"pypi"` from the string `"partial"` to a static object:

```
"catalog_packages": 870264,
"catalog_snapshot": "2026-10-20",
"catalog_source": "https://pypi.org/simple/",
"coverage_kind": "partial",
"scope": "Static snapshot of PyPI's simple index; projects created later are not covered until the catalog refresh lands."
```

That object was a snapshot of the then-frozen catalog. PR #126 was not wired to update those fields later. PR #127 then landed an append-only daily catalog refresh. On artifact-data, `data/production/pypi-projects.txt` is a strict append-only file (verified byte-prefix):

- 57fa02e47e47 2026-10-20 17:40 JST: 870,264 names (original sorted snapshot)
- 32b1d4a0ffc7 2026-11-28 16:56 JST: 954,757 names (+84,493, no removals)
- 5310f4f80c43 2026-11-30 05:42 JST: 956,064 names (+1,307, no removals, unique, no blanks)

The crawl report `reports/registry-artifact-crawl.json` (finished 2026-11-30 08:37:49 JST) has `sources.pypi.catalog_size` 956064 and `catalog_fetched_at` `2026-11-29T20:34:00Z` (2026-11-30 05:34 JST). Registry-state written by `tools/pypi_catalog.py` stores `catalog_size` and `catalog_fetched_at`.

The dictionary branch tip `fbceed7c97e13de991b7b13feca6088dd9251cf5` (2026-11-30 09:01:43 JST, "Refresh generated dictionary") still publishes:

```
coverage.pypi.catalog_packages = 870264
coverage.pypi.catalog_snapshot = "2026-10-20"
coverage.pypi.scope = "...until the catalog refresh lands."
coverage.pypi.coverage_kind = "partial"
coverage.pypi.records = 448802
```

`records` 448802 is `len(pypi.jsonl)` input rows in `rebuild()` (`src/global_executables/pipeline.py`); it is not the catalog size and should not be changed by this PR.

Root cause: `tools/refresh.py` calls `sync_npm_coverage(coverage, state)` when `--registry-state` is given, which overwrites npm / npm-registry `catalog_packages`, `catalog_snapshot`, `scope`, etc. from registry-state. There is no equivalent for PyPI, so the static #126 object is copied into `data/metadata.json` unchanged, including the now-false "until the catalog refresh lands" sentence. `docs/OPERATIONS.md` still presents 870,264 as the current PyPI catalog size in the coverage table (~line 186).

#126 was meant only to describe the then-static snapshot, not to cover post-#127 updates. This PR is the missing wiring.

## PR — branch `codex/pypi-coverage-sync`

Files likely to change:
- `src/global_executables/pipeline.py` (add `sync_pypi_coverage`; keep `sync_npm_coverage` behaviour identical)
- `tools/refresh.py` (call the new helper next to `sync_npm_coverage` when `--registry-state` is provided)
- `data/production/coverage-map.json` (update the fallback object: remove the stale "until the catalog refresh lands" wording; do not mark exhaustive)
- `docs/OPERATIONS.md` (only statements that present 870,264 as the *current* catalog size, especially the coverage table row around line 186; leave dated historical measurements such as the 2026-10-11 notes alone)
- `tests/test_pipeline.py` (existing `test_pypi_catalog_scope_stays_partial_through_rebuild` currently hard-codes 870264 and the old scope sentence — update it; add tests for the new helper, modelled on the npm sync tests in the same file)

Change:

1. Add `sync_pypi_coverage(coverage, state)` in `pipeline.py` (or a clearly named sibling). It must:
   - Always leave (or set) `coverage_kind` to `"partial"`. Never set it to `"exhaustive"`. Unavailable, unreadable, and live-index lag remain, so a missing command is not proof a name is free.
   - If `state["sources"]["pypi"]["catalog_size"]` is a positive `int`, set `catalog_packages` to that value.
   - If `catalog_fetched_at` is a parseable UTC timestamp, set `catalog_snapshot` to its UTC date (`YYYY-MM-DD`).
   - Keep `catalog_source` when already a non-empty string; otherwise default to `https://pypi.org/simple/`.
   - Replace the stale scope sentence. The new scope must state that this is an append-only published catalog refreshed at most daily from PyPI's Simple JSON index, that `catalog_packages` is that published catalog's size (it can lag pypi.org), and that unavailable/unreadable projects mean a missing command is not proof the name is free. Do not say the catalog refresh has not landed.
   - If state is missing, malformed, or lacks those keys, keep the existing descriptor fields (aside from fixing a stale scope only when you are also refreshing from a valid state). Do not crash.
   - Do not alter `records`, `status`, `source`, npm, or any other ecosystem.

2. Call it from `tools/refresh.py` in the same `if args.registry_state and isinstance(coverage, dict):` block that already calls `sync_npm_coverage`.

3. Update the static `pypi` object in `data/production/coverage-map.json` so the fallback (when refresh runs without state) no longer claims "until the catalog refresh lands." You may update the fallback `catalog_packages` / `catalog_snapshot` to the verified 2026-11-30 values (956064, snapshot date `2026-11-29` from `catalog_fetched_at` `2026-11-29T20:34:00Z`), understanding that refresh+state is the source of truth going forward. Keep `coverage_kind` `"partial"`.

4. OPERATIONS.md: update the current-size claim in the coverage table. Do not rewrite historical paragraphs that mention ~870k as a past measurement.

Tests (pytest, no network, no real clock):
- Valid pypi state with `catalog_size` 956064 and `catalog_fetched_at` `2026-11-29T20:34:00Z` => descriptor has those exact `catalog_packages` / `catalog_snapshot` values, `coverage_kind` is `partial`, and the scope does not contain "until the catalog refresh lands".
- Missing / empty / malformed state => no crash; coverage_kind stays partial.
- A complete cursor in state must still not flip coverage_kind to exhaustive.
- `rebuild()` still accepts a pypi object descriptor and keeps coverage_kind partial.
- Existing npm sync tests remain passing and behaviour-identical.
- Run the full Python suite.

Acceptance: `uv run --isolated --no-project --python 3.12 --with-editable '.[test]' pytest -q` passes. After merge, the next "Refresh generated dataset" must write dictionary `coverage.pypi.catalog_packages` equal to the live `data/production/pypi-projects.txt` line count and a snapshot date from `catalog_fetched_at`, with scope that no longer says the refresh has not landed. Crawl-report `coverage_kind` logic, booster, handover, and workflow behaviour are out of scope.

Scope and rules:
- Branch exactly `codex/pypi-coverage-sync` from current origin/main. No other branches, worktrees, tags, or stray files. Do not touch `/home/roomtv/global-executables-booster` or any containers. No network calls besides git/gh.
- Do not write application code on any branch but this one. Do not merge. Do not close issues. Do not change Go crawler `coverage_kind` assignment (`internal/gocrawl/compat.go`).
- Python tests: `uv run --isolated --no-project --python 3.12 --with-editable '.[test]' pytest -q`. Go: only if Go code changes, `docker run --rm -v "$PWD":/src -w /src golang:1.26.11-bookworm go test ./...`.
- When tests pass: commit, `git push -u origin codex/pypi-coverage-sync`, `gh pr create --base main --head codex/pypi-coverage-sync` with a clear description that cites #126 / #127 and the stale 870,264 metadata. Do NOT merge. Stop and print the PR URL, head SHA, and test results.
