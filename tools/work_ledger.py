#!/usr/bin/env python3
"""Operate the coordinator-free Git work ledger on artifact-data."""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from global_executables import work_ledger  # noqa: E402
from global_executables import work_ledger_identity  # noqa: E402
from global_executables.registry_state import load_state  # noqa: E402


def git(*args: str, cwd: Path | None = None, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd or ROOT, check=check, capture_output=True, text=True,
    )


def read(path: Path, source: str) -> dict:
    if not path.is_file():
        return work_ledger.empty_document(source)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return work_ledger.empty_document(source)
    return value if isinstance(value, dict) else work_ledger.empty_document(source)


def write(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8")


def read_json_object(path: Path, label: str) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot load {label} {path}: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"{label} {path} must contain a JSON object")
    return value


def result_commit_failures(document: dict, result_ref: str) -> list[str]:
    """Check completed result commits against a local Git ref, without fetching."""
    failures = []
    for unit, value in document.get("units", {}).items():
        if not isinstance(value, dict) or value.get("status") != "completed":
            continue
        commit = value.get("result_commit")
        if not isinstance(commit, str):
            failures.append(f"completed unit {unit!r} has no result_commit for {result_ref}")
            continue
        result = git("merge-base", "--is-ancestor", commit, result_ref, check=False)
        if result.returncode != 0:
            detail = result.stderr.strip()
            suffix = f": {detail}" if detail else ""
            failures.append(
                f"completed unit {unit!r} result_commit {commit} is not an ancestor "
                f"of {result_ref}{suffix}"
            )
    return failures


def publish(source: str, operation, *, remote: str, branch: str, attempts: int,
            message: str) -> tuple[dict, object]:
    ledger_path = work_ledger.LEDGER_PATH.format(source=source)
    for attempt in range(1, attempts + 1):
        git("fetch", "--quiet", "--depth=1", remote, branch)
        directory = Path(tempfile.mkdtemp(prefix="ge-work-ledger-"))
        shutil.rmtree(directory)
        try:
            git("worktree", "add", "--quiet", "--detach", str(directory), f"{remote}/{branch}")
            target = directory / ledger_path
            before = target.read_text(encoding="utf-8") if target.is_file() else None
            document, result = operation(read(target, source))
            write(target, document)
            if target.read_text(encoding="utf-8") == before:
                return document, result
            git("add", "-f", ledger_path, cwd=directory)
            git("commit", "--quiet", "-m", message, cwd=directory)
            pushed = git("push", "--quiet", remote, f"HEAD:{branch}", cwd=directory, check=False)
            if pushed.returncode == 0:
                return document, result
            if attempt == attempts:
                raise SystemExit(f"ledger publish failed after {attempts} attempts: {pushed.stderr.strip()}")
        finally:
            git("worktree", "remove", "--force", str(directory), check=False)
            shutil.rmtree(directory, ignore_errors=True)
        time.sleep(min(30, attempt * 3))
    raise SystemExit("unreachable")


def catalog_inputs(args) -> tuple[dict, dict[str, int], dict[str, int]]:
    manifest = json.loads(args.manifest.read_text(encoding="utf-8"))
    digest = manifest.get("catalog_digest")
    size = manifest.get("catalog_size")
    if type(size) is not int or size < 0:
        raise ValueError("catalog manifest size must be a non-negative integer")
    catalog = {"digest": digest, "size": size, "snapshot": manifest.get("catalog_snapshot"),
               "source": manifest.get("catalog_source")}
    state = load_state(args.state).get("sources", {}).get(args.source, {})
    cursor = state.get("cursor", 0)
    if type(cursor) is not int or cursor < 0:
        raise ValueError("legacy source cursor must be a non-negative integer")
    sizes, positions = work_ledger.catalogue_counts(args.catalog, min(cursor, size))
    return catalog, sizes, positions


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command",
        choices=["claim", "heartbeat", "checkpoint", "release", "status", "migrate", "verify"],
    )
    parser.add_argument("--source")
    parser.add_argument("--id", default="")
    parser.add_argument("--catalog", type=Path)
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--booster-lease", type=Path)
    parser.add_argument("--checked-file", type=Path)
    parser.add_argument("--count", type=int, default=1)
    parser.add_argument("--ttl-hours", type=float, default=work_ledger.DEFAULT_TTL_HOURS)
    parser.add_argument("--unit")
    parser.add_argument("--position", type=int)
    parser.add_argument("--failures", type=int, default=0)
    parser.add_argument("--complete", action="store_true")
    parser.add_argument("--result-commit")
    parser.add_argument("--remote", default="origin")
    parser.add_argument("--branch", default="artifact-data")
    parser.add_argument("--attempts", type=int, default=5)
    parser.add_argument("--actor-key", type=Path)
    parser.add_argument("--request-policy", default="")
    parser.add_argument("--ledger", type=Path)
    parser.add_argument("--previous-ledger", type=Path)
    parser.add_argument("--registry", type=Path)
    parser.add_argument("--result-ref")
    parser.add_argument("--now")
    args = parser.parse_args()
    if args.command == "migrate" and not args.source:
        parser.error("migrate needs --source")
    args.source = args.source or "npm-registry"
    if not args.id and args.command not in {"status", "migrate", "verify"}:
        parser.error("--id is required")

    if args.command == "migrate":
        if not (args.catalog and args.manifest and args.state):
            parser.error("migrate needs --catalog, --manifest, and --state")
        catalog, sizes, positions = catalog_inputs(args)
        if args.checked_file:
            checked_names = args.checked_file.read_text(encoding="utf-8").splitlines()
            if any(not name for name in checked_names):
                raise ValueError("checked file contains an empty package name")
            checked_positions = work_ledger.checked_prefix_positions(
                args.catalog, set(checked_names),
            )
            positions = {
                unit: max(positions[unit], checked_positions[unit])
                for unit in sizes
            }
        lease_document = None
        if args.booster_lease:
            lease_document = json.loads(args.booster_lease.read_text(encoding="utf-8"))

        def operation(document):
            updated = work_ledger.ensure_catalog(
                document, args.source, catalog, sizes, positions,
            )
            if lease_document is not None:
                updated = work_ledger.migrate_booster_leases(updated, lease_document)
            return updated, work_ledger.status(updated)

        document, _ = publish(
            args.source,
            operation,
            remote=args.remote,
            branch=args.branch,
            attempts=args.attempts,
            message=f"Migrate {args.source} work ledger from booster leases",
        )
        print(json.dumps(work_ledger.status(document), sort_keys=True))
        return 0

    if args.command == "verify":
        if args.ledger is None or args.registry is None:
            parser.error("verify needs --ledger and --registry")
        try:
            document = read_json_object(args.ledger, "ledger")
            registry = work_ledger_identity.load_registry(args.registry)
            observed_at = (work_ledger_identity.parse_timestamp(args.now, field="--now")
                           if args.now else work_ledger.now_utc())
            failures = work_ledger_identity.verify_document(document, registry, now=observed_at)
            if args.previous_ledger is not None:
                previous = read_json_object(args.previous_ledger, "previous ledger")
                failures.extend(work_ledger_identity.verify_transition(previous, document, registry))
            if args.result_ref:
                failures.extend(result_commit_failures(document, args.result_ref))
        except ValueError as error:
            failures = [str(error)]
        if failures:
            for failure in failures:
                print(f"FAIL: {failure}")
            return 1
        print("work ledger verification passed")
        return 0

    if args.command == "claim":
        if not (args.catalog and args.manifest and args.state):
            parser.error("claim needs --catalog, --manifest, and --state")
        catalog, sizes, positions = catalog_inputs(args)
        def operation(document):
            document = work_ledger.ensure_catalog(document, args.source, catalog, sizes, positions)
            operation_time = work_ledger.now_utc()
            if args.actor_key is None:
                return work_ledger.claim(
                    document, args.id, count=args.count,
                    ttl_hours=args.ttl_hours, now=operation_time,
                )
            _preview_document, preview = work_ledger.claim(
                document, args.id, count=args.count,
                ttl_hours=args.ttl_hours, now=operation_time,
            )
            payload = work_ledger_identity.claim_payload(
                actor=args.id, source=args.source,
                catalog_digest=preview["catalog_digest"], units=preview["units"],
                ttl_hours=preview["ttl_hours"], timestamp=preview["started_at"],
            )
            signature = work_ledger_identity.sign_payload(payload, args.actor_key)
            return work_ledger.claim(
                document, args.id, count=args.count, ttl_hours=args.ttl_hours,
                now=operation_time, signature=signature,
            )
        try:
            document, result = publish(args.source, operation, remote=args.remote, branch=args.branch,
                                       attempts=args.attempts,
                                       message=f"Claim {args.source} work for {args.id}")
        except work_ledger.NoWork:
            print(json.dumps({"status": "complete", "units": []}, sort_keys=True))
            return 3
        positions = {unit: document["units"][unit]["position"] for unit in result["units"]}
        print(json.dumps({"status": "claimed", **result, "positions": positions}, sort_keys=True))
        return 0

    if args.command == "checkpoint":
        if args.unit is None or args.position is None or args.result_commit is None:
            parser.error("checkpoint needs --unit, --position, and --result-commit")
        if args.actor_key is not None and not args.request_policy:
            parser.error("signed checkpoint needs --request-policy")
        def operation(document):
            operation_time = work_ledger.now_utc()
            attestation = None
            if args.actor_key is not None:
                payload = work_ledger_identity.checkpoint_payload(
                    actor=args.id, source=args.source, unit=args.unit,
                    catalog_digest=document.get("catalog", {}).get("digest"),
                    result_commit=args.result_commit, final_position=args.position,
                    request_policy=args.request_policy,
                    execution_environment=work_ledger_identity.execution_environment(),
                    timestamp=operation_time,
                )
                attestation = {
                    **payload,
                    "signature": work_ledger_identity.sign_payload(payload, args.actor_key),
                }
            updated = work_ledger.checkpoint(document, args.id, args.unit, args.position,
                                             failures=args.failures, complete=args.complete,
                                             result_commit=args.result_commit,
                                             attestation=attestation, now=operation_time)
            return updated, work_ledger.status(updated)
        document, _ = publish(args.source, operation, remote=args.remote, branch=args.branch,
                              attempts=args.attempts,
                              message=f"Checkpoint {args.source} unit {args.unit} from {args.id}")
        print(json.dumps(work_ledger.status(document), sort_keys=True))
        return 0

    if args.command == "heartbeat":
        operation = lambda document: (work_ledger.heartbeat(document, args.id), None)
        document, _ = publish(args.source, operation, remote=args.remote, branch=args.branch,
                              attempts=args.attempts, message=f"Heartbeat {args.source} work for {args.id}")
        print(json.dumps(work_ledger.status(document), sort_keys=True))
        return 0

    if args.command == "release":
        def operation(document):
            operation_time = work_ledger.now_utc()
            signature = None
            reservation = document.get("reservations", {}).get(args.id)
            if args.actor_key is not None and isinstance(reservation, dict):
                payload = work_ledger_identity.release_payload(
                    actor=args.id, source=args.source,
                    catalog_digest=reservation.get("catalog_digest"),
                    units=reservation.get("units", []), timestamp=operation_time,
                )
                signature = work_ledger_identity.sign_payload(payload, args.actor_key)
            return work_ledger.release(
                document, args.id, signature=signature, now=operation_time,
            ), None
        document, _ = publish(args.source, operation, remote=args.remote, branch=args.branch,
                              attempts=args.attempts, message=f"Release {args.source} work for {args.id}")
        print(json.dumps(work_ledger.status(document), sort_keys=True))
        return 0

    git("fetch", "--quiet", "--depth=1", args.remote, args.branch)
    shown = git("show", f"{args.remote}/{args.branch}:" + work_ledger.LEDGER_PATH.format(source=args.source),
                check=False)
    document = json.loads(shown.stdout) if shown.returncode == 0 else work_ledger.empty_document(args.source)
    print(json.dumps(work_ledger.status(document), indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
