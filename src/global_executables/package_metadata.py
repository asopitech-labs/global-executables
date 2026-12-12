"""Package-universe normalization and bounded registry collection.

The executable dictionary already maps a command to provider ``ecosystem`` and
``package``.  Those two fields are the foreign key for the records written here;
routes to the same package do not create another identity or a collision.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from .model import dumps, filename, shard

SCHEMA_VERSION = 1
ECOSYSTEM = re.compile(r"^[a-z][a-z0-9-]*$")
PYPI_BASE = "https://pypi.org/pypi"
NPM_BASE = "https://registry.npmjs.org"
RUBYGEMS_BASE = "https://rubygems.org/api/v1"
CRATES_DUMP = "https://static.crates.io/db-dump.tar.gz"
CRATES_API = "https://crates.io/api/v1/crates"
GO_PROXY_BASE = "https://proxy.golang.org/cached-only"
GO_MAX_VERSIONS = 2_000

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
    first = _release(dated[0][1], dated[0][0], source_url) if dated else None
    last = _release(dated[-1][1], dated[-1][0], source_url) if dated else None
    selected_value = versions.get(selected_name) if isinstance(selected_name, str) else None
    status = "known" if isinstance(selected_value, dict) else "unavailable"
    return _record("npm", package, first, last,
                   selected_name if isinstance(selected_name, str) else None,
                   _npm_dependencies(selected_value) if isinstance(selected_value, dict) else [],
                   [("versions-and-dependencies", source_url, "npm-full-packument")], collected_at,
                   dependency_status=status)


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


def go_module_package(package: str, version_infos: list[tuple[str, dict[str, Any], str]],
                      selected: dict[str, Any], latest_url: str, mod_body: str,
                      mod_url: str, collected_at: str) -> dict[str, Any]:
    """Normalize official Go proxy version records and the selected go.mod."""
    selected_version = selected.get("Version")
    if not isinstance(selected_version, str) or not selected_version:
        raise ValueError("Go proxy @latest response has no Version")
    dated = sorted(
        (timestamp, version, source_url)
        for version, info, source_url in version_infos
        if (timestamp := _timestamp(info.get("Time"))) is not None
    )
    return _record(
        "go", package,
        _release(dated[0][1], dated[0][0], dated[0][2]) if dated else None,
        _release(dated[-1][1], dated[-1][0], dated[-1][2]) if dated else None,
        selected_version, go_mod_dependencies(mod_body),
        [("versions", latest_url, "go-module-proxy-version-info"),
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


def provider_package_catalog(root: Path, ecosystems: Iterable[str]) -> dict[str, list[str]]:
    """Return provider packages in deterministic user-impact order.

    Packages claiming a command that has another provider package are collected
    first, followed by packages that cover the most commands.  This makes a
    bounded pass improve collision answers before filling the long tail.
    """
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
    return {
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


def collect_http_package(ecosystem: str, package: str, fetch_json: FetchJSON,
                         collected_at: str) -> tuple[dict[str, Any], int]:
    """Collect one package through official HTTP metadata; return record and requests."""
    if ecosystem == "go":
        escaped_path = _go_proxy_escape(package, path=True)
        base = f"{GO_PROXY_BASE}/{escaped_path}"
        list_url = f"{base}/@v/list"
        versions = sorted(set(_payload_text(fetch_json(list_url)).splitlines()))
        latest_url = f"{base}/@latest"
        selected = _payload_json(fetch_json(latest_url))
        if not isinstance(selected, dict):
            raise ValueError("Go proxy @latest response is not an object")
        selected_version = selected.get("Version")
        if not isinstance(selected_version, str) or not selected_version:
            raise ValueError("Go proxy @latest response has no Version")
        if selected_version not in versions:
            versions.append(selected_version)
        if len(versions) > GO_MAX_VERSIONS:
            raise ValueError(
                f"Go module has {len(versions)} versions; limit is {GO_MAX_VERSIONS}"
            )
        version_infos = []
        for version in versions:
            escaped_version = _go_proxy_escape(version, path=False)
            info_url = f"{base}/@v/{escaped_version}.info"
            try:
                info = (selected if version == selected_version
                        else _payload_json(fetch_json(info_url)))
            except Exception as error:
                # A cached list can retain a historical version whose content is
                # no longer served. Preserve the available history instead of
                # inventing a timestamp or losing the whole module record.
                if version != selected_version and getattr(error, "status_code", None) in {
                    404, 410, 451,
                }:
                    continue
                raise
            if not isinstance(info, dict):
                raise ValueError(f"Go proxy version response is not an object: {version}")
            source_url = latest_url if version == selected_version else info_url
            version_infos.append((version, info, source_url))
        escaped_selected = _go_proxy_escape(selected_version, path=False)
        mod_url = f"{base}/@v/{escaped_selected}.mod"
        mod_body = _payload_text(fetch_json(mod_url))
        return go_module_package(
            package, version_infos, selected, latest_url, mod_body, mod_url, collected_at,
        ), len(versions) + 2
    quoted = urllib.parse.quote(package, safe="" if ecosystem != "npm" else "@")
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
                   clock: Callable[[], float] = time.monotonic) -> dict[str, Any]:
    """Run a fixed, resumable package queue and checkpoint after every verdict.

    The queue digest prevents a cursor from being reused with a different population.
    Failed packages stay pending and record bounded diagnostic text. Scheduled refresh
    cycles give every package one verdict before starting the next cycle, so one
    permanently unavailable package cannot prevent successful records from refreshing.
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
    processed = requests = succeeded = dated_records = dependency_edges = 0
    run_failures = final_429_failures = timeout_failures = 0
    # Resetting the cursor when priority order changes puts a new collision at the
    # front.  Within a stable order, rotation keeps a failed high-priority package
    # from consuming every bounded pass.
    start_index = int(state.get("cursor", 0)) % len(names) if names else 0
    order = list(range(start_index, len(names))) + list(range(0, start_index))
    for index in order:
        package = names[index]
        already_visited = attempted if refresh_complete else completed
        if processed >= max(0, budget) or package in already_visited:
            continue
        processed += 1
        package_requests = 0

        def counted_fetch(url: str):
            nonlocal package_requests
            package_requests += 1
            return fetch_json(url)

        try:
            record, request_count = collect_http_package(
                ecosystem, package, counted_fetch, collected_at)
            assert request_count == package_requests
            publish_package_records(root, [record])
            completed.add(package)
            attempted.add(package)
            failures.pop(package, None)
            succeeded += 1
            dated_records += int(record["first_version"] is not None and record["last_version"] is not None)
            dependency_edges += len(record["dependencies"])
        except Exception as error:  # each package is an independent durable queue item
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
        state["completed"] = sorted(completed)
        state["attempted"] = sorted(attempted)
        state["failures"] = dict(sorted(failures.items()))
        _atomic_json(state_path, state)
    pending = [package for package in names if package not in completed]
    return {
        "ecosystem": ecosystem,
        "queue_digest": digest,
        "catalog_packages": len(names),
        "processed": processed,
        "succeeded": succeeded,
        "run_failures": run_failures,
        "requests": requests,
        "dated_records": dated_records,
        "dependency_edges": dependency_edges,
        "final_429_failures": final_429_failures,
        "timeout_failures": timeout_failures,
        "elapsed_seconds": round(clock() - started, 3),
        "cycle": int(state.get("cycle", 1)),
        "attempted": len(attempted),
        "cycle_complete": attempted == set(names),
        "completed": len(completed),
        "pending": len(pending),
        "failures": len(failures),
        "complete": not pending and not failures,
    }
