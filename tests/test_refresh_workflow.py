import fcntl
import os
import subprocess
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
REFRESH = (ROOT / ".github/workflows/refresh.yml").read_text()
GIT_INTAKE = (ROOT / ".github/workflows/git-intake-collector.yml").read_text()
PARALLEL_CRAWL = (ROOT / "tools/crawl_parallel.sh").read_text()
OS_SOURCES = {"arch", "debian", "ubuntu", "homebrew", "msys2", "scoop", "winget", "windows"}


def test_git_intake_collector_is_serial_and_dispatches_only_pending_refresh():
    assert "group: git-intake-collector" in GIT_INTAKE
    assert "cancel-in-progress: false" in GIT_INTAKE
    assert "if: github.ref == 'refs/heads/main'" in GIT_INTAKE
    assert "--repository \"$GITHUB_WORKSPACE\" --limit 20" in GIT_INTAKE
    assert "needs_refresh=" in GIT_INTAKE
    assert "if: steps.collect.outputs.needs_refresh == 'true'" in GIT_INTAKE
    assert "gh workflow run refresh.yml --ref main" in GIT_INTAKE


def test_refresh_reuses_durable_os_samples_by_default():
    assert "refresh_os_samples:" in REFRESH
    os_input = REFRESH.split("refresh_os_samples:", 1)[1].split("permissions:", 1)[0]
    assert "default: false" in os_input

    assert REFRESH.index("Restore latest durable observations") < REFRESH.index("Rebuild from production and registry inputs")
    restore = REFRESH.split("Restore latest durable observations", 1)[1].split("Acquire production OS indexes", 1)[0]
    for source in OS_SOURCES | {"npm", "pypi", "crates", "go", "rubygems", "packagist",
                                "nuget", "macos", "shell"}:
        assert source in restore
    assert "origin/dictionary:reports/production-crawl.json" in REFRESH
    assert "tools/registry_state.py restore --ref origin/artifact-data" in restore
    assert "--state /tmp/registry-state" in restore
    assert "--registry-state /tmp/registry-state " in REFRESH

    acquire = REFRESH.split("Acquire production OS indexes", 1)[1].split("Publish refreshed OS observations", 1)[0]
    assert "if: github.event_name == 'workflow_dispatch' && inputs.refresh_os_samples" in acquire


def test_manual_refresh_forwards_an_explicit_shrink_reason():
    workflow = yaml.safe_load(REFRESH)
    shrink_input = workflow[True]["workflow_dispatch"]["inputs"]["allow_shrink_reason"]
    assert shrink_input == {
        "description": "Explicit reason for intentionally publishing fewer executable names",
        "required": False,
        "type": "string",
    }

    rebuild = next(
        step
        for step in workflow["jobs"]["refresh"]["steps"]
        if step.get("name") == "Rebuild from production and registry inputs"
    )
    assert rebuild["env"]["ALLOW_SHRINK_REASON"] == "${{ inputs.allow_shrink_reason }}"
    assert 'if test -n "$ALLOW_SHRINK_REASON"' in rebuild["run"]
    assert 'shrink_args=(--allow-shrink-reason "$ALLOW_SHRINK_REASON")' in rebuild["run"]
    assert '"${shrink_args[@]}"' in rebuild["run"]


def test_refresh_publishes_os_observations_and_alerts_on_failure():
    publish = REFRESH.split("Publish refreshed OS observations", 1)[1]
    assert "if: github.event_name == 'workflow_dispatch' && inputs.refresh_os_samples" in publish
    for source in OS_SOURCES:
        assert f"${{source}}.jsonl" in publish
    assert "Unable to publish OS observations after three attempts" in publish
    assert "needs.refresh.result == 'failure'" in REFRESH
    assert "gh issue create" in REFRESH


def test_refresh_alerts_when_its_own_budget_cancels_the_run():
    """A run stopped by timeout-minutes ends as cancelled, not failure."""
    assert "timeout-minutes: 90" in REFRESH

    alert = REFRESH.split("alert-refresh-failure:", 1)[1]
    assert "needs.refresh.result == 'failure'" in alert
    assert "needs.refresh.result == 'cancelled'" in alert
    assert "always()" in alert
    assert "did not complete" in alert


def test_local_publish_includes_os_observations_from_the_checkout():
    assert 'SOURCES="${SOURCES-pypi rubygems packagist nuget go}"' in PARALLEL_CRAWL
    assert 'OBSERVATION_SOURCES="${OBSERVATION_SOURCES:-arch debian ubuntu homebrew msys2 scoop winget windows macos shell}"' in PARALLEL_CRAWL
    assert 'local rows="data/production/intermediate/${source}.jsonl"' in PARALLEL_CRAWL
    assert 'local observed="${ROOT_DIR}/${rows}"' in PARALLEL_CRAWL


def test_transactional_sources_use_dedicated_go_runtime_with_failure_restart():
    assert "tools/go_image.sh" in PARALLEL_CRAWL
    assert 'go|npm|pypi|rubygems|packagist)' in PARALLEL_CRAWL
    assert 'global-executables-go-crawler:local' in PARALLEL_CRAWL
    assert "--restart on-failure:5" in PARALLEL_CRAWL
    assert 'crawl --source "${source}" --passes 0' in PARALLEL_CRAWL
    assert 'go|npm|pypi|rubygems|packagist) ;;' in PARALLEL_CRAWL
    assert 'if [ "${needs_python}" = 1 ]' in PARALLEL_CRAWL
    assert 'npm) echo "npm-critical-packages.txt"' in PARALLEL_CRAWL
    assert 'npm-registry) echo "npm-packages.txt npm-packages.txt.manifest.json"' in PARALLEL_CRAWL
    assert 'catalog_transport=npm-packages' in PARALLEL_CRAWL


def test_local_start_requires_an_explicit_npm_ownership_takeover(tmp_path):
    podman = tmp_path / "podman"
    podman.write_text("#!/bin/sh\nexit 0\n")
    podman.chmod(0o755)

    result = subprocess.run(
        ["bash", "tools/crawl_parallel.sh", "start"], cwd=ROOT,
        capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin", "SOURCES": "npm"},
    )

    assert result.returncode == 2
    assert "npm is CI-owned" in result.stderr


def test_local_publish_requires_an_explicit_npm_ownership_takeover(tmp_path):
    podman = tmp_path / "podman"
    podman.write_text("#!/bin/sh\nexit 0\n")
    podman.chmod(0o755)

    result = subprocess.run(
        ["bash", "tools/crawl_parallel.sh", "publish"], cwd=ROOT,
        capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin", "SOURCES": "npm"},
    )

    assert result.returncode == 2
    assert "npm is CI-owned" in result.stderr


def test_parallel_crawl_uses_podman_when_docker_is_missing(tmp_path):
    podman = tmp_path / "podman"
    podman.write_text("#!/bin/sh\nprintf 'Up 1 minute'\n")
    podman.chmod(0o755)

    result = subprocess.run(
        ["bash", "tools/crawl_parallel.sh", "status"], cwd=ROOT,
        capture_output=True, text=True,
        env={**os.environ, "PATH": f"{tmp_path}:/usr/bin:/bin", "BASE": str(tmp_path / "state"),
             "SOURCES": "rubygems"},
    )

    assert result.returncode == 0
    assert "Up 1 minute" in result.stdout
    assert "not running" not in result.stdout


def test_manual_and_watched_publication_share_one_exclusive_lock(tmp_path):
    assert "publish_locked()" in PARALLEL_CRAWL
    assert "flock -n 9" in PARALLEL_CRAWL
    assert "publish_locked 2>&1" in PARALLEL_CRAWL
    assert "publish) publish_locked ;;" in PARALLEL_CRAWL

    base = tmp_path / "crawl"
    publish_lock = tmp_path / "publish.lock"
    with publish_lock.open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = subprocess.run(
            ["bash", "tools/crawl_parallel.sh", "publish"], cwd=ROOT,
            capture_output=True, text=True,
            env={**os.environ, "BASE": str(base), "SOURCES": "", "OBSERVATION_SOURCES": "",
                 "PUBLISH_LOCK": str(publish_lock)},
        )

    assert result.returncode == 0
    assert "publication already in progress" in result.stdout


def test_python_crawl_loop_rejects_transactional_sources():
    for source in ("go", "npm", "pypi", "rubygems", "packagist"):
        result = subprocess.run(
            ["sh", "tools/crawl_loop.sh"], cwd=ROOT, capture_output=True, text=True,
            env={**os.environ, "SOURCES": source},
        )

        assert result.returncode == 2
        assert "transactional Go runtime" in result.stderr
