"""Migration from legacy booster leases into the Git work ledger."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from global_executables import work_ledger
from global_executables.booster import owner_bucket


NOW = datetime(2026, 10, 21, tzinfo=timezone.utc)
DIGEST = "sha256:" + "a" * 64


def _names_in_one_bucket(count: int) -> list[str]:
    groups: dict[int, list[str]] = {}
    candidate = 0
    while True:
        name = f"package-{candidate}"
        bucket = owner_bucket(name)
        groups.setdefault(bucket, []).append(name)
        if len(groups[bucket]) == count:
            return groups[bucket]
        candidate += 1


def _initialized() -> dict:
    sizes = {work_ledger.unit_id(bucket): 0 for bucket in range(256)}
    for bucket in range(5):
        sizes[work_ledger.unit_id(bucket)] = 1
    return work_ledger.ensure_catalog(
        work_ledger.empty_document("pypi"),
        "pypi",
        {"digest": DIGEST, "size": 5, "snapshot": "2026-10-21", "source": "fixture"},
        sizes,
        {unit: 0 for unit in sizes},
    )


def _lease(ranges: str, heartbeat: datetime = NOW) -> dict:
    return {
        "ranges": ranges,
        "heartbeat": heartbeat.isoformat(),
        "ttl_hours": 12.0,
        "started_at": "2026-10-20T18:00:00+09:00",
    }


def test_checked_positions_stop_at_the_first_gap_in_each_unit(tmp_path):
    same_unit = _names_in_one_bucket(4)
    other = next(
        f"other-{index}" for index in range(10_000)
        if owner_bucket(f"other-{index}") != owner_bucket(same_unit[0])
    )
    catalog = tmp_path / "catalog.txt"
    catalog.write_text(
        "\n".join([same_unit[0], other, same_unit[1], same_unit[2], same_unit[3]]) + "\n",
        encoding="utf-8",
    )

    positions = work_ledger.checked_prefix_positions(
        catalog, {same_unit[0], same_unit[1], same_unit[3], other},
    )

    assert set(positions) == {work_ledger.unit_id(bucket) for bucket in range(256)}
    assert positions[work_ledger.unit_id(owner_bucket(same_unit[0]))] == 2
    assert positions[work_ledger.unit_id(owner_bucket(other))] == 1
    assert sum(positions.values()) == 3


def test_migration_reserves_only_live_unfinished_unheld_units_and_preserves_state():
    document = _initialized()
    document["units"]["00"].update({"position": 1, "status": "completed"})
    document["reservations"]["ledger-worker"] = {
        "units": ["01"],
        "catalog_digest": DIGEST,
        "heartbeat": "2026-10-21T00:00:00Z",
        "ttl_hours": 12.0,
        "started_at": "2026-10-20T00:00:00Z",
    }
    before_units = deepcopy(document["units"])
    before_history = deepcopy(document["history"])
    before_existing = deepcopy(document["reservations"]["ledger-worker"])
    leases = {
        "version": 1,
        "leases": {
            "booster": _lease("0-3"),
            "expired": _lease("4", heartbeat=NOW - timedelta(days=1)),
        },
    }

    migrated = work_ledger.migrate_booster_leases(document, leases, now=NOW)

    assert migrated["reservations"]["booster"] == {
        "units": ["02", "03"],
        "catalog_digest": DIGEST,
        "heartbeat": "2026-10-21T00:00:00Z",
        "ttl_hours": 12.0,
        "started_at": "2026-10-20T09:00:00Z",
    }
    assert "expired" not in migrated["reservations"]
    assert migrated["reservations"]["ledger-worker"] == before_existing
    assert migrated["units"] == before_units
    assert migrated["history"] == before_history


def test_migration_does_not_steal_units_from_any_live_ledger_generation():
    document = _initialized()
    document["reservations"]["older-generation"] = {
        "units": ["02"],
        "catalog_digest": "sha256:" + "b" * 64,
        "heartbeat": "2026-10-21T00:00:00Z",
        "ttl_hours": 12.0,
        "started_at": "2026-10-20T00:00:00Z",
    }

    migrated = work_ledger.migrate_booster_leases(
        document, {"version": 1, "leases": {"booster": _lease("2-3")}}, now=NOW,
    )

    assert migrated["reservations"]["booster"]["units"] == ["03"]
    assert migrated["reservations"]["older-generation"]["units"] == ["02"]


def test_migrating_twice_keeps_the_same_reservation():
    leases = {"version": 1, "leases": {"booster": _lease("2-3")}}
    once = work_ledger.migrate_booster_leases(_initialized(), leases, now=NOW)

    twice = work_ledger.migrate_booster_leases(once, leases, now=NOW)

    assert twice == once
    assert twice["reservations"]["booster"] is once["reservations"]["booster"]


def test_migration_requires_a_catalog_generation():
    with pytest.raises(ValueError, match="no catalog"):
        work_ledger.migrate_booster_leases(
            work_ledger.empty_document("pypi"),
            {"version": 1, "leases": {"booster": _lease("0")}},
            now=NOW,
        )
