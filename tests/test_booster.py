"""Local booster: ownership, leases, delta publication (docs/OPERATIONS.md "Local booster")."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from global_executables import booster  # noqa: E402
from global_executables.registry_state import load_state, save_state  # noqa: E402

GOLDEN = ROOT / "internal" / "gocrawl" / "testdata" / "refresh" / "owner-golden.json"
NOW = datetime(2026, 10, 11, 12, 0, tzinfo=timezone.utc)


def test_owner_buckets_and_ranges_match_the_go_golden():
    golden = json.loads(GOLDEN.read_text())
    assert all(booster.owner_bucket(case["name"]) == case["bucket"] for case in golden["cases"])
    for case in golden["ranges"]:
        assert len(booster.parse_ranges(case["text"])) == case["count"], case
    for bad in ("5-2", "256", "a-b", "-3", "0-256"):
        with pytest.raises(ValueError):
            booster.parse_ranges(bad)


def test_ranges_round_trip_and_slices_partition_the_buckets_exactly():
    assert booster.format_ranges(booster.parse_ranges("128-191,0-63,70,64")) == "0-64,70,128-191"
    for count in (1, 2, 3, 5, 7, 256):
        covered: list[int] = []
        for index in range(count):
            covered += sorted(booster.parse_ranges(booster.slice_ranges(index, count)))
        assert sorted(covered) == list(range(256)), "slices neither overlap nor leave a gap"
    names = [f"pkg-{i}" for i in range(5000)]
    mine = set(booster.parse_ranges(booster.slice_ranges(0, 2)))
    shares = sum(booster.owner_bucket(name) in mine for name in names)
    assert 2200 < shares < 2800, "the hash spreads the catalogue evenly"
    assert [booster.owner_bucket(name) for name in names] == [booster.owner_bucket(name) for name in names]


def test_lease_ownership_heartbeat_expiry_and_conflict():
    document = booster.acquire(booster.empty_document(), "laptop", "0-127", NOW, ttl_hours=12)
    assert booster.actions_exclusion(document, NOW + timedelta(hours=11)) == "0-127"
    # The machine went to sleep: after the TTL the range is Actions' again, nobody has to act.
    assert booster.actions_exclusion(document, NOW + timedelta(hours=13)) == ""
    # A heartbeat before the expiry keeps it, and keeps when the lease started.
    renewed = booster.acquire(document, "laptop", "0-127", NOW + timedelta(hours=10), ttl_hours=12)
    assert booster.actions_exclusion(renewed, NOW + timedelta(hours=21)) == "0-127"
    assert renewed["leases"]["laptop"]["started_at"] == NOW.isoformat()
    # An extra machine takes the other half; overlapping a live lease is refused.
    both = booster.acquire(renewed, "desktop", "128-255", NOW + timedelta(hours=10))
    assert booster.actions_exclusion(both, NOW + timedelta(hours=11)) == "0-255"
    with pytest.raises(booster.LeaseConflict):
        booster.acquire(renewed, "intruder", "100-140", NOW + timedelta(hours=11))
    # ...but an expired lease does not block a new owner.
    taken = booster.acquire(document, "intruder", "100-140", NOW + timedelta(hours=13))
    assert booster.actions_exclusion(taken, NOW + timedelta(hours=14)) == "100-140"
    assert booster.actions_exclusion(booster.release(both, "laptop"), NOW + timedelta(hours=11)) == "128-255"
    ancient = booster.acquire(document, "new", "200-210", NOW + timedelta(days=booster.PRUNE_AFTER_DAYS + 1))
    assert "laptop" not in ancient["leases"], "long-dead leases are pruned"
    for bad_id in ("", "../x", "a b"):
        with pytest.raises(ValueError):
            booster.acquire(booster.empty_document(), bad_id, "0-1", NOW)
    assert booster.actions_exclusion({"leases": {"x": {"ranges": "0-9", "heartbeat": "garbage"}}}, NOW) == ""


def source(**overrides):
    entry = {"cursor": 100, "catalog_size": 100, "catalog_complete": True, "feed_cursor": "10",
             "feed_pending": {"f": {"kind": "update"}}, "unavailable": {"gone": "HTTP 404"},
             "failures": {}, "retry_projects": [], "snapshot_generation": 7}
    entry.update(overrides)
    return entry


def test_state_delta_keeps_the_other_writers_packages_and_is_idempotent():
    base = source()
    published = source(unavailable={"gone": "HTTP 404", "by-actions": "HTTP 404"}, feed_cursor="12", snapshot_generation=8)
    # The booster saw two more packages vanish and one come back, retried one, and moved a cursor it does not own.
    local = source(unavailable={"by-booster": "HTTP 404"}, failures={"flaky": "timeout"}, retry_projects=["flaky"],
                   feed_cursor="stale", cursor=3)
    merged, changed = booster.merge_source_delta(published, local, base, scalars=False)
    assert changed
    assert merged["unavailable"] == {"by-actions": "HTTP 404", "by-booster": "HTTP 404"}
    assert merged["failures"] == {"flaky": "timeout"} and merged["retry_projects"] == ["flaky"]
    assert merged["feed_cursor"] == "12" and merged["cursor"] == 100, "a booster never touches cursors or the feed"
    assert merged["snapshot_generation"] == 9
    again, changed_again = booster.merge_source_delta(merged, local, base, scalars=False)
    assert not changed_again and again == merged, "applying the same delta twice changes nothing"
    # The Actions writer takes its own checkpoint scalars as well.
    actions_local = source(feed_cursor="20", snapshot_generation=9, unavailable={"gone": "HTTP 404", "late": "HTTP 404"})
    after_actions, _ = booster.merge_source_delta(merged, actions_local, base, scalars=True)
    assert after_actions["feed_cursor"] == "20"
    assert set(after_actions["unavailable"]) == {"by-actions", "by-booster", "late"}
    # A name the writer removed disappears from the published map, and only that name.
    healed = source(unavailable={})
    cleared, _ = booster.merge_source_delta(after_actions, healed, base, scalars=False)
    assert "gone" not in cleared["unavailable"] and "late" in cleared["unavailable"]


def test_delta_merge_drops_membership_dependent_accounting_without_catalog():
    published = {
        "catalog_size": 3,
        "cursor": 3,
        "unavailable": {"gone": "HTTP 404"},
        "catalog_discovered": 3,
        "catalog_dead": 1,
        "catalog_live": 2,
        "catalog_checked": 2,
        "catalog_resolved": 3,
        "catalog_unresolved": 0,
        "fulfillment": 1.0,
        "catalog_fulfillment_complete": True,
    }
    base = {**published, "unavailable": {"gone": "HTTP 404"}}
    local = {**base, "unavailable": {
        "gone": "HTTP 404",
        "ambiguous": "gave up after 3 attempts: bad archive",
    }}

    merged, changed = booster.merge_source_delta(published, local, base, scalars=False)

    assert changed
    assert merged["catalog_fulfillment_complete"] is False
    for key in (
        "catalog_discovered", "catalog_dead", "catalog_live", "catalog_checked",
        "catalog_resolved", "catalog_unresolved", "fulfillment",
    ):
        assert key not in merged


def row(package, version, command="tool"):
    return json.dumps({"package": package, "version": version, "command": command}, sort_keys=True)


def test_rows_delta_replaces_only_the_packages_the_writer_changed(tmp_path):
    base = tmp_path / "base.jsonl"
    base.write_text("\n".join([row("a", "1"), row("b", "1"), row("c", "1")]) + "\n")
    published = tmp_path / "published.jsonl"  # Actions meanwhile re-read c and found d
    published.write_text("\n".join([row("a", "1"), row("b", "1"), row("c", "2"), row("d", "1")]) + "\n")
    local = tmp_path / "local.jsonl"  # the booster re-read b (new version, second command) and dropped a
    local.write_text("\n".join([row("b", "2"), row("b", "2", "other"), row("c", "1")]) + "\n")
    out = tmp_path / "out.jsonl"
    touched, written = booster.merge_rows_delta(published, local, base, out)
    assert (touched, written) == (2, 2)
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert {(r["package"], r["version"], r["command"]) for r in rows} == {
        ("c", "2", "tool"), ("d", "1", "tool"), ("b", "2", "tool"), ("b", "2", "other")}
    assert "a" not in {r["package"] for r in rows}, "a was dropped by the writer"
    first = out.read_bytes()
    out2 = tmp_path / "out2.jsonl"
    booster.merge_rows_delta(out, local, base, out2)
    assert out2.read_bytes() == first, "the same delta applied twice gives the same bytes"


# --- end to end: two publishers against one bare origin -----------------------------------

GIT = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@example.com",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@example.com",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


class Origin:
    def __init__(self, tmp_path):
        self.root = tmp_path
        self.bare = tmp_path / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", str(self.bare)], check=True, env=GIT_ENV)
        seed = tmp_path / "seed"
        seed.mkdir()
        for args in (("init", "-q", "-b", "artifact-data"), ("commit", "--allow-empty", "-qm", "seed"),
                     ("push", "-q", f"file://{self.bare}", "artifact-data")):
            subprocess.run([*GIT, *args], cwd=seed, check=True, env=GIT_ENV)
        self.work = tmp_path / "work"
        for relative in ("tools/crawl_parallel.sh", "tools/merge_observations.py", "tools/merge_registry_publication.py",
                         "tools/registry_state.py", "tools/transport_shards.py", "tools/booster.py", "tools/cache_handover.py",
                         "src/global_executables/__init__.py", "src/global_executables/registry_state.py",
                         "src/global_executables/booster.py", "src/global_executables/catalog_coverage.py",
                         "src/global_executables/refresh_policy.py",
                         "tools/local_booster.sh"):
            (self.work / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, self.work / relative)
        for args in (("init", "-q", "-b", "main"), ("add", "-A"), ("commit", "-qm", "tools"),
                     ("remote", "add", "origin", f"file://{self.bare}")):
            subprocess.run([*GIT, *args], cwd=self.work, check=True, env=GIT_ENV)

    def writer(self, name, *, booster_mode, base_state, base_rows, source_name="pypi"):
        """A writer's source-local crawl directory seeded with the published base."""
        base = self.root / name
        directory = Path(f"{base}-{source_name}")
        save_state(directory / "data/production/registry-state", {"version": 1, "sources": {source_name: base_state}})
        rows = directory / f"data/production/intermediate/{source_name}.jsonl"
        rows.parent.mkdir(parents=True, exist_ok=True)
        rows.write_text("".join(line + "\n" for line in base_rows))
        shutil.copytree(directory / "data/production/registry-state", directory / ".base/registry-state")
        shutil.copy2(rows, directory / ".base/rows.jsonl")
        environment = {**GIT_ENV, "BASE": str(base), "SOURCES": source_name, "OBSERVATION_SOURCES": " ",
                       "DELTA_SOURCES": source_name, "CONTAINER_RUNTIME": "docker", "BOOSTER": "1" if booster_mode else "0", "PUBLISH_MAX_ATTEMPTS": "6",
                       "BOOSTER_ID": f"{name}-owner", "BOOSTER_RANGES": "0-255",
                       "PUBLISH_LOCK": str(self.root / f"{name}.lock")}
        return directory, environment

    def publish(self, environment):
        return subprocess.run(["bash", "tools/crawl_parallel.sh", "publish"], cwd=self.work, env=environment,
                              capture_output=True, text=True)

    def head(self):
        return subprocess.run(["git", "rev-parse", "artifact-data"], cwd=self.bare, env=GIT_ENV,
                              capture_output=True, text=True).stdout.strip()

    def acquire(self, source, lease_id, ranges="0-255"):
        return subprocess.run(
            [sys.executable, "tools/booster.py", "acquire", "--source", source,
             "--id", lease_id, "--ranges", ranges],
            cwd=self.work, env=GIT_ENV, capture_output=True, text=True,
        )

    def release(self, source, lease_id):
        return subprocess.run(
            [sys.executable, "tools/booster.py", "release", "--source", source,
             "--id", lease_id],
            cwd=self.work, env=GIT_ENV, capture_output=True, text=True,
        )

    def published(self, tmp):
        clone = tmp / "clone"
        shutil.rmtree(clone, ignore_errors=True)
        subprocess.run(["git", "clone", "-q", "-b", "artifact-data", f"file://{self.bare}", str(clone)],
                       check=True, env=GIT_ENV)
        state = load_state(clone / "data/production/registry-state")["sources"]["pypi"]
        rows = subprocess.run([sys.executable, "tools/transport_shards.py", "unpack", "--input-dir",
                               str(clone / "data/production/transport/pypi-observations"), "--output", str(tmp / "rows.jsonl")],
                              cwd=self.work, capture_output=True, text=True)
        assert rows.returncode == 0, rows.stderr
        return clone, state, [json.loads(line) for line in (tmp / "rows.jsonl").read_text().splitlines()]


def rewrite(directory, state_update, rows):
    document = load_state(directory / "data/production/registry-state")
    document["sources"]["pypi"].update(state_update)
    save_state(directory / "data/production/registry-state", document)
    (directory / "data/production/intermediate/pypi.jsonl").write_text("".join(line + "\n" for line in rows))


def test_two_concurrent_publishers_merge_without_losing_either_and_republishing_is_a_no_op(tmp_path):
    origin = Origin(tmp_path)
    initial_rows = [row("a", "1"), row("b", "1")]
    # The first publication: Actions publishes the baseline.
    actions, actions_env = origin.writer("actions", booster_mode=False, base_state=source(), base_rows=[])
    rewrite(actions, {}, initial_rows)
    assert origin.publish(actions_env).returncode == 0
    clone, state, rows = origin.published(tmp_path)
    assert {r["package"] for r in rows} == {"a", "b"} and state["cursor"] == 100
    # Both writers start from that baseline.
    actions, actions_env = origin.writer("actions2", booster_mode=False, base_state=state, base_rows=initial_rows)
    local, booster_env = origin.writer("booster", booster_mode=True, base_state=state, base_rows=initial_rows)
    rewrite(actions, {"feed_cursor": "99", "unavailable": {"gone": "HTTP 404", "x-actions": "HTTP 404"}},
            [row("a", "2"), row("b", "1"), row("feed-pkg", "1")])
    rewrite(local, {"feed_cursor": "stale", "cursor": 5, "unavailable": {"gone": "HTTP 404", "x-booster": "HTTP 404"}},
            [row("a", "1"), row("b", "1"), row("new-1", "1"), row("new-2", "1")])
    results = {}
    threads = [threading.Thread(target=lambda n=n, e=e: results.__setitem__(n, origin.publish(e)))
               for n, e in (("actions", actions_env), ("booster", booster_env))]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert all(result.returncode == 0 for result in results.values()), {k: v.stderr for k, v in results.items()}
    _, state, rows = origin.published(tmp_path)
    assert {(r["package"], r["version"]) for r in rows} == {
        ("a", "2"), ("b", "1"), ("feed-pkg", "1"), ("new-1", "1"), ("new-2", "1")}, "both writers' packages survive"
    assert state["feed_cursor"] == "99" and state["cursor"] == 100, "only Actions moves the feed and the cursors"
    assert set(state["unavailable"]) == {"gone", "x-actions", "x-booster"}
    # Idempotent: publishing the same writers again produces no commit at all.
    head = origin.head()
    for env in (booster_env, actions_env):
        output = origin.publish(env)
        assert output.returncode == 0 and "nothing to publish" in output.stdout, output.stdout + output.stderr
    assert origin.head() == head


def test_lease_held_actions_publish_cannot_roll_back_a_go_booster_advance(tmp_path):
    origin = Origin(tmp_path)
    base = source(
        modules_file="data/production/go-modules.txt",
        cursor=20,
        catalog_size=20,
        catalog_since="2026-09-28T00:00:00Z",
    )
    baseline_rows = [row("module-00", "1")]
    actions, actions_env = origin.writer(
        "go-actions-seed", booster_mode=False, base_state=base,
        base_rows=[], source_name="go",
    )
    catalog = actions / "data/production/go-modules.txt"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text("".join(f"module-{index:02d}\n" for index in range(20)))
    (actions / "data/production/intermediate/go.jsonl").write_text(baseline_rows[0] + "\n")
    assert origin.publish(actions_env).returncode == 0

    # Actions seeds the old snapshot. Before it can publish its reconciliation, the
    # lease holder advances both the checkpoint and the existing Go catalog transport.
    stale_actions, stale_env = origin.writer(
        "go-actions-stale", booster_mode=False, base_state=base,
        base_rows=baseline_rows, source_name="go",
    )
    stale_catalog = stale_actions / "data/production/go-modules.txt"
    stale_catalog.parent.mkdir(parents=True, exist_ok=True)
    stale_catalog.write_text(catalog.read_text())
    booster_state = {
        **base,
        "cursor": 25,
        "catalog_size": 25,
        "catalog_since": "2026-10-08T00:00:00Z",
        "snapshot_generation": 2748,
        "catalog_complete": True,
        "catalog_discovered": 25,
        "catalog_dead": 5,
        "catalog_live": 20,
        "catalog_checked": 10,
        "catalog_resolved": 15,
        "catalog_unresolved": 10,
        "fulfillment": .5,
        "catalog_fulfillment_complete": False,
    }
    local, booster_env = origin.writer(
        "go-booster-advance", booster_mode=True, base_state=base,
        base_rows=baseline_rows, source_name="go",
    )
    acquired = origin.acquire("go", booster_env["BOOSTER_ID"])
    assert acquired.returncode == 0, acquired.stderr
    save_state(local / "data/production/registry-state", {
        "version": 1, "sources": {"go": booster_state},
    })
    booster_catalog = local / "data/production/go-modules.txt"
    booster_catalog.parent.mkdir(parents=True, exist_ok=True)
    # The crawler appends two more names after exporting the state snapshot. Publication
    # must freeze the declared 25-name prefix, not pair a 27-name catalog with that state.
    booster_catalog.write_text("".join(f"module-{index:02d}\n" for index in range(27)))
    (local / "data/production/intermediate/go.jsonl").write_text(
        baseline_rows[0] + "\n" + row("module-24", "1") + "\n"
    )

    advanced = origin.publish(booster_env)
    assert advanced.returncode == 0, advanced.stdout + advanced.stderr
    stale = origin.publish(stale_env)
    assert stale.returncode == 0, stale.stdout + stale.stderr

    clone = tmp_path / "go-race-clone"
    subprocess.run(
        ["git", "clone", "-q", "-b", "artifact-data", f"file://{origin.bare}", str(clone)],
        check=True, env=GIT_ENV,
    )
    published = load_state(clone / "data/production/registry-state")["sources"]["go"]
    assert (published["cursor"], published["catalog_size"], published["catalog_since"]) == (
        25, 25, "2026-10-08T00:00:00Z",
    )
    unpacked_catalog = tmp_path / "published-go-modules.txt"
    subprocess.run(
        [sys.executable, "tools/transport_shards.py", "unpack",
         "--input-dir", str(clone / "data/production/transport/go-modules"),
         "--output", str(unpacked_catalog)],
        cwd=origin.work, check=True,
    )
    assert len(unpacked_catalog.read_text().splitlines()) == 25
    unpacked_rows = tmp_path / "published-go-rows.jsonl"
    subprocess.run(
        [sys.executable, "tools/transport_shards.py", "unpack",
         "--input-dir", str(clone / "data/production/transport/go-observations"),
         "--output", str(unpacked_rows)],
        cwd=origin.work, check=True,
    )
    assert "module-24" in unpacked_rows.read_text()


def test_go_booster_cannot_publish_catalog_after_releasing_its_lease(tmp_path):
    origin = Origin(tmp_path)
    state = source(
        modules_file="data/production/go-modules.txt", cursor=1, catalog_size=1,
        catalog_since="2026-10-08T00:00:00Z",
    )
    local, environment = origin.writer(
        "go-released", booster_mode=True, base_state=state,
        base_rows=[], source_name="go",
    )
    catalog = local / "data/production/go-modules.txt"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text("example.org/module\n")
    acquired = origin.acquire("go", environment["BOOSTER_ID"])
    assert acquired.returncode == 0, acquired.stderr
    released = origin.release("go", environment["BOOSTER_ID"])
    assert released.returncode == 0, released.stderr
    head = origin.head()

    result = origin.publish(environment)

    assert result.returncode != 0
    assert "requires its matching live lease" in result.stderr
    assert origin.head() == head


def test_a_failed_publish_is_retried_with_the_same_delta_after_a_crash(tmp_path):
    origin = Origin(tmp_path)
    local, env = origin.writer("booster", booster_mode=True, base_state=source(), base_rows=[row("a", "1")])
    seed_env = dict(env)
    # Publish the baseline once so the branch has the source.
    actions, actions_env = origin.writer("actions", booster_mode=False, base_state=source(), base_rows=[])
    rewrite(actions, {}, [row("a", "1")])
    assert origin.publish(actions_env).returncode == 0
    rewrite(local, {"unavailable": {"v": "HTTP 404"}}, [row("a", "1"), row("fresh", "3")])
    hook = origin.bare / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    env["PUBLISH_MAX_ATTEMPTS"] = "1"
    before = origin.head()
    failed = origin.publish(env)
    assert failed.returncode != 0 and origin.head() == before
    assert not (local / ".base/rows.jsonl").read_text().count("fresh"), "a failed publish must not advance the base"
    hook.unlink()  # the machine comes back / the network recovers
    ok = origin.publish(seed_env)
    assert ok.returncode == 0 and "published" in ok.stdout.splitlines(), ok.stdout + ok.stderr
    _, state, rows = origin.published(tmp_path)
    assert ("fresh", "3") in {(r["package"], r["version"]) for r in rows} and state["unavailable"] == {"v": "HTTP 404"}
    assert "fresh" in (local / ".base/rows.jsonl").read_text(), "after success the published snapshot is the new base"


def test_booster_publication_throttles_and_forces_the_byte_identical_cache_handover(tmp_path):
    from global_executables.refresh_policy import pack, write_cache

    origin = Origin(tmp_path)
    baseline_rows = [row("a", "1")]
    actions, actions_env = origin.writer("actions", booster_mode=False, base_state=source(), base_rows=[])
    rewrite(actions, {}, baseline_rows)
    assert origin.publish(actions_env).returncode == 0
    _, state, _ = origin.published(tmp_path)

    local, environment = origin.writer("booster", booster_mode=True, base_state=state, base_rows=baseline_rows)
    cache = local / "data/production/cache/pypi.cache.gz"
    write_cache(cache, {"a": pack(10, 1, "1", "c")}, 7)
    first = origin.publish(environment)
    assert first.returncode == 0 and "handover pypi: published (missing)" in first.stdout
    clone, _, _ = origin.published(tmp_path)
    target = clone / "data/production/handover/pypi.cache.gz"
    assert target.read_bytes() == cache.read_bytes(), "the committed handover is the frozen cache byte-for-byte"
    metadata = json.loads((clone / "data/production/handover/pypi.json").read_text())
    assert metadata["entries"] == 1
    assert metadata["extraction_revision"] == 1
    assert metadata["sha256"] == hashlib.sha256(cache.read_bytes()).hexdigest()
    assert isinstance(metadata["published_at"], int)

    head = origin.head()
    write_cache(cache, {"a": pack(11, 2, "1", "c")}, 8)
    fresh = origin.publish(environment)
    assert fresh.returncode == 0 and "handover pypi: skipped (fresh)" in fresh.stdout
    assert origin.head() == head, "a fresh handover does not create another commit"

    forced = origin.publish({**environment, "HANDOVER_FORCE": "1"})
    assert forced.returncode == 0 and "handover pypi: published (forced)" in forced.stdout
    assert origin.head() != head
    forced_head = origin.head()
    equal = origin.publish({**environment, "HANDOVER_FORCE": "1"})
    assert equal.returncode == 0 and "handover pypi: skipped (unchanged)" in equal.stdout
    assert origin.head() == forced_head, "force still does not commit equal deterministic bytes"


def test_go_booster_publishes_handover_and_actions_merges_it_without_taking_its_cursor(tmp_path):
    from global_executables.refresh_policy import pack, read_cache, write_cache

    origin = Origin(tmp_path)
    go_state = source(modules_file="data/production/go-modules.txt", catalog_size=3)
    actions, actions_env = origin.writer(
        "go-actions", booster_mode=False, base_state=go_state, base_rows=[], source_name="go",
    )
    assert origin.publish(actions_env).returncode == 0

    local, environment = origin.writer(
        "go-booster", booster_mode=True, base_state=go_state, base_rows=[], source_name="go",
    )
    acquired = origin.acquire("go", environment["BOOSTER_ID"])
    assert acquired.returncode == 0, acquired.stderr
    catalog = local / "data/production/go-modules.txt"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text("example.org/shared\nexample.org/go-new\nexample.org/actions-only\n")
    cache = local / "data/production/cache/go.cache.gz"
    write_cache(cache, {
        "example.org/shared": pack(11, 1, "1", "c"),
        "example.org/go-new": pack(10, 1, "1", "n"),
    }, 73)
    published = origin.publish(environment)
    assert published.returncode == 0 and "handover go: published (missing)" in published.stdout
    clone = tmp_path / "go-handover-clone"
    subprocess.run(
        ["git", "clone", "-q", "-b", "artifact-data", f"file://{origin.bare}", str(clone)],
        check=True, env=GIT_ENV,
    )
    handover = clone / "data/production/handover/go.cache.gz"
    assert handover.read_bytes() == cache.read_bytes()

    def merge_into(target):
        subprocess.run(
            [sys.executable, "tools/cache_handover.py", "merge", "--source", "go",
             "--base", str(target), "--handover", str(handover)],
            cwd=origin.work, check=True, env=GIT_ENV,
        )

    warm = tmp_path / "warm-go.cache.gz"
    write_cache(warm, {
        "example.org/shared": pack(12, 1, "1", "c"),
        "example.org/actions-only": pack(9, 1, "1", "n"),
    }, 12)
    merge_into(warm)
    checks, cursor, found = read_cache(warm)
    assert found and cursor == 12
    assert set(checks) == {"example.org/shared", "example.org/go-new", "example.org/actions-only"}
    assert checks["example.org/shared"] == pack(12, 1, "1", "c")

    cold = tmp_path / "cold-go.cache.gz"
    merge_into(cold)
    cold_checks, cold_cursor, cold_found = read_cache(cold)
    assert cold_found and cold_cursor == 0 and cold_checks == read_cache(handover)[0]


def test_lease_cli_acquire_conflict_exclusion_expiry_and_release(tmp_path):
    origin = Origin(tmp_path)
    environment = GIT_ENV

    def cli(*args):
        return subprocess.run([sys.executable, "tools/booster.py", *args], cwd=origin.work, env=environment,
                              capture_output=True, text=True)

    assert cli("exclusions", "--source", "pypi", "--ref", "origin/artifact-data").stdout.strip() == ""
    assert cli("acquire", "--source", "pypi", "--id", "laptop", "--ranges", "0-127").returncode == 0
    subprocess.run(["git", "fetch", "-q", "origin", "artifact-data"], cwd=origin.work, check=True, env=GIT_ENV)
    assert cli("exclusions", "--source", "pypi", "--ref", "FETCH_HEAD").stdout.strip() == "0-127"
    clash = cli("acquire", "--source", "pypi", "--id", "other", "--ranges", "64-200")
    assert clash.returncode == 4 and "held by another live lease" in clash.stderr
    assert cli("acquire", "--source", "pypi", "--id", "desktop", "--ranges", "128-255").returncode == 0
    head = subprocess.run(["git", "rev-parse", "artifact-data"], cwd=origin.bare, env=GIT_ENV,
                          capture_output=True, text=True).stdout
    assert cli("renew", "--source", "pypi", "--id", "laptop").returncode == 0, "renew keeps the ranges"
    document = json.loads(subprocess.run(["git", "show", "artifact-data:data/production/booster/pypi.json"],
                                         cwd=origin.bare, env=GIT_ENV,
                                         capture_output=True, text=True).stdout)
    assert document["leases"]["laptop"]["ranges"] == "0-127" and document["leases"]["desktop"]["ranges"] == "128-255"
    assert cli("release", "--source", "pypi", "--id", "laptop").returncode == 0
    subprocess.run(["git", "fetch", "-q", "origin", "artifact-data"], cwd=origin.work, check=True, env=GIT_ENV)
    assert cli("exclusions", "--source", "pypi", "--ref", "FETCH_HEAD").stdout.strip() == "128-255"
    # A lease that is never renewed expires by itself (ttl in the past): Actions owns everything again.
    assert cli("acquire", "--source", "pypi", "--id", "sleepy", "--ranges", "0-9", "--ttl-hours", "0.0000001").returncode == 0
    subprocess.run(["git", "fetch", "-q", "origin", "artifact-data"], cwd=origin.work, check=True, env=GIT_ENV)
    assert "0-9" not in cli("exclusions", "--source", "pypi", "--ref", "FETCH_HEAD").stdout
    assert head != ""


@pytest.mark.parametrize("command", ["acquire", "renew", "release"])
def test_lease_cli_distinguishes_publish_failures_from_conflicts(tmp_path, command):
    origin = Origin(tmp_path)
    result = subprocess.run(
        [sys.executable, "tools/booster.py", command, "--source", "pypi", "--id", "laptop",
         "--remote", "missing-remote", "--attempts", "1"],
        cwd=origin.work, env=GIT_ENV, capture_output=True, text=True,
    )
    assert result.returncode == 6
    assert result.stderr.count("\n") == 1
    assert result.stderr.startswith("lease publish failed: git fetch")
    assert "exited" in result.stderr


def test_lease_cli_formats_a_rejected_push_as_exit_6(tmp_path):
    origin = Origin(tmp_path)
    hook = origin.bare / "hooks/pre-receive"
    hook.write_text("#!/bin/sh\necho rejected-by-test >&2\nexit 1\n")
    hook.chmod(0o755)
    result = subprocess.run(
        [sys.executable, "tools/booster.py", "acquire", "--source", "pypi", "--id", "laptop",
         "--attempts", "1"], cwd=origin.work, env=GIT_ENV, capture_output=True, text=True,
    )
    assert result.returncode == 6
    assert result.stderr.count("\n") == 1
    assert result.stderr.startswith("lease publish failed: git push")
    assert "exited 1:" in result.stderr


@pytest.mark.parametrize(
    ("lease_exit", "message"),
    [
        (4, "the lease was refused: another live booster holds part of 0-255"),
        (6, "could not reach artifact-data (exit 6); will retry"),
    ],
)
def test_local_booster_distinguishes_conflict_from_publish_failure(tmp_path, lease_exit, message):
    origin = Origin(tmp_path)
    fake = origin.work / "tools/booster.py"
    fake.write_text(f"import sys\nsys.exit({lease_exit})\n")
    result = subprocess.run(
        ["bash", "tools/local_booster.sh", "pypi", "run"], cwd=origin.work,
        env={**os.environ, "CONTACT": "t@example.org", "BASE": str(tmp_path / "local")},
        capture_output=True, text=True,
    )
    assert result.returncode == 4
    assert message in result.stderr
    if lease_exit != 4:
        assert "the lease was refused" not in result.stderr


def test_packagist_booster_formats_an_email_contact_as_mailto(tmp_path):
    origin = Origin(tmp_path)
    fake = origin.work / "tools/booster.py"
    fake.write_text(
        "import os, sys\n"
        "print(os.environ.get('GE_USER_AGENT', ''))\n"
        "sys.exit(4)\n"
    )
    result = subprocess.run(
        ["bash", "tools/local_booster.sh", "packagist", "run"],
        cwd=origin.work,
        env={**os.environ, "CONTACT": "me@example.org", "BASE": str(tmp_path / "local")},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 4
    assert "mailto=me@example.org" in result.stdout


def test_registry_refresh_leaves_a_live_boosters_buckets_to_it():
    import yaml
    document = yaml.safe_load((ROOT / ".github/workflows/registry-refresh.yml").read_text())
    steps = next(iter(document["jobs"].values()))["steps"]
    names = [step.get("name", "") for step in steps]
    find = steps[names.index("Find the buckets a local booster owns")]
    refresh = steps[names.index("Refresh one transactional batch")]
    assert names.index("Find the buckets a local booster owns") < names.index("Refresh one transactional batch")
    assert "tools/booster.py exclusions" in find["run"] and "|| true" in find["run"], "a lookup failure means full ownership"
    assert refresh["env"]["EXCLUDE"] == "${{ steps.booster.outputs.exclude }}"
    assert '${EXCLUDE:+--rotation-exclude "${EXCLUDE}"}' in refresh["run"]
    assert "--no-feed" not in refresh["run"], "Actions keeps the feed"


def test_local_booster_script_requires_a_contact_and_documents_every_platform():
    script = ROOT / "tools/local_booster.sh"
    refused = subprocess.run([str(script), "pypi", "run"], capture_output=True, text=True,
                             env={k: v for k, v in os.environ.items() if k != "CONTACT"})
    assert refused.returncode == 2 and "CONTACT" in refused.stderr, "never crawl anonymously"
    assert subprocess.run([str(script), "nuget", "run"], capture_output=True).returncode == 2
    go_unit = subprocess.run([str(script), "go", "unit"], capture_output=True, text=True,
                             env={**os.environ, "CONTACT": "me@example.org"})
    assert go_unit.returncode == 0 and "ge-booster-go" in go_unit.stdout
    unit = subprocess.run([str(script), "pypi", "unit"], capture_output=True, text=True,
                          env={**os.environ, "CONTACT": "me@example.org", "BOOSTER_SLICE": "1/2"})
    assert unit.returncode == 0
    for needle in ("[Service]", "launchd", "@reboot", "Restart=on-failure", "me@example.org"):
        assert needle in unit.stdout
    text = script.read_text()
    assert 'DELTA_SOURCES' in text and "BOOSTER=1" in text, "a booster publishes deltas, never the whole source"
    assert "--no-feed" in text and "--rotation-include" in text and "--max-bytes-per-second" in text
    assert "packagist) catalog=packagist-packages.txt" in text


def test_packagist_booster_rejects_more_than_twenty_static_workers():
    result = subprocess.run(
        [str(ROOT / "tools/local_booster.sh"), "packagist", "unit"],
        capture_output=True,
        text=True,
        env={**os.environ, "CONTACT": "me@example.org", "WORKERS": "21"},
    )
    assert result.returncode == 2
    assert "at most 20" in result.stderr


# --- native mode supervisor: PID tracking, stop ordering, stale PID, double start --------------

import signal  # noqa: E402
import time  # noqa: E402

FAKE_CRAWLER = """#!/usr/bin/env bash
echo "started $$" >> "$EVENTS"
%s
while :; do sleep 0.2; done
"""
POLITE = "trap 'sleep 1; echo crawler-exited >> \"$EVENTS\"; exit 0' TERM"
DEAF = "trap '' TERM"


class Native:
    def __init__(self, tmp_path, crawler_body=POLITE, stop_timeout="20"):
        self.origin = Origin(tmp_path)
        self.tmp = tmp_path
        self.events = tmp_path / "events.log"
        self.events.write_text("")
        self.crawler = tmp_path / "fake-crawler"
        self.crawler.write_text(FAKE_CRAWLER % crawler_body)
        self.crawler.chmod(0o755)
        self.base = tmp_path / "base"
        save_state(self.base / "data/production/registry-state", {"version": 1, "sources": {"pypi": source()}})
        self.dir = Path(f"{self.base}-pypi")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.env = {**GIT_ENV, "BASE": str(self.base), "CONTACT": "t@example.org", "BOOSTER_ID": "box-test",
                    "MODE": "native", "CRAWLER_BIN": str(self.crawler), "EVENTS": str(self.events),
                    "PUBLISH_INTERVAL": "1000", "HEARTBEAT_INTERVAL": "1000", "STOP_TIMEOUT": stop_timeout,
                    "PUBLISH_LOCK": str(tmp_path / "publish.lock"),
                    "PUBLISH_CMD": 'echo publish >> "$EVENTS"'}
        self.procs = []

    def lines(self):
        return self.events.read_text().split("\n")[:-1]

    def run(self, command="run", **extra):
        process = subprocess.Popen(["bash", "tools/local_booster.sh", "pypi", command], cwd=self.origin.work,
                                   env={**self.env, **extra}, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                   start_new_session=True)
        self.procs.append(process)
        return process

    def wait_for(self, predicate, seconds=40):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.1)
        return False

    def lease_document(self):
        shown = subprocess.run(["git", "show", "artifact-data:data/production/booster/pypi.json"], cwd=self.origin.bare,
                               env=GIT_ENV,
                               capture_output=True, text=True)
        return json.loads(shown.stdout) if shown.returncode == 0 else {"leases": {}}

    def crawler_processes(self):
        found = subprocess.run(["pgrep", "-f", str(self.crawler)], capture_output=True, text=True).stdout.split()
        return [pid for pid in found if pid != str(os.getpid())]

    def cleanup(self):
        for process in self.procs:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
        subprocess.run(["pkill", "-KILL", "-f", str(self.crawler)])


@pytest.fixture
def native(tmp_path):
    harness = Native(tmp_path)
    yield harness
    harness.cleanup()


def test_cold_start_creates_the_source_directory_before_recording_the_supervisor(tmp_path):
    harness = Native(tmp_path)
    shutil.rmtree(harness.dir)
    try:
        supervisor = harness.run()
        assert harness.wait_for(lambda: len(harness.lines()) == 1), supervisor.stdout.read()
        assert (harness.dir / "supervisor.pid").is_file()
        os.kill(supervisor.pid, signal.SIGTERM)
        assert supervisor.wait(timeout=60) == 0
    finally:
        harness.cleanup()


def test_a_cold_start_directory_failure_does_not_acquire_a_lease(tmp_path):
    harness = Native(tmp_path)
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory")
    try:
        supervisor = harness.run(BASE=str(blocked / "base"))
        assert supervisor.wait(timeout=30) != 0
        assert harness.lease_document()["leases"] == {}
        assert harness.lines() == []
    finally:
        harness.cleanup()


def test_native_term_stops_the_crawler_first_then_publishes_then_releases_the_lease(native):
    supervisor = native.run()
    assert native.wait_for(lambda: len(native.lines()) == 1), "crawler never started"
    pid = int((native.dir / "booster.pid").read_text())
    assert str(pid) in native.lines()[0], "the PID file names the crawler itself, not a subshell"
    assert native.lease_document()["leases"]["box-test"]["ranges"] == "0-255"
    os.kill(supervisor.pid, signal.SIGTERM)
    assert supervisor.wait(timeout=60) == 0
    # The crawler exits (one second after TERM) BEFORE the final publication.
    assert [line.split()[0] for line in native.lines()] == ["started", "crawler-exited", "publish"], native.lines()
    assert native.lease_document()["leases"] == {}, "the lease is released last"
    assert native.crawler_processes() == [] and not (native.dir / "booster.pid").exists(), "no orphan crawler"
    assert not (native.dir / "supervisor.pid").exists()


def test_a_crawler_that_ignores_term_is_killed_and_nothing_is_published_over_a_live_one(tmp_path):
    harness = Native(tmp_path, crawler_body=DEAF, stop_timeout="2")
    try:
        supervisor = harness.run()
        assert harness.wait_for(lambda: harness.lines())
        os.kill(supervisor.pid, signal.SIGTERM)
        assert supervisor.wait(timeout=60) == 0
        assert harness.lines()[-1] == "publish" and harness.crawler_processes() == [], "KILL after the timeout, then publish"
        assert harness.lease_document()["leases"] == {}
    finally:
        harness.cleanup()


def test_a_stale_or_foreign_pid_file_is_ignored_and_a_second_start_is_refused(native):
    bystander = subprocess.Popen(["sleep", "300"])
    try:
        (native.dir / "booster.pid").write_text("999999\n")
        first = native.run()
        assert native.wait_for(lambda: native.lines()), "a stale PID file must not block the start"
        # A second supervisor for the same directory is refused and starts no second crawler.
        second = native.run()
        assert second.wait(timeout=60) == 3, second.stdout.read()
        assert [line.split()[0] for line in native.lines()] == ["started"]
        os.kill(first.pid, signal.SIGTERM)
        assert first.wait(timeout=60) == 0
        # A PID file naming an unrelated live process is never trusted or killed.
        (native.dir / "booster.pid").write_text(f"{bystander.pid}\n")
        third = native.run()
        assert native.wait_for(lambda: native.lines().count("publish") == 1 and sum(l.startswith("started") for l in native.lines()) == 2)
        os.kill(third.pid, signal.SIGTERM)
        assert third.wait(timeout=60) == 0
        assert bystander.poll() is None, "the unrelated process survived"
    finally:
        bystander.kill()


def test_an_orphan_crawler_without_a_pid_file_blocks_start_and_is_stopped_by_stop(native):
    orphan = subprocess.Popen([str(native.crawler), "crawl", "--source", "pypi", "--rotation-include", "0-255"],
                              cwd=native.dir, env=native.env, start_new_session=True)
    try:
        assert native.wait_for(lambda: native.lines())
        refused = native.run()
        assert refused.wait(timeout=60) == 3 and "already running" in refused.stdout.read()
        stopped = native.run("stop")
        assert stopped.wait(timeout=60) == 0
        assert orphan.wait(timeout=10) == 0 and native.lines()[-1] == "crawler-exited"
    finally:
        if orphan.poll() is None:
            orphan.kill()


def test_heartbeat_only_renewal_commits_nothing_until_the_lease_is_old(tmp_path):
    origin = Origin(tmp_path)
    environment = GIT_ENV

    def cli(*args):
        return subprocess.run([sys.executable, "tools/booster.py", *args, "--source", "pypi", "--id", "m"], cwd=origin.work,
                              env=environment, capture_output=True, text=True)

    assert cli("acquire", "--ranges", "0-255", "--ttl-hours", "18").returncode == 0
    head = origin.head()
    assert cli("renew", "--min-age-hours", "6").returncode == 0
    assert origin.head() == head, "a fresh heartbeat is left alone: no commit"
    time.sleep(0.2)
    assert cli("renew", "--min-age-hours", "0.00001").returncode == 0
    assert origin.head() != head, "an old heartbeat is renewed"
    changed = subprocess.run(["git", "diff", "--name-only", head, origin.head()], cwd=origin.bare, env=GIT_ENV,
                             capture_output=True, text=True).stdout.split()
    assert changed == ["data/production/booster/pypi.json"], "only the lease file, no data blobs"
    document = {"leases": {"m": {"ranges": "0-255", "heartbeat": NOW.isoformat(), "ttl_hours": 18}}}
    assert booster.fresh(document, "m", "0-255", 6, NOW + timedelta(hours=5))
    assert not booster.fresh(document, "m", "0-255", 6, NOW + timedelta(hours=7))
    assert not booster.fresh(document, "m", "0-100", 6, NOW), "other ranges are never fresh"
    assert not booster.fresh(document, "m", "0-255", 6, NOW + timedelta(hours=19)), "an expired lease is not fresh"


def path_without_container_runtimes(tmp_path):
    """A PATH with every system tool except docker and podman (CI runners have both)."""
    bin_dir = tmp_path / "bin-no-runtime"
    bin_dir.mkdir()
    for directory in ("/usr/local/bin", "/usr/bin", "/bin"):
        for tool in Path(directory).iterdir() if Path(directory).is_dir() else []:
            destination = bin_dir / tool.name
            if tool.name in ("docker", "podman") or destination.exists() or destination.is_symlink():
                continue
            destination.symlink_to(tool)
    (bin_dir / "python3").unlink(missing_ok=True)
    (bin_dir / "python3").symlink_to(sys.executable)
    return str(bin_dir)


def test_native_booster_publishes_without_any_container_runtime(tmp_path):
    origin = Origin(tmp_path)
    actions, actions_env = origin.writer("actions", booster_mode=False, base_state=source(), base_rows=[])
    rewrite(actions, {}, [row("a", "1")])
    assert origin.publish(actions_env).returncode == 0
    _, state, _ = origin.published(tmp_path)
    local, env = origin.writer("booster", booster_mode=True, base_state=state, base_rows=[row("a", "1")])
    rewrite(local, {}, [row("a", "1"), row("native", "1")])
    path = path_without_container_runtimes(tmp_path)
    env = {key: value for key, value in env.items() if key != "CONTAINER_RUNTIME"}
    env.update({"PATH": path, "MODE": "native", "BOOSTER_ID": "box-test"})
    assert subprocess.run(["sh", "-c", "command -v docker || command -v podman"], env=env).returncode != 0
    result = subprocess.run(["bash", "tools/local_booster.sh", "pypi", "publish"], cwd=origin.work, env=env,
                            capture_output=True, text=True)
    output = result.stdout + result.stderr
    assert "Podman or Docker is required" not in output and "published" in output, output
    _, _, rows = origin.published(tmp_path)
    assert ("native", "1") in {(r["package"], r["version"]) for r in rows}
    assert "native" in (local / ".base/rows.jsonl").read_text(), "the base advances only after a successful push"
    # Commands that do drive containers still say so instead of failing obscurely.
    status = subprocess.run(["bash", "tools/crawl_parallel.sh", "status"], cwd=origin.work, env={**env, "SOURCES": "pypi"},
                            capture_output=True, text=True)
    assert status.returncode == 1 and "Podman or Docker is required" in status.stderr


def test_coverage_accounts_for_every_catalogue_position():
    catalog = [f"p{i}" for i in range(10)]
    checks = {"p0": "100:1c:1", "p1": "100:2n:1", "p2": "100:0:1", "gone-from-catalog": "100:1n:2"}
    summary = booster.coverage(catalog, checks, {"p3": "HTTP 404"}, {"p4": "timeout"}, ["p5"], rotation_cursor=8)
    assert (summary["has_commands"], summary["no_commands"], summary["unknown_outcome"]) == (1, 1, 1)
    assert (summary["unavailable"], summary["failing"]) == (1, 2)
    assert summary["unaccounted"] == 4 and summary["unaccounted_behind_cursor"] == 2 and summary["unaccounted_ahead_of_cursor"] == 2
    assert (summary["first_unaccounted_index"], summary["last_unaccounted_index"]) == (6, 9)
    accounted = sum(summary[k] for k in ("has_commands", "no_commands", "unknown_outcome", "unavailable", "failing", "unaccounted"))
    assert accounted == len(catalog), "every position falls in exactly one category"
    assert summary["checked_outside_catalog"] == 1


def test_progress_summary_adds_coverage_and_falls_back_for_a_broken_cache(tmp_path):
    from global_executables.refresh_policy import write_cache

    directory = tmp_path / "booster-pypi"
    production = directory / "data/production"
    catalog = production / "pypi-projects.txt"
    catalog.parent.mkdir(parents=True)
    catalog.write_text("".join(f"p{i}\n" for i in range(6)))
    save_state(production / "registry-state", {"version": 1, "sources": {"pypi": {
        "projects_file": "data/production/pypi-projects.txt",
        "unavailable": {"p3": "HTTP 404"},
        "failures": {"p4": "timeout"},
        "retry_projects": ["p4"],
    }}})
    cache = production / "cache/pypi.cache.gz"
    write_cache(cache, {
        "p0": "100:1c:1", "p1": "100:2n:1", "p2": "100:0u:1",
        "outside": "100:1c:1",
    }, 5)
    owners = {"orphans": 2, "duplicates": 3, "catalog_lag": 4}

    progress = booster.progress_summary(directory, "pypi", owners, NOW)

    assert progress == {
        "checked": 4,
        "cache": True,
        "orphans": 2,
        "duplicates": 3,
        "catalog_lag": 4,
        "catalog_size": 6,
        "has_commands": 1,
        "no_commands": 1,
        "unreadable": 1,
        "unavailable": 1,
        "unaccounted": 1,
        "rotation_cursor": 5,
        "checked_outside_catalog": 1,
        "computed_at": NOW.isoformat(),
    }
    command = [
        sys.executable, str(ROOT / "tools/booster.py"), "progress", "--source", "pypi",
        "--dir", str(directory), "--owners-summary", json.dumps(owners), "--now", NOW.isoformat(),
    ]
    completed = subprocess.run(command, check=True, capture_output=True, text=True)
    assert json.loads(completed.stdout) == progress, "progress_json's CLI path emits the same fixed-clock coverage"

    cache.write_bytes(b"not a gzip cache")
    fallback = {"checked": 0, "cache": False, "orphans": 2, "duplicates": 3, "catalog_lag": 4}
    assert booster.progress_summary(directory, "pypi", owners, NOW) == fallback
    completed = subprocess.run(command, check=True, capture_output=True, text=True)
    assert json.loads(completed.stdout) == fallback
    assert fallback == {
        "checked": 0, "cache": False, "orphans": 2, "duplicates": 3, "catalog_lag": 4,
    }
    script = (ROOT / "tools/local_booster.sh").read_text()
    assert 'tools/booster.py" progress' in script
    assert script.count('--progress "$(progress_json)"') == 2, "publication and heartbeat both attach coverage"


def test_go_progress_reads_the_modules_catalog_field(tmp_path):
    from global_executables.refresh_policy import write_cache

    directory = tmp_path / "booster-go"
    production = directory / "data/production"
    catalog = production / "go-modules.txt"
    catalog.parent.mkdir(parents=True)
    catalog.write_text("example.org/cli\nexample.org/library\n")
    save_state(production / "registry-state", {"version": 1, "sources": {"go": {
        "modules_file": "data/production/go-modules.txt",
        "unavailable": {}, "failures": {}, "retry_modules": [],
    }}})
    write_cache(production / "cache/go.cache.gz", {
        "example.org/cli": "100:1c:1", "example.org/library": "100:1n:1",
    }, 2)

    progress = booster.progress_summary(
        directory, "go", {"orphans": 0, "duplicates": 0, "catalog_lag": 0}, NOW,
    )
    assert progress["catalog_size"] == 2
    assert progress["checked"] == 2
    assert progress["has_commands"] == 1 and progress["no_commands"] == 1


def test_go_owners_uses_the_published_prefix_of_the_local_transport_catalog(tmp_path):
    origin = Origin(tmp_path)
    publisher = tmp_path / "go-publisher"
    subprocess.run(["git", "clone", "-q", "-b", "artifact-data", f"file://{origin.bare}", str(publisher)],
                   check=True, env=GIT_ENV)
    module = "example.org/failing"
    announced = "example.org/announced"
    feed_pending = {f"example.org/feed-{index}": {"version": "v1.0.0"} for index in range(1024)}
    feed_pending[announced] = {"version": "v1.0.0"}
    save_state(publisher / "data/production/registry-state", {"version": 1, "sources": {"go": {
        "modules_file": "data/production/go-modules.txt", "catalog_size": 3,
        "failures": {module: "timeout", announced: "timeout"},
        "retry_modules": [module, announced], "feed_pending": feed_pending,
    }}})
    lease = booster.acquire(booster.empty_document(), "go-box", "0-255", datetime.now(timezone.utc))
    booster.write_document(publisher / "data/production/booster/go.json", lease)
    for arguments in (("add", "-f", "data/production"), ("commit", "-qm", "go state"),
                      ("push", "-q", "origin", "artifact-data")):
        subprocess.run([*GIT, *arguments], cwd=publisher, check=True, env=GIT_ENV)
    subprocess.run([*GIT, "fetch", "-q", "origin", "artifact-data"], cwd=origin.work,
                   check=True, env=GIT_ENV)

    directory = tmp_path / "booster-go"
    catalog = directory / "data/production/go-modules.txt"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(f"example.org/first\n{module}\n{announced}\nexample.org/local-tail\n")
    result = subprocess.run(
        [sys.executable, "tools/booster.py", "owners", "--source", "go", "--dir", str(directory),
         "--ref", "origin/artifact-data"], cwd=origin.work, env=GIT_ENV,
        capture_output=True, text=True, check=True,
    )
    report = json.loads(result.stdout)
    assert report["published_catalog_size"] == 3
    assert report["booster_catalog_size"] == 4
    assert report["owners"] == {"actions": 1, "booster:go-box": 1}
    assert report["feed_overlap"] == [announced]
    assert report["orphans"] == 0 and report["duplicates"] == 0


def test_a_crawler_that_quarantined_its_store_is_restarted_and_keeps_the_lease(tmp_path):
    body = POLITE + '\nn=$(cat "$EVENTS.count" 2>/dev/null || echo 0); echo $((n + 1)) > "$EVENTS.count"\n[ "$n" -eq 0 ] && exit 75'
    harness = Native(tmp_path, crawler_body=body)
    harness.env.update({"HEARTBEAT_INTERVAL": "1", "CRASH_CHECK": "1"})
    try:
        supervisor = harness.run()
        assert harness.wait_for(lambda: sum(line.startswith("started") for line in harness.lines()) == 2), harness.lines()
        assert supervisor.poll() is None and harness.lease_document()["leases"]["box-test"]["ranges"] == "0-255"
        os.kill(supervisor.pid, signal.SIGTERM)
        assert supervisor.wait(timeout=60) == 0
        assert harness.lines()[-2:] == ["crawler-exited", "publish"]
    finally:
        harness.cleanup()


def test_a_crash_looping_crawler_hands_the_buckets_back_to_actions(tmp_path):
    harness = Native(tmp_path, crawler_body="exit 1")
    harness.env.update({"HEARTBEAT_INTERVAL": "1", "CRASH_CHECK": "1", "CRASH_LIMIT": "2"})
    try:
        supervisor = harness.run()
        assert supervisor.wait(timeout=90) == 1, supervisor.stdout.read()
        assert sum(line.startswith("started") for line in harness.lines()) == 3, harness.lines()
        assert harness.lines()[-1] == "publish", "the exported (atomic) state is still published"
        assert harness.lease_document()["leases"] == {}, "the lease is released so Actions takes over at once"
    finally:
        harness.cleanup()


def test_abort_stops_without_a_final_publication_and_keeps_the_lease(native):
    supervisor = native.run()
    assert native.wait_for(lambda: len(native.lines()) == 1)
    aborted = native.run("abort")
    assert aborted.wait(timeout=60) == 0 and supervisor.wait(timeout=60) == 0
    assert native.lines() == [native.lines()[0], "crawler-exited"], "no publication"
    assert native.lease_document()["leases"]["box-test"]["ranges"] == "0-255", "the lease is kept"
    assert native.crawler_processes() == [] and not (native.dir / "abort-requested").exists()


ARGUMENTS = POLITE + '\necho "args $*" >> "$EVENTS"'


@pytest.mark.parametrize("verify, expected", [(None, False), ("0", False), ("1", True)])
def test_the_full_store_check_runs_only_when_asked_for(tmp_path, verify, expected):
    """The whole-store check was OOM-killed on a 15 GB machine on every start
    (2026-11-27), so it is opt-in through VERIFY_STORE=1."""
    harness = Native(tmp_path, crawler_body=ARGUMENTS)
    try:
        supervisor = harness.run(**({} if verify is None else {"VERIFY_STORE": verify}))
        assert harness.wait_for(lambda: any(line.startswith("args ") for line in harness.lines()))
        arguments = next(line for line in harness.lines() if line.startswith("args ")).split()
        assert ("--verify-store" in arguments) is expected, arguments
        os.kill(supervisor.pid, signal.SIGTERM)
        assert supervisor.wait(timeout=60) == 0
    finally:
        harness.cleanup()


PROGRESSING = """trap 'echo crawler-exited >> "$EVENTS"; exit 0' TERM
progress=""; previous=""
for argument in "$@"; do [ "$previous" = --progress-file ] && progress="$argument"; previous="$argument"; done
while :; do touch "$progress"; sleep 0.5; done"""


def test_a_stalled_crawler_is_dumped_killed_and_restarted(tmp_path):
    harness = Native(tmp_path)  # the polite fake never touches its progress file
    harness.env.update({"WATCH_INTERVAL": "1", "STALL_TIMEOUT": "3", "STOP_TIMEOUT": "3", "CRASH_LIMIT": "5"})
    try:
        supervisor = harness.run()
        assert harness.wait_for(lambda: sum(line.startswith("started") for line in harness.lines()) >= 2, 60), \
            harness.lines()
        assert harness.lease_document()["leases"]["box-test"]["ranges"] == "0-255", "a stall keeps the lease"
        supervisor.send_signal(signal.SIGTERM)
        output = supervisor.communicate(timeout=60)[0]
        assert "no crawler progress for" in output and "restarting it" in output, output
    finally:
        harness.cleanup()


def test_a_progressing_crawler_is_left_alone(tmp_path):
    harness = Native(tmp_path, crawler_body=PROGRESSING)
    harness.env.update({"WATCH_INTERVAL": "1", "STALL_TIMEOUT": "3"})
    try:
        supervisor = harness.run()
        assert harness.wait_for(lambda: len(harness.lines()) == 1)
        time.sleep(8)
        assert sum(line.startswith("started") for line in harness.lines()) == 1, harness.lines()
        supervisor.send_signal(signal.SIGTERM)
        assert supervisor.wait(timeout=60) == 0
    finally:
        harness.cleanup()


def test_supervisor_syncs_the_pypi_catalog_periodically_without_restarting_the_crawler(tmp_path):
    harness = Native(tmp_path, crawler_body=PROGRESSING)
    publisher = tmp_path / "catalog-publisher"
    subprocess.run(["git", "clone", "-q", "-b", "artifact-data", f"file://{harness.origin.bare}", str(publisher)],
                   check=True, env=GIT_ENV)
    catalog = publisher / "data/production/pypi-projects.txt"
    catalog.parent.mkdir(parents=True, exist_ok=True)
    catalog.write_text("alpha\n", encoding="utf-8")
    for arguments in (("add", str(catalog.relative_to(publisher))), ("commit", "-qm", "seed catalog"),
                      ("push", "-q", "origin", "artifact-data")):
        subprocess.run([*GIT, *arguments], cwd=publisher, check=True, env=GIT_ENV)

    harness.env.update({"WATCH_INTERVAL": "1", "PUBLISH_INTERVAL": "4", "HEARTBEAT_INTERVAL": "1000"})
    local_catalog = harness.dir / "data/production/pypi-projects.txt"
    try:
        supervisor = harness.run()
        assert harness.wait_for(lambda: local_catalog.is_file() and local_catalog.read_text() == "alpha\n")

        subprocess.run([*GIT, "pull", "-q", "--rebase", "origin", "artifact-data"], cwd=publisher,
                       check=True, env=GIT_ENV)
        catalog.write_text("alpha\nbeta\n", encoding="utf-8")
        for arguments in (("add", str(catalog.relative_to(publisher))), ("commit", "-qm", "append catalog"),
                          ("push", "-q", "origin", "artifact-data")):
            subprocess.run([*GIT, *arguments], cwd=publisher, check=True, env=GIT_ENV)

        time.sleep(1.5)
        assert local_catalog.read_text() == "alpha\n", "catalog sync must be throttled, not run every watch tick"
        assert harness.wait_for(lambda: local_catalog.read_text() == "alpha\nbeta\n", seconds=10), \
            "the running supervisor never imported the published tail"
        assert supervisor.poll() is None
        assert sum(line.startswith("started") for line in harness.lines()) == 1, \
            "catalog growth must not restart the crawler"
        supervisor.send_signal(signal.SIGTERM)
        assert supervisor.wait(timeout=60) == 0
    finally:
        harness.cleanup()


def test_stalls_count_towards_the_crash_loop_and_hand_the_lease_back(tmp_path):
    harness = Native(tmp_path)
    harness.env.update({"WATCH_INTERVAL": "1", "STALL_TIMEOUT": "2", "STOP_TIMEOUT": "2", "CRASH_LIMIT": "1"})
    try:
        supervisor = harness.run()
        assert supervisor.wait(timeout=90) == 1, supervisor.stdout.read()
        assert sum(line.startswith("started") for line in harness.lines()) == 2, harness.lines()
        assert harness.lines()[-1] == "publish"
        assert harness.lease_document()["leases"] == {}
    finally:
        harness.cleanup()


def test_an_exited_crawler_is_noticed_within_a_watch_interval_not_a_heartbeat(tmp_path):
    harness = Native(tmp_path, crawler_body="sleep 1; exit 3")
    harness.env.update({"HEARTBEAT_INTERVAL": "3600", "PUBLISH_INTERVAL": "21600", "WATCH_INTERVAL": "1",
                        "CRASH_LIMIT": "10"})
    try:
        supervisor = harness.run()
        assert harness.wait_for(lambda: sum(line.startswith("started") for line in harness.lines()) >= 2, 30)
        supervisor.send_signal(signal.SIGTERM)
        supervisor.wait(timeout=60)
    finally:
        harness.cleanup()


def test_attempt_counts_merge_by_maximum_so_neither_writer_undoes_the_other():
    from global_executables.booster import merge_source_delta
    published = {"failure_attempts": {"a": 2, "b": 1}, "failures": {"a": "x", "b": "y"}}
    base = {"failure_attempts": {"a": 1, "b": 1}, "failures": {"a": "x", "b": "y"}}
    local = {"failure_attempts": {"a": 1, "b": 2, "c": 1}, "failures": {"a": "x2", "b": "y", "c": "z"}}
    base["failure_attempts"]["a"] = 0  # this writer saw "a" change (0 -> 1) since its base
    merged, changed = merge_source_delta(published, local, base, scalars=False)
    assert changed
    assert merged["failure_attempts"] == {"a": 2, "b": 2, "c": 1}, "the higher count wins; new entries arrive"
    # A package that succeeded locally (removed from the map) is still removed.
    merged, _ = merge_source_delta(merged, {"failure_attempts": {"b": 2, "c": 1}}, {"failure_attempts": {"a": 1, "b": 2, "c": 1}},
                                   scalars=False)
    assert merged["failure_attempts"] == {"b": 2, "c": 1}
    # Nothing changed locally: nothing is rewritten.
    same, changed = merge_source_delta(merged, {"failure_attempts": {"b": 2, "c": 1}}, {"failure_attempts": {"b": 2, "c": 1}},
                                      scalars=False)
    assert not changed and same == merged


def test_the_unreadable_outcome_round_trips_and_is_counted():
    from global_executables import refresh_policy
    value = refresh_policy.pack(20000, 0, "2.0", refresh_policy.UNREADABLE)
    assert refresh_policy.unpack_full(value) == (20000, 0, "2.0", "u")
    assert refresh_policy.outcome_summary({"x": value, "y": refresh_policy.pack(1, 0, "1", "n")}) == \
        {"no_commands": 1, "has_commands": 0, "unknown": 0, "unreadable": 1}
    assert refresh_policy.outcome_summary({"y": refresh_policy.pack(1, 0, "1", "n")}) == \
        {"no_commands": 1, "has_commands": 0, "unknown": 0}, "reports without one stay as they were"


# --- orphaned failures (Refs #64) -----------------------------------------------------------

def test_a_newer_result_clears_a_failure_the_writer_never_had_in_its_base():
    # The booster read sapilm and clickhouse-connect after Actions recorded their failures,
    # but its base never had those entries, so the key-by-key delta alone kept them.
    published = {"failures": {"sapilm": "unexpected end of JSON input", "clickhouse-connect": "too big",
                              "other": "kept"},
                 "failure_attempts": {"sapilm": 1, "clickhouse-connect": 2, "other": 1},
                 "retry_projects": ["sapilm", "other", "clickhouse-connect"],
                 "unavailable": {"revived": "gave up", "dead": "gave up"}}
    local = {"failures": {}, "failure_attempts": {}, "retry_projects": [], "unavailable": {}}
    merged, changed = booster.merge_source_delta(published, local, dict(local), scalars=False,
                                                 resolved={"sapilm", "clickhouse-connect", "revived"},
                                                 succeeded={"sapilm", "clickhouse-connect", "revived"})
    assert changed
    assert merged["failures"] == {"other": "kept"}
    assert merged["failure_attempts"] == {"other": 1}
    assert merged["retry_projects"] == ["other"]
    assert merged["unavailable"] == {"dead": "gave up"}


def test_a_resolved_package_that_still_fails_locally_keeps_its_entries():
    published = {"failures": {"a": "old"}, "retry_projects": ["a"], "unavailable": {"b": "x"}}
    local = {"failures": {"a": "old"}, "retry_projects": ["a"], "unavailable": {"b": "x"}}
    merged, changed = booster.merge_source_delta(published, local, dict(local), scalars=False,
                                                 resolved={"a", "b"}, succeeded={"a", "b"})
    assert not changed and merged == published


def test_an_unavailable_entry_clears_its_failure_in_the_published_state():
    # artifact-data 1ba333fff: wagtail-gardentronic was a 404 and also a booster timeout.
    published = {"failures": {"wagtail-gardentronic": "context deadline exceeded", "sapilm": "eof"},
                 "failure_attempts": {"wagtail-gardentronic": 1, "sapilm": 1},
                 "retry_projects": ["sapilm", "wagtail-gardentronic"],
                 "unavailable": {"wagtail-gardentronic": "HTTP 404: Not Found"}}
    local = {"failures": {}, "failure_attempts": {}, "retry_projects": [], "unavailable": {}}
    merged, changed = booster.merge_source_delta(published, local, dict(local), scalars=False)
    assert changed
    assert merged["failures"] == {"sapilm": "eof"}
    assert merged["failure_attempts"] == {"sapilm": 1}
    assert merged["retry_projects"] == ["sapilm"]
    assert merged["unavailable"] == {"wagtail-gardentronic": "HTTP 404: Not Found"}
    # Already consistent: nothing changes, so nothing is published.
    again, changed = booster.merge_source_delta(merged, local, dict(local), scalars=False)
    assert not changed and again == merged


def test_settled_since_counts_newer_checks_and_new_unavailable_entries():
    base_checks = {"same": "20700:1n:1.0", "older": "20700:0n:1.0"}
    local_checks = {"same": "20700:1n:1.0", "older": "20743:0n:1.1", "fresh": "20743:0c:2.0", "dead": "20743:0u:3.0"}
    resolved, succeeded = booster.settled_since(local_checks, base_checks, {"unavailable": {"gaveup": "x"}}, {})
    assert resolved == {"older", "fresh", "dead", "gaveup"}
    assert succeeded == {"older", "fresh"}
    # Without a base cache (first publish after an upgrade) every local result resolves
    # its failure once, but nothing clears a published unavailable entry.
    resolved, succeeded = booster.settled_since(local_checks, None, {"unavailable": {"gaveup": "x"}},
                                                {"unavailable": {"gaveup": "x"}})
    assert resolved == {"same", "older", "fresh", "dead", "gaveup"}
    assert succeeded == set()


def _bucketed(predicate, count=1, prefix="pkg"):
    found, index = [], 0
    while len(found) < count:
        name = f"{prefix}{index}"
        if predicate(booster.owner_bucket(name)):
            found.append(name)
        index += 1
    return found


def test_every_published_failure_has_exactly_one_owner():
    now = datetime(2026, 10, 17, tzinfo=timezone.utc)
    lease = {"leases": {"box-owen": {"ranges": "0-127", "heartbeat": now.isoformat(), "ttl_hours": 12}}}
    in_booster, in_actions = _bucketed(lambda b: b < 128, 3), _bucketed(lambda b: b >= 128, 1)
    feed_born = _bucketed(lambda b: b < 128, 1, prefix="libcuopt-")[0]
    catalog = set(in_booster) | set(in_actions)
    entry = {"failures": {name: "x" for name in [*in_booster, *in_actions, feed_born]},
             "retry_projects": [*in_booster[:2], *in_actions, feed_born],
             "feed_pending": {in_booster[1]: {"kind": "add"}}}
    report = booster.failure_owners(entry, lease, catalog, now=now)
    # in_booster[2] is failing but not queued: nobody retries it.
    assert report["orphans"] == 1 and list(report["orphaned"]) == [in_booster[2]]
    assert report["duplicates"] == 0
    assert report["owners"] == {"actions": 3, "booster:box-owen": 1}  # feed-born + announced + its bucket
    assert report["feed_overlap"] == [in_booster[1]]
    # A published name that has not reached the booster catalogue yet is reported as lag,
    # not as a fatal ownership violation: the supervisor's periodic sync closes this gap.
    report = booster.failure_owners(entry, lease, catalog, booster_catalog=catalog - {in_booster[0]}, now=now)
    assert report["orphans"] == 1 and report["catalog_lag"] == 1 and list(report["lagging"]) == [in_booster[0]]
    assert in_booster[0] not in report["orphaned"]
    # An expired lease hands everything to Actions.
    expired = {"leases": {"box-owen": {"ranges": "0-127", "heartbeat": (now - timedelta(hours=13)).isoformat(),
                                       "ttl_hours": 12}}}
    report = booster.failure_owners(entry, expired, catalog, now=now)
    assert report["owners"] == {"actions": 4} and report["orphans"] == 1


def test_booster_catalog_sync_accepts_only_a_strict_append(tmp_path):
    local = tmp_path / "local.txt"
    published = tmp_path / "published.txt"
    local.write_text("a\nb\n", encoding="utf-8")
    published.write_text("a\nb\nc\n", encoding="utf-8")

    result = booster.sync_catalog_append(local, published)

    assert result.appended == 1 and result.reason == "appended"
    assert local.read_text(encoding="utf-8") == "a\nb\nc\n"

    published.write_text("a\nchanged\nc\nd\n", encoding="utf-8")
    result = booster.sync_catalog_append(local, published)
    assert result.appended == 0 and result.reason == "not-strict-append"
    assert local.read_text(encoding="utf-8") == "a\nb\nc\n"


def test_booster_catalog_sync_leaves_equal_catalog_untouched(tmp_path):
    local = tmp_path / "local.txt"
    published = tmp_path / "published.txt"
    local.write_text("a\n", encoding="utf-8")
    published.write_text("a\n", encoding="utf-8")
    before = local.stat().st_mtime_ns

    result = booster.sync_catalog_append(local, published)

    assert result.appended == 0 and result.reason == "unchanged"
    assert local.stat().st_mtime_ns == before
