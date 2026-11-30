"""Source-generic conformance checks for independently crawled registries."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from global_executables import work_ledger
from global_executables.booster import owner_bucket


SOURCES = ["npm-registry", "pypi", "rubygems", "packagist"]
NOW = datetime(2026, 10, 21, tzinfo=timezone.utc)
COMMIT = "b" * 40


def _names_in_bucket(count: int) -> list[str]:
    groups: dict[int, list[str]] = {}
    candidate = 0
    while True:
        name = f"catalog-name-{candidate}"
        bucket = owner_bucket(name)
        groups.setdefault(bucket, []).append(name)
        if len(groups[bucket]) == count:
            return groups[bucket]
        candidate += 1


def _distinct_bucket_names(count: int) -> list[str]:
    names: dict[int, str] = {}
    candidate = 0
    while len(names) < count:
        name = f"distinct-name-{candidate}"
        names.setdefault(owner_bucket(name), name)
        candidate += 1
    return list(names.values())


def _initialized(tmp_path, source: str, names: list[str], digest_character: str = "a") -> dict:
    catalog_path = tmp_path / f"{source}-{digest_character}.txt"
    catalog_path.write_text("\n".join(names) + "\n", encoding="utf-8")
    sizes, positions = work_ledger.catalogue_counts(catalog_path)
    return work_ledger.ensure_catalog(
        work_ledger.empty_document(source),
        source,
        {
            "digest": "sha256:" + digest_character * 64,
            "size": len(names),
            "snapshot": "2026-10-21",
            "source": "fixture",
        },
        sizes,
        positions,
    )


@pytest.mark.parametrize("source", SOURCES)
def test_each_adopted_source_has_identical_reservation_semantics(tmp_path, source):
    document = _initialized(tmp_path, source, _distinct_bucket_names(2))
    document, first = work_ledger.claim(document, "first", now=NOW)
    document = work_ledger.heartbeat(document, "first", now=NOW + timedelta(minutes=5))
    document, second = work_ledger.claim(document, "second", now=NOW)

    assert set(first["units"]).isdisjoint(second["units"])
    assert work_ledger.status(document, NOW)["live_reservations"]["first"][
        "heartbeat"
    ] == "2026-10-21T00:05:00Z"

    names = _names_in_bucket(3)
    takeover = _initialized(tmp_path, source, names)
    takeover, original = work_ledger.claim(
        takeover, "original", ttl_hours=1, now=NOW,
    )
    unit = original["units"][0]
    takeover = work_ledger.checkpoint(
        takeover, "original", unit, 1, failures=0, complete=False,
        result_commit=COMMIT, now=NOW,
    )
    takeover, _ = work_ledger.claim(takeover, "original", ttl_hours=1, now=NOW)
    with pytest.raises(ValueError, match="monotonically"):
        work_ledger.checkpoint(
            takeover, "original", unit, 0, failures=0, complete=False,
            result_commit=COMMIT, now=NOW,
        )
    takeover, replacement = work_ledger.claim(
        takeover, "replacement", now=NOW + timedelta(hours=2),
    )
    assert replacement["units"] == [unit]
    with pytest.raises(work_ledger.LedgerConflict):
        work_ledger.checkpoint(
            takeover, "original", unit, 2, failures=0, complete=False,
            result_commit=COMMIT, now=NOW + timedelta(hours=2),
        )

    completion = _initialized(tmp_path, source, _names_in_bucket(1))
    completion, reservation = work_ledger.claim(completion, "finisher", now=NOW)
    completion_unit = reservation["units"][0]
    with pytest.raises(ValueError, match="full Git object ID"):
        work_ledger.checkpoint(
            completion, "finisher", completion_unit, 1, failures=0,
            complete=True, result_commit="invalid", now=NOW,
        )
    with pytest.raises(ValueError, match="completed unit"):
        work_ledger.checkpoint(
            completion, "finisher", completion_unit, 0, failures=0,
            complete=True, result_commit=COMMIT, now=NOW,
        )
    with pytest.raises(ValueError, match="no retryable failures"):
        work_ledger.checkpoint(
            completion, "finisher", completion_unit, 1, failures=1,
            complete=True, result_commit=COMMIT, now=NOW,
        )
    completion = work_ledger.checkpoint(
        completion, "finisher", completion_unit, 1, failures=0,
        complete=True, result_commit=COMMIT, now=NOW,
    )
    assert completion["units"][completion_unit]["status"] == "completed"
    assert completion["units"][completion_unit]["result_commit"] == COMMIT

    before = {key: value["position"] for key, value in takeover["units"].items()}
    sizes = {key: value["size"] for key, value in takeover["units"].items()}
    sizes[unit] += 1
    rolled = work_ledger.ensure_catalog(
        takeover,
        source,
        {
            "digest": "sha256:" + "c" * 64,
            "size": sum(sizes.values()),
            "snapshot": "2026-10-22",
            "source": "fixture",
        },
        sizes,
        {key: 0 for key in sizes},
    )
    assert all(rolled["units"][key]["position"] >= position for key, position in before.items())
