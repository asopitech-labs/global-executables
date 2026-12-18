import json
import os
import re
import subprocess
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]


def workflow(name: str) -> str:
    return (ROOT / ".github/workflows" / name).read_text()


def trigger_block(contents: str) -> str:
    return contents.split("permissions:", 1)[0]


def test_durable_environment_samples_are_manual_only():
    base_commands = trigger_block(workflow("base-commands.yml"))

    assert "workflow_dispatch:" in base_commands
    assert "schedule:" not in base_commands


def test_fixture_freshness_is_manual_only_and_does_not_restore_dictionary():
    freshness = workflow("freshness.yml")

    assert "workflow_dispatch:" in trigger_block(freshness)
    assert "schedule:" not in trigger_block(freshness)
    assert "fixtures/freshness/manifest.json" in freshness
    assert "origin/dictionary" not in freshness


def test_crates_change_check_is_daily_and_restores_only_owned_crawl_data():
    registry = workflow("registry-artifacts.yml")
    triggers = trigger_block(registry)
    restore = registry.split("Restore resumable registry state", 1)[1].split(
        "Run bounded artifact inspection", 1
    )[0]

    assert 'cron: "47 4 * * *"' in triggers
    assert "*/6" not in triggers
    assert "tools/registry_state.py restore --ref origin/artifact-data" in restore
    assert "--state data/production/registry-state" in restore
    assert "crates.jsonl" in restore
    for unrelated in (
        "npm-packages",
        "pypi-projects",
        "rubygems-names",
        "packagist-packages",
        "go-modules",
        "nuget-tools",
    ):
        assert unrelated not in restore
    assert "for source in" not in restore


def test_daily_ci_owns_the_bounded_npm_critical_population():
    registry = workflow("registry-artifacts.yml")
    npm_job = registry.split("  npm-critical:", 1)[1]

    assert "needs: crawl" in npm_job
    assert "tools/npm_critical_catalog.py" in npm_job
    assert '"catalog_digest": "sha256:" + hashlib.sha256' in npm_job
    assert "--source npm --passes 0" in npm_job
    assert "SOURCES=npm" in npm_job
    assert "ALLOW_CI_OWNED_NPM=1" in npm_job


def test_package_universe_runs_bulk_and_bounded_provider_lanes_as_a_single_writer():
    universe = workflow("package-universe.yml")
    triggers = trigger_block(universe)

    assert 'cron: "23 5 * * *"' in triggers
    assert 'cron: "53 5 * * 1"' in triggers
    assert 'cron: "17 1,7,13,19 * * *"' in triggers
    assert 'cron: "29 2,8,14,20 * * *"' in triggers
    assert 'cron: "43 0,6,12,18 * * *"' in triggers
    assert 'cron: "47 2 * * *"' in triggers
    assert 'cron: "37 3 * * *"' in triggers
    assert 'cron: "7 4 * * 0"' in triggers
    assert 'cron: "41 6 * * 6"' in triggers
    assert "workflow_dispatch:" in triggers
    assert "crates-full" in triggers
    assert "rubygems-full" in triggers
    assert "rubygems-delta" in triggers
    assert "go-refresh" in triggers
    assert "npm-refresh" in triggers
    assert "pypi-refresh" in triggers
    assert "packagist-refresh" in triggers
    assert "nuget-refresh" in triggers
    assert "desktop-manifests" in triggers
    assert "vcpkg-registry" in triggers
    assert "remaining-registries" in triggers
    assert "group: package-universe-metadata" in universe
    assert "cancel-in-progress: false" in universe
    assert "timeout-minutes: 360" in universe
    assert "package_metadata_bulk.py download crates" in universe
    assert "package_metadata_bulk.py download rubygems" in universe
    assert "package_metadata_bulk.py download rubygems-compact" in universe
    assert "package_metadata_crawl.py run go" in universe
    assert "package_metadata_crawl.py npm-replication" in universe
    assert "/tmp/package-universe-catalogs/npm-collisions.txt" in universe
    assert "package_metadata_crawl.py registry-catalog pypi" in universe
    assert "package_metadata_crawl.py run pypi" in universe
    assert "package_metadata_crawl.py run packagist" in universe
    assert "package_metadata_crawl.py run nuget" in universe
    assert "os_package_metadata.py scoop" in universe
    assert "os_package_metadata.py winget" in universe
    assert "os_package_metadata.py vcpkg" in universe
    assert "package_metadata_bulk.py download hackage" in universe
    assert "package_metadata_bulk.py julia" in universe
    assert "package_metadata_bulk.py cpan" in universe
    assert "clone_julia_registry()" in universe
    assert "for attempt in 1 2 3" in universe.split(
        "clone_julia_registry()", 1
    )[1].split("}", 1)[0]
    assert "clone_julia_registry\n" in universe
    assert "package_metadata_bulk.py swift" not in universe
    assert 'registry-catalog "$ecosystem"' in universe
    assert 'package_metadata_crawl.py run "$ecosystem"' in universe
    assert "package_metadata_bulk.py download winget-repository" in universe
    assert "package_metadata_bulk.py download winget-source" in universe
    assert "package_metadata_crawl.py go-index" in universe
    assert "package_metadata_crawl.py catalog" in universe
    assert "go-index.json.gz" in universe
    assert "--max-pages 500 --allow-incomplete" in universe
    assert "--workers 32" in universe
    assert "inputs.go_budget || '25000'" in universe
    assert "inputs.npm_priority_budget || '2500'" in universe
    assert "inputs.npm_change_budget || '10000'" in universe
    assert "--workers 8" in universe
    assert 'NPM_MAX_DOWNLOADED_BYTES: "2147483648"' in universe
    assert 'NPM_MAX_RECORD_BYTES: "4294967296"' in universe
    assert 'NPM_PENDING_LIMIT: "10000"' in universe
    assert 'NPM_MIN_FREE_BYTES: "5368709120"' in universe
    assert "inputs.pypi_budget || '50000'" in universe
    assert "--workers 4" in universe
    assert "inputs.packagist_budget || '20000'" in universe
    assert "inputs.nuget_budget || '2000'" in universe
    assert "inputs.pub_budget || '100000'" in universe
    assert "inputs.hex_budget || '50000'" in universe
    assert "--workers 20" in universe
    assert "REGISTRY_CONTACT: ${{ vars.REGISTRY_CONTACT }}" in universe
    assert "npm-storage.json" in universe
    assert "tools/validate_dictionary.py" in universe
    assert "Refusing unexplained crates package shrink" in universe
    assert "Refusing unexplained RubyGems package shrink" in universe
    assert "Refusing unexplained Go package shrink" in universe
    assert "Refusing unexplained PyPI package shrink" in universe
    assert "Refusing unexplained Packagist package shrink" in universe
    assert "Refusing unexplained NuGet package shrink" in universe
    assert "Refusing unexplained Scoop package shrink" in universe
    assert "Refusing unexplained winget package shrink" in universe
    assert "Refusing unexplained vcpkg package shrink" in universe
    assert "Refusing unexplained $ecosystem package shrink" in universe
    assert "inputs.allow_shrink_reason" in universe
    assert "push origin HEAD:dictionary" in universe
    assert "push origin HEAD:artifact-data" in universe
    assert universe.index("push origin HEAD:dictionary") < universe.index(
        "Publish reports and checkpoints after dictionary success"
    )
    assert "rubygems-compact-full-baseline.json" in universe
    assert "data/production/package-universe-state/go.json" in universe
    assert "data/production/package-universe-state/npm-replication.json" in universe
    assert "data/production/package-universe-state/pypi.json" in universe
    assert "data/production/package-universe-state/packagist.json" in universe
    assert "data/production/package-universe-state/nuget.json" in universe
    assert "data/production/package-universe-state/pub.json" in universe
    assert "data/production/package-universe-state/hex.json" in universe
    assert "data/production/package-universe-state/hackage.next.json" in universe
    assert "data/production/package-universe-state/julia.next.json" in universe
    assert "data/production/package-universe-state/cpan.next.json" in universe
    assert "data/production/package-universe-state/scoop.next.json" in universe
    assert "data/production/package-universe-state/winget.next.json" in universe
    assert "data/production/package-universe-state/vcpkg.next.json" in universe
    assert universe.index("push origin HEAD:dictionary") < universe.index(
        'for checkpoint in hackage julia cpan scoop winget vcpkg; do'
    )
    assert "needs.publish.result == 'failure'" in universe


def test_broad_npm_crawl_keeps_a_separate_source_and_dictionary_input():
    broad = workflow("npm-registry.yml")
    worker = (ROOT / "tools/npm_distributed_worker.sh").read_text()
    refresh = workflow("refresh.yml")
    critical = workflow("registry-artifacts.yml")
    assert "tools/npm_distributed_worker.sh" in broad
    assert "concurrency:" not in broad
    assert "SOURCES=npm-registry" in worker
    assert "tools/work_ledger.py claim" in worker
    assert "tools/npm_full_catalog.py" in worker
    assert "tools/npm_registry_crawl.py" in worker
    assert "tools/work_ledger.py checkpoint" in worker
    assert "--source npm --passes 0" in critical
    assert "npm npm-registry pypi" in refresh
    assert "data/production/intermediate/npm-registry.jsonl" in refresh
    assert 'SOURCES="${SOURCES-pypi rubygems packagist nuget go}"' in (
        ROOT / "tools/crawl_parallel.sh"
    ).read_text()


def test_local_crawlers_are_completion_boosters_not_refresh_workers():
    parallel = (ROOT / "tools/crawl_parallel.sh").read_text()

    start = parallel.split("start()", 1)[1].split("status()", 1)[0]
    watch = parallel.split("watch()", 1)[1]
    assert "--continuous" not in start
    assert "CONTINUOUS=1" not in start
    assert 'gh workflow run refresh.yml --ref main' not in watch


def test_ci_periodically_refreshes_every_completed_registry_in_parallel():
    refresh = workflow("registry-refresh.yml")
    triggers = trigger_block(refresh)

    assert 'cron: "17 */6 * * *"' in triggers
    assert "matrix:" in refresh and "max-parallel: 5" in refresh
    for source in ("go", "pypi", "rubygems", "packagist", "nuget"):
        assert source in refresh
    assert 'select(.cursor >= .catalog_size)' in refresh
    assert 'select((.catalog_size | type) == "number")' in refresh
    assert "--passes 1 --continuous" in refresh
    assert "tools/registry_artifact_crawl.py" in refresh
    assert 'observations changed' in refresh
    assert 'gh workflow run refresh.yml --ref main' in refresh
    assert 'gh workflow run pages.yml --ref main' in refresh
    assert "grep -qx 'published'" in refresh
    assert refresh.index('bash tools/crawl_parallel.sh publish)') < refresh.index(
        'gh workflow run pages.yml --ref main'
    )


def test_lease_held_go_reconciles_and_publishes_without_running_a_crawler():
    steps = yaml.safe_load(workflow("registry-refresh.yml"))["jobs"]["refresh"]["steps"]
    named = {step.get("name", ""): step for step in steps}
    restore = named["Restore the completed source checkpoint"]
    reconcile = named["Reconcile lease-held booster observations"]
    ownership = named["Find the buckets a local booster owns"]
    crawl = named["Refresh one transactional batch"]
    publish = named["Publish refresh progress and update derived data"]

    assert 'echo "crawl_eligible=false" >> "$GITHUB_OUTPUT"' in restore["run"]
    assert 'echo "publish_eligible=true" >> "$GITHUB_OUTPUT"' in restore["run"]
    assert restore["run"].index('[ "${SOURCE}" = go ]') < restore["run"].index(".cursor >= .catalog_size")
    assert reconcile["if"] == (
        "steps.restore.outputs.publish_eligible == 'true' && "
        "(steps.booster.outputs.crawl_eligible != 'true' || "
        "steps.crawl.outputs.lease_held == 'true')"
    )
    assert "tools/registry_state.py reconcile-catalog" in reconcile["run"]
    assert publish["if"] == (
        "steps.restore.outputs.publish_eligible == 'true' && steps.ledger.outputs.mode != 'ledger'"
    )
    for name in (
        "Run one opted-in ledger work unit",
        "Refresh one transactional batch",
        "Refresh one NuGet batch",
    ):
        assert "steps.booster.outputs.crawl_eligible == 'true'" in named[name]["if"]
        assert "publish_eligible" not in named[name]["if"]
    assert 'if [ "${SOURCE}" = go ] && [ -n "${exclude}" ]' in ownership["run"]
    assert "exclusions --source go --ref origin/artifact-data || echo held" in ownership["run"]
    assert "exclusions --source go --ref origin/artifact-data || echo held" in crawl["run"]
    assert ownership["run"].index("git fetch --quiet --depth=1 origin artifact-data") < ownership["run"].index("exclusions --source go")
    assert crawl["run"].index("git fetch --quiet --depth=1 origin artifact-data") < crawl["run"].index("exclusions --source go")
    assert crawl["run"].index("docker build") < crawl["run"].index("exclusions --source go")
    assert crawl["run"].index("exclusions --source go") < crawl["run"].index("docker run")
    assert 'echo "lease_held=true" >> "$GITHUB_OUTPUT"' in crawl["run"]
    assert 'echo "crawl_eligible=false" >> "$GITHUB_OUTPUT"' in ownership["run"]
    assert "DELTA_SOURCES='pypi go packagist'" in restore["run"]
    assert "DELTA_SOURCES='pypi go packagist'" in publish["run"]


def test_registry_refresh_merges_the_booster_handover_after_cache_restore():
    steps = yaml.safe_load(workflow("registry-refresh.yml"))["jobs"]["refresh"]["steps"]
    names = [step.get("name", "") for step in steps]
    restore = names.index("Restore the schedule cache")
    merge = names.index("Merge the local booster schedule cache")
    ownership = names.index("Find the buckets a local booster owns")
    step = steps[merge]

    assert restore < merge < ownership
    assert step["continue-on-error"] is True
    assert step["if"] == "steps.restore.outputs.publish_eligible == 'true'"
    assert "tools/cache_handover.py enabled" in step["run"]
    assert "tools/cache_handover.py merge" in step["run"]
    assert "origin/artifact-data" in step["run"]


def test_registry_refresh_ledger_wiring_is_explicitly_opt_in_and_falls_back():
    document = yaml.safe_load(workflow("registry-refresh.yml"))
    worker = (ROOT / "tools/registry_ledger_worker.sh").read_text()
    ledger_input = document[True]["workflow_dispatch"]["inputs"]["ledger_sources"]
    assert ledger_input["default"] == ""
    steps = document["jobs"]["refresh"]["steps"]
    names = [step.get("name", "") for step in steps]
    booster = names.index("Find the buckets a local booster owns")
    ledger = names.index("Run one opted-in ledger work unit")
    legacy = names.index("Refresh one transactional batch")
    publish = names.index("Publish refresh progress and update derived data")
    ledger_step = steps[ledger]

    assert booster < ledger < legacy
    assert ledger_step["env"]["DISPATCH_LEDGER_SOURCES"] == "${{ inputs.ledger_sources }}"
    assert ledger_step["env"]["SCHEDULE_LEDGER_SOURCES"] == "${{ vars.ledger_sources }}"
    assert "EVENT_NAME" in ledger_step["env"]
    assert "pypi|rubygems|packagist" in ledger_step["run"]
    assert "grep -Fxq" in ledger_step["run"]
    assert "tools/registry_ledger_worker.sh" in ledger_step["run"]
    assert "--rotation-include" in worker
    assert "--no-feed" not in worker
    assert '${GE_USER_AGENT:+-e GE_USER_AGENT}' in worker
    assert "steps.ledger.outputs.mode != 'ledger'" in steps[legacy]["if"]
    assert "steps.ledger.outputs.mode != 'ledger'" in steps[publish]["if"]
    downstream = steps[names.index("Update derived data after a ledger publication")]
    assert downstream["if"] == "steps.ledger.outputs.mode == 'ledger'"
    assert "gh workflow run refresh.yml --ref main" in downstream["run"]
    assert "gh workflow run pages.yml --ref main" in downstream["run"]


def test_pypi_catalog_refresh_runs_before_eligibility_and_uses_contact():
    refresh = workflow("registry-refresh.yml")
    restore = refresh.split("Restore the completed source checkpoint", 1)[1].split(
        "Prepare the schedule cache", 1
    )[0]

    assert "tools/pypi_catalog.py" in restore
    assert restore.index("tools/pypi_catalog.py") < restore.index("crawl_eligible=true")
    assert 'REGISTRY_CONTACT: ${{ vars.REGISTRY_CONTACT }}' in refresh
    assert 'elif [ "${SOURCE}" = pypi ]; then' in restore


def test_packagist_catalog_refresh_and_partial_completion_are_always_eligible():
    refresh = workflow("registry-refresh.yml")
    restore = refresh.split("Restore the completed source checkpoint", 1)[1].split(
        "Prepare the schedule cache", 1
    )[0]

    assert "tools/packagist_catalog.py" in restore
    assert restore.index("tools/packagist_catalog.py") < restore.index("crawl_eligible=true")
    assert 'elif [ "${SOURCE}" = packagist ]; then' in restore
    assert "Packagist catalog work is always eligible" in restore
    assert "-e GE_USER_AGENT" in refresh
    assert "mailto=${{ vars.REGISTRY_CONTACT }}" in refresh
    assert "PyPI catalog work is always eligible" in restore


def test_go_refresh_can_finish_a_catalog_after_the_page_limit_is_reached():
    steps = yaml.safe_load(workflow("registry-refresh.yml"))["jobs"]["refresh"]["steps"]
    restore = next(step for step in steps if step.get("name") == "Restore the completed source checkpoint")
    crawl = next(step for step in steps if step.get("name") == "Refresh one transactional batch")
    match = re.search(r"\| jq -e \\\n\s+'([^']+)'", restore["run"])
    assert match is not None
    eligibility = match.group(1)

    for source, state, eligible in (
        ("go", {"catalog_size": 100, "cursor": 100, "catalog_complete": False}, True),
        ("go", {"catalog_size": 100, "cursor": 99, "catalog_complete": False}, False),
        ("pypi", {"catalog_size": 100, "cursor": 100, "catalog_complete": False}, False),
        ("pypi", {"catalog_size": 100, "cursor": 100, "catalog_complete": True}, True),
    ):
        result = subprocess.run(
            ["jq", "-e", eligibility], input=json.dumps(state), text=True,
            capture_output=True, env={**os.environ, "SOURCE": source}, check=False,
        )
        assert (result.returncode == 0) == eligible, (source, state, result.stderr)

    assert 'if [ "${SOURCE}" = go ]; then' in crawl["run"]
    assert "catalog_pages=100" in crawl["run"]
    assert '--catalog-pages "${catalog_pages}"' in crawl["run"]


def test_registry_derivations_run_only_after_a_changed_publication():
    registry = workflow("registry-artifacts.yml")
    publish = registry.split("Publish resumable state and normalized observations", 1)[1].split(
        "Queue the next crawl or the generated refresh", 1
    )[0]
    queue = registry.split("Queue the next crawl or the generated refresh", 1)[1]

    assert "id: publish" in publish
    assert "'.sources.crates.unchanged == true'" in publish
    assert 'echo "changed=true" >> "$GITHUB_OUTPUT"' in publish
    assert "steps.publish.outputs.changed" in queue
    assert 'test "$PUBLISHED_CHANGED" = true' in queue
    assert "gh workflow run refresh.yml" in queue
    assert "gh workflow run pages.yml" not in registry


def test_pages_has_no_duplicate_registry_completion_trigger():
    pages = trigger_block(workflow("pages.yml"))

    assert "workflow_dispatch:" in pages
    assert "workflow_run:" not in pages


def test_pages_retries_a_failed_deploy_without_hiding_the_last_failure():
    document = yaml.safe_load(workflow("pages.yml"))
    job = document["jobs"]["deploy"]
    steps = job["steps"]
    deploys = [step for step in steps if step.get("uses") == "actions/deploy-pages@v4"]

    assert job["environment"]["url"] == "${{ steps.deployment.outputs.page_url }}"
    assert len(deploys) == 2
    assert deploys[0]["id"] == "deployment_attempt_1"
    assert deploys[0]["continue-on-error"] is True
    assert deploys[1]["id"] == "deployment_attempt_2"
    assert deploys[1]["if"] == "steps.deployment_attempt_1.outcome == 'failure'"
    assert "continue-on-error" not in deploys[1]
    wait = next(step for step in steps if step.get("name") == "Wait before retrying the deployment")
    assert wait["if"] == "steps.deployment_attempt_1.outcome == 'failure'"
    assert wait["run"] == "sleep 15"
    output = next(step for step in steps if step.get("id") == "deployment")
    assert "PAGE_URL_ATTEMPT_1" in output["env"]
    assert "PAGE_URL_ATTEMPT_2" in output["env"]


def test_feature_pull_requests_do_not_also_run_push_validation():
    validate = trigger_block(workflow("validate.yml"))

    assert "pull_request:" in validate
    assert "push:\n    branches: [main]" in validate


def test_weekly_upstream_smoke_remains_a_bounded_live_monitor():
    smoke = workflow("upstream-smoke.yml")

    assert "schedule:" in trigger_block(smoke)
    assert "tools/live_smoke.py" in smoke


def test_conan_walk_is_daily_resumable_and_restores_only_its_own_catalogue():
    cpp = workflow("cpp-registries.yml")
    triggers = trigger_block(cpp)
    restore = cpp.split("Restore the resumable ConanCenter walk", 1)[1].split(
        "Inspect a bounded batch of ConanCenter packages", 1
    )[0]

    assert 'cron: "23 5 * * *"' in triggers
    assert "*/6" not in triggers
    assert "tools/registry_state.py restore --ref origin/artifact-data" in restore
    assert "--state data/production/registry-state" in restore
    # The published cursor counts positions in this catalogue, so resuming without it
    # would walk a different list from the one the cursor described.
    assert "conan-recipes.txt.gz" in restore
    assert "conan.jsonl" in restore
    for unrelated in ("npm-packages", "pypi-projects", "rubygems-names",
                      "packagist-packages", "go-modules", "nuget-tools", "crates.jsonl"):
        assert unrelated not in restore
    assert "--source conan" in cpp
    assert "SOURCES=conan" in cpp


def test_ci_does_not_fetch_the_repository_history_for_data_jobs():
    for name in ("base-commands.yml", "cpp-registries.yml", "freshness.yml",
                 "jvm-channels.yml", "pages.yml", "registry-artifacts.yml",
                 "registry-refresh.yml"):
        assert "fetch-depth: 0" not in workflow(name)

    cpp = workflow("cpp-registries.yml")
    assert cpp.count("fetch-depth: 1") == 2
    assert cpp.count("git fetch --depth=1 origin artifact-data") == 2

    pages = workflow("pages.yml")
    assert "git fetch --shallow-since='7 days ago' origin artifact-data" in pages
    assert "git fetch --depth=1 origin dictionary" in pages

    for path in (ROOT / "tools/crawl_parallel.sh", ROOT / "tools/crawl_container.sh"):
        contents = path.read_text()
        assert "git fetch --quiet --depth=1 origin artifact-data" in contents
        assert "git fetch origin artifact-data --quiet" not in contents

    assert "if: always()" not in cpp
    registry = workflow("registry-artifacts.yml")
    assert "if: always()" not in registry
    assert "!cancelled()" in cpp and "!cancelled()" in registry


def test_conan_continuation_is_keyed_on_the_cursor_not_on_coverage():
    queue = workflow("cpp-registries.yml").split(
        "Continue the walk or refresh the dictionary", 1)[1]

    # ConanCenter is never exhaustive while recipes remain that nobody has built, so a
    # self-dispatch keyed on coverage would queue a run forever.
    assert "cursor < .sources.conan.catalog_size" in queue
    assert "coverage_kind" not in queue
    assert "gh workflow run cpp-registries.yml" in queue
    assert 'test "$PUBLISHED_CHANGED" = true' in queue
    assert "gh workflow run refresh.yml" in queue


def test_recipe_snapshots_publish_as_observations_and_derive_only_on_change():
    cpp = workflow("cpp-registries.yml")
    recipes = cpp.split("  recipes:", 1)[1]

    assert "--source vcpkg --source xmake" in recipes
    assert "OBSERVATION_SOURCES='vcpkg xmake'" in recipes
    assert "SOURCES=''" in recipes
    assert "steps.publish.outputs.changed == 'true'" in recipes
    assert "gh workflow run refresh.yml --ref main" in recipes


def test_recipe_snapshot_report_reaches_the_published_page():
    cpp = workflow("cpp-registries.yml")
    pages = workflow("pages.yml")
    parallel = (ROOT / "tools/crawl_parallel.sh").read_text()

    # A snapshot collector advances no cursor, so it has nothing to merge into the
    # registry report and needs its own published report to stay visible.
    assert "OBSERVATION_REPORT=reports/cpp-registry-crawl.json" in cpp
    assert 'OBSERVATION_REPORT:-' in parallel
    assert "origin/artifact-data:reports/cpp-registry-crawl.json" in pages
    assert "--recipe-report /tmp/cpp-registry-crawl.json" in pages


def test_jvm_channel_snapshots_publish_and_refresh_only_on_change():
    jvm = workflow("jvm-channels.yml")
    triggers = trigger_block(jvm)
    restore = jvm.split("Restore the published JVM channel observations", 1)[1].split(
        "Collect bounded JVM command channels", 1
    )[0]
    refresh = workflow("refresh.yml")

    assert 'cron: "47 5 * * *"' in triggers
    assert "coursier jbang sdkman" in restore
    assert "sdkman.cache.json" in restore
    for unrelated in ("npm", "pypi", "rubygems", "packagist", "nuget", "conan"):
        assert unrelated not in restore
    assert "--source coursier --source jbang --source sdkman" in jvm
    assert "OBSERVATION_SOURCES='coursier jbang sdkman'" in jvm
    assert "OBSERVATION_REPORT=reports/jvm-channel-crawl.json" in jvm
    assert "${source}.cache.json" in (ROOT / "tools/crawl_parallel.sh").read_text()
    assert "grep -qx 'observations changed'" in jvm
    assert "steps.publish.outputs.changed == 'true'" in jvm
    assert "gh workflow run refresh.yml --ref main" in jvm
    for source in ("coursier", "jbang", "sdkman"):
        assert f"data/production/intermediate/{source}.jsonl" in refresh


def test_refresh_refuses_to_publish_jvm_coverage_before_catalog_observations_exist():
    refresh = workflow("refresh.yml")
    gate = refresh.split("Require bounded JVM channel observations", 1)[1].split(
        "Acquire production OS indexes", 1
    )[0]

    assert "for source in coursier jbang sdkman" in gate
    assert 'test ! -s "data/production/intermediate/${source}.jsonl"' in gate
    assert "run jvm-channels.yml first" in gate
    assert "exit 1" in gate


def test_hackage_snapshot_publishes_and_refreshes_only_on_change():
    hackage = workflow("hackage.yml")
    triggers = trigger_block(hackage)
    refresh = workflow("refresh.yml")

    assert 'cron: "23 6 * * *"' in triggers
    assert "01-index.tar.gz" not in hackage  # acquisition URL stays centralized in production.py
    assert "--source hackage" in hackage
    assert "OBSERVATION_SOURCES='hackage'" in hackage
    assert "OBSERVATION_REPORT=reports/hackage-crawl.json" in hackage
    assert "grep -qx 'observations changed'" in hackage
    assert "steps.publish.outputs.changed == 'true'" in hackage
    assert "gh workflow run refresh.yml --ref main" in hackage
    assert "data/production/intermediate/hackage.jsonl" in refresh


def test_refresh_refuses_to_publish_hackage_coverage_before_observations_exist():
    refresh = workflow("refresh.yml")
    gate = refresh.split("Require bounded Hackage observations", 1)[1].split(
        "Acquire production OS indexes", 1
    )[0]

    assert 'test ! -s "data/production/intermediate/hackage.jsonl"' in gate
    assert "run hackage.yml first" in gate
    assert "exit 1" in gate
