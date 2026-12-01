from __future__ import annotations

import subprocess
import json
from pathlib import Path

import pytest

from global_executables import crawl_events


def git(directory: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(directory), *args], text=True,
                          capture_output=True, check=True).stdout.strip()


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


def observation(checked_at="2026-11-30T00:00:00Z"):
    return {
        "contract_version": "package-discovery-v1", "outcome": "verified_entry_point",
        "verification_complete": True, "ecosystem": "npm", "package": "sample",
        "canonical_package": "sample", "requested_version": None,
        "requested_command": None, "target": {}, "version": "1.0",
        "commands": [{"command": "sample", "entry_point": "bin/sample.js"}],
        "checked_at": checked_at, "unresolved": [],
        "metadata_url": "https://registry.npmjs.org/sample/latest",
        "artifact_url": "https://registry.npmjs.org/sample/-/sample-1.0.tgz",
        "artifact_digest": "sha256:" + "a" * 64,
        "verification_method": "npm-package-json-bin-and-tar-member",
    }


class Engine:
    def __init__(self):
        self.calls = []

    def discover(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return observation()


def test_repeated_acquisition_of_same_artifact_creates_distinct_events(repo):
    checkout, remote = repo
    engine = Engine()
    first = crawl_events.produce_event(checkout, "npm", "sample", discovery_engine=engine,
                                       clock=lambda: 1_796_000_000)
    second = crawl_events.produce_event(checkout, "npm", "sample", discovery_engine=engine,
                                        clock=lambda: 1_796_000_001)

    assert first["status"] == second["status"] == "committed"
    assert first["event_id"] != second["event_id"]
    assert crawl_events.validate_event(first["event"])
    assert len(git(remote, "for-each-ref", "--format=%(refname)", "refs/heads/crawl").splitlines()) == 2
    assert all(call[1]["revalidate"] is True for call in engine.calls)


def test_same_event_ref_race_fails_without_overwrite(repo):
    checkout, remote = repo
    clock = lambda: 1_796_000_000
    first = crawl_events.produce_event(checkout, "npm", "sample", discovery_engine=Engine(),
                                       clock=clock)
    before = git(remote, "rev-parse", "refs/heads/" + first["branch"])
    second = crawl_events.produce_event(checkout, "npm", "sample", discovery_engine=Engine(),
                                        clock=clock)

    assert first["status"] == "committed"
    assert second["status"] == "failed"
    assert git(remote, "rev-parse", "refs/heads/" + first["branch"]) == before


def test_readback_mismatch_is_failed(repo, monkeypatch):
    checkout, remote = repo
    original = crawl_events._remote_head

    def mismatch(repository, remote_name, branch, timeout):
        if branch.startswith("crawl/"):
            return "0" * 40
        return original(repository, remote_name, branch, timeout)

    monkeypatch.setattr(crawl_events, "_remote_head", mismatch)
    result = crawl_events.produce_event(checkout, "npm", "sample", discovery_engine=Engine(),
                                        clock=lambda: 1_796_000_000)
    assert result["status"] == "failed"
    assert result["reason"] == "crawl ref read-back mismatch"
    assert len(git(remote, "for-each-ref", "--format=%(refname)", "refs/heads/crawl").splitlines()) == 1


def test_required_base_is_checked_before_registry_observation(repo):
    checkout, _remote = repo
    tree = git(checkout, "rev-parse", "HEAD^{tree}")
    outside = subprocess.run(
        ["git", "-C", str(checkout), "commit-tree", tree, "-m", "outside base"],
        text=True, capture_output=True, check=True,
    ).stdout.strip()
    git(checkout, "push", "-q", "origin", f"{outside}:refs/heads/outside-base")
    engine = Engine()

    result = crawl_events.produce_event(
        checkout, "npm", "sample", discovery_engine=engine,
        required_base=outside, clock=lambda: 1_796_000_000,
    )

    assert result["status"] == "failed"
    assert "does not descend" in result["reason"]
    assert engine.calls == []


def test_candidate_identity_excludes_check_time_and_commands():
    first = crawl_events.candidate_from_result(observation())
    changed = observation("2026-11-30T00:01:00Z")
    changed["commands"] = [{"command": "other", "entry_point": "bin/other.js"}]
    second = crawl_events.candidate_from_result(changed)
    assert first["candidate_id"] == second["candidate_id"]


@pytest.mark.parametrize("mutation", ["identity", "commands", "evidence"])
def test_event_validation_rejects_cross_field_and_shape_mismatches(mutation):
    event = crawl_events.event_from_result(
        observation(), base_sha="a" * 40, producer_id="test",
        acquired_at="2026-11-30T00:00:01Z")
    event = json.loads(json.dumps(event))
    if mutation == "identity":
        event["package"] = "different"
    elif mutation == "commands":
        event["commands"] = [1]
        event["observation"]["commands"] = [1]
    else:
        event["evidence"]["artifact_digest"] = "sha256:" + "b" * 64
    event["event_id"] = crawl_events.event_id(event)
    with pytest.raises(crawl_events.CrawlEventError):
        crawl_events.validate_event(event)


def test_event_validation_rejects_non_official_url_shape():
    event = crawl_events.event_from_result(
        observation(), base_sha="a" * 40, producer_id="test",
        acquired_at="2026-11-30T00:00:01Z")
    bad = "https://user@registry.npmjs.org/sample/latest#fragment"
    event["evidence"]["metadata_url"] = bad
    event["observation"]["metadata_url"] = bad
    event["event_id"] = crawl_events.event_id(event)
    with pytest.raises(crawl_events.CrawlEventError):
        crawl_events.validate_event(event)
