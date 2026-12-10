import json
import stat
import tarfile
import zipfile
from io import BytesIO

import pytest

from global_executables.production import (ACCUMULATING_SOURCES, COLLECTED_SOURCES,
                                           SDKMAN_CACHE_SCHEMA, SDKMAN_PARSER_REVISION,
                                           ProductionSourceError, _arch_text,
                                           _crawl_coursier, _crawl_hackage, _crawl_homebrew,
                                           _crawl_jbang,
                                           _crawl_os, _crawl_sdkman, _sdkman_archive_commands,
                                           _sdkman_hook_kind,
                                           _merge_observations, crawl_sources,
                                           reparsed_path, sdkman_cache_path)


def test_arch_archive_is_normalized_to_exhaustive_records():
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        payload = b"usr/bin/demo\nusr/share/doc/demo/readme\n"
        info = tarfile.TarInfo("demo-1/files")
        info.size = len(payload)
        archive.addfile(info, BytesIO(payload))
    rows, coverage = _crawl_os("arch", stream.getvalue(), "test://arch")
    assert [row["command"] for row in rows] == ["demo"]
    assert coverage["coverage_kind"] == "exhaustive"


def test_production_source_report_keeps_artifact_sources_failed(tmp_path):
    report = crawl_sources(["npm"], tmp_path / "intermediate", tmp_path / "report.json")
    assert report["status"] == "failed"
    assert report["sources"]["npm"]["status"] == "failed"
    assert "artifact" in report["sources"]["npm"]["error"]


def test_failed_collection_uses_a_stored_observation_without_erasing_it(tmp_path, monkeypatch):
    from global_executables import production

    output = tmp_path / "intermediate" / "debian.jsonl"
    output.parent.mkdir()
    stored = {"command": "kept", "ecosystem": "debian", "package": "kept",
              "source": "stored", "confidence": "filesystem"}
    output.write_text(json.dumps(stored) + "\n")

    def fail(*args, **kwargs):
        raise ProductionSourceError("upstream unavailable")

    monkeypatch.setattr(production, "crawl_source", fail)
    report = crawl_sources(["debian"], output.parent, tmp_path / "report.json")

    assert report["status"] == "degraded"
    assert report["failed"] == [] and report["fallbacks"] == ["debian"]
    assert report["sources"]["debian"]["status"] == "fallback"
    assert report["sources"]["debian"]["records"] == 1
    assert json.loads(output.read_text()) == stored


def test_every_locally_collected_source_accumulates_durable_observations(tmp_path):
    assert ACCUMULATING_SOURCES == COLLECTED_SOURCES
    output = tmp_path / "debian.jsonl"
    old = {"command": "old-name", "ecosystem": "debian", "package": "old-package",
           "source": "debian-index", "confidence": "filesystem"}
    shared_old = {"command": "shared", "ecosystem": "debian", "package": "old-package",
                  "version": "1", "source": "debian-index", "confidence": "filesystem"}
    output.write_text(json.dumps(old) + "\n" + json.dumps(shared_old) + "\n")
    shared_new = {**shared_old, "version": "2"}

    merged = _merge_observations([shared_new], output)

    assert old in merged
    assert shared_new in merged
    assert shared_old not in merged


def test_malformed_stored_observation_is_not_silently_discarded(tmp_path):
    output = tmp_path / "debian.jsonl"
    output.write_text('{not json}\n')

    with pytest.raises(json.JSONDecodeError):
        _merge_observations([], output)


def test_homebrew_formula_catalog_uses_declared_executable_inventory():
    rows, coverage = _crawl_homebrew(json.dumps([{"name": "demo", "versions": {"stable": "1.0"}, "homepage": "https://example.test", "executables": ["demo"]}]).encode(), "test://homebrew")
    assert rows[0]["command"] == "demo"
    assert coverage["coverage_kind"] == "exhaustive"


def test_coursier_catalog_reports_apps_effective_names_and_native_slices():
    body = json.dumps({
        "scala-experimental": {
            "name": "scala", "launcherType": "graalvm-native-image", "prebuiltBinaries": {}},
        "scala": {"launcherType": "prebuilt", "prebuiltBinaries": {}},
    }).encode()

    rows, coverage = _crawl_coursier(
        body, "https://raw.githubusercontent.com/coursier/apps/main/listings/apps.json")

    assert [(row["command"], row["package"], row["registry"]) for row in rows] == [
        ("scala", "scala", "coursier-main"),
        ("scala", "scala-experimental", "coursier-main"),
    ]
    assert coverage["apps"] == 2 and coverage["commands"] == 1
    assert coverage["prebuilt_commands"] == 1
    assert coverage["graalvm_native_image_commands"] == 1
    assert coverage["coverage_kind"] == "exhaustive"


def test_jbang_catalog_reports_aliases_and_excludes_templates():
    body = json.dumps({
        "aliases": {"hello": {"script-ref": "hello.java"}, "h2": {"script-ref": "g:a:1"}},
        "templates": {"github": {"file-refs": {"a": "b"}}},
    }).encode()

    rows, coverage = _crawl_jbang(body, "test://jbang")

    assert [row["command"] for row in rows] == ["h2", "hello"]
    assert coverage["aliases"] == coverage["records"] == 2
    assert coverage["templates_excluded"] == 1
    assert coverage["coverage_kind"] == "exhaustive"


def _tar_member(archive, name, payload):
    info = tarfile.TarInfo(name)
    info.size = len(payload)
    archive.addfile(info, BytesIO(payload))


def test_hackage_bulk_index_uses_latest_version_and_latest_revision():
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        _tar_member(archive, "demo/1.0/demo.cabal",
                    b"name: demo\nversion: 1.0\nexecutable old\n  main-is: Old.hs\n")
        _tar_member(archive, "demo/2.0/demo.cabal",
                    b"name: demo\nversion: 2.0\nexecutable first-revision\n  main-is: Main.hs\n")
        _tar_member(archive, "private/1/private.cabal",
                    b"name: private\nversion: 1\nexecutable helper\n  scope: private\n  main-is: H.hs\n")
        _tar_member(archive, "demo/2.0/demo.cabal",
                    b"name: demo\nversion: 2.0\nexecutable current\n  main-is: Main.hs\n")
        # A late tar entry for an older version must not replace the package maximum.
        _tar_member(archive, "demo/1.0/demo.cabal",
                    b"name: demo\nversion: 1.0\nexecutable stale-revision\n  main-is: Old.hs\n")

    rows, coverage = _crawl_hackage(stream.getvalue(), "test://01-index.tar.gz")

    assert [(row["command"], row["package"], row["version"]) for row in rows] == [
        ("current", "demo", "2.0")]
    assert coverage == {
        "status": "success", "coverage_kind": "exhaustive", "records": 1,
        "commands": 1, "packages": 2, "declaring_packages": 1,
        "private_executables_excluded": 1, "disabled_executables_excluded": 0,
        "source": "test://01-index.tar.gz", "_reparsed_packages": {
            ("hackage", "demo"), ("hackage", "private")},
    }


def test_java_channel_crawl_aggregates_bounded_catalog_metrics(tmp_path, monkeypatch):
    from global_executables import production

    main = json.dumps({
        "scala-experimental": {
            "name": "scala", "launcherType": "graalvm-native-image", "prebuilt": "main"},
        "scala": {"launcherType": "prebuilt", "prebuiltBinaries": {}},
    }).encode()
    contrib = json.dumps({
        "rsc": {"launcherType": "graalvm-native-image", "prebuilt": "contrib"},
        "plantuml": {},
    }).encode()
    jbang = json.dumps({
        "aliases": {"hello": {"script-ref": "hello.java"}},
        "templates": {"github": {"file-refs": {"a": "b"}}},
    }).encode()

    def fetch(url, timeout=300):
        body = jbang if "jbang" in url else contrib if url.endswith("apps-contrib.json") else main
        return body, {"downloaded_bytes": len(body)}

    monkeypatch.setattr(production, "fetch", fetch)
    report = production.crawl_sources(
        ["coursier", "jbang"], tmp_path / "intermediate", tmp_path / "report.json")

    coursier = report["sources"]["coursier"]
    assert coursier["apps"] == coursier["records"] == 4
    assert coursier["commands"] == 3
    assert coursier["prebuilt_commands"] == 2
    assert coursier["graalvm_native_image_commands"] == 2
    assert coursier["index_count"] == 2
    assert report["sources"]["jbang"]["aliases"] == 1
    assert report["sources"]["jbang"]["templates_excluded"] == 1
    assert report["coverage_kind"] == "exhaustive"


@pytest.mark.parametrize(("crawler", "body"), [
    (_crawl_coursier, b'{"broken": null}'),
    (_crawl_jbang, b'{"aliases": {"broken": null}}'),
])
def test_java_channel_catalogs_fail_closed_on_malformed_entries(crawler, body):
    with pytest.raises(ProductionSourceError, match="malformed"):
        crawler(body, "test://catalog")


def _zip_member(archive, name, mode, payload=b"#!/bin/sh\n"):
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = mode << 16
    archive.writestr(info, payload)


def _sdkman_default_zip_hook(extra=""):
    return ("#!/bin/bash\n"
            "#Post Hook: default-zip\n"
            "function __sdkman_post_installation_hook {\n"
            "    __sdkman_echo_debug \"No Linux 64bit post-install hook found.\"\n"
            "    __sdkman_echo_debug \"Moving $binary_input to $zip_output\"\n"
            "    mv -f \"$binary_input\" \"$zip_output\"\n"
            f"{extra}"
            "}\n").encode()


def test_sdkman_zip_uses_the_normalized_path_directory_and_real_filenames(tmp_path):
    artifact = tmp_path / "kotlin.zip"
    with zipfile.ZipFile(artifact, "w") as archive:
        _zip_member(archive, "kotlin-2.5.0/bin/kotlin", stat.S_IFREG | 0o755)
        _zip_member(archive, "kotlin-2.5.0/bin/kotlinc", stat.S_IFLNK | 0o777,
                    b"kotlin")
        _zip_member(archive, "kotlin-2.5.0/bin/kotlinc-chain", stat.S_IFLNK | 0o777,
                    b"kotlinc")
        _zip_member(archive, "kotlin-2.5.0/bin/kotlin.bat", stat.S_IFREG | 0o755)
        _zip_member(archive, "kotlin-2.5.0/bin/compiler.jar", stat.S_IFREG | 0o755)
        _zip_member(archive, "kotlin-2.5.0/bin/internal/helper", stat.S_IFREG | 0o755)
        _zip_member(archive, "kotlin-2.5.0/bin/README", stat.S_IFREG | 0o644)
        _zip_member(archive, "kotlin-2.5.0/bin/not-runnable", stat.S_IFLNK | 0o777,
                    b"README")
        _zip_member(archive, "kotlin-2.5.0/bin/broken", stat.S_IFLNK | 0o777,
                    b"missing")
        _zip_member(archive, "kotlin-2.5.0/bin/escape", stat.S_IFLNK | 0o777,
                    b"../../../outside")
        _zip_member(archive, "kotlin-2.5.0/bin/safe-relative", stat.S_IFLNK | 0o777,
                    b"../lib/real")
        _zip_member(archive, "kotlin-2.5.0/lib/real", stat.S_IFREG | 0o755)
        _zip_member(archive, "kotlin-2.5.0/README", stat.S_IFREG | 0o644)

    assert _sdkman_archive_commands(artifact, "zip") == [
        "kotlin", "kotlinc", "kotlinc-chain", "safe-relative"]


def test_sdkman_tar_and_root_only_distributions_follow_sdkmans_path_rules(tmp_path):
    tar_artifact = tmp_path / "clojure.tgz"
    with tarfile.open(tar_artifact, "w:gz") as archive:
        command = tarfile.TarInfo("clojure-tools/bin/clj")
        command.mode = 0o755
        command.size = 2
        archive.addfile(command, BytesIO(b"#!"))
        link = tarfile.TarInfo("clojure-tools/bin/clojure")
        link.type = tarfile.SYMTYPE
        link.linkname = "clj"
        archive.addfile(link)
        hardlink = tarfile.TarInfo("clojure-tools/bin/clj-hard")
        hardlink.type = tarfile.LNKTYPE
        hardlink.linkname = "clojure-tools/bin/clj"
        archive.addfile(hardlink)
    assert _sdkman_archive_commands(tar_artifact, "tar") == ["clj", "clj-hard", "clojure"]

    root_artifact = tmp_path / "lein.zip"
    with zipfile.ZipFile(root_artifact, "w") as archive:
        _zip_member(archive, "leiningen/lein", stat.S_IFREG | 0o755)
        _zip_member(archive, "leiningen/README", stat.S_IFREG | 0o644)
    assert _sdkman_archive_commands(root_artifact, "zip") == ["lein"]


def test_sdkman_only_accepts_the_exact_default_zip_template():
    assert _sdkman_hook_kind(_sdkman_default_zip_hook().decode()) == "zip"
    assert _sdkman_hook_kind(_sdkman_default_zip_hook(
        '    mv "$zip_output" "$zip_output.changed"\n').decode()) is None
    assert _sdkman_hook_kind(_sdkman_default_zip_hook().decode().replace(
        "No Linux 64bit post-install hook found.", "$(rm -f $zip_output)")) is None
    assert _sdkman_hook_kind(
        "#!/bin/bash\n#Post Hook: default-zip\nfunction hook { :; }\n") is None


def test_sdkman_accepts_the_exact_linux_java_tarball_template():
    hook = """#!/bin/bash
#Post Hook: linux-java-tarball
function __sdkman_post_installation_hook {
    __sdkman_echo_debug "A Linux hook was found."
    __sdkman_validate_binary_input "$binary_input" || return 1
    local present_dir="$(pwd)"
    local work_dir="${SDKMAN_DIR}/tmp/out"
    echo ""
    echo "Repackaging Java..."
    mkdir -p "$work_dir"
    /usr/bin/env tar zxf "$binary_input" -C "$work_dir"
    cd "$work_dir"
    /usr/bin/env zip -qyr "$zip_output" .
    cd "$present_dir"
    echo "Done repackaging..."
    rm -f "$binary_input"
    rm -rf "$work_dir"
}
function __sdkman_validate_binary_input {
    if ! tar tzf "$1" &> /dev/null; then
        echo "Download has failed"
        return 1
    fi
}
"""
    assert _sdkman_hook_kind(hook) == "tar"
    assert _sdkman_hook_kind(hook.replace(
        'rm -f "$binary_input"', 'mv "$work_dir" "$work_dir.changed"')) is None
    assert _sdkman_hook_kind(hook.replace(
        'echo "Repackaging Java..."', 'echo "$(rm -f $zip_output)"')) is None


def test_sdkman_accepts_the_exact_default_tarball_template():
    hook = """#!/bin/bash
#Post Hook: default-tarball
function __sdkman_post_installation_hook {
    __sdkman_echo_debug "No Linux hook found."
    __sdkman_check_commands_present || return 1
    __sdkman_validate_binary_input "$binary_input" || return 1
    local present_dir="$(pwd)"
    local work_dir="${SDKMAN_DIR}/tmp/out"
    echo ""
    __sdkman_echo_green "Repackaging..."
    mkdir -p "$work_dir"
    /usr/bin/env tar zxf "$binary_input" -C "$work_dir"
    cd "$work_dir"
    /usr/bin/env zip -qyr "$zip_output" .
    cd "$present_dir"
    __sdkman_echo_green "Done repackaging..."
    rm -f "$binary_input"
    rm -rf "$work_dir"
}
function __sdkman_validate_binary_input {
    if ! tar tzf "$1" &> /dev/null; then
        __sdkman_echo_red "Download failed"
        return 1
    fi
}
function __sdkman_check_commands_present {
    if ! which tar &> /dev/null || ! which gzip &> /dev/null; then
        __sdkman_echo_red 'tar and/or gzip not available on this system.'
        return 1
    fi
}
"""
    assert _sdkman_hook_kind(hook) == "tar"
    assert _sdkman_hook_kind(hook.replace(
        '__sdkman_echo_green "Repackaging..."', 'echo "safe"; mv x y')) is None


def test_sdkman_crawl_reuses_stable_rows_and_never_substitutes_candidate_ids(
        tmp_path, monkeypatch):
    from global_executables import production

    output = tmp_path / "sdkman.jsonl"
    cached = {"command": "mvn", "ecosystem": "sdkman", "package": "maven",
              "version": "3.9.16", "repository": None,
              "source": "https://broker.sdkman.io/download/maven/3.9.16/linuxx64",
              "confidence": "filesystem", "source_type": "language_package",
              "package_system": "sdkman", "language": "jvm",
              "registry": "sdkman-linuxx64", "distribution_family": "linux",
              "distribution": "linuxx64", "latest_version": "3.9.16"}
    output.write_text(json.dumps(cached) + "\n")
    sdkman_cache_path(output).write_text(json.dumps({
        "schema": SDKMAN_CACHE_SCHEMA,
        "parser_revision": SDKMAN_PARSER_REVISION,
        "platform": "linuxx64",
        "candidates": {"maven": {
            "version": "3.9.16",
            "source": "https://broker.sdkman.io/download/maven/3.9.16/linuxx64",
            "archive_kind": "zip",
            "commands": ["mvn"],
            "artifact_digest": "sha256:cached",
        }},
    }))

    def fake_fetch(url, timeout=300):
        if url.endswith("/candidates/all"):
            body = b"maven,scalacli"
        elif "/default/maven" in url:
            body = b"3.9.16"
        elif "/default/scalacli" in url:
            body = b"1.9.1"
        elif "/validate/" in url:
            body = b"valid"
        elif "/hooks/post/" in url:
            body = _sdkman_default_zip_hook()
        else:
            raise AssertionError(url)
        return body, {"downloaded_bytes": len(body), "source": url}

    downloaded = []

    def fake_fetch_to_path(url, path, timeout=300):
        downloaded.append(url)
        with zipfile.ZipFile(path, "w") as archive:
            _zip_member(archive, "scala-cli/bin/scala-cli", stat.S_IFREG | 0o755)
        return {"downloaded_bytes": path.stat().st_size, "final_url": url,
                "artifact_digest": "sha256:fixture"}

    monkeypatch.setattr(production, "fetch", fake_fetch)
    monkeypatch.setattr(production, "fetch_to_path", fake_fetch_to_path)
    rows, coverage = _crawl_sdkman(output, timeout=10)

    assert [(row["command"], row["package"]) for row in rows] == [
        ("mvn", "maven"), ("scala-cli", "scalacli")]
    assert "maven" not in {row["command"] for row in rows}
    assert downloaded == [
        "https://broker.sdkman.io/download/scalacli/1.9.1/linuxx64"]
    assert coverage["candidates_discovered"] == coverage["candidates_checked"] == 2
    assert coverage["artifacts_checked"] == coverage["artifacts_reused"] == 1
    assert coverage["commands"] == 2
    assert coverage["coverage_kind"] == "exhaustive"
    assert {json.loads(line)["command"] for line in output.read_text().splitlines()} == {
        "mvn", "scala-cli"}


def test_sdkman_crawl_reports_candidate_specific_hooks_as_partial(tmp_path, monkeypatch):
    from global_executables import production

    def fake_fetch(url, timeout=300):
        if url.endswith("/candidates/all"):
            body = b"custom,nostable"
        elif "/default/nostable" in url:
            raise ProductionSourceError("HTTP 400", status_code=400)
        elif "/default/" in url:
            body = b"1.0"
        elif "/validate/" in url:
            body = b"valid"
        elif "/hooks/post/" in url:
            body = b"#!/bin/bash\n#Post Hook: candidate-specific-rewrite\n"
        else:
            raise AssertionError(url)
        return body, {"downloaded_bytes": len(body)}

    monkeypatch.setattr(production, "fetch", fake_fetch)
    rows, coverage = _crawl_sdkman(tmp_path / "sdkman.jsonl", timeout=10)

    assert rows == []
    assert coverage["coverage_kind"] == "partial"
    assert coverage["unsupported_candidates"] == ["custom"]
    assert coverage["unavailable_candidates"] == ["nostable"]


def test_sdkman_crawl_reports_one_artifact_failure_and_continues(tmp_path, monkeypatch):
    from global_executables import production

    def fake_fetch(url, timeout=300):
        if url.endswith("/candidates/all"):
            body = b"broken,working"
        elif "/default/" in url:
            body = b"1.0"
        elif "/validate/" in url:
            body = b"valid"
        elif "/hooks/post/" in url:
            body = _sdkman_default_zip_hook()
        else:
            raise AssertionError(url)
        return body, {"downloaded_bytes": len(body)}

    def fake_fetch_to_path(url, path, timeout=300):
        if "/broken/" in url:
            raise ProductionSourceError("total transfer time exceeded")
        with zipfile.ZipFile(path, "w") as archive:
            _zip_member(archive, "working/bin/actual", stat.S_IFREG | 0o755)
        return {"downloaded_bytes": path.stat().st_size, "final_url": url,
                "artifact_digest": "sha256:fixture"}

    monkeypatch.setattr(production, "fetch", fake_fetch)
    monkeypatch.setattr(production, "fetch_to_path", fake_fetch_to_path)
    rows, coverage = _crawl_sdkman(tmp_path / "sdkman.jsonl", timeout=10)

    assert [(row["command"], row["package"]) for row in rows] == [("actual", "working")]
    assert coverage["failed_candidates"] == ["broken"]
    assert coverage["artifacts_checked"] == 1
    assert coverage["coverage_kind"] == "partial"


def test_sdkman_cache_reuses_zero_command_results_and_invalidates_parser_revisions(
        tmp_path, monkeypatch):
    from global_executables import production

    output = tmp_path / "sdkman.jsonl"
    downloads = []
    hook = [_sdkman_default_zip_hook()]

    def fake_fetch(url, timeout=300):
        if url.endswith("/candidates/all"):
            body = b"server"
        elif "/default/" in url:
            body = b"1.0"
        elif "/validate/" in url:
            body = b"valid"
        elif "/hooks/post/" in url:
            body = hook[0]
        else:
            raise AssertionError(url)
        return body, {"downloaded_bytes": len(body)}

    def fake_fetch_to_path(url, path, timeout=300):
        downloads.append(url)
        with zipfile.ZipFile(path, "w") as archive:
            _zip_member(archive, "server/README", stat.S_IFREG | 0o644)
        return {"downloaded_bytes": path.stat().st_size, "final_url": url,
                "artifact_digest": "sha256:empty"}

    monkeypatch.setattr(production, "fetch", fake_fetch)
    monkeypatch.setattr(production, "fetch_to_path", fake_fetch_to_path)

    first_rows, first = _crawl_sdkman(output, timeout=10)
    second_rows, second = _crawl_sdkman(output, timeout=10)

    assert first_rows == second_rows == []
    assert first["artifacts_checked"] == 1
    assert second["artifacts_reused"] == 1
    assert len(downloads) == 1

    hook[0] = b"#!/bin/bash\n#Post Hook: candidate-specific-rewrite\n"
    changed_rows, changed = _crawl_sdkman(output, timeout=10)
    assert changed_rows == []
    assert changed["artifacts_reused"] == 0
    assert changed["unsupported_candidates"] == ["server"]
    assert len(downloads) == 1
    hook[0] = _sdkman_default_zip_hook()

    cache = json.loads(sdkman_cache_path(output).read_text())
    cache["parser_revision"] = "old-parser"
    sdkman_cache_path(output).write_text(json.dumps(cache))
    _, invalidated = _crawl_sdkman(output, timeout=10)
    assert invalidated["artifacts_checked"] == 1
    assert len(downloads) == 2

    sdkman_cache_path(output).write_text('{"schema":')
    _, recovered = _crawl_sdkman(output, timeout=10)
    assert recovered["artifacts_checked"] == 1
    assert len(downloads) == 3

    sdkman_cache_path(output).write_text("[]")
    _, recovered_nonobject = _crawl_sdkman(output, timeout=10)
    assert recovered_nonobject["artifacts_checked"] == 1
    assert len(downloads) == 4


def test_sdkman_metadata_failure_after_checkpoint_keeps_new_rows_and_reparsed_sidecar(
        tmp_path, monkeypatch):
    from global_executables import production

    output = tmp_path / "sdkman.jsonl"
    output.write_text(json.dumps({
        "command": "old-name", "ecosystem": "sdkman", "package": "first",
        "version": "0.9", "source": "test://old",
    }) + "\n")

    def fake_fetch(url, timeout=300):
        if url.endswith("/candidates/all"):
            body = b"first,middle,last"
        elif "/default/middle" in url:
            raise ProductionSourceError("temporary metadata outage", status_code=503)
        elif "/default/" in url:
            body = b"1.0"
        elif "/validate/" in url:
            body = b"valid"
        elif "/hooks/post/" in url:
            body = _sdkman_default_zip_hook()
        else:
            raise AssertionError(url)
        return body, {"downloaded_bytes": len(body)}

    def fake_fetch_to_path(url, path, timeout=300):
        candidate = "first" if "/first/" in url else "last"
        with zipfile.ZipFile(path, "w") as archive:
            _zip_member(archive, f"{candidate}/bin/{candidate}-cmd", stat.S_IFREG | 0o755)
        return {"downloaded_bytes": path.stat().st_size, "final_url": url,
                "artifact_digest": f"sha256:{candidate}"}

    monkeypatch.setattr(production, "fetch", fake_fetch)
    monkeypatch.setattr(production, "fetch_to_path", fake_fetch_to_path)
    rows, coverage = _crawl_sdkman(output, timeout=10)

    assert [(row["command"], row["package"]) for row in rows] == [
        ("first-cmd", "first"), ("last-cmd", "last")]
    assert coverage["failed_candidates"] == ["middle"]
    assert coverage["coverage_kind"] == "partial"
    sidecar = json.loads(reparsed_path(output).read_text())
    assert sidecar["packages"] == [["sdkman", "first"], ["sdkman", "last"]]
    assert "old-name" not in output.read_text()


def _repository_tarball(members: dict[str, bytes]) -> bytes:
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, payload in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(payload)
            archive.addfile(info, BytesIO(payload))
    return stream.getvalue()


def test_vcpkg_snapshot_records_declared_tools_and_stays_partial():
    from global_executables.production import _crawl_vcpkg

    body = _repository_tarball({
        "vcpkg-master/ports/toolkit/portfile.cmake":
            b"vcpkg_copy_tools(TOOL_NAMES toolkit-run AUTO_CLEAN)\n",
        "vcpkg-master/ports/toolkit/vcpkg.json": b'{"name": "toolkit", "version": "1.4.0"}',
        "vcpkg-master/ports/headers/portfile.cmake": b"vcpkg_cmake_install()\n",
        "vcpkg-master/ports/headers/vcpkg.json": b'{"name": "headers", "version-string": "2.0.0"}',
    })
    rows, coverage = _crawl_vcpkg(body, "test://vcpkg")
    assert [(row["command"], row["package"], row["version"]) for row in rows] == [
        ("toolkit-run", "toolkit", "1.4.0")]
    assert coverage["packages"] == 2 and coverage["declaring_packages"] == 1
    # A port that installs a command without calling vcpkg_copy_tools names nothing,
    # so reading every port still cannot license a negative answer.
    assert coverage["coverage_kind"] == "partial"


def test_reparsed_vcpkg_ports_replace_their_stale_rows(tmp_path, monkeypatch):
    from global_executables import production

    output = tmp_path / "intermediate" / "vcpkg.jsonl"
    output.parent.mkdir()
    stale = [
        # Rows an older parser read out of openexr's comments.
        {"command": "not", "ecosystem": "vcpkg", "package": "openexr", "source": production.SOURCE_URLS["vcpkg"]},
        {"command": "exrcheck", "ecosystem": "vcpkg", "package": "openexr", "source": production.SOURCE_URLS["vcpkg"]},
        # A port that has left the snapshot keeps its durable evidence.
        {"command": "oldtool", "ecosystem": "vcpkg", "package": "retired", "source": production.SOURCE_URLS["vcpkg"]},
    ]
    output.write_text("".join(json.dumps(row) + "\n" for row in stale))
    body = _repository_tarball({
        "vcpkg-master/ports/openexr/portfile.cmake":
            b"vcpkg_copy_tools(\n  TOOL_NAMES\n    exr2aces\n    # not installed: exrcheck\n    exrinfo\n  AUTO_CLEAN\n)\n",
        "vcpkg-master/ports/openexr/vcpkg.json": b'{"name": "openexr", "version": "3.4.0"}',
    })
    monkeypatch.setattr(production, "fetch", lambda url, timeout=300: (body, {"downloaded_bytes": len(body)}))
    report = production.crawl_sources(["vcpkg"], tmp_path / "intermediate", tmp_path / "report.json")
    rows = [json.loads(line) for line in output.read_text().splitlines() if line.strip()]
    assert sorted((row["package"], row["command"]) for row in rows) == [
        ("openexr", "exr2aces"), ("openexr", "exrinfo"), ("retired", "oldtool")]
    # The package set is merge bookkeeping and never reaches the published report.
    assert production.REPARSED_PACKAGES not in json.dumps(report)


def test_xmake_snapshot_records_binary_packages_only():
    from global_executables.production import _crawl_xmake

    body = _repository_tarball({
        "xmake-repo-master/packages/d/demotool/xmake.lua":
            b'package("demotool")\n    set_kind("binary")\n    add_versions("1.3.1", "aa")\n',
        "xmake-repo-master/packages/d/demolib/xmake.lua":
            b'package("demolib")\n    set_kind("library")\n',
    })
    rows, coverage = _crawl_xmake(body, "test://xmake")
    assert [(row["command"], row["confidence"]) for row in rows] == [("demotool", "inferred")]
    assert coverage["packages"] == 2 and coverage["coverage_kind"] == "partial"


def test_reparsed_xmake_packages_drop_rows_for_names_no_longer_inferred(tmp_path, monkeypatch):
    from global_executables import production

    output = tmp_path / "intermediate" / "xmake.jsonl"
    output.parent.mkdir()
    source = production.SOURCE_URLS["xmake"]
    output.write_text("".join(json.dumps(row) + "\n" for row in [
        {"command": "autotools", "ecosystem": "xmake", "package": "autotools", "source": source},
        {"command": "meson", "ecosystem": "xmake", "package": "meson", "source": source, "version": "0.50.1"},
    ]))
    body = _repository_tarball({
        "xmake-repo-master/packages/a/autotools/xmake.lua":
            b'package("autotools")\n    set_kind("binary")\n    add_versions("1.0", "aa")\n',
        "xmake-repo-master/packages/m/meson/xmake.lua":
            b'package("meson")\n    set_kind("binary")\n    add_versions("1.12.1", "aa")\n'
            b'    add_versions("0.50.1", "bb")\n',
    })
    monkeypatch.setattr(production, "fetch", lambda url, timeout=300: (body, {"downloaded_bytes": len(body)}))
    production.crawl_sources(["xmake"], tmp_path / "intermediate", tmp_path / "report.json")
    rows = [json.loads(line) for line in output.read_text().splitlines() if line.strip()]
    assert [(row["command"], row["version"]) for row in rows] == [("meson", "1.12.1")]


def test_cpp_sources_never_claim_an_exhaustive_report(tmp_path, monkeypatch):
    from global_executables import production

    body = _repository_tarball({
        "vcpkg-master/ports/toolkit/portfile.cmake":
            b"vcpkg_copy_tools(TOOL_NAMES toolkit-run AUTO_CLEAN)\n",
        "vcpkg-master/ports/toolkit/vcpkg.json": b'{"name": "toolkit", "version": "1.4.0"}',
    })
    monkeypatch.setattr(production, "fetch", lambda url, timeout=300: (body, {"downloaded_bytes": len(body)}))
    report = production.crawl_sources(["vcpkg"], tmp_path / "intermediate", tmp_path / "report.json")
    assert report["status"] == "success"
    assert report["coverage_kind"] == "partial"
    assert report["sources"]["vcpkg"]["coverage_kind"] == "partial"
