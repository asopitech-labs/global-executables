from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]
CONFIG = ROOT / "deploy/data-branch/vercel.json"
STAGE_SCRIPT = ROOT / "tools/stage_data_branch_vercel_config.sh"
PUBLISH_SCRIPT = ROOT / "tools/publish_data_branch_vercel_config.sh"


def _read(relative: str) -> str:
    return (ROOT / relative).read_text(encoding="utf-8")


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )


def test_data_branch_config_disables_every_automatic_deployment():
    assert json.loads(CONFIG.read_text(encoding="utf-8")) == {
        "$schema": "https://openapi.vercel.sh/vercel.json",
        "git": {"deploymentEnabled": False},
    }


def test_stage_script_copies_and_stages_the_data_branch_config(tmp_path: Path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)

    subprocess.run(["bash", str(STAGE_SCRIPT), str(tmp_path)], check=True)

    assert (tmp_path / "vercel.json").read_bytes() == CONFIG.read_bytes()
    staged = subprocess.run(
        ["git", "diff", "--cached", "--name-only"],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert staged.stdout.splitlines() == ["vercel.json"]


def test_publish_workflow_seeds_every_persistent_data_branch():
    workflow = _read(".github/workflows/publish-data-branch-config.yml")
    publisher = PUBLISH_SCRIPT.read_text(encoding="utf-8")

    assert "run: bash tools/publish_data_branch_vercel_config.sh" in workflow
    assert "probes-deploy" not in workflow
    assert "for branch in dictionary artifact-data freshness-data; do" in publisher
    assert 'stage_data_branch_vercel_config.sh" "$target"' in publisher
    assert 'push "$remote" "HEAD:$branch"' in publisher
    assert "for attempt in 1 2 3; do" in publisher


def test_publish_workflow_runs_when_its_inputs_reach_main():
    workflow = _read(".github/workflows/publish-data-branch-config.yml")

    assert "branches: [main]" in workflow
    assert '- "deploy/data-branch/vercel.json"' in workflow
    assert '- "tools/publish_data_branch_vercel_config.sh"' in workflow
    assert '- "tools/stage_data_branch_vercel_config.sh"' in workflow
    assert '- ".github/workflows/publish-data-branch-config.yml"' in workflow
    assert "workflow_dispatch:" in workflow


def test_publisher_seeds_all_branches_and_second_run_is_a_no_op(tmp_path: Path):
    remote = tmp_path / "origin.git"
    checkout = tmp_path / "checkout"
    work_root = tmp_path / "worktrees"
    _git(tmp_path, "init", "--bare", "-q", str(remote))
    _git(tmp_path, "init", "-q", "-b", "main", str(checkout))
    _git(checkout, "config", "user.name", "test")
    _git(checkout, "config", "user.email", "test@example.com")
    (checkout / "seed.txt").write_text("seed\n", encoding="utf-8")
    _git(checkout, "add", "seed.txt")
    _git(checkout, "commit", "-q", "-m", "seed")
    _git(checkout, "remote", "add", "origin", str(remote))
    for branch in ("dictionary", "artifact-data", "freshness-data"):
        _git(checkout, "push", "-q", "origin", f"HEAD:{branch}")

    environment = {
        **os.environ,
        "DATA_BRANCH_CONFIG_WORK_ROOT": str(work_root),
    }
    subprocess.run(
        ["bash", str(PUBLISH_SCRIPT)],
        cwd=checkout,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    first_heads = {}
    for branch in ("dictionary", "artifact-data", "freshness-data"):
        first_heads[branch] = _git(
            tmp_path, "--git-dir", str(remote), "rev-parse", branch
        ).stdout.strip()
        published = _git(
            tmp_path, "--git-dir", str(remote), "show", f"{branch}:vercel.json"
        ).stdout
        assert published.encode() == CONFIG.read_bytes()
        assert _git(
            tmp_path, "--git-dir", str(remote), "show", f"{branch}:seed.txt"
        ).stdout == "seed\n"

    subprocess.run(
        ["bash", str(PUBLISH_SCRIPT)],
        cwd=checkout,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
    )
    second_heads = {
        branch: _git(
            tmp_path, "--git-dir", str(remote), "rev-parse", branch
        ).stdout.strip()
        for branch in ("dictionary", "artifact-data", "freshness-data")
    }
    assert second_heads == first_heads


def test_probe_deploy_branch_keeps_its_deployable_config():
    config = json.loads(_read("deploy/probes/vercel.json"))

    assert config.get("git", {}).get("deploymentEnabled") is not False
    assert config["outputDirectory"] == "."
