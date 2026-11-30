"""Git integration tests for the coordinator-free work-ledger CLI."""
from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from global_executables import work_ledger

SCRIPT = Path(__file__).parents[1] / "tools" / "work_ledger.py"
SPEC = importlib.util.spec_from_file_location("work_ledger_cli", SCRIPT)
assert SPEC and SPEC.loader
work_ledger_cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(work_ledger_cli)

DIGEST = "sha256:" + "a" * 64
NOW = datetime(2026, 10, 21, tzinfo=timezone.utc)


def git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True,
    )


def configure_author(repository: Path) -> None:
    git(repository, "config", "user.name", "Work Ledger Test")
    git(repository, "config", "user.email", "work-ledger@example.invalid")


def initialized(document: dict) -> dict:
    sizes = {work_ledger.unit_id(bucket): 0 for bucket in range(256)}
    sizes["00"] = 1
    sizes["01"] = 1
    return work_ledger.ensure_catalog(
        document,
        "npm-registry",
        {"digest": DIGEST, "size": 2, "snapshot": "2026-10-21", "source": "fixture"},
        sizes,
        {unit: 0 for unit in sizes},
    )


@pytest.mark.skipif(shutil.which("git") is None, reason="git is required")
def test_publish_reloads_and_reselects_after_a_rejected_push(tmp_path, monkeypatch):
    remote = tmp_path / "remote.git"
    seed = tmp_path / "seed"
    worker = tmp_path / "worker"
    racer = tmp_path / "racer"
    git(tmp_path, "init", "--bare", str(remote))
    git(tmp_path, "init", str(seed))
    configure_author(seed)
    git(seed, "switch", "-c", "artifact-data")
    (seed / "README.md").write_text("fixture\n", encoding="utf-8")
    git(seed, "add", "README.md")
    git(seed, "commit", "-m", "Initialize artifact branch")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-u", "origin", "artifact-data")
    git(tmp_path, "clone", "--branch", "artifact-data", str(remote), str(worker))
    git(tmp_path, "clone", "--branch", "artifact-data", str(remote), str(racer))
    configure_author(worker)
    configure_author(racer)

    monkeypatch.setattr(work_ledger_cli, "ROOT", worker)
    monkeypatch.setattr(work_ledger_cli.time, "sleep", lambda _seconds: None)
    ledger_path = Path(work_ledger.LEDGER_PATH.format(source="npm-registry"))
    operation_calls = 0
    observed_actors: list[set[str]] = []

    def operation(document):
        nonlocal operation_calls
        operation_calls += 1
        observed_actors.append(set(document["reservations"]))
        updated, reservation = work_ledger.claim(initialized(document), "worker", now=NOW)
        if operation_calls == 1:
            raced, _ = work_ledger.claim(
                initialized(work_ledger.empty_document("npm-registry")), "racer", now=NOW,
            )
            work_ledger_cli.write(racer / ledger_path, raced)
            git(racer, "add", str(ledger_path))
            git(racer, "commit", "-m", "Race the first ledger publish")
            git(racer, "push", "origin", "artifact-data")
        return updated, reservation

    document, reservation = work_ledger_cli.publish(
        "npm-registry",
        operation,
        remote="origin",
        branch="artifact-data",
        attempts=2,
        message="Claim fixture work",
    )

    remote_ledger = json.loads(
        git(
            tmp_path,
            f"--git-dir={remote}",
            "show",
            f"artifact-data:{ledger_path.as_posix()}",
        ).stdout
    )
    assert operation_calls == 2
    assert observed_actors == [set(), {"racer"}]
    assert set(remote_ledger["reservations"]) == {"racer", "worker"}
    assert set(remote_ledger["reservations"]["racer"]["units"]).isdisjoint(
        remote_ledger["reservations"]["worker"]["units"]
    )
    assert remote_ledger == document
    assert reservation == remote_ledger["reservations"]["worker"]


def test_migrate_combines_checked_prefixes_and_carries_live_booster_ownership(
        tmp_path, monkeypatch, capsys):
    catalog_path = tmp_path / "catalog.txt"
    names = []
    bucket = None
    candidate = 0
    while len(names) < 3:
        name = f"migration-package-{candidate}"
        candidate_bucket = work_ledger.owner_bucket(name)
        if bucket is None or candidate_bucket == bucket:
            bucket = candidate_bucket
            names.append(name)
        candidate += 1
    catalog_path.write_text("\n".join(names) + "\n", encoding="utf-8")
    checked_path = tmp_path / "checked.txt"
    checked_path.write_text("\n".join(names[:2]) + "\n", encoding="utf-8")
    now = datetime.now(timezone.utc)
    booster_path = tmp_path / "booster.json"
    booster_path.write_text(json.dumps({
        "version": 1,
        "leases": {"legacy-worker": {
            "ranges": str(bucket),
            "heartbeat": now.isoformat(),
            "ttl_hours": 12.0,
            "started_at": now.isoformat(),
        }},
    }), encoding="utf-8")
    sizes, cursor_positions = work_ledger.catalogue_counts(catalog_path)
    captured = {}

    monkeypatch.setattr(
        work_ledger_cli,
        "catalog_inputs",
        lambda _args: (
            {"digest": DIGEST, "size": 3, "snapshot": "fixture", "source": "fixture"},
            sizes,
            cursor_positions,
        ),
    )

    def fake_publish(source, operation, **kwargs):
        captured.update({"source": source, **kwargs})
        return operation(work_ledger.empty_document(source))

    monkeypatch.setattr(work_ledger_cli, "publish", fake_publish)
    monkeypatch.setattr(sys, "argv", [
        "work_ledger.py", "migrate",
        "--source", "pypi",
        "--catalog", str(catalog_path),
        "--manifest", str(tmp_path / "manifest.json"),
        "--state", str(tmp_path / "state"),
        "--checked-file", str(checked_path),
        "--booster-lease", str(booster_path),
    ])

    assert work_ledger_cli.main() == 0

    output = json.loads(capsys.readouterr().out)
    unit = work_ledger.unit_id(bucket)
    assert output["remaining_packages"] == 1
    assert output["live_reservations"]["legacy-worker"]["units"] == [unit]
    assert captured["source"] == "pypi"
    assert captured["message"] == "Migrate pypi work ledger from booster leases"
