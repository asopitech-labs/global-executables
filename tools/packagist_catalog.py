#!/usr/bin/env python3
"""Conditionally refresh Packagist's append-only package catalogue."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import math
import os
import tempfile
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, NamedTuple

from global_executables.registry_state import load_state, save_state


CATALOG_URL = "https://repo.packagist.org/packages/list.json"
MINIMUM_LIVE_RATIO = 0.95
MAXIMUM_GROWTH_RATIO = 0.50
MINIMUM_FETCH_INTERVAL = timedelta(hours=24)
MAXIMUM_RESPONSE_BYTES = 64 * 1024 * 1024


class RefreshResult(NamedTuple):
    added: int = 0
    missing: int = 0
    not_modified: bool = False
    skipped: bool = False
    error: str = ""


def user_agent(contact: str = "") -> str:
    details = "+https://github.com/asopitech-labs/global-executables"
    if contact.strip():
        details += f"; mailto={contact.strip()}"
    return f"global-executables-packagist-catalog/1.0 ({details})"


def _utc_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _identity(name: str) -> str:
    return name.casefold()


def _valid_name(name: object) -> bool:
    return (
        isinstance(name, str)
        and name == name.strip()
        and name.count("/") == 1
        and all(part for part in name.split("/"))
        and "\n" not in name
        and "\r" not in name
    )


def _catalog_names(path: Path) -> tuple[bytes, list[str], dict[str, str]]:
    body = path.read_bytes()
    if body and not body.endswith(b"\n"):
        raise ValueError("local catalog does not end with a newline")
    try:
        names = body.decode("utf-8").splitlines()
    except UnicodeDecodeError as error:
        raise ValueError("local catalog is not UTF-8") from error
    identities: dict[str, str] = {}
    for name in names:
        if not _valid_name(name):
            raise ValueError("local catalog contains an invalid package name")
        identity = _identity(name)
        if identity in identities:
            raise ValueError(f"local catalog has duplicate package name {identity!r}")
        identities[identity] = name
    return body, names, identities


def _live_names(body: bytes) -> dict[str, str]:
    try:
        payload = json.loads(body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"malformed Packagist JSON: {error}") from error
    package_names = payload.get("packageNames") if isinstance(payload, dict) else None
    if not isinstance(package_names, list) or not package_names:
        raise ValueError("malformed Packagist JSON: packageNames is not a non-empty array")
    names: dict[str, str] = {}
    for name in package_names:
        if not _valid_name(name):
            raise ValueError("malformed Packagist JSON: package name is invalid")
        identity = _identity(name)
        if identity in names:
            raise ValueError(f"malformed Packagist JSON: duplicate package name {identity!r}")
        names[identity] = name
    return names


def _atomic_write(path: Path, body: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    temporary = Path(temporary_name)
    try:
        os.fchmod(descriptor, 0o644)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _save_attempt(state_path: Path, state: dict, entry: dict, now: datetime, error: str) -> None:
    entry["catalog_fetched_at"] = _utc_text(now)
    entry["catalog_refresh_error"] = error
    save_state(state_path, state)


def refresh_catalog(
    catalog_path: Path,
    companion_path: Path,
    state_path: Path,
    *,
    opener: Callable = urllib.request.urlopen,
    now: datetime | None = None,
    contact: str | None = None,
) -> RefreshResult:
    """Fetch and append new names; every rejection keeps both catalogue files intact."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    state = load_state(state_path)
    sources = state.setdefault("sources", {})
    entry = sources.setdefault("packagist", {})
    fetched_at = _parse_time(entry.get("catalog_fetched_at"))
    if fetched_at is not None and now - fetched_at < MINIMUM_FETCH_INTERVAL:
        return RefreshResult(skipped=True)

    try:
        old_body, old_names, old_identities = _catalog_names(catalog_path)
    except (OSError, ValueError) as error:
        message = f"local catalog error: {error}"
        _save_attempt(state_path, state, entry, now, message)
        return RefreshResult(error=message)

    entry["catalog_size"] = len(old_names)
    headers = {
        "Accept": "application/json",
        "User-Agent": user_agent(contact if contact is not None else os.environ.get("REGISTRY_CONTACT", "")),
    }
    if isinstance(entry.get("catalog_etag"), str) and entry["catalog_etag"]:
        headers["If-None-Match"] = entry["catalog_etag"]
    request = urllib.request.Request(CATALOG_URL, headers=headers)
    try:
        with opener(request, timeout=120) as response:
            response_body = response.read(MAXIMUM_RESPONSE_BYTES + 1)
            if len(response_body) > MAXIMUM_RESPONSE_BYTES:
                raise ValueError(f"response exceeds {MAXIMUM_RESPONSE_BYTES} bytes")
            etag = response.headers.get("ETag")
    except urllib.error.HTTPError as error:
        if error.code == 304:
            _save_attempt(state_path, state, entry, now, "")
            return RefreshResult(not_modified=True)
        message = f"Packagist catalog request failed: HTTP {error.code}"
        _save_attempt(state_path, state, entry, now, message)
        return RefreshResult(error=message)
    except (OSError, TimeoutError, ValueError) as error:
        message = f"Packagist catalog request failed: {error}"
        _save_attempt(state_path, state, entry, now, message)
        return RefreshResult(error=message)

    try:
        live = _live_names(response_body)
        old_count = len(old_identities)
        if len(live) < math.ceil(old_count * MINIMUM_LIVE_RATIO):
            raise ValueError(
                f"live catalog shrunk below 95%: {len(live)} < {math.ceil(old_count * MINIMUM_LIVE_RATIO)}"
            )
        added_identities = live.keys() - old_identities.keys()
        if len(added_identities) > math.floor(old_count * MAXIMUM_GROWTH_RATIO):
            raise ValueError(f"catalog growth exceeds 50%: {len(added_identities)} new for {old_count} existing")
    except ValueError as error:
        message = str(error)
        _save_attempt(state_path, state, entry, now, message)
        return RefreshResult(error=message)

    additions = sorted((live[identity] for identity in added_identities), key=lambda name: (_identity(name), name))
    missing = len(old_identities.keys() - live.keys())
    new_body = old_body
    if additions:
        new_body += "".join(f"{name}\n" for name in additions).encode("utf-8")
        # Install the companion first so publication never sees it lag the canonical file.
        _atomic_write(companion_path, gzip.compress(new_body, compresslevel=9, mtime=0))
        _atomic_write(catalog_path, new_body)

    entry.update({
        "catalog_complete": True,
        "catalog_digest": "sha256:" + hashlib.sha256(new_body).hexdigest(),
        "catalog_etag": etag or entry.get("catalog_etag", ""),
        "catalog_live_size": len(live),
        "catalog_missing": missing,
        "catalog_scope": "Packagist package-name index",
        "catalog_size": len(old_names) + len(additions),
        "catalog_snapshot": now.date().isoformat(),
        "catalog_source": CATALOG_URL,
    })
    _save_attempt(state_path, state, entry, now, "")
    return RefreshResult(added=len(additions), missing=missing)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog", type=Path, required=True)
    parser.add_argument("--companion", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    args = parser.parse_args()
    result = refresh_catalog(args.catalog, args.companion, args.state)
    print(json.dumps(result._asdict(), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
