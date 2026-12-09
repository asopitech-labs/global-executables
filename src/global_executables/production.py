"""Production-source acquisition with explicit, fail-closed coverage reporting.

The collector downloads upstream indexes, normalizes only executable evidence,
and writes resumable intermediate JSONL files.  It never upgrades a source to
exhaustive merely because an endpoint returned HTTP 200: registry sources that
require package-artifact inspection remain failed until their adapter has
completed that inspection.
"""
from __future__ import annotations

import gzip
import io
import json
import os
import platform
import sqlite3
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from collections.abc import Callable
from typing import Any

from .collectors import (coursier_apps, homebrew_metadata, jbang_catalog, package_files,
                         record, scoop_manifests, vcpkg_ports, vcpkg_tool_names,
                         winget_commands, windows_command, xmake_packages)
from .model import read_jsonl, valid_command, write_jsonl


USER_AGENT = "global-executables-production/1.0 (+https://github.com/asopitech-labs/global-executables)"

# A distribution is not one index.  Arch keeps almost everything outside `core`, and
# Debian's stable/main is a fraction of what the archive ships.
SOURCE_INDEXES = {
    "debian": [
        "https://deb.debian.org/debian/dists/stable/main/Contents-amd64.gz",
        "https://deb.debian.org/debian/dists/stable/contrib/Contents-amd64.gz",
        "https://deb.debian.org/debian/dists/stable/non-free/Contents-amd64.gz",
        "https://deb.debian.org/debian/dists/stable/non-free-firmware/Contents-amd64.gz",
        "https://deb.debian.org/debian/dists/sid/main/Contents-amd64.gz",
    ],
    "ubuntu": ["https://archive.ubuntu.com/ubuntu/dists/noble/Contents-amd64.gz"],
    "arch": [
        "https://geo.mirror.pkgbuild.com/core/os/x86_64/core.files",
        "https://geo.mirror.pkgbuild.com/extra/os/x86_64/extra.files",
        "https://geo.mirror.pkgbuild.com/multilib/os/x86_64/multilib.files",
    ],
    # MSYS2 ships Windows binaries through pacman databases, so the Arch reader applies.
    "msys2": [
        "https://repo.msys2.org/msys/x86_64/msys.files",
        "https://repo.msys2.org/mingw/mingw64/mingw64.files",
        "https://repo.msys2.org/mingw/ucrt64/ucrt64.files",
        "https://repo.msys2.org/mingw/clang64/clang64.files",
    ],
    "homebrew": ["https://formulae.brew.sh/api/formula.json"],
    # The official bucket list points at three third-party repositories, so the
    # owner cannot be assumed, and two of them default to `main` rather than `master`.
    "scoop": [f"https://codeload.github.com/{repository}/tar.gz/refs/heads/{branch}"
              for repository, branch in (
                  ("ScoopInstaller/Main", "master"), ("ScoopInstaller/Extras", "master"),
                  ("ScoopInstaller/Versions", "master"), ("ScoopInstaller/Nirsoft", "master"),
                  ("ScoopInstaller/PHP", "master"), ("ScoopInstaller/Java", "master"),
                  ("ScoopInstaller/Nonportable", "master"), ("niheaven/scoop-sysinternals", "main"),
                  ("matthewjberger/scoop-nerd-fonts", "master"), ("Calinou/scoop-games", "master"))],
    "winget": ["https://cdn.winget.microsoft.com/cache/source.msix"],
    # Official Windows images, read as archives rather than run.  Pinned by digest at
    # crawl time so the shipped command set of each release stays reproducible.
    # Apple publishes no manifest for the base command set, so it is read from an
    # installed system root and pinned to that system's build version.
    "macos": ["/"],
    # Built-ins are never files, so nothing else in this crawler can reach them.
    "shell": ["bash", "zsh", "ksh", "fish", "sh", "cmd"],
    "windows": [f"{repository}:{tag}" for repository, tag in (
        ("windows/servercore", "ltsc2025-amd64"), ("windows/servercore", "ltsc2022-amd64"),
        ("windows/nanoserver", "ltsc2025-amd64"), ("windows/nanoserver", "ltsc2022-amd64"))],
    # C and C++ distribute through several recipe repositories rather than one
    # registry, and each repository is a single snapshot tarball.
    "vcpkg": ["https://codeload.github.com/microsoft/vcpkg/tar.gz/refs/heads/master"],
    "xmake": ["https://codeload.github.com/xmake-io/xmake-repo/tar.gz/refs/heads/master"],
    # These channels directly declare the launcher name that their installers expose.
    # Maven coordinates may appear inside descriptors, but do not establish PATH names.
    "coursier": [
        "https://raw.githubusercontent.com/coursier/apps/main/listings/apps.json",
        "https://raw.githubusercontent.com/coursier/apps/main/listings/apps-contrib.json",
    ],
    "jbang": ["https://raw.githubusercontent.com/jbangdev/jbang-catalog/main/jbang-catalog.json"],
    "npm": ["https://replicate.npmjs.com/_all_docs"],
    "pypi": ["https://pypi.org/simple/"],
    "crates": ["https://index.crates.io/config.json"],
}
SOURCE_URLS = {source: urls[0] for source, urls in SOURCE_INDEXES.items()}
FILE_INDEX_SOURCES = {"debian", "ubuntu", "arch", "msys2"}
COLLECTED_SOURCES = FILE_INDEX_SOURCES | {"homebrew", "scoop", "winget", "windows", "macos", "shell",
                                          "vcpkg", "xmake", "coursier", "jbang"}
# A source whose upstream declares commands for only part of its population can never
# report the absence of a name, however completely its own index was read.
PARTIAL_DECLARATION_SOURCES = {"winget", "vcpkg", "xmake"}
# A recipe snapshot reports which packages it parsed, so their stale rows can be replaced.
REPARSED_PACKAGES = "_reparsed_packages"
PREBUILT_COMMANDS = "_prebuilt_commands"
GRAALVM_NATIVE_IMAGE_COMMANDS = "_graalvm_native_image_commands"


def reparsed_path(output: Path) -> Path:
    """Sidecar naming the packages a run re-parsed, read by tools/merge_observations.py.

    The collector replaces those packages' rows in its own output, but publication
    merges that output into the branch copy again; without the sidecar the merge
    re-added every row the collector had just replaced (#58).
    """
    return output.with_name(f"{output.stem}.reparsed.json")
PACMAN_IDENTITY = {"arch": ("arch", "archlinux"), "msys2": ("windows", "msys2")}
# There is no privileged observation of a base command set: every run samples one
# installed system.  Those samples accumulate rather than replace each other, so a
# second machine, architecture or release widens the coverage instead of erasing it.
ACCUMULATING_SOURCES = COLLECTED_SOURCES


def _merge_observations(rows: list[dict[str, Any]], output: Path,
                        reparsed: set[tuple[str, str]] | None = None) -> list[dict[str, Any]]:
    # A stable provider identity replaces its older metadata, while an executable that
    # disappeared from a moving upstream index remains durable evidence that the name
    # has been published before.
    #
    # `reparsed` names the `(ecosystem, package)` pairs whose recipe this run read and
    # parsed successfully.  For those the new rows are the whole answer: an older row
    # the current parser no longer produces was a parser mistake, not a command that
    # left upstream, so it is replaced rather than carried forward.  A package absent
    # from the snapshot keeps its durable rows.
    reparsed = reparsed or set()

    def identity(row: dict[str, Any]) -> tuple[Any, ...]:
        return row.get("command"), row.get("ecosystem"), row.get("package"), row.get("source")

    merged = {identity(row): row for row in rows}
    if output.is_file():
        for previous in read_jsonl(output):
            if (previous.get("ecosystem"), previous.get("package")) in reparsed:
                continue
            merged.setdefault(identity(previous), previous)
    return list(merged.values())


class ProductionSourceError(RuntimeError):
    """A source could not be collected to its declared completeness."""


def fetch(url: str, timeout: int = 300) -> tuple[bytes, dict[str, Any]]:
    started = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            return body, {
                "url": url,
                "final_url": response.url,
                "status_code": response.status,
                "downloaded_bytes": len(body),
                "duration_seconds": round(time.monotonic() - started, 3),
            }
    except (urllib.error.URLError, TimeoutError) as error:
        raise ProductionSourceError(f"download failed: {error}") from error


def _arch_text(body: bytes) -> str:
    if body[:4] == b"\x28\xb5\x2f\xfd":  # MSYS2 publishes its pacman databases zstd-compressed
        # Imported here so a collector that never meets zstd does not need the library.
        import zstandard
        body = zstandard.ZstdDecompressor().stream_reader(io.BytesIO(body)).read()
    blocks: list[str] = []
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:*") as archive:
        for member in archive:
            if not member.isfile() or not member.name.endswith("/files"):
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            package = member.name.rsplit("/", 1)[0]
            files = handle.read().decode("utf-8", "replace").rstrip("\n")
            blocks.append(f"%NAME%\n{package}\n%FILES%\n{files}")
    return "\n\n".join(blocks)


def _crawl_os(source: str, body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if source in {"debian", "ubuntu"}:
        text = gzip.decompress(body).decode("utf-8", "replace")
        rows = package_files(text, source, source_url)
    else:
        family, distribution = PACMAN_IDENTITY[source]
        rows = package_files(_arch_text(body), source, source_url,
                             family=family, distribution=distribution)
    return rows, {"status": "success", "coverage_kind": "exhaustive", "records": len(rows), "source": source_url}


MCR = "https://mcr.microsoft.com/v2"
MANIFEST_ACCEPT = ("application/vnd.docker.distribution.manifest.v2+json,"
                   "application/vnd.oci.image.manifest.v1+json")
# Windows layers store the filesystem under Files/.  These are the directories on the
# default PATH, which is what makes a file a command a user can type: System32 alone
# misses WMIC under Wbem, powershell, and the bundled OpenSSH client.
WINDOWS_EXEC_DIRS = ("files/windows/system32/", "files/windows/", "files/windows/syswow64/",
                     "files/windows/system32/wbem/",
                     "files/windows/system32/windowspowershell/v1.0/",
                     "files/windows/system32/openssh/")
WINDOWS_EXEC_SUFFIXES = (".exe", ".com", ".bat", ".cmd")


def _windows_image_rows(repository: str, tag: str, timeout: int) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """List the commands an official Windows image ships, pinned to its digest.

    The base command set is not packaged by anything, so it cannot be read from a
    registry — but a container layer is an ordinary tar, so the image can be inspected
    without running Windows.  The tag moves and the digest does not, so the digest is
    what the evidence cites.
    """
    request = urllib.request.Request(f"{MCR}/{repository}/manifests/{tag}",
                                     headers={"User-Agent": USER_AGENT, "Accept": MANIFEST_ACCEPT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        manifest = json.load(response)
        digest = response.headers.get("Docker-Content-Digest", "")
    reference = f"{repository}@{digest}" if digest else f"{repository}:{tag}"
    commands: dict[str, str] = {}
    downloaded = 0
    for layer in manifest.get("layers", []):
        blob = urllib.request.Request(f"{MCR}/{repository}/blobs/{layer['digest']}",
                                      headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(blob, timeout=timeout) as stream:
            with tarfile.open(fileobj=gzip.GzipFile(fileobj=stream), mode="r|") as archive:
                for member in archive:
                    if not member.isfile():
                        continue
                    normalised = member.name.replace("\\", "/")
                    path = normalised.lower()
                    if not path.startswith("files/"):
                        continue  # the image also carries a nested UtilityVM tree
                    # A command sits directly in one of these directories, not in a subtree.
                    if path.rsplit("/", 1)[0] + "/" not in WINDOWS_EXEC_DIRS:
                        continue
                    if not path.endswith(WINDOWS_EXEC_SUFFIXES):
                        continue
                    filename = normalised.rsplit("/", 1)[-1]
                    # The image ships ARP.EXE beside attrib.exe; NTFS is case-insensitive,
                    # so the command a user types folds to one name and must collide with
                    # the `arp` every Linux index already carries.
                    commands.setdefault(windows_command(filename).lower(), filename)
        downloaded += layer.get("size", 0)
    rows = [record(command, "windows", repository.rsplit("/", 1)[-1], tag, None, reference,
                   confidence="filesystem", source_type="os_package", package_system="windows-image",
                   distribution_family="windows", distribution=repository.rsplit("/", 1)[-1],
                   image_digest=digest or None, shipped_as=filename)
            for command, filename in sorted(commands.items())]
    return rows, {"status": "success", "coverage_kind": "exhaustive", "records": len(rows),
                  "source": reference, "image_digest": digest, "downloaded_bytes": downloaded,
                  "url": f"{MCR}/{repository}/manifests/{tag}", "final_url": reference,
                  "status_code": 200, "duration_seconds": 0.0}


MACOS_SYSTEM_VERSION = "System/Library/CoreServices/SystemVersion.plist"
MACOS_PATH_FILE = "etc/paths"
# Everything Apple ships lives under these; /usr/local/bin is where third-party
# installers land and Homebrew is collected as its own source.
MACOS_VENDOR_PREFIXES = ("/usr/bin", "/bin", "/usr/sbin", "/sbin", "/System/")


def _macos_rows(root: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Enumerate the base command set Apple ships, pinned to the OS build.

    Apple neither packages this set nor publishes a manifest for it, so it has to be
    read from an installed system.  The build version identifies the release as
    precisely as an image digest does for Windows, so that is what the evidence cites.
    """
    version_file = root / MACOS_SYSTEM_VERSION
    if not version_file.is_file():
        raise ProductionSourceError(f"not a macOS system root: {root}")
    import plistlib
    version = plistlib.loads(version_file.read_bytes())
    product = version.get("ProductVersion", "unknown")
    build = version.get("ProductBuildVersion", "unknown")
    machine = platform.machine()
    reference = f"macos@{product}-{build}-{machine}"

    path_file = root / MACOS_PATH_FILE
    declared = [line.strip() for line in path_file.read_text().splitlines()] if path_file.is_file() else []
    directories = [entry for entry in declared if entry.startswith(MACOS_VENDOR_PREFIXES)]
    commands: dict[str, str] = {}
    for entry in directories:
        directory = root / entry.lstrip("/")
        if not directory.is_dir():
            continue
        for name in os.listdir(directory):
            item = directory / name
            try:
                if item.is_dir():
                    continue
                executable = os.access(item, os.X_OK)
            except OSError:
                # Some system binaries refuse stat to an unprivileged reader; the name
                # still occupies a PATH directory, which is the evidence being collected.
                executable = True
            if executable:
                commands.setdefault(name, entry)
    if not commands:
        raise ProductionSourceError(f"no commands found under {directories}")
    rows = [record(command, "macos", "macos-base", product, None, reference,
                   confidence="filesystem", source_type="os_package", package_system="macos-base",
                   distribution_family="macos", distribution="macos",
                   os_build=build, os_arch=machine, shipped_in=directory)
            for command, directory in sorted(commands.items())]
    return rows, {"status": "success", "coverage_kind": "exhaustive", "records": len(rows),
                  "source": reference, "os_version": product, "os_build": build, "os_arch": machine,
                  "directories": directories, "downloaded_bytes": 0,
                  "url": reference, "final_url": reference, "status_code": 200, "duration_seconds": 0.0}


# A built-in is a name a user types that is never a file, so no filesystem or registry
# scan can reach it.  The set is fixed per shell release, and most shells will list it.
SHELL_INTROSPECTION = {
    "bash": (["-c", "compgen -b"], ["-c", 'printf %s "$BASH_VERSION"']),
    "zsh": (["-c", "print -l ${(ok)builtins}"], ["-c", 'printf %s "$ZSH_VERSION"']),
    "fish": (["-c", "builtin --names"], ["-c", "echo $version"]),
    "ksh": (["-c", "builtin"], ["-c", 'echo ${.sh.version}']),
}
# dash and cmd.exe cannot be asked, so their sets come from the specification and the
# vendor's own reference instead.  Both are stable and small.
DOCUMENTED_BUILTINS = {
    "sh": ("https://pubs.opengroup.org/onlinepubs/9699919799/idx/utilities.html", "POSIX.1-2017", (
        "break", ":", "continue", ".", "eval", "exec", "exit", "export", "readonly", "return",
        "set", "shift", "times", "trap", "unset", "alias", "bg", "cd", "command", "false", "fc",
        "fg", "getopts", "hash", "jobs", "kill", "newgrp", "pwd", "read", "true", "umask",
        "unalias", "wait", "type", "ulimit")),
    "cmd": ("https://learn.microsoft.com/windows-server/administration/windows-commands/cmd", "Windows", (
        "assoc", "break", "call", "cd", "chdir", "cls", "color", "copy", "date", "del", "dir",
        "dpath", "echo", "endlocal", "erase", "exit", "for", "ftype", "goto", "if", "keys", "md",
        "mkdir", "mklink", "move", "path", "pause", "popd", "prompt", "pushd", "rd", "rem", "ren",
        "rename", "rmdir", "set", "setlocal", "shift", "start", "time", "title", "type", "ver",
        "verify", "vol")),
}


def _shell_builtin_rows(shell: str, executable: str | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Record a shell's built-in commands, pinned to the shell release that defines them.

    Asking the shell is preferable to transcribing a manual: it is verifiable, and the
    set moves between releases — macOS' bash 3.2 declares 58 built-ins where Debian's
    bash 5.2 declares 61.
    """
    import shutil
    import subprocess
    if shell in DOCUMENTED_BUILTINS:
        reference, release, names = DOCUMENTED_BUILTINS[shell]
        version = release
    else:
        binary = executable or shutil.which(shell)
        if not binary:
            raise ProductionSourceError(f"shell is not installed here: {shell}")
        listing, probe = SHELL_INTROSPECTION[shell]
        names = [line.strip() for line in
                 subprocess.run([binary, *listing], capture_output=True, text=True,
                                timeout=60).stdout.splitlines() if line.strip()]
        # ksh lists absolute paths for its bundled utilities beside the true built-ins.
        names = [name for name in names if "/" not in name]
        version = subprocess.run([binary, *probe], capture_output=True, text=True,
                                 timeout=60).stdout.strip() or "unknown"
        reference = f"{shell}@{version}"
    # `.` and `..` are directory entries once converted to canonical file paths, and
    # any other name rejected by the model is equally unusable as published evidence.
    commands = sorted({name for name in names if valid_command(name)})
    if not commands:
        raise ProductionSourceError(f"shell reported no built-ins: {shell}")
    rows = [record(command, "shell", shell, version, None, reference,
                   confidence="direct", source_type="shell_builtin",
                   package_system="shell-builtin", shell=shell, shell_version=version)
            for command in commands]
    return rows, {"status": "success", "coverage_kind": "exhaustive", "records": len(rows),
                  "source": reference, "shell": shell, "shell_version": version,
                  "downloaded_bytes": 0, "url": reference, "final_url": reference,
                  "status_code": 200, "duration_seconds": 0.0}


def _crawl_scoop(body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read a Scoop bucket's manifests from its repository tarball."""
    manifests: list[tuple[str, dict[str, Any]]] = []
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as archive:
        for member in archive:
            if "/bucket/" not in member.name or not member.name.endswith(".json"):
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            try:
                manifests.append((member.name.rsplit("/", 1)[-1][:-5],
                                  json.loads(handle.read().decode("utf-8", "replace"))))
            except json.JSONDecodeError:
                continue
    if not manifests:
        raise ProductionSourceError(f"scoop bucket carried no manifests: {source_url}")
    rows = scoop_manifests(manifests, source_url)
    return rows, {"status": "success", "coverage_kind": "exhaustive", "records": len(rows),
                  "packages": len(manifests), "source": source_url}


def _crawl_winget(body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read winget's declared commands from the published source index."""
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        members = [name for name in archive.namelist() if name.lower().endswith("index.db")]
        if not members:
            raise ProductionSourceError(f"winget source carries no index: {source_url}")
        payload = archive.read(members[0])
    with tempfile.NamedTemporaryFile(suffix=".db") as handle:
        handle.write(payload)
        handle.flush()
        connection = sqlite3.connect(handle.name)
        try:
            pairs = list(connection.execute(
                "select commands.command, ids.id from commands_map"
                " join commands on commands.rowid = commands_map.command"
                " join manifest on manifest.rowid = commands_map.manifest"
                " join ids on ids.rowid = manifest.id"))
        finally:
            connection.close()
    rows = winget_commands(pairs, source_url)
    return rows, {"status": "success", "coverage_kind": "partial", "records": len(rows),
                  "packages": len({package for _, package in pairs}), "source": source_url,
                  "note": "winget declares Commands only for manifests that opt in"}


def _crawl_homebrew(body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    value = json.loads(body)
    rows = homebrew_metadata(value, source_url)
    return rows, {
        "status": "success",
        "coverage_kind": "exhaustive",
        "records": len(rows),
        "packages": len(value) if isinstance(value, list) else None,
        "source": source_url,
    }


def _json_object(body: bytes, source_url: str) -> dict[str, Any]:
    try:
        value = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ProductionSourceError(f"catalog is not valid JSON: {source_url}: {error}") from error
    if not isinstance(value, dict):
        raise ProductionSourceError(f"catalog root is not an object: {source_url}")
    return value


def _crawl_coursier(body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read one of Coursier's Main or Contrib app listings."""
    value = _json_object(body, source_url)
    registry = "coursier-contrib" if source_url.endswith("apps-contrib.json") else "coursier-main"
    rows = coursier_apps(value, registry, source_url)
    if not value or len(rows) != len(value):
        raise ProductionSourceError(
            f"coursier catalog has malformed app descriptors: {len(rows)} of {len(value)} parsed")
    prebuilt = {
        row["command"] for row in rows
        if "prebuilt" in value[row["package"]] or "prebuiltBinaries" in value[row["package"]]
    }
    graalvm = {
        row["command"] for row in rows
        if value[row["package"]].get("launcherType") == "graalvm-native-image"
    }
    return rows, {
        "status": "success", "coverage_kind": "exhaustive", "records": len(rows),
        "apps": len(value), "commands": len({row["command"] for row in rows}),
        "prebuilt_commands": len(prebuilt),
        "graalvm_native_image_commands": len(graalvm), "source": source_url,
        PREBUILT_COMMANDS: prebuilt, GRAALVM_NATIVE_IMAGE_COMMANDS: graalvm,
    }


def _crawl_jbang(body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read aliases, but never templates, from JBang's bounded default catalog."""
    value = _json_object(body, source_url)
    aliases = value.get("aliases")
    templates = value.get("templates", {})
    if not isinstance(aliases, dict) or not aliases:
        raise ProductionSourceError(f"jbang catalog carried no alias object: {source_url}")
    if not isinstance(templates, dict):
        raise ProductionSourceError(f"jbang catalog templates are not an object: {source_url}")
    rows = jbang_catalog(value, source_url)
    if len(rows) != len(aliases):
        raise ProductionSourceError(
            f"jbang catalog has malformed aliases: {len(rows)} of {len(aliases)} parsed")
    return rows, {
        "status": "success", "coverage_kind": "exhaustive", "records": len(rows),
        "aliases": len(aliases), "templates_excluded": len(templates), "source": source_url,
    }


def _tarball_members(body: bytes, keep: Callable[[str], bool]) -> dict[str, str]:
    """Read the text members a recipe repository snapshot carries, by relative path."""
    members: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(body), mode="r:gz") as archive:
        for member in archive:
            if not member.isfile() or not keep(member.name):
                continue
            handle = archive.extractfile(member)
            if handle is None:
                continue
            members[member.name.split("/", 1)[-1]] = handle.read().decode("utf-8", "replace")
    return members


def _crawl_vcpkg(body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read the tools vcpkg ports declare through `vcpkg_copy_tools`."""
    members = _tarball_members(body, lambda name: "/ports/" in name
                              and name.rsplit("/", 1)[-1] in {"portfile.cmake", "vcpkg.json"})
    ports: dict[str, dict[str, str]] = {}
    for path, text in members.items():
        parts = path.split("/")
        if len(parts) != 3 or parts[0] != "ports":
            continue
        ports.setdefault(parts[1], {})[parts[2]] = text
    if not ports:
        raise ProductionSourceError(f"vcpkg snapshot carried no ports: {source_url}")
    triples = []
    declaring = 0
    unresolved = 0
    for port, files in sorted(ports.items()):
        portfile = files.get("portfile.cmake", "")
        names, missing = vcpkg_tool_names(portfile)
        unresolved += missing
        if names:
            declaring += 1
        triples.append((port, _vcpkg_version(files.get("vcpkg.json", "")), portfile))
    rows = vcpkg_ports(triples, source_url)
    return rows, {"status": "success", "coverage_kind": "partial", "records": len(rows),
                  "packages": len(ports), "declaring_packages": declaring,
                  "unresolved_tool_names": unresolved, "source": source_url,
                  "note": "vcpkg names tools only in ports that call vcpkg_copy_tools",
                  REPARSED_PACKAGES: {("vcpkg", port) for port in ports}}


def _vcpkg_version(manifest: str) -> str | None:
    try:
        value = json.loads(manifest) if manifest else {}
    except json.JSONDecodeError:
        return None
    for key in ("version", "version-semver", "version-string", "version-date"):
        if isinstance(value.get(key), str):
            return value[key]
    return None


def _crawl_xmake(body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Read the packages xmake-repo declares as binaries."""
    members = _tarball_members(body, lambda name: "/packages/" in name and name.endswith("/xmake.lua"))
    definitions: dict[str, str] = {}
    for path, text in members.items():
        parts = path.split("/")
        if len(parts) != 4 or parts[0] != "packages":
            continue
        definitions[parts[2]] = text
    if not definitions:
        raise ProductionSourceError(f"xmake-repo snapshot carried no packages: {source_url}")
    rows = xmake_packages(sorted(definitions.items()), source_url)
    return rows, {"status": "success", "coverage_kind": "partial", "records": len(rows),
                  "packages": len(definitions), "declaring_packages": len(rows), "source": source_url,
                  "note": "xmake declares the package kind but never the installed command name",
                  REPARSED_PACKAGES: {("xmake", package) for package in definitions}}


def _crawl_index(source: str, body: bytes, source_url: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if source == "coursier":
        return _crawl_coursier(body, source_url)
    if source == "jbang":
        return _crawl_jbang(body, source_url)
    if source == "vcpkg":
        return _crawl_vcpkg(body, source_url)
    if source == "xmake":
        return _crawl_xmake(body, source_url)
    if source == "homebrew":
        return _crawl_homebrew(body, source_url)
    if source == "scoop":
        return _crawl_scoop(body, source_url)
    if source == "winget":
        return _crawl_winget(body, source_url)
    return _crawl_os(source, body, source_url)


def crawl_source(source: str, output: Path, timeout: int = 300) -> dict[str, Any]:
    if source not in SOURCE_INDEXES:
        raise ProductionSourceError(f"unknown production source: {source}")
    if source not in COLLECTED_SOURCES:
        raise ProductionSourceError(
            f"{source} requires a package-artifact inventory adapter; HTTP metadata alone is not executable evidence"
        )
    # A sidecar left by an earlier run must not outlive a run that failed or fell back.
    reparsed_path(output).unlink(missing_ok=True)
    rows: list[dict[str, Any]] = []
    indexes: list[dict[str, Any]] = []
    reparsed: set[tuple[str, str]] = set()
    observed_commands: set[str] = set()
    prebuilt_commands: set[str] = set()
    graalvm_native_image_commands: set[str] = set()
    catalog_items = 0
    templates_excluded = 0
    downloaded = 0
    coverage_kind = "exhaustive"
    for source_url in SOURCE_INDEXES[source]:
        if source == "shell":
            try:
                index_rows, index_coverage = _shell_builtin_rows(source_url)
            except ProductionSourceError as error:
                # A shell absent from this machine is simply not observed here.
                indexes.append({"status": "skipped", "coverage_kind": "partial",
                                "records": 0, "source": source_url, "reason": str(error)})
                coverage_kind = "partial"
                continue
            transfer = {"downloaded_bytes": 0}
        elif source == "macos":
            index_rows, index_coverage = _macos_rows(Path(source_url))
            transfer = {"downloaded_bytes": 0}
        elif source == "windows":
            repository, _, tag = source_url.rpartition(":")
            index_rows, index_coverage = _windows_image_rows(repository, tag, timeout)
            transfer = {"downloaded_bytes": index_coverage["downloaded_bytes"]}
        else:
            body, transfer = fetch(source_url, timeout)
            index_rows, index_coverage = _crawl_index(source, body, source_url)
        rows.extend(index_rows)
        observed_commands.update(row["command"] for row in index_rows)
        # The package set is bookkeeping for the merge, not part of the published report.
        reparsed |= index_coverage.pop(REPARSED_PACKAGES, set())
        prebuilt_commands |= index_coverage.pop(PREBUILT_COMMANDS, set())
        graalvm_native_image_commands |= index_coverage.pop(GRAALVM_NATIVE_IMAGE_COMMANDS, set())
        catalog_items += index_coverage.get("apps", index_coverage.get("aliases", 0))
        templates_excluded += index_coverage.get("templates_excluded", 0)
        downloaded += transfer["downloaded_bytes"]
        if index_coverage.get("coverage_kind") != "exhaustive":
            coverage_kind = index_coverage["coverage_kind"]
        indexes.append({**index_coverage, **transfer})
    if source in ACCUMULATING_SOURCES:
        rows = _merge_observations(rows, output, reparsed)
    write_jsonl(sorted(rows, key=lambda row: (row["command"], row["package"], row["source"])), output)
    if reparsed:
        reparsed_path(output).write_text(
            json.dumps({"packages": sorted([list(pair) for pair in reparsed])}, ensure_ascii=False) + "\n")
    result = {"status": "success", "coverage_kind": coverage_kind, "records": len(rows),
            "indexes": indexes, "index_count": len(indexes), "downloaded_bytes": downloaded,
            "source": indexes[-1].get("source", SOURCE_INDEXES[source][0]),
            "observed": [index.get("source") for index in indexes],
            "url": SOURCE_INDEXES[source][0], "final_url": indexes[-1].get("final_url"),
            "status_code": indexes[-1].get("status_code"),
            "duration_seconds": round(sum(i.get("duration_seconds", 0) for i in indexes), 3)}
    if source == "coursier":
        result.update({"apps": catalog_items, "commands": len(observed_commands),
                       "prebuilt_commands": len(prebuilt_commands),
                       "graalvm_native_image_commands": len(graalvm_native_image_commands)})
    elif source == "jbang":
        result.update({"aliases": catalog_items, "commands": len(observed_commands),
                       "templates_excluded": templates_excluded})
    return result


def crawl_sources(sources: list[str], output_dir: Path, report_path: Path, timeout: int = 300) -> dict[str, Any]:
    report: dict[str, Any] = {
        "status": "success",
        "coverage_kind": "exhaustive" if set(sources) <= (COLLECTED_SOURCES - PARTIAL_DECLARATION_SOURCES) else "partial",
        "declared_sources": sorted(SOURCE_URLS),
        "requested_sources": sorted(sources),
        "sources": {},
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    for source in sources:
        output = output_dir / f"{source}.jsonl"
        try:
            report["sources"][source] = crawl_source(source, output, timeout)
        except ProductionSourceError as error:
            try:
                stored = read_jsonl(output) if output.is_file() else []
            except (json.JSONDecodeError, OSError) as stored_error:
                stored = []
                error = ProductionSourceError(f"{error}; stored fallback is unreadable: {stored_error}")
            if stored:
                report["sources"][source] = {
                    "status": "fallback",
                    "coverage_kind": "unknown",
                    "records": len(stored),
                    "source": SOURCE_URLS.get(source, source),
                    "stored_source": str(output),
                    "error": str(error),
                }
                if report["status"] == "success":
                    report["status"] = "degraded"
                report["coverage_kind"] = "partial"
            else:
                report["sources"][source] = {
                    "status": "failed",
                    "coverage_kind": "unknown",
                    "records": 0,
                    "source": SOURCE_URLS.get(source, source),
                    "error": str(error),
                }
                report["status"] = "failed"
    report["failed"] = sorted(source for source, value in report["sources"].items() if value["status"] == "failed")
    report["fallbacks"] = sorted(source for source, value in report["sources"].items() if value["status"] == "fallback")
    report["uncollected"] = sorted(set(SOURCE_URLS) - set(report["sources"]))
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    return report
