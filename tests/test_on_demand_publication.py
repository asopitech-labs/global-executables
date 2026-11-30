"""Verified live observations persist, refresh, withdraw, and reconcile by source."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from global_executables.model import write_jsonl
from global_executables.on_demand import (
    PROJECTION,
    StaleObservationError,
    claim_id,
    fold_crawl_events,
    persist_observation,
    reconcile_indexed,
)
from global_executables.crawl_events import EVENT_ROOT, event_from_result
from global_executables.pipeline import RebuildPolicy, load_canonical, rebuild

ROOT = Path(__file__).parents[1]


def observation(*, checked_at="2026-10-21T00:00:00Z", commands=None,
                outcome="verified_entry_point", version="1.0"):
    commands = [{"command": "sample", "entry_point": "bin/sample.js"}] if commands is None else commands
    return {
        "contract_version": "package-discovery-v1",
        "outcome": outcome,
        "ecosystem": "npm",
        "package": "sample-package",
        "canonical_package": "sample-package",
        "requested_version": None,
        "requested_command": None,
        "target": {},
        "commands": commands,
        "unresolved": [] if commands else ["release declares no installed commands"],
        "checked_at": checked_at,
        "publication_status": "not_indexed",
        "verification_complete": True,
        "version": version,
        "metadata_url": f"https://registry.npmjs.org/sample-package/{version}",
        "artifact_url": f"https://registry.npmjs.org/sample-package/-/sample-package-{version}.tgz",
        "artifact_digest": "sha256:" + "a" * 64,
        "verification_method": "npm-package-json-bin-and-tar-member",
        "cache": {"status": "miss", "age_seconds": 0},
    }


def policy():
    return RebuildPolicy(replace_sources=frozenset({"on-demand"}))


def git(directory: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(directory), *args], text=True,
                          capture_output=True, check=True).stdout.strip()


def init_artifact(root: Path) -> None:
    root.mkdir(exist_ok=True)
    git(root, "init", "-q")
    git(root, "config", "user.name", "Tester")
    git(root, "config", "user.email", "test@example.invalid")
    (root / "README.md").write_text("seed\n")
    git(root, "add", "README.md")
    git(root, "commit", "-qm", "seed")


def merge_event(root: Path, value: dict, acquired_at: str, base: str | None = None):
    main = git(root, "branch", "--show-current") or "master"
    base = base or git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", "--detach", base)
    event = event_from_result(value, base_sha=base, producer_id="test",
                              acquired_at=acquired_at)
    path = root / EVENT_ROOT / f'{event["event_id"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(event, sort_keys=True) + "\n")
    git(root, "add", str(path.relative_to(root)))
    git(root, "commit", "-qm", "crawl event")
    tip = git(root, "rev-parse", "HEAD")
    git(root, "checkout", "-q", main)
    git(root, "merge", "--no-ff", "-qm", "merge crawl event", tip)
    return event, tip


def test_persist_writes_append_only_event_current_claim_and_projection(tmp_path):
    result = persist_observation(tmp_path, observation())
    identifier = claim_id("npm", "sample-package")
    claim_path = tmp_path / "data/production/on-demand/claims" / f"{identifier[:32]}.json"
    claim = json.loads(claim_path.read_text())
    rows = [json.loads(line) for line in (tmp_path / PROJECTION).read_text().splitlines()]

    assert result["changed"] is True
    assert claim["publication"] == {"status": "queued_for_refresh", "snapshot": None}
    assert claim["status"] == "active"
    assert rows[0]["source"] == "on-demand"
    assert rows[0]["claim_id"] == identifier
    assert rows[0]["provenance"][0]["event_digest"] == claim["event_digest"]
    assert (tmp_path / "data/production/on-demand/events"
            / f'{claim["event_digest"][:32]}.json').is_file()


def test_duplicate_is_idempotent_and_older_result_cannot_rewind(tmp_path):
    current = observation(checked_at="2026-10-21T02:00:00Z")
    first = persist_observation(tmp_path, current)
    second = persist_observation(tmp_path, current)
    assert first["changed"] is True and second["changed"] is False

    with pytest.raises(StaleObservationError):
        persist_observation(tmp_path, observation(checked_at="2026-10-21T01:00:00Z", version="0.9"))


def test_exact_version_observation_cannot_replace_current_release(tmp_path):
    exact = observation()
    exact["requested_version"] = "1.0"

    with pytest.raises(ValueError, match="registry-selected current release"):
        persist_observation(tmp_path, exact)


def test_verified_observation_flows_to_dictionary_and_readback_marks_indexed(tmp_path):
    artifact = tmp_path / "artifact"
    dictionary = tmp_path / "dictionary"
    persisted = persist_observation(artifact, observation())
    rebuild(dictionary, [artifact / PROJECTION], "2026-10-21", {"on-demand": "partial"}, policy=policy())

    record = load_canonical(dictionary)["sample"]
    provider = record["providers"][0]
    assert provider["source"] == "on-demand"
    assert provider["claim_id"] == persisted["claim"]["claim_id"]
    assert reconcile_indexed(artifact, dictionary) == {"indexed": 1, "queued": 0, "unchanged": 0}
    claim = json.loads(next((artifact / "data/production/on-demand/claims").glob("*.json")).read_text())
    assert claim["publication"] == {"status": "indexed", "snapshot": "2026-10-21"}


def test_failed_readback_is_queued(tmp_path):
    artifact = tmp_path / "artifact"
    dictionary = tmp_path / "dictionary"
    persist_observation(artifact, observation())
    empty = tmp_path / "empty.jsonl"
    empty.write_text("")
    dictionary.mkdir()
    rebuild(dictionary, [empty], "2026-10-21", "partial")

    assert reconcile_indexed(artifact, dictionary) == {"indexed": 0, "queued": 0, "unchanged": 1}
    claim = json.loads(next((artifact / "data/production/on-demand/claims").glob("*.json")).read_text())
    assert claim["publication"]["status"] == "queued_for_refresh"


def test_authoritative_withdrawal_removes_only_on_demand_source(tmp_path):
    artifact = tmp_path / "artifact"
    dictionary = tmp_path / "dictionary"
    persist_observation(artifact, observation())
    crawler = tmp_path / "npm.jsonl"
    write_jsonl([{
        "command": "sample", "ecosystem": "npm", "package": "other-package", "version": "3",
        "repository": None, "source": "npm-registry", "confidence": "direct",
    }], crawler)
    rebuild(dictionary, [crawler, artifact / PROJECTION], "2026-10-21",
            {"npm": "partial", "on-demand": "partial"}, policy=policy())

    withdrawn = observation(checked_at="2026-10-22T00:00:00Z", commands=[],
                            outcome="unverified", version="2.0")
    persist_observation(artifact, withdrawn)
    assert (artifact / PROJECTION).read_text() == ""
    rebuild(dictionary, [crawler, artifact / PROJECTION], "2026-10-22",
            {"npm": "partial", "on-demand": "partial"}, policy=policy())

    providers = load_canonical(dictionary)["sample"]["providers"]
    assert [provider["source"] for provider in providers] == ["npm-registry"]
    assert reconcile_indexed(artifact, dictionary)["indexed"] == 1
    events = list((artifact / "data/production/on-demand/events").glob("**/*.json"))
    assert len(events) == 2


def test_withdrawal_of_sole_source_is_an_authorized_source_owned_shrink(tmp_path):
    artifact = tmp_path / "artifact"
    dictionary = tmp_path / "dictionary"
    persist_observation(artifact, observation())
    rebuild(dictionary, [artifact / PROJECTION], "2026-10-21", "partial", policy=policy())
    persist_observation(artifact, observation(checked_at="2026-10-22T00:00:00Z", commands=[],
                                              outcome="not_published", version=None))

    rebuild(dictionary, [artifact / PROJECTION], "2026-10-22", "partial", policy=policy())

    assert load_canonical(dictionary) == {}


def test_withdrawn_claim_can_reappear_with_new_verified_evidence(tmp_path):
    artifact = tmp_path / "artifact"
    persist_observation(artifact, observation())
    persist_observation(artifact, observation(
        checked_at="2026-10-22T00:00:00Z", commands=[], outcome="unverified", version="2.0"))
    result = persist_observation(artifact, observation(
        checked_at="2026-10-23T00:00:00Z", version="2.1"))

    rows = [json.loads(line) for line in (artifact / PROJECTION).read_text().splitlines()]
    assert result["claim"]["status"] == "active"
    assert rows[0]["version"] == "2.1"
    assert len(list((artifact / "data/production/on-demand/events").glob("*.json"))) == 3


def test_crawl_fold_uses_producer_outcome_not_user_candidate(tmp_path):
    artifact = tmp_path / "artifact"
    init_artifact(artifact)
    absent = observation(commands=[], outcome="not_published", version=None)
    absent["artifact_url"] = None
    absent["artifact_digest"] = None
    merge_event(artifact, absent, "2026-11-30T00:00:01Z")

    counts = fold_crawl_events(artifact)
    claim = json.loads(next((artifact / "data/production/on-demand/claims").glob("*.json")).read_text())
    assert counts["withdrawn"] == 1
    assert claim["status"] == "withdrawn"
    assert (artifact / PROJECTION).read_text() == ""


def test_fold_proven_command_absence_withdraws_only_on_demand_provider(tmp_path):
    artifact = tmp_path / "artifact"
    dictionary = tmp_path / "dictionary"
    init_artifact(artifact)
    persist_observation(artifact, observation(version="1.0"))
    git(artifact, "add", "data/production/on-demand")
    git(artifact, "commit", "-qm", "legacy provider")
    absent = observation(checked_at="2026-11-30T01:00:00Z", commands=[],
                         outcome="unverified", version="2.0")
    merge_event(artifact, absent, "2026-11-30T01:00:00Z")
    fold_crawl_events(artifact)

    crawler = tmp_path / "npm.jsonl"
    write_jsonl([{
        "command": "sample", "ecosystem": "npm", "package": "other-package", "version": "3",
        "repository": None, "source": "npm-registry", "confidence": "direct",
    }], crawler)
    rebuild(dictionary, [crawler, artifact / PROJECTION], "2026-11-30",
            {"npm": "partial", "on-demand": "partial"}, policy=policy())
    providers = load_canonical(dictionary)["sample"]["providers"]
    assert [provider["source"] for provider in providers] == ["npm-registry"]


def test_temporary_event_does_not_withdraw_and_causal_time_does_not_rewind(tmp_path):
    artifact = tmp_path / "artifact"
    init_artifact(artifact)
    first, _ = merge_event(artifact, observation(version="1.0"), "2026-11-30T02:00:00Z")
    newer = observation(checked_at="2026-11-30T01:00:00Z", version="2.0")
    second, _ = merge_event(artifact, newer, "2026-11-30T01:00:00Z")
    temporary = observation(checked_at="2026-11-30T03:00:00Z", commands=[],
                            outcome="temporarily_unavailable", version=None)
    temporary["verification_complete"] = False
    temporary["artifact_url"] = None
    temporary["artifact_digest"] = None
    merge_event(artifact, temporary, "2026-11-30T03:00:00Z")

    fold_crawl_events(artifact)
    claim = json.loads(next((artifact / "data/production/on-demand/claims").glob("*.json")).read_text())
    assert claim["status"] == "active"
    assert claim["release_version"] == "2.0"
    assert claim["event_digest"] == second["event_id"]
    assert claim["event_digest"] != first["event_id"]


def test_concurrent_latest_keeps_legacy_provider_and_marks_unresolved(tmp_path):
    artifact = tmp_path / "artifact"
    init_artifact(artifact)
    persist_observation(artifact, observation(version="0.9"))
    git(artifact, "add", "data/production/on-demand")
    git(artifact, "commit", "-qm", "legacy provider")
    common_base = git(artifact, "rev-parse", "HEAD")
    first = observation(version="1.0")
    first["artifact_digest"] = "sha256:" + "b" * 64
    merge_event(artifact, first, "2026-11-30T01:00:00Z", common_base)
    second = observation(version="2.0")
    second["commands"] = [{"command": "sample2", "entry_point": "bin/sample2.js"}]
    second["artifact_digest"] = "sha256:" + "c" * 64
    merge_event(artifact, second, "2026-11-30T02:00:00Z", common_base)

    counts = fold_crawl_events(artifact)
    claim = json.loads(next((artifact / "data/production/on-demand/claims").glob("*.json")).read_text())
    rows = [json.loads(line) for line in (artifact / PROJECTION).read_text().splitlines()]
    assert counts["unresolved"] == 1
    assert claim["release_version"] == "0.9"
    assert claim["resolution"]["status"] == "unresolved"
    assert [row["command"] for row in rows] == ["sample"]


def test_legacy_provider_survives_when_no_crawl_event_exists(tmp_path):
    persist_observation(tmp_path, observation(version="0.9"))
    before = (tmp_path / PROJECTION).read_text()
    counts = fold_crawl_events(tmp_path)
    assert counts["legacy_preserved"] == 1
    assert (tmp_path / PROJECTION).read_text() == before


def test_unmerged_event_file_cannot_change_projection(tmp_path):
    artifact = tmp_path / "artifact"
    init_artifact(artifact)
    base = git(artifact, "rev-parse", "HEAD")
    event = event_from_result(observation(), base_sha=base, producer_id="test",
                              acquired_at="2026-11-30T00:00:01Z")
    path = artifact / EVENT_ROOT / f'{event["event_id"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(event, sort_keys=True) + "\n")

    counts = fold_crawl_events(artifact)
    assert counts == {"active": 0, "withdrawn": 0, "unresolved": 0,
                      "legacy_preserved": 0}
    assert not (artifact / "data/production/on-demand/claims").exists()


def test_committed_producer_branch_event_cannot_change_projection_before_merge(tmp_path):
    artifact = tmp_path / "artifact"
    init_artifact(artifact)
    base = git(artifact, "rev-parse", "HEAD")
    event = event_from_result(observation(), base_sha=base, producer_id="test",
                              acquired_at="2026-11-30T00:00:01Z")
    path = artifact / EVENT_ROOT / f'{event["event_id"]}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(event, sort_keys=True) + "\n")
    git(artifact, "add", str(path.relative_to(artifact)))
    git(artifact, "commit", "-qm", "unmerged producer event")

    counts = fold_crawl_events(artifact)
    assert counts["active"] == 0
    assert not (artifact / "data/production/on-demand/claims").exists()


def test_withdrawal_preserves_same_command_from_other_on_demand_package(tmp_path):
    artifact = tmp_path / "artifact"
    init_artifact(artifact)
    persist_observation(artifact, observation(version="1.0"))
    other = observation(version="1.0")
    other.update({
        "package": "other-package", "canonical_package": "other-package",
        "metadata_url": "https://registry.npmjs.org/other-package/1.0",
        "artifact_url": "https://registry.npmjs.org/other-package/-/other-package-1.0.tgz",
        "artifact_digest": "sha256:" + "b" * 64,
    })
    persist_observation(artifact, other)
    git(artifact, "add", "data/production/on-demand")
    git(artifact, "commit", "-qm", "two legacy providers")
    absent = observation(commands=[], outcome="not_published", version=None)
    absent["artifact_url"] = None
    absent["artifact_digest"] = None
    merge_event(artifact, absent, "2026-11-30T01:00:00Z")

    fold_crawl_events(artifact)
    rows = [json.loads(line) for line in (artifact / PROJECTION).read_text().splitlines()]
    assert [(row["command"], row["package"]) for row in rows] == [
        ("sample", "other-package")]


@pytest.mark.parametrize("variant", ["exact", "target"])
def test_exact_and_target_specific_events_do_not_replace_neutral_projection(tmp_path, variant):
    artifact = tmp_path / "artifact"
    init_artifact(artifact)
    value = observation(version="1.0")
    if variant == "exact":
        value["requested_version"] = "1.0"
    else:
        value["target"] = {"platform_tag": "manylinux_2_17_x86_64"}
    merge_event(artifact, value, "2026-11-30T01:00:00Z")

    counts = fold_crawl_events(artifact)
    assert counts["active"] == 0
    assert not (artifact / "data/production/on-demand/claims").exists()


def test_workflows_keep_artifact_and_dictionary_publication_separate():
    acquisition = (ROOT / ".github/workflows/on-demand-discovery.yml").read_text(encoding="utf-8")
    refresh = (ROOT / ".github/workflows/refresh.yml").read_text(encoding="utf-8")

    assert "tools/git_intake_runner_smoke.py" in acquisition
    assert "GLOBAL_EXECUTABLES_INTAKE_REPOSITORY" in acquisition
    assert "- .github/workflows/on-demand-discovery.yml" in acquisition
    assert "- src/global_executables/git_intake_collector.py" in acquisition
    assert "github.event_name == 'push' && 'global-executables'" in acquisition
    assert "HEAD:artifact-data" not in acquisition
    assert "gh workflow run git-intake-collector.yml" in acquisition
    assert "--replace-source on-demand" in refresh
    assert "reconcile-discovery" in refresh
    assert "--dictionary-root /tmp/dictionary-publish" in refresh
