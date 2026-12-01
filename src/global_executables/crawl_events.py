"""Immutable candidate and crawl-event contracts plus the crawl producer.

The user-side candidate is only a priority hint. A producer always reacquires
registry evidence and writes its own observation in one immutable Git commit.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

CANDIDATE_SCHEMA_VERSION = 1
EVENT_SCHEMA_VERSION = 1
CONTRACT_VERSION = "package-discovery-v1"
EVENT_ROOT = Path("data/production/on-demand/crawl-events")
EVENT_PREFIX = "crawl/"
MAX_EVENT_BYTES = 64 * 1024
_ID = re.compile(r"^[0-9a-f]{64}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_COMMAND = re.compile(r"^[^/\\\x00-\x1f\x7f]{1,255}$")


class CrawlEventError(ValueError):
    """A candidate, event, or immutable producer ref is invalid."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def _package(ecosystem: str, value: Any) -> str:
    if ecosystem not in {"npm", "pypi"} or not isinstance(value, str) or not value:
        raise CrawlEventError("unsupported ecosystem or invalid package identifier")
    package = value.lower()
    if ecosystem == "pypi":
        package = re.sub(r"[-_.]+", "-", package)
    if len(package) > 255 or any(character in package for character in "\r\n\x00"):
        raise CrawlEventError("invalid package identifier")
    return package


def _timestamp(value: Any, field: str) -> str:
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as error:
        raise CrawlEventError(f"invalid {field}") from error
    if parsed.tzinfo is None:
        raise CrawlEventError(f"{field} requires timezone")
    return str(value)


def _official_url(value: Any, hosts: set[str]) -> bool:
    if not isinstance(value, str) or len(value) > 2048:
        return False
    parsed = urllib.parse.urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        return False
    return (parsed.scheme == "https" and parsed.hostname in hosts and port in (None, 443)
            and not parsed.username and not parsed.password and not parsed.fragment)


def _utc(value: float) -> str:
    return datetime.fromtimestamp(value, timezone.utc).isoformat().replace("+00:00", "Z")


def candidate_from_result(result: dict[str, Any], *, ecosystem: str | None = None,
                          package: str | None = None, version: str | None = None,
                          target: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a stable user-side hint without turning it into crawl evidence."""
    ecosystem = str(result.get("ecosystem") or ecosystem or "").lower()
    package = _package(ecosystem, result.get("canonical_package") or result.get("package") or package)
    requested_version = result.get("requested_version", version)
    selector = "exact" if requested_version is not None else "latest"
    target = result.get("target") or target or {}
    if not isinstance(target, dict):
        raise CrawlEventError("candidate target must be an object")
    evidence = {
        key: result[key]
        for key in ("metadata_url", "artifact_url", "artifact_digest")
        if isinstance(result.get(key), str) and result[key]
    }
    urls = result.get("source_urls")
    if isinstance(urls, list):
        evidence["source_urls"] = sorted({item for item in urls if isinstance(item, str)})
    identity = {
        "ecosystem": ecosystem, "package": package, "selector": selector,
        "requested_version": requested_version, "target": target, "evidence": evidence,
    }
    return {
        "schema_version": CANDIDATE_SCHEMA_VERSION,
        "candidate_id": hashlib.sha256(_canonical(identity)).hexdigest(),
        **identity,
        "checked_at": result.get("checked_at"),
    }


def user_result(result: dict[str, Any], *, ecosystem: str | None = None,
                package: str | None = None, version: str | None = None,
                target: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the shared CLI/MCP result for undefined candidate ingress."""
    return {
        **result,
        "candidate": candidate_from_result(result, ecosystem=ecosystem, package=package,
                                             version=version, target=target),
        "candidate_submission": {
            "status": "not_submitted", "reason": "candidate_ingress_undefined",
        },
    }


def event_id(event: dict[str, Any]) -> str:
    payload = {key: value for key, value in event.items() if key != "event_id"}
    return hashlib.sha256(_canonical(payload)).hexdigest()


def validate_event(event: dict[str, Any]) -> dict[str, Any]:
    required = {
        "schema_version", "event_id", "ecosystem", "package", "selector",
        "requested_version", "target", "producer_id", "source_id", "artifact_base",
        "acquired_at", "checked_at", "outcome", "evidence", "commands",
        "candidate_ids", "observation",
    }
    if not isinstance(event, dict) or set(event) != required:
        raise CrawlEventError("event fields differ from schema v1")
    if event["schema_version"] != EVENT_SCHEMA_VERSION:
        raise CrawlEventError("unsupported event schema")
    if event["source_id"] != CONTRACT_VERSION:
        raise CrawlEventError("unsupported producer source contract")
    ecosystem = event["ecosystem"]
    if _package(ecosystem, event["package"]) != event["package"]:
        raise CrawlEventError("event package is not canonical")
    if event["selector"] not in {"latest", "exact"}:
        raise CrawlEventError("invalid selector")
    if event["selector"] == "exact" and not isinstance(event["requested_version"], str):
        raise CrawlEventError("exact selector requires a version")
    if event["selector"] == "latest" and event["requested_version"] is not None:
        raise CrawlEventError("latest selector cannot carry a requested version")
    if not isinstance(event["target"], dict) or len(_canonical(event["target"])) > 2048:
        raise CrawlEventError("invalid target")
    if not isinstance(event["producer_id"], str) or not event["producer_id"]:
        raise CrawlEventError("invalid producer identity")
    if not re.fullmatch(r"[0-9a-f]{40,64}", str(event["artifact_base"])):
        raise CrawlEventError("invalid artifact-data base")
    _timestamp(event["acquired_at"], "acquired_at")
    _timestamp(event["checked_at"], "checked_at")
    if event["outcome"] not in {
        "verified_entry_point", "not_published", "unverified",
        "temporarily_unavailable", "unsupported", "rate_limited",
    }:
        raise CrawlEventError("invalid producer outcome")
    if not isinstance(event["evidence"], dict) or not isinstance(event["commands"], list):
        raise CrawlEventError("invalid event evidence or commands")
    if len(event["commands"]) > 128:
        raise CrawlEventError("too many command declarations")
    names: set[str] = set()
    for command in event["commands"]:
        if not isinstance(command, dict) or set(command) != {"command", "entry_point"}:
            raise CrawlEventError("invalid command declaration")
        name, entry_point = command["command"], command["entry_point"]
        if (not isinstance(name, str) or not _COMMAND.fullmatch(name) or name in names
                or not isinstance(entry_point, str) or not entry_point
                or len(entry_point) > 1024 or any(ord(value) < 32 for value in entry_point)):
            raise CrawlEventError("invalid or duplicate command declaration")
        names.add(name)
    digest = event["evidence"].get("artifact_digest")
    if digest is not None and not _DIGEST.fullmatch(str(digest)):
        raise CrawlEventError("invalid artifact digest")
    if (not isinstance(event["candidate_ids"], list)
            or any(not _ID.fullmatch(str(item)) for item in event["candidate_ids"])):
        raise CrawlEventError("invalid triggering candidate IDs")
    observation = event["observation"]
    if not isinstance(observation, dict) or observation.get("outcome") != event["outcome"]:
        raise CrawlEventError("observation differs from event outcome")
    expected_package = _package(event["ecosystem"],
                                observation.get("canonical_package") or observation.get("package"))
    consistent = (
        observation.get("contract_version") == event["source_id"]
        and observation.get("ecosystem") == event["ecosystem"]
        and expected_package == event["package"]
        and observation.get("requested_version") == event["requested_version"]
        and (observation.get("target") or {}) == event["target"]
        and observation.get("checked_at") == event["checked_at"]
        and observation.get("commands", []) == event["commands"]
    )
    if not consistent:
        raise CrawlEventError("observation identity differs from event fields")
    expected_evidence = {
        key: observation[key]
        for key in ("metadata_url", "artifact_url", "artifact_digest", "verification_method")
        if observation.get(key) is not None
    }
    if isinstance(observation.get("source_urls"), list):
        expected_evidence["source_urls"] = observation["source_urls"]
    if event["evidence"] != expected_evidence:
        raise CrawlEventError("observation evidence differs from event evidence")
    if event["outcome"] == "verified_entry_point":
        if not observation.get("verification_complete") or not event["commands"]:
            raise CrawlEventError("verified event lacks completed command evidence")
        for key, hosts in (
            ("metadata_url", {"registry.npmjs.org"} if event["ecosystem"] == "npm" else {"pypi.org"}),
            ("artifact_url", {"registry.npmjs.org"} if event["ecosystem"] == "npm"
             else {"files.pythonhosted.org"}),
        ):
            if not _official_url(event["evidence"].get(key), hosts):
                raise CrawlEventError("verified event lacks official evidence URL")
        if not _DIGEST.fullmatch(str(event["evidence"].get("artifact_digest", ""))):
            raise CrawlEventError("verified event lacks artifact digest")
    if event["outcome"] == "not_published" and (
            not observation.get("verification_complete") or event["commands"]
            or not _official_url(event["evidence"].get("metadata_url"),
                                 {"registry.npmjs.org"} if event["ecosystem"] == "npm"
                                 else {"pypi.org"})):
        raise CrawlEventError("package absence is not authoritative")
    if event["event_id"] != event_id(event) or not _ID.fullmatch(event["event_id"]):
        raise CrawlEventError("event ID does not match acquisition evidence")
    if len(_canonical(event)) + 1 > MAX_EVENT_BYTES:
        raise CrawlEventError("event exceeds size limit")
    return event


def event_from_result(result: dict[str, Any], *, base_sha: str, producer_id: str,
                      acquired_at: str, candidate_ids: list[str] | None = None) -> dict[str, Any]:
    ecosystem = str(result.get("ecosystem", "")).lower()
    package = _package(ecosystem, result.get("canonical_package") or result.get("package"))
    requested_version = result.get("requested_version")
    evidence = {
        key: result[key]
        for key in ("metadata_url", "artifact_url", "artifact_digest", "verification_method")
        if result.get(key) is not None
    }
    if isinstance(result.get("source_urls"), list):
        evidence["source_urls"] = result["source_urls"]
    event = {
        "schema_version": EVENT_SCHEMA_VERSION,
        "ecosystem": ecosystem,
        "package": package,
        "selector": "exact" if requested_version is not None else "latest",
        "requested_version": requested_version,
        "target": result.get("target") or {},
        "producer_id": producer_id,
        "source_id": CONTRACT_VERSION,
        "artifact_base": base_sha,
        "acquired_at": acquired_at,
        "checked_at": result.get("checked_at") or acquired_at,
        "outcome": result.get("outcome"),
        "evidence": evidence,
        "commands": result.get("commands") or [],
        "candidate_ids": sorted(set(candidate_ids or [])),
        "observation": result,
    }
    event["event_id"] = event_id(event)
    return validate_event(event)


def _git(repository: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
    environment = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never"}
    return subprocess.run(["git", "-C", str(repository), *args], text=True,
                          capture_output=True, timeout=timeout, env=environment)


def _checked_git(repository: Path, *args: str, timeout: int = 30) -> str:
    result = _git(repository, *args, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def _remote_head(repository: Path, remote: str, branch: str, timeout: int) -> str:
    value = _checked_git(repository, "ls-remote", "--heads", remote, branch, timeout=timeout)
    if not value:
        raise RuntimeError(f"remote branch is unavailable: {branch}")
    return value.split()[0]


def produce_event(repository: str | Path, ecosystem: str, package: str, *,
                  version: str | None = None, target: dict[str, Any] | None = None,
                  candidate_ids: list[str] | None = None, producer_id: str = "crawl-producer",
                  remote: str = "origin", timeout: int = 30, discovery_engine: Any = None,
                  clock: Callable[[], float] = time.time,
                  required_base: str | None = None,
                  required_ancestors: list[str] | None = None) -> dict[str, Any]:
    """Reacquire a package and atomically create one never-overwritten crawl ref."""
    repository = Path(repository).resolve()
    try:
        base_sha = _remote_head(repository, remote, "artifact-data", timeout)
        _checked_git(repository, "fetch", "--no-tags", remote, base_sha, timeout=timeout)
        required = [value for value in [required_base, *(required_ancestors or [])]
                    if value]
        for required_commit in required:
            if not re.fullmatch(r"[0-9a-f]{40,64}", required_commit):
                raise CrawlEventError("invalid required artifact-data ancestor")
            if _git(repository, "cat-file", "-e", f"{required_commit}^{{commit}}",
                    timeout=timeout).returncode:
                raise RuntimeError("required conflict ancestor is unavailable locally")
            contains = _git(repository, "merge-base", "--is-ancestor",
                            required_commit, base_sha, timeout=timeout)
            if contains.returncode:
                raise RuntimeError(
                    "artifact-data head does not descend from every required conflict ancestor")
        if discovery_engine is None:
            # The lazy import lets the merge-only module validate events without
            # importing registry/network acquisition paths.
            from .discovery import PackageDiscovery
            discovery_engine = PackageDiscovery()
        result = discovery_engine.discover(ecosystem, package, version, target=target or {},
                                           revalidate=True)
        event = event_from_result(result, base_sha=base_sha, producer_id=producer_id,
                                  acquired_at=_utc(clock()), candidate_ids=candidate_ids)
        identifier = event["event_id"]
        branch = EVENT_PREFIX + identifier
        path = EVENT_ROOT / f"{identifier}.json"
        if _checked_git(repository, "ls-remote", "--heads", remote, branch, timeout=timeout):
            return {"status": "failed", "event_id": identifier, "branch": branch,
                    "reason": "crawl ref already exists or could not be created"}
        with tempfile.TemporaryDirectory(prefix="ge-crawl-event-") as temporary:
            worktree = Path(temporary) / "tree"
            _checked_git(repository, "worktree", "add", "--detach", str(worktree), base_sha,
                         timeout=timeout)
            try:
                destination = worktree / path
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_bytes(_canonical(event) + b"\n")
                _checked_git(worktree, "add", "--", path.as_posix(), timeout=timeout)
                _checked_git(worktree, "-c", "core.hooksPath=/dev/null",
                             "-c", "user.name=global-executables-crawl",
                             "-c", "user.email=crawl@users.noreply.github.com",
                             "commit", "-m", f"Record crawl event {identifier}", timeout=timeout)
                commit = _checked_git(worktree, "rev-parse", "HEAD", timeout=timeout)
                pushed = _git(worktree, "push", "--porcelain",
                              f"--force-with-lease=refs/heads/{branch}:",
                              remote, f"HEAD:refs/heads/{branch}", timeout=timeout)
            finally:
                _git(repository, "worktree", "remove", "--force", str(worktree), timeout=timeout)
        if pushed.returncode or "[new branch]" not in (pushed.stdout + pushed.stderr):
            return {"status": "failed", "event_id": identifier, "branch": branch,
                    "reason": "crawl ref already exists or could not be created"}
        observed = _remote_head(repository, remote, branch, timeout)
        if observed != commit:
            return {"status": "failed", "event_id": identifier, "branch": branch,
                    "reason": "crawl ref read-back mismatch"}
        return {"status": "committed", "event_id": identifier, "branch": branch,
                "commit": commit, "event": event}
    except (OSError, RuntimeError, subprocess.TimeoutExpired, CrawlEventError) as error:
        return {"status": "failed", "reason": str(error)[:512]}
