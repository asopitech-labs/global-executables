from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from global_executables import booster, registry_ledger_worker, work_ledger
from global_executables.refresh_policy import write_cache
from global_executables.registry_state import save_state


ROOT = Path(__file__).parents[1]
LEDGER_SCRIPT = ROOT / "tools" / "work_ledger.py"
SPEC = importlib.util.spec_from_file_location("registry_worker_work_ledger_cli", LEDGER_SCRIPT)
assert SPEC and SPEC.loader
work_ledger_cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(work_ledger_cli)


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    )


def configure_author(repository: Path) -> None:
    git(repository, "config", "user.name", "Registry Ledger Test")
    git(repository, "config", "user.email", "registry-ledger@example.invalid")


def names_in_bucket(count: int, prefix: str = "package") -> list[str]:
    groups: dict[int, list[str]] = {}
    candidate = 0
    while True:
        name = f"{prefix}-{candidate}"
        bucket = booster.owner_bucket(name)
        groups.setdefault(bucket, []).append(name)
        if len(groups[bucket]) == count:
            return groups[bucket]
        candidate += 1


def distinct_bucket_names(count: int) -> list[str]:
    names: dict[int, str] = {}
    candidate = 0
    while len(names) < count:
        name = f"distinct-{candidate}"
        names.setdefault(booster.owner_bucket(name), name)
        candidate += 1
    return list(names.values())


def invoke_cli(monkeypatch, capsys, repository: Path, *arguments: str) -> tuple[int, str]:
    monkeypatch.setattr(work_ledger_cli, "ROOT", repository)
    monkeypatch.setattr(sys, "argv", [str(LEDGER_SCRIPT), *arguments])
    result = work_ledger_cli.main()
    return result, capsys.readouterr().out


def test_manifest_matches_the_npm_raw_byte_digest_and_size(tmp_path):
    catalog = tmp_path / "pypi-projects.txt"
    catalog.write_bytes("alpha\nbéta\n".encode())
    state = tmp_path / "registry-state"
    save_state(state, {"version": 1, "sources": {"pypi": {
        "catalog_fetched_at": "2026-11-29T20:34:00Z",
    }}})

    manifest = registry_ledger_worker.catalog_manifest(catalog, "pypi", state)

    npm_digest = "sha256:" + hashlib.sha256(catalog.read_bytes()).hexdigest()
    assert manifest["catalog_digest"] == npm_digest
    assert manifest["catalog_size"] == 2
    assert manifest["catalog_bytes"] == catalog.stat().st_size
    assert manifest["catalog_snapshot"] == "2026-11-29"


def test_worker_decisions_cover_ledger_claim_and_booster_fallbacks():
    available = {
        "version": 1, "source": "pypi", "catalog": {"digest": "sha256:" + "a" * 64},
        "units": {"0a": {"status": "available"}},
    }
    claim = {"status": "claimed", "units": ["0a"], "positions": {"0a": 2}}

    assert registry_ledger_worker.ledger_decision(available, "pypi").mode == "ledger"
    assert registry_ledger_worker.ledger_decision(None, "pypi").mode == "legacy"
    assert registry_ledger_worker.ledger_decision(
        work_ledger.empty_document("pypi"), "pypi",
    ).mode == "legacy"
    assert registry_ledger_worker.claim_decision(3, None, "").mode == "legacy"
    decision = registry_ledger_worker.claim_decision(0, claim, "10-12")
    assert decision.mode == "legacy"
    assert decision.release is True
    assert decision.unit == "0a"
    assert registry_ledger_worker.claim_decision(0, claim, "11-12").mode == "ledger"


def test_checkpoint_task_advances_only_a_proven_contiguous_unit_prefix(tmp_path):
    owned = names_in_bucket(3)
    bucket = booster.owner_bucket(owned[0])
    foreign = next(
        name for name in distinct_bucket_names(2)
        if booster.owner_bucket(name) != bucket
    )
    candidate = 0
    while True:
        missing_owned = f"missing-owned-{candidate}"
        if booster.owner_bucket(missing_owned) == bucket:
            break
        candidate += 1
    catalog = tmp_path / "catalog.txt"
    catalog.write_text("\n".join([owned[0], foreign, owned[1], owned[2]]) + "\n")
    state = tmp_path / "registry-state"
    report = tmp_path / "report.json"
    cache = tmp_path / "cache.gz"
    report.write_text(json.dumps({
        "status": "success", "interrupted": False,
        "sources": {"pypi": {"status": "success", "catalog_size": 4}},
    }))
    save_state(state, {"version": 1, "sources": {"pypi": {
        "catalog_size": 4, "cursor": 4,
        "failures": {foreign: "timeout", missing_owned: "timeout"},
        "unavailable": {}, "retry_projects": [foreign, missing_owned],
    }}})
    manifest = registry_ledger_worker.write_catalog_manifest(catalog, "pypi", state)
    write_cache(cache, {owned[2]: "20700:0n:1.0"}, 0)

    task = registry_ledger_worker.checkpoint_task(
        source="pypi", unit=f"{bucket:02x}", claim_position=1,
        catalog=catalog, manifest_path=manifest, state_path=state,
        cache_path=cache, report_path=report,
    )

    assert task == {
        "complete": False, "failures": 0, "position": 1,
        "size": 3, "unit": f"{bucket:02x}",
    }
    assert json.loads(report.read_text())["sources"]["pypi"]["task"] == task


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_pypi_cutover_dry_run_then_claim_simulated_crawl_and_checkpoint(
    tmp_path, monkeypatch, capsys,
):
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    worker = tmp_path / "worker"
    git(tmp_path, "init", "--bare", str(remote))
    git(tmp_path, "init", str(seed))
    configure_author(seed)
    git(seed, "switch", "-c", "artifact-data")
    (seed / "README.md").write_text("fixture\n")
    git(seed, "add", "README.md")
    git(seed, "commit", "-m", "Initialize artifact branch")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-u", "origin", "artifact-data")
    git(tmp_path, "clone", "--branch", "artifact-data", str(remote), str(worker))
    configure_author(worker)

    first = names_in_bucket(3, "first")
    first_bucket = booster.owner_bucket(first[0])
    other = names_in_bucket(2, "other")
    while booster.owner_bucket(other[0]) == first_bucket:
        other = names_in_bucket(2, "different-" + other[0])
    other_bucket = booster.owner_bucket(other[0])
    free = next(
        name for name in distinct_bucket_names(20)
        if booster.owner_bucket(name) not in {first_bucket, other_bucket}
    )
    names = [first[0], other[0], free, first[1], other[1], first[2]]
    catalog = tmp_path / "pypi-projects.txt"
    catalog.write_text("\n".join(names) + "\n")
    state = tmp_path / "registry-state"
    save_state(state, {"version": 1, "sources": {"pypi": {
        "catalog_size": len(names), "cursor": 2,
    }}})
    manifest = registry_ledger_worker.write_catalog_manifest(catalog, "pypi", state)
    checked = tmp_path / "checked.txt"
    checked.write_text("\n".join([first[0], first[1]]) + "\n")
    now = datetime.now(timezone.utc)
    lease = booster.acquire(
        booster.empty_document(), "legacy-booster", str(other_bucket), now=now,
    )
    lease_path = tmp_path / "booster.json"
    lease_path.write_text(json.dumps(lease))

    result, _output = invoke_cli(
        monkeypatch, capsys, worker, "migrate", "--source", "pypi",
        "--catalog", str(catalog), "--manifest", str(manifest),
        "--state", str(state), "--checked-file", str(checked),
        "--booster-lease", str(lease_path),
    )
    assert result == 0
    ledger_path = Path(work_ledger.LEDGER_PATH.format(source="pypi"))
    migrated = json.loads(git(
        tmp_path, f"--git-dir={remote}", "show", f"artifact-data:{ledger_path.as_posix()}",
    ).stdout)
    sizes, cursor_positions = work_ledger.catalogue_counts(catalog, 2)
    checked_positions = work_ledger.checked_prefix_positions(catalog, {first[0], first[1]})
    for unit, entry in migrated["units"].items():
        assert entry["position"] >= cursor_positions[unit]
        assert entry["position"] >= checked_positions[unit]
    booster_units = migrated["reservations"]["legacy-booster"]["units"]
    assert f"{other_bucket:02x}" in booster_units

    result, output = invoke_cli(
        monkeypatch, capsys, worker, "claim", "--source", "pypi", "--id", "worker-a",
        "--catalog", str(catalog), "--manifest", str(manifest), "--state", str(state),
    )
    assert result == 0
    claim = json.loads(output)
    unit = claim["units"][0]
    assert unit not in booster_units
    position = claim["positions"][unit]

    save_state(state, {"version": 1, "sources": {"pypi": {
        "catalog_size": len(names), "cursor": len(names),
        "failures": {}, "unavailable": {}, "retry_projects": [],
    }}})
    cache = tmp_path / "pypi.cache.gz"
    unit_names = [name for name in names if f"{booster.owner_bucket(name):02x}" == unit]
    write_cache(
        cache,
        {name: "20700:0n:1.0" for name in unit_names[position:]},
        0,
    )
    report = tmp_path / "registry-artifact-crawl.json"
    report.write_text(json.dumps({
        "status": "success", "interrupted": False,
        "sources": {"pypi": {"status": "success", "catalog_size": len(names)}},
    }))
    task = registry_ledger_worker.checkpoint_task(
        source="pypi", unit=unit, claim_position=position, catalog=catalog,
        manifest_path=manifest, state_path=state, cache_path=cache,
        report_path=report,
    )
    assert task["complete"] is True
    assert task["position"] == sizes[unit]
    result_commit = git(
        tmp_path, f"--git-dir={remote}", "rev-parse", "artifact-data",
    ).stdout.strip()
    result, _output = invoke_cli(
        monkeypatch, capsys, worker, "checkpoint", "--source", "pypi",
        "--id", "worker-a", "--unit", unit, "--position", str(task["position"]),
        "--failures", "0", "--complete", "--result-commit", result_commit,
    )
    assert result == 0
    final = json.loads(git(
        tmp_path, f"--git-dir={remote}", "show", f"artifact-data:{ledger_path.as_posix()}",
    ).stdout)
    assert final["units"][unit]["status"] == "completed"
    assert final["units"][unit]["position"] == sizes[unit]
    assert "worker-a" not in final["reservations"]


def test_checkpoint_uses_claimed_catalog_prefix_when_catalog_grows(tmp_path):
    owned = names_in_bucket(3, "growth")
    bucket = booster.owner_bucket(owned[0])
    unit = f"{bucket:02x}"
    catalog = tmp_path / "pypi-projects.txt"
    catalog.write_text("\n".join(owned[:2]) + "\n")
    state = tmp_path / "registry-state"
    save_state(state, {"version": 1, "sources": {"pypi": {
        "catalog_size": 2, "cursor": 0,
    }}})
    manifest_path = registry_ledger_worker.write_catalog_manifest(catalog, "pypi", state)
    pinned_manifest = json.loads(manifest_path.read_text())
    pinned_sizes, initial = work_ledger.catalogue_counts(catalog)
    document = work_ledger.ensure_catalog(
        work_ledger.empty_document("pypi"), "pypi",
        {"digest": pinned_manifest["catalog_digest"], "size": 2},
        pinned_sizes, initial,
    )
    document, claim = work_ledger.claim(document, "worker-a")
    assert claim["units"] == [unit]

    with catalog.open("a", encoding="utf-8") as stream:
        stream.write(owned[2] + "\n")
    save_state(state, {"version": 1, "sources": {"pypi": {
        "catalog_size": 3, "cursor": 3,
        "failures": {}, "unavailable": {}, "retry_projects": [],
    }}})
    cache = tmp_path / "pypi.cache.gz"
    write_cache(cache, {name: "20700:0n:1.0" for name in owned}, 0)
    report = tmp_path / "registry-artifact-crawl.json"
    report.write_text(json.dumps({
        "status": "success", "interrupted": False,
        "sources": {"pypi": {"status": "success", "catalog_size": 3}},
    }))

    task = registry_ledger_worker.checkpoint_task(
        source="pypi", unit=unit, claim_position=0, catalog=catalog,
        manifest_path=manifest_path, state_path=state, cache_path=cache,
        report_path=report,
    )

    assert task == {
        "complete": True, "failures": 0, "position": 2,
        "size": 2, "unit": unit,
    }
    completed = work_ledger.checkpoint(
        document, "worker-a", unit, task["position"], failures=0,
        complete=True, result_commit="a" * 40,
    )
    grown_manifest = registry_ledger_worker.catalog_manifest(catalog, "pypi", state)
    grown_sizes, grown_initial = work_ledger.catalogue_counts(catalog)
    extended = work_ledger.ensure_catalog(
        completed, "pypi",
        {"digest": grown_manifest["catalog_digest"], "size": 3},
        grown_sizes, grown_initial,
    )
    assert extended["units"][unit]["position"] == 2
    assert extended["units"][unit]["size"] == 3
    assert extended["units"][unit]["status"] == "available"

    catalog.write_text("replacement\n" + "\n".join(owned[1:]) + "\n")
    with pytest.raises(ValueError, match="prefix differs from the claimed generation"):
        registry_ledger_worker.checkpoint_task(
            source="pypi", unit=unit, claim_position=0, catalog=catalog,
            manifest_path=manifest_path, state_path=state, cache_path=cache,
            report_path=report,
        )
