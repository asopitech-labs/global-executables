# ge-keep/ge-trace-data

Kept on 2026-12-06 during box cleanup (`/workspace` was 82% full).

## Why these files were kept
Hand-written investigation notes and Codex briefs for global-executables (PR #125–#128 and related prompts/logs/diffs). These are not regenerable from the GitHub repo alone.

- `codex-brief.md` — implementation brief (PyPI booster coverage / catalog freshness, 2026-11-28).
- `codex/` — prompts, follow-ups, logs, and diffs used to drive those PRs.

## What was deleted (reproducible / dumps)
The rest of `/workspace/ge-trace-data` (~5.1G):

- `dict/` — clone of the `dictionary` branch (HEAD `3c5004ecbe`, only dirty file was a missing generated `core.75.weekly.json`).
- `p0.gz`–`p5.gz`, `simple.json`, `dtree.json`, `meta.json`, `cat.txt`, `catu.txt`, package-name lists, `lease.json`, `report.json`, `tman.json`, `dict.clone.log` — fetched or generated traces.
- `v127/` — catalog refresh workdir plus a copy of `tools/pypi_catalog.py` already on `origin/main` via #127.

Re-clone dictionary with:
`git clone --branch dictionary --single-branch https://github.com/asopitech-labs/global-executables.git`
