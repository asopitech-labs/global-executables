"""Coordinator-free work reservations persisted in Git history.

Every worker reads the same ledger, chooses an unfinished unit, and attempts to push its
reservation. A push race is retried against the new head by the CLI. No process assigns
work: Git is only the compare-and-swap log for reservations, checkpoints, and evidence.
"""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .booster import BUCKETS, is_live, owner_bucket, parse_ranges

VERSION = 1
DEFAULT_TTL_HOURS = 12.0
PRUNE_AFTER_DAYS = 30
LEDGER_PATH = "data/production/work-ledger/{source}.json"
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40,64}\Z")


class LedgerConflict(RuntimeError):
    """A stale worker attempted to change work now owned by somebody else."""


class NoWork(RuntimeError):
    """The current catalogue generation has no unreserved unfinished unit."""


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _time(value: Any) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _stamp(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def unit_id(bucket: int) -> str:
    if not 0 <= bucket < BUCKETS:
        raise ValueError(f"unit must be within 0-{BUCKETS - 1}")
    return f"{bucket:02x}"


def catalogue_counts(path: Path, prefix: int = 0) -> tuple[dict[str, int], dict[str, int]]:
    """Return total and already-processed package counts for every hash bucket."""
    totals = {unit_id(bucket): 0 for bucket in range(BUCKETS)}
    positions = dict(totals)
    with path.open(encoding="utf-8") as stream:
        for index, raw in enumerate(stream):
            name = raw.rstrip("\r\n")
            if not name:
                raise ValueError(f"empty package name at catalogue index {index}")
            key = unit_id(owner_bucket(name))
            totals[key] += 1
            if index < prefix:
                positions[key] += 1
    return totals, positions


def checked_prefix_positions(path: Path, checked: set[str]) -> dict[str, int]:
    """Return each unit's longest catalogue prefix present in ``checked``."""
    positions = {unit_id(bucket): 0 for bucket in range(BUCKETS)}
    blocked: set[str] = set()
    with path.open(encoding="utf-8") as stream:
        for index, raw in enumerate(stream):
            name = raw.rstrip("\r\n")
            if not name:
                raise ValueError(f"empty package name at catalogue index {index}")
            key = unit_id(owner_bucket(name))
            if key in blocked:
                continue
            if name in checked:
                positions[key] += 1
            else:
                blocked.add(key)
    return positions


def empty_document(source: str) -> dict[str, Any]:
    if not _ID.fullmatch(source):
        raise ValueError("source must use 1-128 letters, digits, '.', '_' or '-'")
    return {"version": VERSION, "source": source, "catalog": None, "units": {},
            "reservations": {}, "history": [], "audit": []}


def _live(reservation: Any, now: datetime) -> bool:
    if not isinstance(reservation, dict):
        return False
    beat = _time(reservation.get("heartbeat"))
    try:
        ttl = float(reservation.get("ttl_hours", DEFAULT_TTL_HOURS))
    except (TypeError, ValueError):
        return False
    return beat is not None and now - beat < timedelta(hours=ttl)


def _validate_catalog(catalog: dict[str, Any]) -> None:
    if not _DIGEST.fullmatch(str(catalog.get("digest", ""))):
        raise ValueError("catalog digest must be sha256:<64 lowercase hex characters>")
    if type(catalog.get("size")) is not int or catalog["size"] < 0:
        raise ValueError("catalog size must be a non-negative integer")


def ensure_catalog(document: dict[str, Any], source: str, catalog: dict[str, Any],
                   sizes: dict[str, int], initial: dict[str, int]) -> dict[str, Any]:
    """Initialize or roll the ledger to a reproducible catalogue generation."""
    if document.get("version") != VERSION or document.get("source") != source:
        raise ValueError("ledger version or source does not match this operation")
    _validate_catalog(catalog)
    if set(sizes) != {unit_id(bucket) for bucket in range(BUCKETS)}:
        raise ValueError("catalogue sizes must describe all 256 units")
    if sum(sizes.values()) != catalog["size"]:
        raise ValueError("unit sizes do not add up to catalog size")
    current = document.get("catalog")
    if isinstance(current, dict) and current.get("digest") == catalog["digest"]:
        if any(document.get("units", {}).get(key, {}).get("size") != size
               for key, size in sizes.items()):
            raise ValueError("ledger unit sizes differ from the same catalog digest")
        return document

    previous_units = document.get("units", {}) if isinstance(document.get("units"), dict) else {}
    units: dict[str, dict[str, Any]] = {}
    for key, size in sorted(sizes.items()):
        old = previous_units.get(key, {})
        old_position = old.get("position", 0)
        seed_position = initial.get(key, 0)
        position = min(size, max(old_position if isinstance(old_position, int) else 0,
                                 seed_position if isinstance(seed_position, int) else 0))
        attested_unchanged = (
            isinstance(old, dict) and old.get("status") == "completed"
            and old.get("size") == size and old.get("position") == size
            and isinstance(old.get("attestation"), dict)
        )
        if attested_unchanged:
            units[key] = dict(old)
        else:
            # A legacy cursor can seed position == size, but it cannot authenticate who
            # produced that result. Keep it claimable so a worker can add an attestation
            # without repeating already-accounted requests.
            status = "empty" if size == 0 else "available"
            units[key] = {"size": size, "position": position, "status": status,
                          "failures": 0, "attempts": 0}
    history = list(document.get("history", [])) if isinstance(document.get("history"), list) else []
    if isinstance(current, dict):
        history.append({"catalog": current, "completed_units": sum(
            entry.get("status") == "completed" for entry in previous_units.values()
            if isinstance(entry, dict))})
    updated = {"version": VERSION, "source": source, "catalog": dict(catalog),
               "units": units, "reservations": {}, "history": history[-20:],
               "audit": list(document.get("audit", []))
               if isinstance(document.get("audit"), list) else []}
    if isinstance(document.get("updated_at"), str):
        updated["updated_at"] = document["updated_at"]
    return updated


def migrate_booster_leases(document: dict[str, Any], lease_document: dict[str, Any], *,
                           now: datetime | None = None) -> dict[str, Any]:
    """Add live legacy booster leases as reservations without disturbing ledger state."""
    now = now or now_utc()
    catalog = document.get("catalog")
    if not isinstance(catalog, dict):
        raise ValueError("ledger has no catalog generation")
    reservations = dict(document.get("reservations", {}))
    units = document.get("units", {})
    leases = lease_document.get("leases", {})
    if not isinstance(leases, dict):
        return document

    held = {
        unit
        for reservation in reservations.values()
        if _live(reservation, now)
        for unit in reservation.get("units", [])
    }
    changed = False
    for actor, lease in sorted(leases.items()):
        if actor in reservations or not is_live(lease, now):
            continue
        try:
            buckets = parse_ranges(str(lease.get("ranges", "")))
        except (AttributeError, ValueError):
            continue
        selected = [
            key for key in (unit_id(bucket) for bucket in sorted(buckets))
            if key in units
            and isinstance(units[key], dict)
            and units[key].get("status") != "completed"
            and key not in held
        ]
        if not selected:
            continue
        heartbeat = _time(lease.get("heartbeat"))
        started_at = _time(lease.get("started_at"))
        if heartbeat is None or started_at is None:
            raise ValueError(f"live booster lease {actor!r} has invalid timestamps")
        ttl_hours = float(lease.get("ttl_hours", DEFAULT_TTL_HOURS))
        reservations[actor] = {
            "units": selected,
            "catalog_digest": catalog["digest"],
            "heartbeat": _stamp(heartbeat),
            "ttl_hours": ttl_hours,
            "started_at": _stamp(started_at),
        }
        held.update(selected)
        changed = True
    return {**document, "reservations": reservations} if changed else document


def _prune(document: dict[str, Any], now: datetime) -> dict[str, Any]:
    reservations = document.get("reservations", {})
    cutoff = now - timedelta(days=PRUNE_AFTER_DAYS)
    kept = {actor: value for actor, value in reservations.items()
            if isinstance(value, dict) and (_time(value.get("heartbeat")) or now) > cutoff}
    return {**document, "reservations": kept}


def claim(document: dict[str, Any], actor: str, *, count: int = 1,
          ttl_hours: float = DEFAULT_TTL_HOURS, now: datetime | None = None,
          signature: str | None = None) -> tuple[dict[str, Any], dict[str, Any]]:
    """Reserve unfinished units without a coordinator; return the updated ledger and lease."""
    now = now or now_utc()
    if not _ID.fullmatch(actor):
        raise ValueError("actor must use 1-128 letters, digits, '.', '_' or '-'")
    if count < 1 or count > BUCKETS:
        raise ValueError(f"count must be within 1-{BUCKETS}")
    if not 0 < ttl_hours <= 168:
        raise ValueError("ttl_hours must be greater than zero and at most 168")
    document = _prune(document, now)
    catalog = document.get("catalog")
    if not isinstance(catalog, dict):
        raise ValueError("ledger has no catalog generation")
    reservations = dict(document.get("reservations", {}))
    existing = reservations.get(actor)
    if _live(existing, now) and existing.get("catalog_digest") == catalog.get("digest"):
        if signature is not None and existing.get("signature") != signature:
            existing = {**existing, "signature": signature}
            reservations[actor] = existing
            document = {**document, "reservations": reservations, "updated_at": _stamp(now)}
        return document, existing
    held = {unit for owner, reservation in reservations.items() if owner != actor and _live(reservation, now)
            and reservation.get("catalog_digest") == catalog.get("digest")
            for unit in reservation.get("units", [])}
    units = document.get("units", {})
    available = [key for key, value in sorted(units.items())
                 if isinstance(value, dict) and value.get("status") == "available" and key not in held]
    if not available:
        raise NoWork("no unreserved unfinished work remains for this catalog generation")
    start = int.from_bytes(hashlib.sha256(actor.encode()).digest()[:4], "big") % len(available)
    ordered = available[start:] + available[:start]
    selected = ordered[:count]
    reservation = {"units": selected, "catalog_digest": catalog["digest"],
                   "heartbeat": _stamp(now), "ttl_hours": ttl_hours,
                   "started_at": _stamp(now)}
    if signature is not None:
        reservation["signature"] = signature
    reservations[actor] = reservation
    updated = {**document, "reservations": reservations, "updated_at": _stamp(now)}
    return updated, reservation


def heartbeat(document: dict[str, Any], actor: str, now: datetime | None = None) -> dict[str, Any]:
    now = now or now_utc()
    reservations = dict(document.get("reservations", {}))
    reservation = reservations.get(actor)
    if not _live(reservation, now):
        raise LedgerConflict(f"actor {actor!r} has no live reservation")
    reservations[actor] = {**reservation, "heartbeat": _stamp(now)}
    return {**document, "reservations": reservations, "updated_at": _stamp(now)}


def release(document: dict[str, Any], actor: str, *, signature: str | None = None,
            now: datetime | None = None) -> dict[str, Any]:
    now = now or now_utc()
    reservation = document.get("reservations", {}).get(actor)
    if not isinstance(reservation, dict):
        return document
    reservations = {key: value for key, value in document.get("reservations", {}).items()
                    if key != actor}
    record = {"kind": "release", "actor": actor, "source": document.get("source"),
              "catalog_digest": reservation.get("catalog_digest"),
              "units": list(reservation.get("units", [])), "timestamp": _stamp(now)}
    if signature is not None:
        record["signature"] = signature
    audit = list(document.get("audit", [])) if isinstance(document.get("audit"), list) else []
    audit.append(record)
    return {**document, "reservations": reservations, "audit": audit,
            "updated_at": _stamp(now)}


def checkpoint(document: dict[str, Any], actor: str, unit: str, position: int, *,
               failures: int, complete: bool, result_commit: str,
               now: datetime | None = None,
               attestation: dict[str, Any] | None = None) -> dict[str, Any]:
    """Advance one reserved unit after its crawl result is durable on the same Git branch."""
    now = now or now_utc()
    if not _COMMIT.fullmatch(result_commit):
        raise ValueError("result_commit must be a full Git object ID")
    reservations = dict(document.get("reservations", {}))
    reservation = reservations.get(actor)
    catalog = document.get("catalog", {})
    if (not _live(reservation, now) or reservation.get("catalog_digest") != catalog.get("digest")
            or unit not in reservation.get("units", [])):
        raise LedgerConflict(f"actor {actor!r} does not hold unit {unit}")
    units = {key: dict(value) for key, value in document.get("units", {}).items()}
    current = units.get(unit)
    if current is None:
        raise ValueError(f"unknown unit {unit}")
    if not current["position"] <= position <= current["size"]:
        raise ValueError("checkpoint position must advance monotonically within the unit")
    if failures < 0:
        raise ValueError("failure count cannot be negative")
    if complete and (position != current["size"] or failures):
        raise ValueError("a completed unit must reach its end with no retryable failures")
    if attestation is not None and not isinstance(attestation, dict):
        raise ValueError("attestation must be an object")
    current.update({"position": position, "failures": failures,
                    "status": "completed" if complete else "available",
                    "attempts": int(current.get("attempts", 0)) + 1,
                    "updated_at": _stamp(now), "actor": actor,
                    "result_commit": result_commit,
                    "catalog_digest": catalog.get("digest")})
    if attestation is not None:
        current["attestation"] = dict(attestation)
    units[unit] = current
    remaining = [item for item in reservation["units"] if item != unit]
    if remaining:
        reservations[actor] = {**reservation, "units": remaining, "heartbeat": _stamp(now)}
    else:
        reservations.pop(actor, None)
    return {**document, "units": units, "reservations": reservations,
            "updated_at": _stamp(now)}


def status(document: dict[str, Any], now: datetime | None = None) -> dict[str, Any]:
    now = now or now_utc()
    units = document.get("units", {})
    live = {actor: reservation for actor, reservation in document.get("reservations", {}).items()
            if _live(reservation, now)}
    return {"version": document.get("version"), "source": document.get("source"),
            "catalog": document.get("catalog"), "units": len(units),
            "completed_units": sum(value.get("status") == "completed" for value in units.values()),
            "remaining_packages": sum(max(0, value.get("size", 0) - value.get("position", 0))
                                      for value in units.values()),
            "retryable_failures": sum(value.get("failures", 0) for value in units.values()),
            "live_reservations": live}
