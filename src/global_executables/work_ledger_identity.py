"""Offline OpenSSH identities and attestations for the Git work ledger."""
from __future__ import annotations

import json
import platform
import re
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import __version__

NAMESPACE = "global-executables-work-ledger-v1"
REGISTRY_VERSION = 1
REGISTRY_PATH = "data/production/work-ledger/actors.json"

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}\Z")
_COMMIT = re.compile(r"[0-9a-f]{40,64}\Z")
_FINGERPRINT = re.compile(r"SHA256:[A-Za-z0-9+/]+={0,2}\Z")


def format_timestamp(value: datetime) -> str:
    """Return a canonical RFC3339 UTC timestamp."""
    if value.tzinfo is None:
        raise ValueError("timestamp must be timezone-aware")
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def parse_timestamp(value: Any, *, field: str = "timestamp") -> datetime:
    """Parse an RFC3339 timestamp and require it to denote UTC."""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be an RFC3339 UTC string")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"{field} must be an RFC3339 UTC string") from error
    if parsed.tzinfo is None or parsed.utcoffset() != timezone.utc.utcoffset(parsed):
        raise ValueError(f"{field} must be an RFC3339 UTC string")
    return parsed.astimezone(timezone.utc)


def canonical_json(payload: dict[str, Any]) -> bytes:
    """Encode a signed payload without insignificant JSON whitespace."""
    _validate_base_payload(payload)
    try:
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
        )
    except (TypeError, ValueError) as error:
        raise ValueError(f"payload must contain canonical JSON values: {error}") from error
    return encoded.encode("utf-8")


def _validate_base_payload(payload: Any) -> None:
    if not isinstance(payload, dict):
        raise ValueError("signed payload must be an object")
    if payload.get("kind") not in {"claim", "release", "checkpoint"}:
        raise ValueError("payload kind must be claim, release, or checkpoint")
    for field in ("actor", "source"):
        if not _ID.fullmatch(str(payload.get(field, ""))):
            raise ValueError(f"payload {field} is invalid")
    if not _DIGEST.fullmatch(str(payload.get("catalog_digest", ""))):
        raise ValueError("payload catalog_digest is invalid")
    parse_timestamp(payload.get("timestamp"), field="payload timestamp")


def _timestamp(value: str | datetime) -> str:
    if isinstance(value, datetime):
        return format_timestamp(value)
    parse_timestamp(value)
    return value


def claim_payload(*, actor: str, source: str, catalog_digest: str, units: list[str],
                  ttl_hours: float, timestamp: str | datetime) -> dict[str, Any]:
    payload = {
        "kind": "claim", "actor": actor, "source": source,
        "catalog_digest": catalog_digest, "timestamp": _timestamp(timestamp),
        "units": list(units), "ttl_hours": ttl_hours,
    }
    canonical_json(payload)
    return payload


def release_payload(*, actor: str, source: str, catalog_digest: str, units: list[str],
                    timestamp: str | datetime) -> dict[str, Any]:
    payload = {
        "kind": "release", "actor": actor, "source": source,
        "catalog_digest": catalog_digest, "timestamp": _timestamp(timestamp),
        "units": list(units),
    }
    canonical_json(payload)
    return payload


def checkpoint_payload(*, actor: str, source: str, unit: str, catalog_digest: str,
                       result_commit: str, final_position: int, request_policy: str,
                       execution_environment: dict[str, str], timestamp: str | datetime,
                       tool_version: str = __version__) -> dict[str, Any]:
    if not isinstance(unit, str) or not unit:
        raise ValueError("checkpoint unit must be a non-empty string")
    if not _COMMIT.fullmatch(result_commit):
        raise ValueError("checkpoint result_commit must be a full Git object ID")
    if type(final_position) is not int or final_position < 0:
        raise ValueError("checkpoint final_position must be a non-negative integer")
    if not isinstance(tool_version, str) or not tool_version:
        raise ValueError("checkpoint tool_version must be a non-empty string")
    if not isinstance(request_policy, str) or not request_policy:
        raise ValueError("checkpoint request_policy must be a non-empty string")
    if (not isinstance(execution_environment, dict) or not execution_environment
            or any(not isinstance(key, str) or not isinstance(value, str)
                   for key, value in execution_environment.items())):
        raise ValueError(
            "checkpoint execution_environment must be a non-empty string dictionary"
        )
    payload = {
        "kind": "checkpoint", "actor": actor, "source": source,
        "catalog_digest": catalog_digest, "timestamp": _timestamp(timestamp),
        "unit": unit, "result_commit": result_commit, "final_position": final_position,
        "tool_version": tool_version, "request_policy": request_policy,
        "execution_environment": dict(execution_environment),
    }
    canonical_json(payload)
    return payload


def execution_environment() -> dict[str, str]:
    return {"python": platform.python_version(), "platform": platform.platform()}


def public_key_fingerprint(public_key: str) -> str:
    """Compute the OpenSSH SHA256 fingerprint for one public-key line."""
    if not isinstance(public_key, str) or "\n" in public_key or "\r" in public_key:
        raise ValueError("public_key must be one OpenSSH public-key line")
    with tempfile.TemporaryDirectory(prefix="ge-ledger-key-") as directory:
        path = Path(directory) / "actor.pub"
        path.write_text(public_key.strip() + "\n", encoding="utf-8")
        try:
            result = subprocess.run(
                ["ssh-keygen", "-lf", str(path)], check=False, capture_output=True, text=True,
            )
        except OSError as error:
            raise ValueError(f"cannot run ssh-keygen: {error}") from error
    if result.returncode != 0:
        raise ValueError(f"public_key is not accepted by ssh-keygen: {result.stderr.strip()}")
    fields = result.stdout.split()
    if len(fields) < 2 or not _FINGERPRINT.fullmatch(fields[1]):
        raise ValueError("ssh-keygen did not return a SHA256 public-key fingerprint")
    return fields[1]


def validate_registry(value: Any) -> dict[str, Any]:
    """Validate public actor metadata, including every declared fingerprint."""
    if not isinstance(value, dict) or value.get("version") != REGISTRY_VERSION:
        raise ValueError(f"actor registry version must be {REGISTRY_VERSION}")
    actors = value.get("actors")
    if not isinstance(actors, dict):
        raise ValueError("actor registry actors must be an object")
    fingerprints: dict[str, str] = {}
    for actor, entry in actors.items():
        if not isinstance(actor, str) or not _ID.fullmatch(actor):
            raise ValueError(f"actor registry id {actor!r} is invalid")
        keys = entry.get("keys") if isinstance(entry, dict) else None
        if not isinstance(keys, list) or not keys:
            raise ValueError(f"actor {actor!r} must have a non-empty keys list")
        for index, key in enumerate(keys):
            label = f"actor {actor!r} key {index}"
            if not isinstance(key, dict):
                raise ValueError(f"{label} must be an object")
            public_key = key.get("public_key")
            declared = key.get("fingerprint")
            if not isinstance(declared, str) or not _FINGERPRINT.fullmatch(declared):
                raise ValueError(f"{label} fingerprint is invalid")
            actual = public_key_fingerprint(public_key)
            if actual != declared:
                raise ValueError(f"{label} fingerprint does not match public_key")
            previous = fingerprints.setdefault(declared, actor)
            if previous != actor:
                raise ValueError(f"fingerprint {declared} is registered to multiple actors")
            not_before = parse_timestamp(key.get("not_before"), field=f"{label} not_before")
            not_after = parse_timestamp(key.get("not_after"), field=f"{label} not_after")
            if not_before >= not_after:
                raise ValueError(f"{label} validity window is empty")
            for optional in ("revoked_at", "compromised_from"):
                if key.get(optional) is not None:
                    parse_timestamp(key[optional], field=f"{label} {optional}")
    return value


def load_registry(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot load actor registry {path}: {error}") from error
    return validate_registry(value)


def _valid_keys(registry: dict[str, Any], actor: str, signed_at: datetime) -> list[dict[str, Any]]:
    entry = registry.get("actors", {}).get(actor)
    if not isinstance(entry, dict):
        return []
    valid = []
    for key in entry.get("keys", []):
        not_before = parse_timestamp(key["not_before"])
        not_after = parse_timestamp(key["not_after"])
        if not not_before <= signed_at < not_after:
            continue
        if key.get("revoked_at") is not None and signed_at >= parse_timestamp(key["revoked_at"]):
            continue
        if (key.get("compromised_from") is not None
                and signed_at >= parse_timestamp(key["compromised_from"])):
            continue
        valid.append(key)
    return valid


def sign_payload(payload: dict[str, Any], private_key: Path) -> str:
    """Create an armored OpenSSH detached signature for canonical payload bytes."""
    data = canonical_json(payload)
    with tempfile.TemporaryDirectory(prefix="ge-ledger-sign-") as directory:
        message = Path(directory) / "payload.json"
        message.write_bytes(data)
        result = subprocess.run(
            ["ssh-keygen", "-Y", "sign", "-f", str(private_key), "-n", NAMESPACE,
             str(message)],
            check=False, capture_output=True, text=True,
        )
        signature_path = Path(str(message) + ".sig")
        if result.returncode != 0 or not signature_path.is_file():
            detail = result.stderr.strip() or result.stdout.strip()
            raise ValueError(f"ssh-keygen could not sign work-ledger payload: {detail}")
        return signature_path.read_text(encoding="utf-8")


def _verify_with_key(payload: dict[str, Any], signature: str, actor: str,
                     key: dict[str, Any]) -> bool:
    with tempfile.TemporaryDirectory(prefix="ge-ledger-verify-") as directory:
        allowed = Path(directory) / "allowed_signers"
        signature_path = Path(directory) / "payload.sig"
        allowed.write_text(f"{actor} {key['public_key'].strip()}\n", encoding="utf-8")
        signature_path.write_text(signature, encoding="utf-8")
        result = subprocess.run(
            ["ssh-keygen", "-Y", "verify", "-f", str(allowed), "-I", actor,
             "-n", NAMESPACE, "-s", str(signature_path)],
            input=canonical_json(payload), check=False, capture_output=True,
        )
    return result.returncode == 0


def verify_signature(payload: dict[str, Any], signature: Any,
                     registry: dict[str, Any]) -> str | None:
    """Return a human-readable failure, or ``None`` when one registered key verifies."""
    try:
        validate_registry(registry)
        canonical_json(payload)
        signed_at = parse_timestamp(payload["timestamp"])
    except (KeyError, TypeError, ValueError) as error:
        return str(error)
    if not isinstance(signature, str) or "BEGIN SSH SIGNATURE" not in signature:
        return "detached OpenSSH signature is missing or malformed"
    actor = payload["actor"]
    keys = _valid_keys(registry, actor, signed_at)
    if not keys:
        return f"actor {actor!r} has no key valid at {payload['timestamp']}"
    try:
        if any(_verify_with_key(payload, signature, actor, key) for key in keys):
            return None
    except (OSError, ValueError) as error:
        return f"OpenSSH verification failed: {error}"
    return f"signature does not match a key registered to actor {actor!r} at signing time"


def _release_record_failure(record: Any, registry: dict[str, Any]) -> str | None:
    if not isinstance(record, dict):
        return "release audit record must be an object"
    payload = {key: value for key, value in record.items() if key != "signature"}
    if payload.get("kind") != "release" or not isinstance(payload.get("units"), list):
        return "release audit payload is malformed"
    error = verify_signature(payload, record.get("signature"), registry)
    return f"release signature {error}" if error else None


def _checkpoint_attestation_failure(unit: str, value: Any, source: Any,
                                    registry: dict[str, Any]) -> str | None:
    if not isinstance(value, dict) or not isinstance(value.get("attestation"), dict):
        return "attestation is missing"
    attestation = value["attestation"]
    payload = {key: item for key, item in attestation.items() if key != "signature"}
    expected = {
        "kind": "checkpoint", "actor": value.get("actor"), "source": source,
        "unit": unit, "catalog_digest": value.get("catalog_digest"),
        "result_commit": value.get("result_commit"),
        "final_position": value.get("position"),
    }
    for field, expected_value in expected.items():
        if payload.get(field) != expected_value:
            return f"attestation {field} does not match unit record"
    for field in ("tool_version", "request_policy"):
        if not isinstance(payload.get(field), str) or not payload[field]:
            return f"attestation {field} is missing"
    environment = payload.get("execution_environment")
    if not isinstance(environment, dict) or not environment:
        return "attestation execution_environment is missing"
    error = verify_signature(payload, attestation.get("signature"), registry)
    return f"attestation signature is invalid: {error}" if error else None


def verify_document(document: dict[str, Any], registry: dict[str, Any], *,
                    now: datetime) -> list[str]:
    """Return every identity and attestation policy failure in one ledger snapshot."""
    failures: list[str] = []
    try:
        validate_registry(registry)
    except (OSError, ValueError) as error:
        return [f"actor registry is invalid: {error}"]
    source = document.get("source")
    catalog = document.get("catalog")
    catalog_digest = catalog.get("digest") if isinstance(catalog, dict) else None

    from . import work_ledger

    reservations = document.get("reservations", {})
    if not isinstance(reservations, dict):
        failures.append("reservations must be an object")
        reservations = {}
    for actor, reservation in reservations.items():
        if not work_ledger._live(reservation, now):
            continue
        if reservation.get("catalog_digest") != catalog_digest:
            failures.append(
                f"live reservation for actor {actor!r} catalog digest does not match ledger"
            )
        try:
            payload = claim_payload(
                actor=actor, source=source,
                catalog_digest=reservation.get("catalog_digest"),
                units=reservation.get("units"), ttl_hours=reservation.get("ttl_hours"),
                timestamp=reservation.get("started_at"),
            )
            error = verify_signature(payload, reservation.get("signature"), registry)
        except (TypeError, ValueError) as exception:
            error = str(exception)
        if error:
            failures.append(f"live reservation for actor {actor!r} has invalid claim signature: {error}")

    units = document.get("units", {})
    if not isinstance(units, dict):
        failures.append("units must be an object")
        units = {}
    for unit, value in units.items():
        if not isinstance(value, dict):
            continue
        completed = value.get("status") == "completed"
        if not completed and not isinstance(value.get("attestation"), dict):
            continue
        if completed and not isinstance(value.get("attestation"), dict):
            failures.append(f"completed unit {unit!r} has no attestation")
            continue
        error = _checkpoint_attestation_failure(unit, value, source, registry)
        if error:
            failures.append(f"unit {unit!r} {error}")
        if completed and value.get("position") != value.get("size"):
            failures.append(
                f"completed unit {unit!r} attestation final_position does not match position"
            )

    audit = document.get("audit", [])
    if not isinstance(audit, list):
        failures.append("audit must be a list")
        audit = []
    for index, record in enumerate(audit):
        error = _release_record_failure(record, registry)
        if isinstance(record, dict) and record.get("source") != source:
            failures.append(f"audit release record {index} source does not match ledger")
        if error:
            failures.append(f"audit release record {index} is invalid: {error}")
    return failures


def _document_time(document: dict[str, Any]) -> datetime | None:
    candidates: list[datetime] = []
    for value in [document.get("updated_at")]:
        if value is not None:
            try:
                candidates.append(parse_timestamp(value))
            except ValueError:
                pass
    for reservation in document.get("reservations", {}).values():
        if isinstance(reservation, dict):
            for field in ("heartbeat", "started_at"):
                try:
                    candidates.append(parse_timestamp(reservation.get(field)))
                except ValueError:
                    pass
    for unit in document.get("units", {}).values():
        if isinstance(unit, dict) and unit.get("updated_at") is not None:
            try:
                candidates.append(parse_timestamp(unit["updated_at"]))
            except ValueError:
                pass
    for record in document.get("audit", []):
        if isinstance(record, dict) and record.get("timestamp") is not None:
            try:
                candidates.append(parse_timestamp(record["timestamp"]))
            except ValueError:
                pass
    return max(candidates) if candidates else None


def verify_transition(before: dict[str, Any], after: dict[str, Any],
                      registry: dict[str, Any]) -> list[str]:
    """Detect reservation removal without checkpoint, owner release, or lease expiry."""
    failures: list[str] = []
    try:
        validate_registry(registry)
    except (OSError, ValueError) as error:
        return [f"actor registry is invalid: {error}"]
    before_audit = before.get("audit", [])
    after_audit = after.get("audit", [])
    if not isinstance(before_audit, list) or not isinstance(after_audit, list):
        return ["audit must be a list in both transition documents"]
    append_only = after_audit[:len(before_audit)] == before_audit
    if not append_only:
        failures.append("audit is not append-only across the ledger transition")
        new_audit = after_audit
    else:
        new_audit = after_audit[len(before_audit):]
    after_time = _document_time(after)
    before_time = _document_time(before)

    from . import work_ledger

    before_reservations = before.get("reservations", {})
    after_reservations = after.get("reservations", {})
    if not isinstance(before_reservations, dict) or not isinstance(after_reservations, dict):
        return failures + ["reservations must be an object in both transition documents"]
    before_units = before.get("units", {})
    after_units = after.get("units", {})
    for actor, reservation in before_reservations.items():
        if not isinstance(reservation, dict):
            continue
        observed_before = before_time
        if observed_before is None:
            try:
                observed_before = parse_timestamp(reservation.get("heartbeat"))
            except ValueError:
                continue
        if not work_ledger._live(reservation, observed_before):
            continue
        units = reservation.get("units", [])
        after_reservation = after_reservations.get(actor)
        claim_fields = ("catalog_digest", "started_at", "ttl_hours", "signature")
        same_claim = (
            isinstance(after_reservation, dict)
            and all(after_reservation.get(field) == reservation.get(field)
                    for field in claim_fields)
        )
        if same_claim and after_reservation.get("units") == units:
            continue
        checkpointed = False
        for unit in units:
            after_unit = after_units.get(unit) if isinstance(after_units, dict) else None
            before_unit = before_units.get(unit) if isinstance(before_units, dict) else None
            if (not isinstance(after_unit, dict) or after_unit == before_unit
                    or after_unit.get("actor") != actor):
                continue
            if _checkpoint_attestation_failure(
                    unit, after_unit, after.get("source"), registry) is not None:
                continue
            attestation = after_unit["attestation"]
            try:
                checkpoint_time = parse_timestamp(attestation.get("timestamp"))
                started_at = parse_timestamp(reservation.get("started_at"))
            except ValueError:
                continue
            if checkpoint_time < started_at or (after_time is not None
                                                 and checkpoint_time > after_time):
                continue
            if after_unit.get("catalog_digest") != reservation.get("catalog_digest"):
                continue
            checkpointed = True
            break
        expired = after_time is not None and not work_ledger._live(reservation, after_time)
        released = False
        for record in new_audit:
            if not isinstance(record, dict) or record.get("actor") != actor:
                continue
            if _release_record_failure(record, registry) is not None:
                continue
            if record.get("source") != before.get("source"):
                continue
            if record.get("catalog_digest") != reservation.get("catalog_digest"):
                continue
            if not set(units).issubset(set(record.get("units", []))):
                continue
            try:
                release_time = parse_timestamp(record.get("timestamp"))
                started_at = parse_timestamp(reservation.get("started_at"))
            except ValueError:
                continue
            if release_time < started_at or (after_time is not None and release_time > after_time):
                continue
            released = True
            break
        if not (checkpointed or expired or released):
            failures.append(
                f"live reservation for actor {actor!r} vanished without an owner-signed release, "
                "same-actor checkpoint, or lease expiry"
            )
    return failures
