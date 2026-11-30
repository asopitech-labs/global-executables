"""Offline identity and attestation policy for the distributed work ledger."""
from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from global_executables import work_ledger, work_ledger_identity

DIGEST = "sha256:" + "a" * 64
COMMIT = "b" * 40
OTHER_COMMIT = "c" * 40
SCRIPT = Path(__file__).parents[1] / "tools" / "work_ledger.py"


@pytest.fixture
def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


@pytest.fixture
def keypair(tmp_path: Path) -> Path:
    if shutil.which("ssh-keygen") is None:
        pytest.skip("ssh-keygen is required")
    private_key = tmp_path / "actor-key"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(private_key)],
        check=True,
    )
    return private_key


def registry(actor: str, private_key: Path, now: datetime, **overrides: str) -> dict:
    public_key = private_key.with_suffix(".pub").read_text(encoding="utf-8").strip()
    key = {
        "public_key": public_key,
        "fingerprint": work_ledger_identity.public_key_fingerprint(public_key),
        "not_before": work_ledger_identity.format_timestamp(now - timedelta(days=1)),
        "not_after": work_ledger_identity.format_timestamp(now + timedelta(days=1)),
        **overrides,
    }
    return {"version": 1, "actors": {actor: {"keys": [key]}}}


def initialized() -> dict:
    document = work_ledger.empty_document("npm-registry")
    sizes = {work_ledger.unit_id(bucket): 1 for bucket in range(256)}
    return work_ledger.ensure_catalog(
        document,
        "npm-registry",
        {"digest": DIGEST, "size": 256, "snapshot": "fixture", "source": "fixture"},
        sizes,
        {unit: 0 for unit in sizes},
    )


def signed_claim(document: dict, actor: str, private_key: Path, now: datetime) -> tuple[dict, dict]:
    _preview_document, preview = work_ledger.claim(document, actor, now=now)
    payload = work_ledger_identity.claim_payload(
        actor=actor,
        source=document["source"],
        catalog_digest=preview["catalog_digest"],
        units=preview["units"],
        ttl_hours=preview["ttl_hours"],
        timestamp=preview["started_at"],
    )
    signature = work_ledger_identity.sign_payload(payload, private_key)
    return work_ledger.claim(document, actor, now=now, signature=signature)


def completed_document(
    actor: str, private_key: Path, now: datetime, actor_registry: dict | None = None,
) -> tuple[dict, dict]:
    document, reservation = signed_claim(initialized(), actor, private_key, now)
    unit = reservation["units"][0]
    payload = work_ledger_identity.checkpoint_payload(
        actor=actor,
        source=document["source"],
        unit=unit,
        catalog_digest=DIGEST,
        result_commit=COMMIT,
        final_position=document["units"][unit]["size"],
        request_policy="npm-politeness-v1",
        execution_environment={"python": "3.12", "platform": "test"},
        timestamp=now,
    )
    attestation = {
        **payload,
        "signature": work_ledger_identity.sign_payload(payload, private_key),
    }
    document = work_ledger.checkpoint(
        document,
        actor,
        unit,
        document["units"][unit]["size"],
        failures=0,
        complete=True,
        result_commit=COMMIT,
        attestation=attestation,
        now=now,
    )
    return document, actor_registry or registry(actor, private_key, now)


def test_claim_identity_and_unsigned_or_foreign_release_are_policy_failures(
    keypair: Path, now: datetime,
):
    actor_registry = registry("actor-a", keypair, now)
    document, reservation = work_ledger.claim(initialized(), "actor-b", now=now)
    forged_payload = work_ledger_identity.claim_payload(
        actor="actor-a",
        source=document["source"],
        catalog_digest=reservation["catalog_digest"],
        units=reservation["units"],
        ttl_hours=reservation["ttl_hours"],
        timestamp=reservation["started_at"],
    )
    document["reservations"]["actor-b"]["signature"] = (
        work_ledger_identity.sign_payload(forged_payload, keypair)
    )
    failures = work_ledger_identity.verify_document(document, actor_registry, now=now)
    assert any("actor-b" in failure and "claim" in failure for failure in failures)

    before, _ = signed_claim(initialized(), "actor-a", keypair, now)
    unsigned_after = work_ledger.release(before, "actor-a", now=now + timedelta(minutes=1))
    transition_failures = work_ledger_identity.verify_transition(before, unsigned_after, actor_registry)
    assert any("actor-a" in failure and "release" in failure for failure in transition_failures)

    foreign_payload = work_ledger_identity.release_payload(
        actor="actor-b",
        source=before["source"],
        catalog_digest=DIGEST,
        units=before["reservations"]["actor-a"]["units"],
        timestamp=now + timedelta(minutes=1),
    )
    foreign_after = copy.deepcopy(unsigned_after)
    foreign_after["audit"][-1] = {
        **foreign_payload,
        "signature": work_ledger_identity.sign_payload(foreign_payload, keypair),
    }
    assert work_ledger_identity.verify_transition(before, foreign_after, actor_registry)


def test_owner_signed_release_verifies_cleanly(keypair: Path, now: datetime):
    actor_registry = registry("actor-a", keypair, now)
    before, reservation = signed_claim(initialized(), "actor-a", keypair, now)
    release_time = now + timedelta(minutes=1)
    payload = work_ledger_identity.release_payload(
        actor="actor-a", source=before["source"],
        catalog_digest=reservation["catalog_digest"], units=reservation["units"],
        timestamp=release_time,
    )
    after = work_ledger.release(
        before, "actor-a", signature=work_ledger_identity.sign_payload(payload, keypair),
        now=release_time,
    )

    assert work_ledger_identity.verify_document(after, actor_registry, now=release_time) == []
    assert work_ledger_identity.verify_transition(before, after, actor_registry) == []


def test_same_actor_claim_replacement_does_not_hide_a_vanished_reservation(
    keypair: Path, now: datetime,
):
    actor_registry = registry("actor-a", keypair, now)
    before, _ = signed_claim(initialized(), "actor-a", keypair, now)
    replacement, _ = signed_claim(
        initialized(), "actor-a", keypair, now + timedelta(minutes=1),
    )
    after = copy.deepcopy(before)
    after["reservations"]["actor-a"] = replacement["reservations"]["actor-a"]
    after["updated_at"] = work_ledger_identity.format_timestamp(now + timedelta(minutes=1))

    assert work_ledger_identity.verify_document(
        after, actor_registry, now=now + timedelta(minutes=1),
    ) == []
    assert work_ledger_identity.verify_transition(before, after, actor_registry)


def test_forged_same_actor_checkpoint_cannot_justify_reservation_removal(
    keypair: Path, now: datetime,
):
    actor_registry = registry("actor-a", keypair, now)
    before, reservation = signed_claim(initialized(), "actor-a", keypair, now)
    unit = reservation["units"][0]
    after = copy.deepcopy(before)
    after["reservations"].pop("actor-a")
    after["units"][unit].update({
        "actor": "actor-a", "position": 1, "status": "available",
        "result_commit": COMMIT, "catalog_digest": DIGEST,
        "updated_at": work_ledger_identity.format_timestamp(now + timedelta(minutes=1)),
    })
    after["updated_at"] = work_ledger_identity.format_timestamp(now + timedelta(minutes=1))

    assert work_ledger_identity.verify_document(
        after, actor_registry, now=now + timedelta(minutes=1),
    ) == []
    assert work_ledger_identity.verify_transition(before, after, actor_registry)


def test_signed_partial_checkpoint_can_release_reserved_work(
    keypair: Path, now: datetime,
):
    actor_registry = registry("actor-a", keypair, now)
    before, reservation = signed_claim(initialized(), "actor-a", keypair, now)
    unit = reservation["units"][0]
    checkpoint_time = now + timedelta(minutes=1)
    payload = work_ledger_identity.checkpoint_payload(
        actor="actor-a", source=before["source"], unit=unit,
        catalog_digest=DIGEST, result_commit=COMMIT, final_position=0,
        request_policy="npm-politeness-v1",
        execution_environment={"python": "3.12", "platform": "test"},
        timestamp=checkpoint_time,
    )
    after = work_ledger.checkpoint(
        before, "actor-a", unit, 0, failures=1, complete=False,
        result_commit=COMMIT,
        attestation={**payload, "signature": work_ledger_identity.sign_payload(payload, keypair)},
        now=checkpoint_time,
    )

    assert work_ledger_identity.verify_document(after, actor_registry, now=checkpoint_time) == []
    assert work_ledger_identity.verify_transition(before, after, actor_registry) == []


def test_matching_checkpoint_attestation_verifies_and_tampering_fails(
    keypair: Path, now: datetime,
):
    document, actor_registry = completed_document("actor-a", keypair, now)
    assert work_ledger_identity.verify_document(document, actor_registry, now=now) == []

    changed_commit = copy.deepcopy(document)
    unit = next(unit for unit, value in changed_commit["units"].items()
                if value["status"] == "completed")
    changed_commit["units"][unit]["result_commit"] = OTHER_COMMIT
    assert any("result_commit" in failure for failure in work_ledger_identity.verify_document(
        changed_commit, actor_registry, now=now,
    ))

    changed_position = copy.deepcopy(document)
    changed_position["units"][unit]["position"] = 0
    assert any("final_position" in failure for failure in work_ledger_identity.verify_document(
        changed_position, actor_registry, now=now,
    ))


def test_catalog_rotation_preserves_attested_unchanged_units(
    keypair: Path, now: datetime,
):
    document, actor_registry = completed_document("actor-a", keypair, now)
    completed_unit = next(
        unit for unit, value in document["units"].items() if value["status"] == "completed"
    )
    original = copy.deepcopy(document["units"][completed_unit])
    sizes = {work_ledger.unit_id(bucket): 1 for bucket in range(256)}

    rotated = work_ledger.ensure_catalog(
        document, "npm-registry",
        {"digest": "sha256:" + "d" * 64, "size": 256,
         "snapshot": "next", "source": "fixture"},
        sizes, {unit: 0 for unit in sizes},
    )

    assert rotated["units"][completed_unit] == original
    assert work_ledger_identity.verify_document(rotated, actor_registry, now=now) == []


def test_rotation_preserves_history_and_compromise_is_time_bounded(
    tmp_path: Path, keypair: Path, now: datetime,
):
    successor = tmp_path / "successor-key"
    subprocess.run(
        ["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(successor)],
        check=True,
    )
    actor_registry = registry(
        "actor-a", keypair, now,
        not_after=work_ledger_identity.format_timestamp(now),
        compromised_from=work_ledger_identity.format_timestamp(now - timedelta(minutes=30)),
    )
    successor_public = successor.with_suffix(".pub").read_text(encoding="utf-8").strip()
    actor_registry["actors"]["actor-a"]["keys"].append({
        "public_key": successor_public,
        "fingerprint": work_ledger_identity.public_key_fingerprint(successor_public),
        "not_before": work_ledger_identity.format_timestamp(now),
        "not_after": work_ledger_identity.format_timestamp(now + timedelta(days=2)),
    })

    historical_time = now - timedelta(hours=1)
    historical, _ = completed_document("actor-a", keypair, historical_time, actor_registry)
    assert work_ledger_identity.verify_document(historical, actor_registry, now=now) == []

    compromised_time = now - timedelta(minutes=15)
    compromised, _ = completed_document("actor-a", keypair, compromised_time, actor_registry)
    failures = work_ledger_identity.verify_document(compromised, actor_registry, now=now)
    assert any("attestation signature" in failure for failure in failures)


def test_verification_uses_only_document_and_registry_json_files(
    tmp_path: Path, keypair: Path, now: datetime,
):
    document, actor_registry = completed_document("actor-a", keypair, now)
    document_path = tmp_path / "ledger.json"
    registry_path = tmp_path / "actors.json"
    document_path.write_text(json.dumps(document), encoding="utf-8")
    registry_path.write_text(json.dumps(actor_registry), encoding="utf-8")

    loaded_document = json.loads(document_path.read_text(encoding="utf-8"))
    loaded_registry = work_ledger_identity.load_registry(registry_path)
    assert work_ledger_identity.verify_document(loaded_document, loaded_registry, now=now) == []


def test_verify_cli_rejects_unsigned_transition(
    tmp_path: Path, keypair: Path, now: datetime,
):
    before, _ = signed_claim(initialized(), "actor-a", keypair, now)
    after = work_ledger.release(before, "actor-a", now=now + timedelta(minutes=1))
    before_path = tmp_path / "before.json"
    after_path = tmp_path / "after.json"
    registry_path = tmp_path / "actors.json"
    before_path.write_text(json.dumps(before), encoding="utf-8")
    after_path.write_text(json.dumps(after), encoding="utf-8")
    registry_path.write_text(json.dumps(registry("actor-a", keypair, now)), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "verify", "--ledger", str(after_path),
         "--previous-ledger", str(before_path), "--registry", str(registry_path),
         "--now", work_ledger_identity.format_timestamp(now + timedelta(minutes=1))],
        cwd=SCRIPT.parents[1], check=False, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert "release" in result.stdout
