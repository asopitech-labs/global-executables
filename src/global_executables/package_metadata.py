"""Package-universe normalization and bounded registry collection.

The executable dictionary already maps a command to provider ``ecosystem`` and
``package``.  Those two fields are the foreign key for the records written here;
routes to the same package do not create another identity or a collision.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from functools import cmp_to_key
from pathlib import Path
from typing import Any, Callable, Iterable

from .model import dumps, filename, shard

SCHEMA_VERSION = 1
ECOSYSTEM = re.compile(r"^[a-z][a-z0-9-]*$")
PYPI_BASE = "https://pypi.org/pypi"
PYPI_SIMPLE = "https://pypi.org/simple/"
NPM_BASE = "https://registry.npmjs.org"
NPM_REPLICATION_BASE = "https://replicate.npmjs.com"
# First observed for this rollout on 2026-12-12.  Starting from the measured
# sequence makes retries deterministic even before the first durable checkpoint.
NPM_INITIAL_SEQUENCE = 151_964_976
RUBYGEMS_BASE = "https://rubygems.org/api/v1"
CRATES_DUMP = "https://static.crates.io/db-dump.tar.gz"
CRATES_API = "https://crates.io/api/v1/crates"
GO_PROXY_BASE = "https://proxy.golang.org/cached-only"
GO_INDEX_URL = "https://index.golang.org/index"
GO_INDEX_PAGE_SIZE = 2_000
PACKAGIST_P2_BASE = "https://repo.packagist.org/p2"
NUGET_REGISTRATION_BASE = "https://api.nuget.org/v3/registration5-gz-semver2"
_GO_SEMVER = re.compile(
    r"^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?$"
)

FetchJSON = Callable[[str], Any]


def _payload_json(value: Any) -> Any:
    if isinstance(value, bytes):
        return json.loads(value)
    if isinstance(value, str):
        return json.loads(value)
    return value


def _payload_text(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("utf-8")
    if isinstance(value, str):
        return value
    raise TypeError(f"expected text response, got {type(value).__name__}")


def _payload_bytes(value: Any) -> bytes:
    if isinstance(value, bytes):
        return value
    if isinstance(value, str):
        return value.encode("utf-8")
    raise TypeError(f"expected byte response, got {type(value).__name__}")


def _timestamp(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _release(version: Any, published_at: Any, source_url: str) -> dict[str, str] | None:
    timestamp = _timestamp(published_at)
    if not isinstance(version, str) or not version or timestamp is None:
        return None
    return {"version": version, "published_at": timestamp, "source_url": source_url}


def _dependency(name: Any, requirement: Any, kind: str = "runtime", *,
                optional: bool = False, target: Any = None) -> dict[str, Any] | None:
    if not isinstance(name, str) or not name.strip():
        return None
    result: dict[str, Any] = {
        "name": name.strip(),
        "requirement": requirement if isinstance(requirement, str) else None,
        "kind": kind,
        "optional": bool(optional),
    }
    if isinstance(target, str) and target.strip():
        result["target"] = target.strip()
    return result


def _sort_dependencies(values: Iterable[dict[str, Any] | None]) -> list[dict[str, Any]]:
    unique = {
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")): value
        for value in values if value is not None
    }
    return sorted(unique.values(), key=lambda value: (
        value["name"].casefold(), value["name"], value["kind"], value["requirement"] or "",
        value.get("target", ""), value["optional"],
    ))


def _record(ecosystem: str, package: str, first: dict[str, str] | None,
            last: dict[str, str] | None, dependency_version: str | None,
            dependencies: Iterable[dict[str, Any] | None],
            source_urls: list[tuple[str, str, str]], collected_at: str,
            *, dependency_status: str = "known") -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "ecosystem": ecosystem,
        "package": package,
        "first_version": first,
        "last_version": last,
        "dependency_version": dependency_version,
        "dependency_status": dependency_status,
        "dependencies": _sort_dependencies(dependencies),
        "provenance": [
            {"role": role, "source_url": url, "collected_at": collected_at, "method": method}
            for role, url, method in source_urls
        ],
    }


_PYPI_REQUIREMENT = re.compile(
    r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?\s*(.*)$")


def _normalized_pypi_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def pypi_project_names(value: dict[str, Any]) -> list[str]:
    """Return the live project population from the PEP 691 Simple JSON index."""
    projects = value.get("projects")
    if not isinstance(projects, list):
        raise ValueError("PyPI Simple JSON has no projects array")
    names = [
        project.get("name") for project in projects
        if isinstance(project, dict) and isinstance(project.get("name"), str)
        and project["name"]
    ]
    if len(names) != len(projects):
        raise ValueError("PyPI Simple JSON contains a project without a name")
    if len(names) != len(set(names)):
        raise ValueError("PyPI Simple JSON contains duplicate project names")
    return names


def pypi_package(value: dict[str, Any], source_url: str, collected_at: str) -> dict[str, Any]:
    """Normalize one project-level PyPI JSON response."""
    info = value.get("info") if isinstance(value.get("info"), dict) else {}
    package = info.get("name")
    if not isinstance(package, str) or not package:
        raise ValueError("PyPI metadata has no project name")
    releases = value.get("releases") if isinstance(value.get("releases"), dict) else {}
    dated: list[tuple[str, str]] = []
    for version, files in releases.items():
        timestamps = sorted(filter(None, (
            _timestamp(file.get("upload_time_iso_8601") or file.get("upload_time"))
            for file in files if isinstance(file, dict)
        ))) if isinstance(files, list) else []
        if isinstance(version, str) and version and timestamps:
            dated.append((timestamps[0], version))
    dated.sort()
    selected_name = info.get("version")
    first = _release(dated[0][1], dated[0][0], source_url) if dated else None
    last = _release(dated[-1][1], dated[-1][0], source_url) if dated else None
    dependencies = []
    for raw in info.get("requires_dist") or []:
        if not isinstance(raw, str):
            continue
        match = _PYPI_REQUIREMENT.match(raw)
        if match:
            requirement = match.group(2).strip() or None
            optional = bool(requirement and re.search(r"\bextra\s*==", requirement))
            dependencies.append(_dependency(match.group(1), requirement,
                                            "optional" if optional else "runtime",
                                            optional=optional))
    return _record("pypi", package, first, last,
                   selected_name if isinstance(selected_name, str) else None, dependencies,
                   [("versions-and-dependencies", source_url, "pypi-project-json")], collected_at,
                   dependency_status="known" if isinstance(info.get("requires_dist"), list) else "unavailable")


def _npm_dependencies(version: dict[str, Any]) -> list[dict[str, Any] | None]:
    result: list[dict[str, Any] | None] = []
    optional_names = set((version.get("optionalDependencies") or {}).keys())
    for field, kind in (("dependencies", "runtime"), ("devDependencies", "development"),
                        ("peerDependencies", "peer"), ("optionalDependencies", "optional"),
                        ("acceptDependencies", "accepted")):
        entries = version.get(field)
        if not isinstance(entries, dict):
            continue
        for name, requirement in entries.items():
            if kind == "runtime" and name in optional_names:
                continue  # npm specifies that optionalDependencies overrides dependencies
            peer_meta = (version.get("peerDependenciesMeta") or {}).get(name, {})
            optional = kind == "optional" or name in optional_names or (
                kind == "peer" and isinstance(peer_meta, dict) and peer_meta.get("optional") is True)
            result.append(_dependency(name, requirement, kind, optional=optional))
    return result


def npm_package(value: dict[str, Any], source_url: str, collected_at: str) -> dict[str, Any]:
    """Normalize one full npm packument."""
    package = value.get("name")
    if not isinstance(package, str) or not package:
        raise ValueError("npm packument has no package name")
    times = value.get("time") if isinstance(value.get("time"), dict) else {}
    versions = value.get("versions") if isinstance(value.get("versions"), dict) else {}
    selected_name = (value.get("dist-tags") or {}).get("latest")
    dated = sorted(
        (timestamp, version) for version, raw in times.items()
        if version not in {"created", "modified"} and (timestamp := _timestamp(raw)) is not None
    )
    # npm's package birth fact is the registry's explicit creation timestamp.
    # The earliest dated version supplies the schema's version identity, but its
    # publication timestamp must not replace ``time.created`` when npm provides it.
    created = _timestamp(times.get("created"))
    first = _release(dated[0][1], created or dated[0][0], source_url) if dated else None
    last = _release(dated[-1][1], dated[-1][0], source_url) if dated else None
    selected_value = versions.get(selected_name) if isinstance(selected_name, str) else None
    status = "known" if isinstance(selected_value, dict) else "unavailable"
    return _record("npm", package, first, last,
                   selected_name if isinstance(selected_name, str) else None,
                   _npm_dependencies(selected_value) if isinstance(selected_value, dict) else [],
                   [("versions-and-dependencies", source_url, "npm-full-packument")], collected_at,
                   dependency_status=status)


def _composer_versions(value: dict[str, Any], package: str) -> list[dict[str, Any]]:
    packages = value.get("packages") if isinstance(value.get("packages"), dict) else {}
    raw_versions = next((versions for name, versions in packages.items()
                         if isinstance(name, str) and name.casefold() == package.casefold()), None)
    if not isinstance(raw_versions, list) or not raw_versions:
        raise ValueError(f"Packagist metadata has no versions for {package}")
    versions: list[dict[str, Any]] = []
    previous: dict[str, Any] = {}
    for raw in raw_versions:
        if not isinstance(raw, dict):
            continue
        current = dict(previous) if value.get("minified") == "composer/2.0" else {}
        for key, item in raw.items():
            if item == "__unset":
                current.pop(key, None)
            else:
                current[key] = item
        versions.append(current)
        previous = current
    if not versions:
        raise ValueError(f"Packagist metadata has no object versions for {package}")
    return versions


def packagist_package(value: dict[str, Any], package: str, source_url: str,
                       collected_at: str) -> dict[str, Any]:
    """Normalize Composer v2 P2 metadata, including its minified inheritance."""
    versions = _composer_versions(value, package)
    dated: list[tuple[str, str, str]] = []
    for version in versions:
        name = version.get("version")
        timestamp = _timestamp(version.get("published-time") or version.get("time"))
        if isinstance(name, str) and name and timestamp is not None:
            dated.append((timestamp, name, source_url))
    dated.sort()
    stable = [version for version in versions
              if "dev" not in str(version.get("version_normalized") or "").casefold()
              and not str(version.get("version") or "").casefold().startswith("dev-")]
    selected = (stable or versions)[0]
    selected_name = selected.get("version")
    dependencies: list[dict[str, Any] | None] = []
    for field, kind in (("require", "runtime"), ("require-dev", "development")):
        entries = selected.get(field)
        if not isinstance(entries, dict):
            continue
        dependencies.extend(_dependency(name, requirement, kind)
                            for name, requirement in entries.items())
    return _record(
        "packagist", package,
        _release(dated[0][1], dated[0][0], dated[0][2]) if dated else None,
        _release(dated[-1][1], dated[-1][0], dated[-1][2]) if dated else None,
        selected_name if isinstance(selected_name, str) else None,
        dependencies,
        [("versions-and-dependencies", source_url, "packagist-composer-v2-p2")],
        collected_at,
    )


def _nuget_version_parts(value: str) -> tuple[tuple[int, int, int, int], tuple[str, ...] | None]:
    without_build = value.split("+", 1)[0]
    core, separator, prerelease = without_build.partition("-")
    numbers = core.split(".")
    if not 1 <= len(numbers) <= 4 or any(not item.isdigit() for item in numbers):
        raise ValueError(f"invalid normalized NuGet version: {value!r}")
    padded = tuple(int(item) for item in numbers) + (0,) * (4 - len(numbers))
    identifiers = tuple(prerelease.casefold().split(".")) if separator else None
    return padded, identifiers


def _compare_nuget_versions(left: str, right: str) -> int:
    left_core, left_pre = _nuget_version_parts(left)
    right_core, right_pre = _nuget_version_parts(right)
    if left_core != right_core:
        return (left_core > right_core) - (left_core < right_core)
    if left_pre is None or right_pre is None:
        return (left_pre is None) - (right_pre is None)
    for left_item, right_item in zip(left_pre, right_pre):
        if left_item == right_item:
            continue
        left_numeric = left_item.isdigit()
        right_numeric = right_item.isdigit()
        if left_numeric and right_numeric:
            return (int(left_item) > int(right_item)) - (int(left_item) < int(right_item))
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return (left_item > right_item) - (left_item < right_item)
    return (len(left_pre) > len(right_pre)) - (len(left_pre) < len(right_pre))


def _nuget_registration_entries(value: dict[str, Any], fetch_json: FetchJSON) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for page in value.get("items") or []:
        if not isinstance(page, dict):
            continue
        items = page.get("items")
        if not isinstance(items, list):
            page_url = page.get("@id")
            if not isinstance(page_url, str) or not page_url:
                raise ValueError("NuGet registration page has neither items nor an @id")
            expanded = _payload_json(fetch_json(page_url))
            items = expanded.get("items") if isinstance(expanded, dict) else None
        if not isinstance(items, list):
            raise ValueError("NuGet registration page has no item array")
        entries.extend(item for item in items if isinstance(item, dict))
    return entries


def nuget_registration_package(value: dict[str, Any], package: str, source_url: str,
                                collected_at: str, fetch_json: FetchJSON) -> dict[str, Any]:
    """Normalize one official NuGet registration index and its paged entries."""
    entries = _nuget_registration_entries(value, fetch_json)
    versions: list[dict[str, Any]] = []
    for entry in entries:
        catalog = entry.get("catalogEntry")
        if isinstance(catalog, str):
            catalog = _payload_json(fetch_json(catalog))
        if not isinstance(catalog, dict):
            continue
        identity = catalog.get("id")
        version = catalog.get("version")
        if not isinstance(identity, str) or identity.casefold() != package.casefold():
            raise ValueError(f"NuGet registration id {identity!r} does not match provider {package!r}")
        if not isinstance(version, str) or not version:
            continue
        published = _timestamp(catalog.get("published"))
        if published is not None and published.startswith("1900-01-01T"):
            published = None
        versions.append({"version": version, "published": published,
                         "listed": catalog.get("listed") is not False,
                         "catalog": catalog})
    if not versions:
        raise ValueError(f"NuGet registration has no versions for {package}")
    dated = sorted((item["published"], item["version"], item["catalog"].get("@id") or source_url)
                   for item in versions if item["published"] is not None)
    history_complete = len(dated) == len(versions)
    listed = [item for item in versions if item["listed"]]
    stable = [item for item in listed if _nuget_version_parts(item["version"])[1] is None]
    candidates = stable or listed or versions
    selected = max(candidates, key=cmp_to_key(
        lambda left, right: _compare_nuget_versions(left["version"], right["version"])))
    dependencies: list[dict[str, Any] | None] = []
    groups = selected["catalog"].get("dependencyGroups")
    if isinstance(groups, list):
        for group in groups:
            if not isinstance(group, dict):
                continue
            target = group.get("targetFramework")
            for dependency in group.get("dependencies") or []:
                if isinstance(dependency, dict):
                    dependencies.append(_dependency(
                        dependency.get("id"), dependency.get("range"), target=target))
    selected_source = selected["catalog"].get("@id") or source_url
    return _record(
        "nuget", package,
        _release(dated[0][1], dated[0][0], dated[0][2]) if history_complete else None,
        _release(dated[-1][1], dated[-1][0], dated[-1][2]) if history_complete else None,
        selected["version"], dependencies,
        [("versions", source_url, "nuget-v3-registration"),
         ("dependencies", selected_source, "nuget-v3-registration-catalog-entry")],
        collected_at,
        dependency_status="known",
    )


def _go_unquote(value: str) -> str:
    if value.startswith("`"):
        if not value.endswith("`"):
            raise ValueError("unterminated raw string in go.mod")
        return value[1:-1]
    if not value.startswith('"') or not value.endswith('"'):
        return value
    source = value[1:-1]
    output: list[str] = []
    escapes = {"a": "\a", "b": "\b", "f": "\f", "n": "\n", "r": "\r",
               "t": "\t", "v": "\v", "\\": "\\", '"': '"'}
    index = 0
    while index < len(source):
        if source[index] != "\\":
            output.append(source[index])
            index += 1
            continue
        index += 1
        if index >= len(source):
            raise ValueError("unterminated escape in go.mod string")
        marker = source[index]
        if marker in escapes:
            output.append(escapes[marker])
            index += 1
            continue
        if marker in "01234567":
            raw = source[index:index + 3]
            if len(raw) != 3 or any(item not in "01234567" for item in raw):
                raise ValueError("invalid octal escape in go.mod string")
            output.append(chr(int(raw, 8)))
            index += 3
            continue
        widths = {"x": 2, "u": 4, "U": 8}
        width = widths.get(marker)
        if width is None:
            raise ValueError(f"invalid escape \\{marker} in go.mod string")
        raw = source[index + 1:index + 1 + width]
        if len(raw) != width or any(item not in "0123456789abcdefABCDEF" for item in raw):
            raise ValueError(f"invalid \\{marker} escape in go.mod string")
        output.append(chr(int(raw, 16)))
        index += width + 1
    return "".join(output)


def _go_mod_tokens(body: str) -> list[str]:
    tokens: list[str] = []
    index = 0
    while index < len(body):
        if body[index].isspace():
            index += 1
            continue
        if body.startswith("//", index):
            newline = body.find("\n", index + 2)
            index = len(body) if newline < 0 else newline + 1
            continue
        if body[index] in "()":
            tokens.append(body[index])
            index += 1
            continue
        if body[index] in {'"', "`"}:
            quote = body[index]
            start = index
            index += 1
            while index < len(body):
                if quote == '"' and body[index] == "\\":
                    index += 2
                    continue
                if body[index] == quote:
                    index += 1
                    break
                index += 1
            else:
                raise ValueError("unterminated string in go.mod")
            tokens.append(_go_unquote(body[start:index]))
            continue
        start = index
        while (index < len(body) and not body[index].isspace()
               and body[index] not in "()"):
            if body.startswith("//", index):
                break
            index += 1
        if start == index:
            raise ValueError(f"invalid token in go.mod at byte {index}")
        tokens.append(body[start:index])
    return tokens


def go_mod_dependencies(body: str) -> list[dict[str, Any] | None]:
    """Return module requirements declared by one go.mod file.

    Each ``require`` is a graph edge carrying a minimum version. ``replace`` and
    ``exclude`` are intentionally ignored because directives in dependency
    modules do not apply when another module consumes them.
    """
    tokens = _go_mod_tokens(body)
    dependencies: list[dict[str, Any] | None] = []
    index = 0
    while index < len(tokens):
        if tokens[index] != "require":
            index += 1
            continue
        index += 1
        if index >= len(tokens):
            raise ValueError("go.mod require directive has no arguments")
        if tokens[index] != "(":
            if index + 1 >= len(tokens):
                raise ValueError("go.mod require directive lacks a version")
            dependencies.append(_dependency(tokens[index], tokens[index + 1]))
            index += 2
            continue
        index += 1
        while index < len(tokens) and tokens[index] != ")":
            if index + 1 >= len(tokens) or tokens[index + 1] == ")":
                raise ValueError("go.mod require block has an incomplete entry")
            dependencies.append(_dependency(tokens[index], tokens[index + 1]))
            index += 2
        if index >= len(tokens):
            raise ValueError("go.mod require block is not closed")
        index += 1
    return dependencies


def _go_proxy_escape(value: str, *, path: bool) -> str:
    escaped = "".join("!" + item.lower() if "A" <= item <= "Z" else item
                      for item in value)
    safe = "/!$&'()*+,-.=@_~" if path else "!$&'()*+,-.=@_~"
    return urllib.parse.quote(escaped, safe=safe)


def go_module_package(package: str, history: dict[str, Any], mod_body: str,
                      mod_url: str, collected_at: str) -> dict[str, Any]:
    """Normalize Go index first-cache events and one selected go.mod.

    The index timestamps say when proxy.golang.org first cached a version. They
    are deliberately not presented as upstream repository release timestamps.
    The selected dependency version is the last event in that chronological
    feed, which keeps collection to one cached-only ``.mod`` request per module.
    """
    first_event = history.get("first")
    last_event = history.get("last")
    if not isinstance(first_event, dict) or not isinstance(last_event, dict):
        raise ValueError("Go module has no complete index history")
    selected_version = last_event.get("version")
    if not isinstance(selected_version, str) or not selected_version:
        raise ValueError("Go module index history has no selected version")
    first = _release(first_event.get("version"), first_event.get("timestamp"), GO_INDEX_URL)
    last = _release(last_event.get("version"), last_event.get("timestamp"), GO_INDEX_URL)
    if first is None or last is None:
        raise ValueError("Go module index history has an invalid event")
    return _record(
        "go", package,
        first,
        last,
        selected_version, go_mod_dependencies(mod_body),
        [("versions", GO_INDEX_URL, "go-module-index-first-cache-feed"),
         ("dependencies", mod_url, "go-module-proxy-go-mod")],
        collected_at,
    )


def rubygems_package(versions: list[dict[str, Any]], latest: dict[str, Any],
                     versions_url: str, latest_url: str, collected_at: str) -> dict[str, Any]:
    """Normalize RubyGems versions history and current gem metadata."""
    package = latest.get("name")
    if not isinstance(package, str) or not package:
        raise ValueError("RubyGems metadata has no gem name")
    dated = sorted(
        (timestamp, str(item.get("number"))) for item in versions if isinstance(item, dict)
        if item.get("number") is not None and (timestamp := _timestamp(item.get("created_at"))) is not None
    )
    selected_name = latest.get("version")
    first = _release(dated[0][1], dated[0][0], versions_url) if dated else None
    last = _release(dated[-1][1], dated[-1][0], versions_url) if dated else None
    dependencies: list[dict[str, Any] | None] = []
    raw_dependencies = latest.get("dependencies")
    if isinstance(raw_dependencies, dict):
        for field, kind in (("runtime", "runtime"), ("development", "development")):
            entries = raw_dependencies.get(field)
            if isinstance(entries, list):
                dependencies.extend(_dependency(item.get("name"), item.get("requirements"), kind)
                                    for item in entries if isinstance(item, dict))
    return _record("rubygems", package, first, last,
                   selected_name if isinstance(selected_name, str) else None, dependencies,
                   [("versions", versions_url, "rubygems-versions-api"),
                    ("dependencies", latest_url, "rubygems-gem-api")], collected_at,
                   dependency_status="known" if isinstance(raw_dependencies, dict) else "unavailable")


def crates_dump_records(tables: dict[str, bytes], source_url: str,
                        collected_at: str) -> list[dict[str, Any]]:
    """Normalize the four relevant CSV tables from the official crates.io dump."""
    def rows(name: str) -> list[dict[str, str]]:
        try:
            return list(csv.DictReader(io.StringIO(tables[name].decode("utf-8-sig"))))
        except KeyError as error:
            raise ValueError(f"crates.io dump is missing {name}") from error

    crates = {row["id"]: row for row in rows("crates.csv")}
    versions_by_crate: dict[str, list[dict[str, str]]] = {}
    versions_by_id: dict[str, dict[str, str]] = {}
    for version in rows("versions.csv"):
        if version.get("crate_id") not in crates:
            continue
        versions_by_crate.setdefault(version["crate_id"], []).append(version)
        versions_by_id[version["id"]] = version
    dependencies_by_version: dict[str, list[dict[str, str]]] = {}
    for dependency in rows("dependencies.csv"):
        if dependency.get("version_id") in versions_by_id:
            dependencies_by_version.setdefault(dependency["version_id"], []).append(dependency)
    kind_names = {"0": "runtime", "1": "development", "2": "build"}
    records = []
    for crate_id, crate in sorted(crates.items(), key=lambda item: item[1].get("name", "")):
        versions = [version for version in versions_by_crate.get(crate_id, [])
                    if _timestamp(version.get("created_at")) is not None]
        if not versions:
            continue
        versions.sort(key=lambda item: (_timestamp(item.get("created_at")) or "", item.get("num", "")))
        active = [version for version in versions if str(version.get("yanked", "")).lower() not in {"t", "true", "1"}]
        selected_row = (active or versions)[-1]
        dependencies = []
        for raw in dependencies_by_version.get(selected_row["id"], []):
            target_crate = crates.get(raw.get("crate_id", ""), {})
            name = target_crate.get("name") or raw.get("explicit_name")
            dependencies.append(_dependency(name, raw.get("req"), kind_names.get(raw.get("kind", ""), "unknown"),
                                            optional=str(raw.get("optional", "")).lower() in {"t", "true", "1"},
                                            target=raw.get("target")))
        records.append(_record(
            "crates", crate["name"],
            _release(versions[0].get("num"), versions[0].get("created_at"), source_url),
            _release(versions[-1].get("num"), versions[-1].get("created_at"), source_url),
            selected_row.get("num"), dependencies,
            [("versions-and-dependencies", source_url, "crates-io-database-dump")], collected_at,
        ))
    return records


def crates_api_package(value: dict[str, Any], dependency_value: dict[str, Any],
                       versions_url: str, dependencies_url: str,
                       collected_at: str) -> dict[str, Any]:
    """Normalize a bounded crates.io API pilot; production uses the DB dump."""
    crate = value.get("crate") if isinstance(value.get("crate"), dict) else {}
    package = crate.get("name")
    if not isinstance(package, str) or not package:
        raise ValueError("crates.io API metadata has no crate name")
    versions = value.get("versions") if isinstance(value.get("versions"), list) else []
    dated = sorted(
        (timestamp, str(item.get("num"))) for item in versions if isinstance(item, dict)
        if item.get("num") is not None and (timestamp := _timestamp(item.get("created_at"))) is not None
    )
    selected_name = crate.get("default_version") or crate.get("max_stable_version") or crate.get("max_version")
    kind_names = {"normal": "runtime", "dev": "development", "build": "build"}
    dependencies = []
    raw_dependencies = dependency_value.get("dependencies")
    if isinstance(raw_dependencies, list):
        for raw in raw_dependencies:
            if isinstance(raw, dict):
                dependencies.append(_dependency(
                    raw.get("crate_id") or raw.get("explicit_name"), raw.get("req"),
                    kind_names.get(raw.get("kind"), "unknown"),
                    optional=raw.get("optional") is True, target=raw.get("target")))
    return _record(
        "crates", package,
        _release(dated[0][1], dated[0][0], versions_url) if dated else None,
        _release(dated[-1][1], dated[-1][0], versions_url) if dated else None,
        selected_name if isinstance(selected_name, str) else None, dependencies,
        [("versions", versions_url, "crates-io-bounded-api-pilot"),
         ("dependencies", dependencies_url, "crates-io-bounded-api-pilot")], collected_at,
        dependency_status="known" if isinstance(raw_dependencies, list) else "unavailable",
    )


def package_record_path(ecosystem: str, package: str) -> str:
    """Return the dictionary-relative path for one provider foreign key."""
    if not isinstance(ecosystem, str) or not ECOSYSTEM.fullmatch(ecosystem):
        raise ValueError(f"invalid package ecosystem: {ecosystem!r}")
    if not isinstance(package, str) or not package:
        raise ValueError("package name must be a non-empty string")
    return f"data/packages/{ecosystem}/{shard(package)}/{filename(package)}"


def publish_package_records(root: Path, records: Iterable[dict[str, Any]]) -> int:
    """Atomically replace supplied package records in deterministic dictionary paths."""
    count = 0
    seen: set[tuple[str, str]] = set()
    for record in sorted(records, key=lambda item: (item["ecosystem"], item["package"].casefold(), item["package"])):
        key = (record["ecosystem"], record["package"])
        if key in seen:
            raise ValueError(f"duplicate package metadata record: {key[0]}/{key[1]}")
        seen.add(key)
        path = root / package_record_path(*key)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(dumps(record))
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
        count += 1
    return count


def provider_package_catalog_details(
        root: Path, ecosystems: Iterable[str],
) -> tuple[dict[str, list[str]], dict[str, dict[str, int]]]:
    """Return ordered provider packages and their user-impact denominators."""
    selected = set(ecosystems)
    invalid = sorted(ecosystem for ecosystem in selected if not ECOSYSTEM.fullmatch(ecosystem))
    if invalid:
        raise ValueError(f"invalid package ecosystems: {invalid!r}")
    scores: dict[str, dict[str, list[int]]] = {
        ecosystem: {} for ecosystem in sorted(selected)
    }
    for path in sorted((root / "data/executables").glob("**/*.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        identities = {
            (provider.get("ecosystem"), provider.get("package").strip())
            for provider in value.get("providers", [])
            if isinstance(provider, dict)
            and isinstance(provider.get("ecosystem"), str)
            and isinstance(provider.get("package"), str)
            and provider.get("package").strip()
        }
        collision = len(identities) > 1
        for ecosystem, package in identities:
            if ecosystem in scores:
                score = scores[ecosystem].setdefault(package, [0, 0])
                score[0] += int(collision)
                score[1] += 1
    catalog = {
        ecosystem: sorted(
            packages,
            key=lambda package: (
                -packages[package][0],
                -packages[package][1],
                package.casefold(),
                package,
            ),
        )
        for ecosystem, packages in scores.items()
    }
    details = {
        ecosystem: {
            "provider_packages": len(packages),
            "collision_packages": sum(1 for score in packages.values() if score[0] > 0),
            "collision_claims": sum(score[0] for score in packages.values()),
            "provided_commands": sum(score[1] for score in packages.values()),
        }
        for ecosystem, packages in scores.items()
    }
    return catalog, details


def provider_package_catalog(root: Path, ecosystems: Iterable[str]) -> dict[str, list[str]]:
    """Return provider packages in deterministic user-impact order.

    Packages claiming a command that has another provider package are collected
    first, followed by packages that cover the most commands.  This makes a
    bounded pass improve collision answers before filling the long tail.
    """
    return provider_package_catalog_details(root, ecosystems)[0]


def _go_semver_parts(value: str) -> tuple[tuple[int, int, int], tuple[str, ...] | None] | None:
    match = _GO_SEMVER.fullmatch(value)
    if match is None:
        return None
    prerelease = tuple(match.group(4).split(".")) if match.group(4) else None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3))), prerelease


def _compare_go_versions(left: str, right: str) -> int:
    left_parts = _go_semver_parts(left)
    right_parts = _go_semver_parts(right)
    if left_parts is None or right_parts is None:
        return (left > right) - (left < right)
    if left_parts[0] != right_parts[0]:
        return (left_parts[0] > right_parts[0]) - (left_parts[0] < right_parts[0])
    left_pre, right_pre = left_parts[1], right_parts[1]
    if left_pre is None or right_pre is None:
        return (left_pre is None) - (right_pre is None)
    for left_item, right_item in zip(left_pre, right_pre):
        if left_item == right_item:
            continue
        left_numeric = left_item.isdigit()
        right_numeric = right_item.isdigit()
        if left_numeric and right_numeric:
            return (int(left_item) > int(right_item)) - (int(left_item) < int(right_item))
        if left_numeric != right_numeric:
            return -1 if left_numeric else 1
        return (left_item > right_item) - (left_item < right_item)
    return (len(left_pre) > len(right_pre)) - (len(left_pre) < len(right_pre))


def provider_package_versions(root: Path, packages: Iterable[str]) -> dict[str, str]:
    """Return the dictionary-observed selected version for requested Go modules."""
    wanted = set(packages)
    versions: dict[str, str] = {}
    for path in sorted((root / "data/executables").glob("**/*.json")):
        value = json.loads(path.read_text(encoding="utf-8"))
        for provider in value.get("providers", []):
            if not isinstance(provider, dict) or provider.get("ecosystem") != "go":
                continue
            package = provider.get("package")
            if package not in wanted:
                continue
            version = provider.get("latest_version") or provider.get("version")
            if not isinstance(version, str) or not version:
                continue
            previous = versions.get(package)
            if previous is None or _compare_go_versions(version, previous) > 0:
                versions[package] = version
    return versions


def run_go_mod_pilot(selections: dict[str, str], fetch_text: FetchJSON, *, workers: int,
                     clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Measure one cached-only selected ``.mod`` request per priority module."""
    started = clock()
    items = list(selections.items())
    worker_count = max(1, workers)
    succeeded = requests = dependency_edges = failures = 0
    final_429_failures = timeout_failures = 0

    def collect(package: str, version: str) -> tuple[int, Exception | None]:
        escaped_path = _go_proxy_escape(package, path=True)
        escaped_version = _go_proxy_escape(version, path=False)
        url = f"{GO_PROXY_BASE}/{escaped_path}/@v/{escaped_version}.mod"
        try:
            dependencies = go_mod_dependencies(_payload_text(fetch_text(url)))
            return len(_sort_dependencies(dependencies)), None
        except Exception as error:
            return 0, error

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        batch_size = worker_count * 4
        for offset in range(0, len(items), batch_size):
            futures = [
                executor.submit(collect, package, version)
                for package, version in items[offset:offset + batch_size]
            ]
            for future in as_completed(futures):
                requests += 1
                edges, error = future.result()
                if error is None:
                    succeeded += 1
                    dependency_edges += edges
                    continue
                failures += 1
                details = _failure_details(error)
                final_429_failures += int(details.get("status_code") == 429)
                timeout_failures += int(details.get("category") == "timeout")
    elapsed = round(clock() - started, 3)
    return {
        "priority_modules": len(items),
        "processed": len(items),
        "succeeded": succeeded,
        "failures": failures,
        "requests": requests,
        "dependency_edges": dependency_edges,
        "final_429_failures": final_429_failures,
        "timeout_failures": timeout_failures,
        "elapsed_seconds": elapsed,
        "throughput_modules_per_second": (
            round(len(items) / elapsed, 3) if elapsed > 0 else None
        ),
        "workers": worker_count,
    }


def prune_package_records(root: Path, ecosystem: str, packages: Iterable[str]) -> int:
    """Remove records no longer referenced by the current provider catalog."""
    names = {package for package in packages if isinstance(package, str) and package}
    if not names:
        raise ValueError(f"refusing to prune an empty {ecosystem} provider catalog")
    expected = {root / package_record_path(ecosystem, package) for package in names}
    base = root / "data/packages" / ecosystem
    removed = 0
    for path in sorted(base.glob("**/*.json")):
        if path not in expected:
            path.unlink()
            removed += 1
    for directory in sorted(base.glob("*"), reverse=True):
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    return removed


def _load_gzip_json(path: Path) -> dict[str, Any]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"compressed JSON state is not an object: {path}")
    return value


def _atomic_gzip_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
                compressed.write(dumps(value).encode("utf-8"))
            raw.flush()
            os.fsync(raw.fileno())
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _go_index_page(body: Any) -> list[dict[str, str]]:
    entries: list[dict[str, str]] = []
    previous: datetime | None = None
    for line_number, raw in enumerate(_payload_text(body).splitlines(), 1):
        if not raw.strip():
            continue
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as error:
            raise ValueError(f"invalid Go index JSON on line {line_number}") from error
        if not isinstance(value, dict):
            raise ValueError(f"Go index line {line_number} is not an object")
        path = value.get("Path")
        version = value.get("Version")
        timestamp = _timestamp(value.get("Timestamp"))
        if not isinstance(path, str) or not path or not isinstance(version, str) or not version:
            raise ValueError(f"Go index line {line_number} lacks Path or Version")
        if timestamp is None:
            raise ValueError(f"Go index line {line_number} has an invalid Timestamp")
        parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if previous is not None and parsed < previous:
            raise ValueError("Go index timestamps regressed within a page")
        previous = parsed
        entries.append({"path": path, "version": version, "timestamp": timestamp})
    return entries


def refresh_go_index(packages: Iterable[str], state_path: Path, fetch_text: FetchJSON,
                     collected_at: str, *, page_size: int = GO_INDEX_PAGE_SIZE,
                     max_pages: int = 500,
                     clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Refresh first/last index events for a fixed provider population.

    ``since`` includes its boundary. The checkpoint therefore remembers every
    path/version already consumed at the cursor timestamp and removes those
    duplicates on resume. Only target-module summaries are retained, not the
    tens of millions of feed rows.
    """
    if page_size <= 0 or page_size > GO_INDEX_PAGE_SIZE:
        raise ValueError(f"Go index page size must be in 1..{GO_INDEX_PAGE_SIZE}")
    names = sorted(set(
        name.strip() for name in packages if isinstance(name, str) and name.strip()
    ))
    if not names:
        raise ValueError("Go index target catalog is empty")
    targets = set(names)
    digest = queue_digest("go", names)
    started = clock()
    catalog_changed = False
    if state_path.is_file():
        state = _load_gzip_json(state_path)
        if state.get("version") != 1 or state.get("index_url") != GO_INDEX_URL:
            raise ValueError("Go index state has a different format or source")
        catalog_changed = state.get("catalog_digest") != digest
    else:
        state = {}
    if not state:
        state = {
            "version": 1,
            "index_url": GO_INDEX_URL,
            "catalog_digest": digest,
            "cursor": "",
            "cursor_seen": [],
            "complete": False,
            "histories": {},
        }
    state["catalog_digest"] = digest
    histories = state.get("histories")
    if not isinstance(histories, dict):
        raise ValueError("Go index state histories are not an object")
    cursor = state.get("cursor") if isinstance(state.get("cursor"), str) else ""
    cursor_seen = {
        (item[0], item[1]) for item in state.get("cursor_seen", [])
        if isinstance(item, list) and len(item) == 2
        and isinstance(item[0], str) and isinstance(item[1], str)
    }
    pages = requests = downloaded_bytes = entries_read = new_entries = matched_events = 0
    complete = False
    while max_pages <= 0 or pages < max_pages:
        query = {"limit": str(page_size)}
        if cursor:
            query["since"] = cursor
        url = f"{GO_INDEX_URL}?{urllib.parse.urlencode(query)}"
        body = fetch_text(url)
        requests += 1
        downloaded_bytes += len(body) if isinstance(body, (bytes, str)) else 0
        entries = _go_index_page(body)
        entries_read += len(entries)
        page_new = [
            entry for entry in entries
            if not (entry["timestamp"] == cursor
                    and (entry["path"], entry["version"]) in cursor_seen)
        ]
        new_entries += len(page_new)
        for entry in page_new:
            if entry["path"] not in targets:
                continue
            matched_events += 1
            history = histories.setdefault(entry["path"], {})
            event = {"version": entry["version"], "timestamp": entry["timestamp"]}
            if not isinstance(history.get("first"), dict):
                history["first"] = event
            history["last"] = event
        if entries:
            last_timestamp = entries[-1]["timestamp"]
            next_seen = {
                (entry["path"], entry["version"])
                for entry in entries if entry["timestamp"] == last_timestamp
            }
            if last_timestamp == cursor:
                next_seen.update(cursor_seen)
            if len(entries) >= page_size and not page_new:
                raise ValueError("Go index pagination made no progress at its since boundary")
            cursor = last_timestamp
            cursor_seen = next_seen
        pages += 1
        complete = len(entries) < page_size
        state.update({
            "cursor": cursor,
            "cursor_seen": [list(item) for item in sorted(cursor_seen)],
            "complete": complete,
            "histories": histories,
            "updated_at": collected_at,
        })
        if pages % 500 == 0 or complete:
            _atomic_gzip_json(state_path, state)
        if complete:
            break
    if pages and not complete:
        _atomic_gzip_json(state_path, state)
    elapsed = round(clock() - started, 3)
    return {
        "index_url": GO_INDEX_URL,
        "catalog_packages": len(names),
        "catalog_digest": digest,
        "catalog_changed": catalog_changed,
        "state_reset": False,
        "pages": pages,
        "requests": requests,
        "downloaded_bytes": downloaded_bytes,
        "entries_read": entries_read,
        "new_entries": new_entries,
        "matched_events": matched_events,
        "histories": len(histories),
        "cursor": cursor,
        "complete": complete,
        "elapsed_seconds": elapsed,
    }


def load_go_index_history(state_path: Path, packages: Iterable[str]) -> dict[str, Any]:
    names = [name.strip() for name in packages if isinstance(name, str) and name.strip()]
    targets = set(names)
    state = _load_gzip_json(state_path)
    if state.get("version") != 1 or state.get("index_url") != GO_INDEX_URL:
        raise ValueError("Go index state has a different format or source")
    if state.get("catalog_digest") != queue_digest("go", names):
        raise ValueError("Go index state belongs to a different provider catalog")
    if state.get("complete") is not True:
        raise ValueError("Go index state has not reached the end of the feed")
    histories = state.get("histories")
    if not isinstance(histories, dict):
        raise ValueError("Go index state histories are not an object")
    return {path: value for path, value in histories.items() if path in targets}


def collect_http_package(ecosystem: str, package: str, fetch_json: FetchJSON,
                         collected_at: str, *,
                         go_index: dict[str, Any] | None = None) -> tuple[dict[str, Any], int]:
    """Collect one package through official HTTP metadata; return record and requests."""
    if ecosystem == "go":
        if go_index is None:
            raise ValueError("Go collection requires a complete module-index history")
        history = go_index.get(package)
        if not isinstance(history, dict):
            raise ValueError("Go module is absent from the cached module-index feed")
        last = history.get("last")
        selected_version = last.get("version") if isinstance(last, dict) else None
        if not isinstance(selected_version, str) or not selected_version:
            raise ValueError("Go module index history has no selected version")
        escaped_path = _go_proxy_escape(package, path=True)
        base = f"{GO_PROXY_BASE}/{escaped_path}"
        escaped_selected = _go_proxy_escape(selected_version, path=False)
        mod_url = f"{base}/@v/{escaped_selected}.mod"
        mod_body = _payload_text(fetch_json(mod_url))
        return go_module_package(package, history, mod_body, mod_url, collected_at), 1
    if ecosystem == "hex":
        from .remaining_package_metadata import HEX_REPOSITORY, hex_package

        url = f"{HEX_REPOSITORY}/packages/{urllib.parse.quote(package, safe='')}"
        return hex_package(_payload_bytes(fetch_json(url)), package, url, collected_at), 1
    quoted = urllib.parse.quote(package, safe="" if ecosystem != "npm" else "@")
    if ecosystem == "pub":
        from .remaining_package_metadata import PUB_API, pub_package

        url = f"{PUB_API}/packages/{quoted}"
        return pub_package(_payload_json(fetch_json(url)), url, collected_at), 1
    if ecosystem == "pypi":
        url = f"{PYPI_BASE}/{quoted}/json"
        record = pypi_package(fetch_json(url), url, collected_at)
        if _normalized_pypi_name(record["package"]) != _normalized_pypi_name(package):
            raise ValueError(
                f"PyPI metadata package {record['package']!r} does not match provider {package!r}"
            )
        record["package"] = package
        return record, 1
    if ecosystem == "npm":
        url = f"{NPM_BASE}/{quoted}"
        return npm_package(fetch_json(url), url, collected_at), 1
    if ecosystem == "packagist":
        package_path = urllib.parse.quote(package, safe="/")
        url = f"{PACKAGIST_P2_BASE}/{package_path}.json"
        return packagist_package(fetch_json(url), package, url, collected_at), 1
    if ecosystem == "nuget":
        url = f"{NUGET_REGISTRATION_BASE}/{urllib.parse.quote(package.casefold(), safe='')}/index.json"
        request_count = 0

        def fetch_registration(request_url: str) -> Any:
            nonlocal request_count
            request_count += 1
            return fetch_json(request_url)

        return nuget_registration_package(
            fetch_registration(url), package, url, collected_at, fetch_registration
        ), request_count
    if ecosystem == "rubygems":
        versions_url = f"{RUBYGEMS_BASE}/versions/{quoted}.json"
        latest_url = f"{RUBYGEMS_BASE}/gems/{quoted}.json"
        return rubygems_package(fetch_json(versions_url), fetch_json(latest_url),
                                versions_url, latest_url, collected_at), 2
    if ecosystem == "crates":
        versions_url = f"{CRATES_API}/{quoted}"
        value = fetch_json(versions_url)
        crate = value.get("crate") if isinstance(value, dict) else None
        selected_name = crate.get("default_version") if isinstance(crate, dict) else None
        if not isinstance(selected_name, str) or not selected_name:
            raise ValueError("crates.io API metadata has no default version")
        dependencies_url = f"{CRATES_API}/{quoted}/{urllib.parse.quote(selected_name, safe='')}/dependencies"
        return crates_api_package(value, fetch_json(dependencies_url), versions_url,
                                  dependencies_url, collected_at), 2
    raise ValueError(f"unsupported HTTP package ecosystem: {ecosystem}")


def queue_digest(ecosystem: str, packages: Iterable[str]) -> str:
    payload = json.dumps([ecosystem, sorted(set(packages))], separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


def _queue_order_digest(ecosystem: str, packages: Iterable[str]) -> str:
    payload = json.dumps([ecosystem, list(packages)], separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(payload.encode()).hexdigest()


def _atomic_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(dumps(value))
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _remove_package_record(root: Path, ecosystem: str, package: str) -> bool:
    path = root / package_record_path(ecosystem, package)
    if not path.exists():
        return False
    path.unlink()
    parent = path.parent
    if parent.is_dir() and not any(parent.iterdir()):
        parent.rmdir()
    return True


def npm_change_page(value: Any) -> tuple[list[dict[str, Any]], int | str, int | None]:
    """Validate one npm CouchDB changes page without accepting embedded docs."""
    if not isinstance(value, dict) or not isinstance(value.get("results"), list):
        raise ValueError("npm changes response has no results array")
    last_sequence = value.get("last_seq")
    if not isinstance(last_sequence, (int, str)) or isinstance(last_sequence, bool):
        raise ValueError("npm changes response has no last_seq")
    pending = value.get("pending")
    if pending is not None and (not isinstance(pending, int) or isinstance(pending, bool)):
        raise ValueError("npm changes response has an invalid pending count")
    entries: list[dict[str, Any]] = []
    for raw in value["results"]:
        if not isinstance(raw, dict):
            raise ValueError("npm changes response contains a non-object result")
        package = raw.get("id")
        if not isinstance(package, str) or not package:
            raise ValueError("npm changes response contains a result without an id")
        if package.startswith("_"):
            continue
        entries.append({"package": package, "deleted": raw.get("deleted") is True})
    return entries, last_sequence, pending


def run_npm_replication(priority_packages: Iterable[str], state_path: Path, root: Path,
                        fetch_json: FetchJSON, collected_at: str, *,
                        priority_budget: int, change_budget: int, workers: int = 8,
                        initial_sequence: int | str = NPM_INITIAL_SEQUENCE,
                        pending_limit: int = 10_000,
                        clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Seed npm provider packages, then follow the bounded full-registry change feed.

    The fixed initial sequence prevents a failed first run from choosing a newer
    baseline and silently losing changes.  Once every priority package has one
    verdict, change IDs are queued from ``_changes`` and their full packuments are
    fetched separately because npm no longer supports ``include_docs=true``.
    Failed change packages stay in the bounded durable pending list even when the
    opaque feed cursor advances.
    """
    if priority_budget < 0 or change_budget < 0:
        raise ValueError("npm replication budgets must be non-negative")
    if pending_limit < 1 or change_budget > pending_limit:
        raise ValueError("npm change budget must fit within the pending limit")
    names = list(dict.fromkeys(
        name.strip() for name in priority_packages
        if isinstance(name, str) and name.strip()
    ))
    priority_digest = queue_digest("npm-priority", names)
    started = clock()
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("version") != 1 or state.get("source") != NPM_REPLICATION_BASE:
            raise ValueError("npm replication state has a different format or source")
        if state.get("priority_digest") != priority_digest:
            current = set(names)
            state["priority_digest"] = priority_digest
            for field in ("priority_attempted", "priority_completed", "priority_unavailable"):
                state[field] = sorted(current.intersection(state.get(field, [])))
            state["priority_failures"] = {
                package: details
                for package, details in state.get("priority_failures", {}).items()
                if package in current
            }
    else:
        state = {
            "version": 1,
            "source": NPM_REPLICATION_BASE,
            "since": initial_sequence,
            "initial_sequence": initial_sequence,
            "priority_digest": priority_digest,
            "priority_attempted": [],
            "priority_completed": [],
            "priority_unavailable": [],
            "priority_failures": {},
            "pending_changes": [],
            "updated_at": collected_at,
        }
    pending_values = state.get("pending_changes", [])
    if not isinstance(pending_values, list) or len(pending_values) > pending_limit:
        raise ValueError("npm replication pending changes exceed the configured limit")
    pending_by_name: dict[str, bool] = {}
    for entry in pending_values:
        if (not isinstance(entry, dict) or not isinstance(entry.get("package"), str)
                or not entry["package"]):
            raise ValueError("npm replication state contains an invalid pending change")
        pending_by_name[entry["package"]] = entry.get("deleted") is True

    root_value = fetch_json(f"{NPM_REPLICATION_BASE}/")
    if not isinstance(root_value, dict):
        raise ValueError("npm replication root is not an object")
    document_count = root_value.get("doc_count")
    update_sequence = root_value.get("update_seq")
    if not isinstance(document_count, int) or document_count < 1:
        raise ValueError("npm replication root has no positive doc_count")
    if not isinstance(update_sequence, (int, str)) or isinstance(update_sequence, bool):
        raise ValueError("npm replication root has no update_seq")

    requests = 1
    succeeded = unavailable = failures = removed = dependency_edges = 0
    priority_processed = change_processed = changes_received = ignored_changes = 0
    attempted = set(state.get("priority_attempted", []))
    completed = set(state.get("priority_completed", []))
    unavailable_names = set(state.get("priority_unavailable", []))
    priority_failures = (
        state.get("priority_failures", {})
        if isinstance(state.get("priority_failures"), dict) else {}
    )

    def collect(package: str) -> tuple[str, int, dict[str, Any] | None, Exception | None]:
        url = f"{NPM_BASE}/{urllib.parse.quote(package, safe='@')}"
        try:
            record = npm_package(fetch_json(url), url, collected_at)
            if record["package"] != package:
                raise ValueError(
                    f"npm metadata package {record['package']!r} does not match change {package!r}"
                )
            return package, 1, record, None
        except Exception as error:
            return package, 1, None, error

    def permanent(error: Exception) -> bool:
        details = _failure_details(error)
        return details.get("status_code") in {404, 405, 410, 451}

    def collect_batch(packages: list[str], *, priority: bool) -> None:
        nonlocal requests, succeeded, unavailable, failures, removed, dependency_edges
        nonlocal priority_processed, change_processed
        with ThreadPoolExecutor(max_workers=max(1, workers)) as executor:
            futures = [executor.submit(collect, package) for package in packages]
            for future in as_completed(futures):
                package, package_requests, record, error = future.result()
                requests += package_requests
                if priority:
                    priority_processed += 1
                    attempted.add(package)
                else:
                    change_processed += 1
                if error is None:
                    assert record is not None
                    publish_package_records(root, [record])
                    succeeded += 1
                    dependency_edges += len(record["dependencies"])
                    if priority:
                        completed.add(package)
                        unavailable_names.discard(package)
                        priority_failures.pop(package, None)
                    else:
                        pending_by_name.pop(package, None)
                    continue
                if permanent(error):
                    removed += int(_remove_package_record(root, "npm", package))
                    unavailable += 1
                    if priority:
                        unavailable_names.add(package)
                        completed.discard(package)
                        priority_failures.pop(package, None)
                    else:
                        pending_by_name.pop(package, None)
                    continue
                failures += 1
                details = _failure_details(error)
                if priority:
                    prior = priority_failures.get(package, {})
                    priority_failures[package] = {
                        "attempts": int(prior.get("attempts", 0)) + 1,
                        **details,
                    }

    # Retry old priority failures first, then give every new priority package one
    # verdict before reading the full-registry feed.
    priority_candidates = list(priority_failures)
    priority_candidates.extend(package for package in names if package not in attempted)
    collect_batch(priority_candidates[:priority_budget], priority=True)

    feed_requests = 0
    feed_pending: int | None = None
    if attempted == set(names):
        room = pending_limit - len(pending_by_name)
        page_limit = min(change_budget, room)
        if page_limit > 0:
            query = urllib.parse.urlencode({"since": state["since"], "limit": page_limit})
            change_value = fetch_json(f"{NPM_REPLICATION_BASE}/_changes?{query}")
            requests += 1
            feed_requests = 1
            entries, last_sequence, feed_pending = npm_change_page(change_value)
            changes_received = len(entries)
            ignored_changes = len(change_value["results"]) - len(entries)
            for entry in entries:
                pending_by_name[entry["package"]] = entry["deleted"]
            if len(pending_by_name) > pending_limit:
                raise ValueError("npm changes page exceeded the pending limit")
            state["since"] = last_sequence

        change_candidates: list[str] = []
        for package, deleted in list(pending_by_name.items()):
            if len(change_candidates) >= change_budget:
                break
            if deleted:
                removed += int(_remove_package_record(root, "npm", package))
                pending_by_name.pop(package, None)
                unavailable += 1
                change_processed += 1
            else:
                change_candidates.append(package)
        collect_batch(change_candidates, priority=False)

    state.update({
        "priority_attempted": sorted(attempted),
        "priority_completed": sorted(completed),
        "priority_unavailable": sorted(unavailable_names),
        "priority_failures": dict(sorted(priority_failures.items())),
        "pending_changes": [
            {"package": package, "deleted": deleted}
            for package, deleted in pending_by_name.items()
        ],
        "updated_at": collected_at,
    })
    _atomic_json(state_path, state)
    elapsed = round(clock() - started, 3)
    processed = priority_processed + change_processed
    return {
        "ecosystem": "npm",
        "replication_source": NPM_REPLICATION_BASE,
        "registry_documents": document_count,
        "registry_update_sequence": update_sequence,
        "initial_sequence": state["initial_sequence"],
        "since": state["since"],
        "priority_packages": len(names),
        "priority_processed": priority_processed,
        "priority_attempted": len(attempted),
        "priority_completed": len(completed),
        "priority_unavailable": len(unavailable_names),
        "priority_failures": len(priority_failures),
        "feed_requests": feed_requests,
        "feed_pending": feed_pending,
        "changes_received": changes_received,
        "ignored_changes": ignored_changes,
        "pending_changes": len(pending_by_name),
        "change_processed": change_processed,
        "succeeded": succeeded,
        "unavailable": unavailable,
        "failures": failures,
        "removed_records": removed,
        "requests": requests,
        "dependency_edges": dependency_edges,
        "processed": processed,
        "elapsed_seconds": elapsed,
        "throughput_packages_per_second": (
            round(processed / elapsed, 3) if elapsed > 0 else None
        ),
        "workers": max(1, workers),
        "pending_limit": pending_limit,
    }


def _failure_details(error: Exception) -> dict[str, Any]:
    result: dict[str, Any] = {"error": f"{type(error).__name__}: {error}"[:500]}
    category = getattr(error, "category", None)
    status_code = getattr(error, "status_code", None)
    if isinstance(category, str):
        result["category"] = category
    elif isinstance(error, TimeoutError):
        result["category"] = "timeout"
    if isinstance(status_code, int):
        result["status_code"] = status_code
    elif isinstance(error, urllib.error.HTTPError):
        result["status_code"] = error.code
    return result


def run_http_queue(ecosystem: str, packages: Iterable[str], state_path: Path, root: Path,
                   fetch_json: FetchJSON, collected_at: str, budget: int, *,
                   reconcile_queue: bool = False, refresh_complete: bool = False,
                   go_index: dict[str, Any] | None = None, workers: int = 1,
                   clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Run a fixed, resumable package queue and checkpoint bounded verdict groups.

    The queue digest prevents a cursor from being reused with a different population.
    Failed packages stay pending and record bounded diagnostic text. Scheduled refresh
    cycles give every package one verdict before starting the next cycle, so one
    permanently unavailable package cannot prevent successful records from refreshing.
    Production publishes the final queue checkpoint only after package records publish.
    """
    names = list(dict.fromkeys(
        name.strip() for name in packages if isinstance(name, str) and name.strip()
    ))
    digest = queue_digest(ecosystem, names)
    order_digest = _queue_order_digest(ecosystem, names)
    started = clock()
    state_changed = False
    if state_path.is_file():
        state = json.loads(state_path.read_text(encoding="utf-8"))
        if state.get("version") != 1 or state.get("ecosystem") != ecosystem:
            raise ValueError("package metadata queue state has a different format or ecosystem")
        if state.get("queue_digest") != digest:
            if not reconcile_queue:
                raise ValueError("package metadata queue changed; use a new state path")
            name_set = set(names)
            state["queue_digest"] = digest
            state["completed"] = sorted(name_set.intersection(state.get("completed", [])))
            state["failures"] = {
                package: failure for package, failure in state.get("failures", {}).items()
                if package in name_set
            }
            state["attempted"] = sorted(
                name_set.intersection(state.get("attempted", []))
            )
            state["cursor"] = 0
            state_changed = True
    else:
        state = {"version": 1, "ecosystem": ecosystem, "queue_digest": digest,
                 "queue_order_digest": order_digest,
                 "completed": [], "failures": {}, "attempted": [], "cursor": 0,
                 "cycle": 1, "cycle_started_at": collected_at}
        state_changed = True
    if state.get("queue_order_digest") != order_digest:
        state["queue_order_digest"] = order_digest
        state["cursor"] = 0
        state_changed = True
    completed = set(state.get("completed", []))
    failures = state.get("failures", {}) if isinstance(state.get("failures"), dict) else {}
    attempted = set(state.get("attempted", []))
    if "attempted" not in state:
        attempted = completed.union(failures)
        state["attempted"] = sorted(attempted)
        state_changed = True
    if "cycle" not in state:
        state["cycle"] = 1
        state_changed = True
    if refresh_complete and names and attempted == set(names):
        completed.clear()
        attempted.clear()
        state["completed"] = []
        state["attempted"] = []
        state["cursor"] = 0
        state["cycle"] = int(state.get("cycle", 1)) + 1
        state["cycle_started_at"] = collected_at
        state_changed = True
    if state_changed:
        _atomic_json(state_path, state)
    requests = succeeded = dated_records = dependency_edges = 0
    run_failures = final_429_failures = timeout_failures = 0
    # Resetting the cursor when priority order changes puts a new collision at the
    # front.  Within a stable order, rotation keeps a failed high-priority package
    # from consuming every bounded pass.
    start_index = int(state.get("cursor", 0)) % len(names) if names else 0
    order = list(range(start_index, len(names))) + list(range(0, start_index))
    candidates: list[tuple[int, str]] = []
    already_visited = attempted if refresh_complete else completed
    for index in order:
        package = names[index]
        if len(candidates) >= max(0, budget):
            break
        if package in already_visited:
            continue
        candidates.append((index, package))

    def collect(index: int, package: str) -> tuple[int, str, int, dict[str, Any] | None, Exception | None]:
        package_requests = 0

        def counted_fetch(url: str):
            nonlocal package_requests
            package_requests += 1
            return fetch_json(url)

        try:
            record, request_count = collect_http_package(
                ecosystem, package, counted_fetch, collected_at, go_index=go_index)
            assert request_count == package_requests
            return index, package, package_requests, record, None
        except Exception as error:  # each package is an independent durable queue item
            return index, package, package_requests, None, error

    worker_count = max(1, workers)

    def checkpoint_queue() -> None:
        state["completed"] = sorted(completed)
        state["attempted"] = sorted(attempted)
        state["failures"] = dict(sorted(failures.items()))
        _atomic_json(state_path, state)

    with ThreadPoolExecutor(max_workers=worker_count) as executor:
        verdict_number = 0
        batch_size = worker_count * 4
        for offset in range(0, len(candidates), batch_size):
            futures = [
                executor.submit(collect, index, package)
                for index, package in candidates[offset:offset + batch_size]
            ]
            for future in as_completed(futures):
                verdict_number += 1
                index, package, package_requests, record, error = future.result()
                if error is None:
                    assert record is not None
                    publish_package_records(root, [record])
                    completed.add(package)
                    attempted.add(package)
                    failures.pop(package, None)
                    succeeded += 1
                    dated_records += int(
                        record["first_version"] is not None
                        and record["last_version"] is not None
                    )
                    dependency_edges += len(record["dependencies"])
                else:
                    prior = failures.get(package, {})
                    details = _failure_details(error)
                    failures[package] = {
                        "attempts": int(prior.get("attempts", 0)) + 1,
                        **details,
                    }
                    attempted.add(package)
                    run_failures += 1
                    final_429_failures += int(details.get("status_code") == 429)
                    timeout_failures += int(details.get("category") == "timeout")
                requests += package_requests
                state["cursor"] = (index + 1) % len(names) if names else 0
                if verdict_number % 250 == 0:
                    checkpoint_queue()
    if candidates:
        checkpoint_queue()
    pending = [package for package in names if package not in completed]
    elapsed = round(clock() - started, 3)
    return {
        "ecosystem": ecosystem,
        "queue_digest": digest,
        "catalog_packages": len(names),
        "processed": len(candidates),
        "succeeded": succeeded,
        "run_failures": run_failures,
        "requests": requests,
        "dated_records": dated_records,
        "dependency_edges": dependency_edges,
        "final_429_failures": final_429_failures,
        "timeout_failures": timeout_failures,
        "elapsed_seconds": elapsed,
        "throughput_modules_per_second": (
            round(len(candidates) / elapsed, 3) if elapsed > 0 else None
        ),
        "workers": worker_count,
        "cycle": int(state.get("cycle", 1)),
        "attempted": len(attempted),
        "cycle_complete": attempted == set(names),
        "completed": len(completed),
        "pending": len(pending),
        "failures": len(failures),
        "complete": not pending and not failures,
    }
