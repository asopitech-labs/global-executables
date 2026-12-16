You are implementing one focused change in the repository at the current directory (asopitech-labs/global-executables, clone of main). Read AGENTS.md and follow it.

# Implementation brief: retry GitHub Pages deploy on a recurring artifact-metadata flake

Repo: asopitech-labs/global-executables (base: main @ c0aeaae344307e6e78d35c7790d2545e29b6d82a). Investigation 2026-11-30 JST.

## Background (verified facts)

Workflow "Deploy index playground" (`.github/workflows/pages.yml`, workflow id 337402263) already has `concurrency.group: pages` and `cancel-in-progress: true`. Every recent failure fails in the same place: the "Build static playground", `configure-pages`, and `upload-pages-artifact@v3` steps succeed, then `actions/deploy-pages@v4` fails with:

```
Fetching artifact metadata failed. Is githubstatus.com reporting issues with API requests, Pages, or Actions? Please re-run the deployment at a later time.
Error: No artifacts named "github-pages" were found for this workflow run. Ensure artifacts are uploaded with actions/upload-artifact@v4 or later.
```

Verified failed runs (all the same two error lines; times are JST):

- 45981187456 2026-11-27 19:19
- 46070284334 2026-11-27 06:26 (next calendar day UTC)
- 46074845841 2026-11-28 07:09
- 46093207899 2026-11-28 10:27
- 46127573799 2026-11-28 17:49
- 46271560123 2026-11-29 23:12:39  https://github.com/asopitech-labs/global-executables/actions/runs/46271560123
- 46307817357 2026-11-30 05:40:21  https://github.com/asopitech-labs/global-executables/actions/runs/46307817357

The latest run 46326604698 (2026-11-30 09:03:19 JST) succeeded, including "Deploy to GitHub Pages". Subsequent dispatches routinely succeed, so this is a recurring, transient GitHub Pages/API flake, not a broken site build. The workflow is dispatched often; in the 50 most recent runs there were also several `cancelled` conclusions from `cancel-in-progress`.

## PR — branch `codex/pages-deploy-retry`

Change only `.github/workflows/pages.yml` (and a test only if the repo already validates this workflow).

Requirements:
- Keep the existing concurrency group. Do not silently drop deploys. You may leave `cancel-in-progress: true` (cancelled runs are distinct from this flake) unless a comment-backed reason in the PR says otherwise.
- After a successful `actions/upload-pages-artifact@v3`, retry `actions/deploy-pages@v4` a small, bounded number of times (2–3 attempts, short delay) when it fails. Prefer a solution that does not add a third-party retry action. A second/third `actions/deploy-pages@v4` step gated on the previous attempt's failure, or an equivalent in-repo pattern already used in this repository, is acceptable. The step id used by `environment.url: ${{ steps.deployment.outputs.page_url }}` must still resolve to the successful deployment.
- Do not `continue-on-error` the last attempt. A persistent failure must still fail the job.
- Add a short comment in the workflow citing the failure mode (artifact metadata fetch flake after a successful upload).
- Do not change playground build logic, report restoration, or permissions.

Tests: if the repo has workflow YAML parse/schema tests, run them. Otherwise a parse check (`python` or `actionlint` only if already available; do not add a new linter dependency) is enough. Do not add network tests.

Scope and rules:
- Branch exactly `codex/pages-deploy-retry` from current origin/main. No other branches, worktrees, tags, or stray files. Do not touch booster checkouts or containers. No network calls besides git/gh.
- When checks pass: commit, `git push -u origin codex/pages-deploy-retry`, `gh pr create --base main --head codex/pages-deploy-retry` with a description citing the run URLs and the exact error. Do NOT merge. Stop and print the PR URL, head SHA, and any test results.
