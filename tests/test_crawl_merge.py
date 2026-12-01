from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from global_executables import crawl_events, crawl_merge


def git(directory: Path, *args: str, check=True) -> str:
    return subprocess.run(["git", "-C", str(directory), *args], text=True,
                          capture_output=True, check=check).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    remote = tmp_path / "remote.git"
    remote.mkdir()
    git(remote, "init", "--bare", "-q")
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-q")
    git(seed, "config", "user.name", "Tester")
    git(seed, "config", "user.email", "test@example.invalid")
    (seed / "README.md").write_text("seed\n")
    git(seed, "add", "README.md")
    git(seed, "commit", "-qm", "seed")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-q", "origin", "HEAD:refs/heads/artifact-data")
    return seed, remote


def observation(outcome="verified_entry_point", commands=None):
    commands = [{"command": "sample", "entry_point": "bin/sample.js"}] if commands is None else commands
    return {
        "contract_version": "package-discovery-v1", "outcome": outcome,
        "verification_complete": True, "ecosystem": "npm", "package": "sample",
        "canonical_package": "sample", "requested_version": None,
        "requested_command": None, "target": {}, "version": "1.0",
        "commands": commands, "checked_at": "2026-11-30T00:00:00Z", "unresolved": [],
        "metadata_url": "https://registry.npmjs.org/sample/latest",
        "artifact_url": "https://registry.npmjs.org/sample/-/sample-1.0.tgz",
        "artifact_digest": "sha256:" + "a" * 64,
    }


def event_branch(seed: Path, *, acquired="2026-11-30T00:00:01Z", extra=False):
    base = git(seed, "ls-remote", "--heads", "origin", "artifact-data").split()[0]
    git(seed, "checkout", "-q", "--detach", base)
    event = crawl_events.event_from_result(observation(), base_sha=base,
                                            producer_id="test", acquired_at=acquired)
    path = seed / crawl_events.EVENT_ROOT / f'{event["event_id"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(event, sort_keys=True) + "\n")
    git(seed, "add", str(path.relative_to(seed)))
    if extra:
        (seed / "extra.txt").write_text("extra\n")
        git(seed, "add", "extra.txt")
    git(seed, "commit", "-qm", "crawl event")
    tip = git(seed, "rev-parse", "HEAD")
    git(seed, "push", "-q", "origin", f"HEAD:refs/heads/crawl/{event['event_id']}")
    return event, tip


def malformed_branch(seed: Path, identifier: str, body: str):
    base = git(seed, "ls-remote", "--heads", "origin", "artifact-data").split()[0]
    git(seed, "checkout", "-q", "--detach", base)
    path = seed / crawl_events.EVENT_ROOT / f"{identifier}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)
    git(seed, "add", str(path.relative_to(seed)))
    git(seed, "commit", "-qm", "malformed crawl event")
    git(seed, "push", "-q", "origin", f"HEAD:refs/heads/crawl/{identifier}")


def test_valid_ref_merges_no_ff_and_reachable_tip_is_skipped(repo):
    seed, remote = repo
    event, tip = event_branch(seed)
    report = crawl_merge.merge_crawl_events(seed)
    assert [item["ref"] for item in report["merged"]] == ["crawl/" + event["event_id"]]
    head = git(remote, "rev-parse", "refs/heads/artifact-data")
    assert len(git(remote, "rev-list", "--parents", "-n", "1", head).split()) == 3
    assert git(remote, "merge-base", "--is-ancestor", tip, head, check=False) == ""

    again = crawl_merge.merge_crawl_events(seed)
    assert again["skipped"][0]["reason"] == "already_reachable"


def test_reachable_refs_do_not_consume_the_pending_merge_limit(repo):
    seed, _remote = repo
    events = [
        event_branch(seed, acquired="2026-11-30T00:00:01Z")[0],
        event_branch(seed, acquired="2026-11-30T00:00:02Z")[0],
    ]

    first = crawl_merge.merge_crawl_events(seed, limit=1)
    second = crawl_merge.merge_crawl_events(seed, limit=1)

    assert len(first["merged"]) == 1
    assert len(second["merged"]) == 1
    assert {item["ref"] for item in first["merged"] + second["merged"]} == {
        "crawl/" + event["event_id"] for event in events
    }
    assert second["skipped"][0]["reason"] == "already_reachable"


def test_malformed_shapes_remain_unmerged_with_reasons(repo):
    seed, remote = repo
    extra, _tip = event_branch(seed, acquired="2026-11-30T00:00:02Z", extra=True)
    malformed_branch(seed, "b" * 64, "{}\n")
    malformed_branch(seed, "c" * 64, "{" + " " * (crawl_events.MAX_EVENT_BYTES + 1) + "}\n")
    before = git(remote, "rev-parse", "refs/heads/artifact-data")
    report = crawl_merge.merge_crawl_events(seed)
    reasons = {item["ref"]: item["reason"] for item in report["rejected"]}
    assert reasons["crawl/" + extra["event_id"]] == "unexpected_delta"
    assert reasons["crawl/" + "b" * 64] == "invalid_event"
    assert reasons["crawl/" + "c" * 64] == "event_too_large"
    assert git(remote, "rev-parse", "refs/heads/artifact-data") == before


def test_two_commit_and_outside_parent_refs_stay_unmerged(repo):
    seed, _remote = repo
    two, _tip = event_branch(seed, acquired="2026-11-30T00:00:03Z")
    git(seed, "commit", "--allow-empty", "-qm", "second producer commit")
    git(seed, "push", "-q", "--force", "origin",
        f"HEAD:refs/heads/crawl/{two['event_id']}")

    artifact = git(seed, "ls-remote", "--heads", "origin", "artifact-data").split()[0]
    tree = git(seed, "rev-parse", artifact + "^{tree}")
    outside = subprocess.run(["git", "-C", str(seed), "commit-tree", tree, "-m", "outside"],
                             text=True, capture_output=True, check=True).stdout.strip()
    git(seed, "checkout", "-q", "--detach", outside)
    event = crawl_events.event_from_result(observation(), base_sha=outside,
                                            producer_id="test",
                                            acquired_at="2026-11-30T00:00:04Z")
    path = seed / crawl_events.EVENT_ROOT / f'{event["event_id"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(event, sort_keys=True) + "\n")
    git(seed, "add", str(path.relative_to(seed)))
    git(seed, "commit", "-qm", "outside-parent crawl event")
    git(seed, "push", "-q", "origin", f"HEAD:refs/heads/crawl/{event['event_id']}")

    report = crawl_merge.merge_crawl_events(seed)
    reasons = {item["ref"]: item["reason"] for item in report["rejected"]}
    assert reasons["crawl/" + two["event_id"]] == "parent_outside_artifact_data"
    assert reasons["crawl/" + event["event_id"]] == "parent_outside_artifact_data"


def test_non_fast_forward_push_fetches_and_retries(repo, monkeypatch):
    seed, remote = repo
    event, _tip = event_branch(seed)
    original = crawl_merge._git
    injected = False

    def race(root, *args, **kwargs):
        nonlocal injected
        if args[:3] == ("push", "origin", "HEAD:artifact-data") and not injected:
            injected = True
            head = git(seed, "ls-remote", "--heads", "origin", "artifact-data").split()[0]
            git(seed, "checkout", "-q", "--detach", head)
            (seed / "rival.txt").write_text("rival\n")
            git(seed, "add", "rival.txt")
            git(seed, "commit", "-qm", "concurrent artifact update")
            git(seed, "push", "-q", "origin", "HEAD:artifact-data")
        return original(root, *args, **kwargs)

    monkeypatch.setattr(crawl_merge, "_git", race)
    report = crawl_merge.merge_crawl_events(seed)
    assert injected is True
    assert report["merged"][0]["ref"] == "crawl/" + event["event_id"]
    assert report["rejected"] == []


def test_merge_module_has_no_discovery_dependency():
    assert "global_executables.discovery" not in {
        value.__module__ for value in vars(crawl_merge).values() if hasattr(value, "__module__")
    }
