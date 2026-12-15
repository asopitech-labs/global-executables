from io import BytesIO
import json
import re
import tarfile
import pathlib
import urllib.error
import urllib.parse
import zipfile

import pytest

import global_executables.registry_artifact as registry_artifact
from global_executables.collectors import npm_metadata
from global_executables.registry_artifact import _failure_state, _postgres_array
from global_executables.registry_state import load_state


def test_crates_binaries_come_from_the_dump_not_from_downloads(tmp_path, monkeypatch):
    """crates.io states bin_names per version, so no .crate is ever fetched."""
    dump = BytesIO()
    files = {
        "2026-08-19/metadata.json": b'{"timestamp": "2026-08-19T02:00:27Z"}',
        "2026-08-19/data/crates.csv": b"id,name,repository\n1,ripgrep,https://example.test/rg\n2,serde,\n",
        "2026-08-19/data/default_versions.csv": b"crate_id,version_id\n1,11\n2,22\n",
        "2026-08-19/data/versions.csv": (b"id,crate_id,num,yanked,bin_names\n"
                                         b'11,1,15.2.0,f,"{rg}"\n'
                                         b'22,2,1.0.229,f,{}\n'
                                         b'33,1,0.1.0,t,"{old-rg}"\n'),
    }
    with tarfile.open(fileobj=dump, mode="w:gz") as archive:
        for name, body in files.items():
            info = tarfile.TarInfo(name); info.size = len(body)
            archive.addfile(info, BytesIO(body))
    payload = dump.getvalue()

    class _Response:
        headers = {"Last-Modified": "Wed, 19 Aug 2026 02:00:00 GMT", "Content-Length": str(len(payload))}
        def __init__(self): self._stream = BytesIO(payload)
        def read(self, size=-1): return self._stream.read(size)
        def __enter__(self): return self
        def __exit__(self, *args): return False

    requested = []
    monkeypatch.setattr(registry_artifact, "content_length", lambda url, timeout=120: len(payload))
    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen",
                        lambda request, timeout=None: requested.append(request.full_url) or _Response())
    monkeypatch.setattr(registry_artifact, "fetch",
                        lambda *a, **k: pytest.fail("the dump must not trigger artifact downloads"))
    output = tmp_path / "crates.jsonl"
    state = {"page": 194, "seek": "abc", "cursor": 19300}

    report = registry_artifact._crawl_crates(state, output, 10, 10_000_000, 120)

    assert report["coverage_kind"] == "exhaustive" and report["complete"] is True
    assert report["catalog_size"] == 2 and report["crates_with_binaries"] == 1
    assert requested == [registry_artifact.CRATES_DB_DUMP, registry_artifact.CRATES_DB_DUMP]
    assert "page" not in state and "seek" not in state  # the retired cursor is dropped
    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert [(row["command"], row["package"], row["version"]) for row in rows] == [("rg", "ripgrep", "15.2.0")]


def test_postgres_array_literals_from_the_dump():
    assert _postgres_array("{rg}") == ["rg"]
    assert _postgres_array("{}") == []
    assert _postgres_array('{"cargo-add","cargo-rm"}') == ["cargo-add", "cargo-rm"]
    assert _postgres_array('{"with,comma"}') == ["with,comma"]
    assert _postgres_array("") == []


def test_permanent_registry_conditions_are_not_retryable_failures():
    state = {
        "failures": {
            "no-dist": "latest release has no wheel or sdist",
            "yanked": "crate has no non-yanked version: yanked",
            "transient": "HTTP Error 503: first byte timeout",
        },
        "retry_projects": ["no-dist", "old-source"],
        "retry_crates": ["yanked", "transient"],
    }
    failures, unavailable, _attempts = _failure_state(state)
    assert set(unavailable) == {"no-dist", "yanked"}
    assert set(failures) == {"transient"}
    assert state["retry_projects"] == ["old-source"]


def _http_error(code: str | int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.invalid/x", int(code), "gone", {}, None)


def test_withdrawn_and_route_collision_answers_are_permanent():
    """410 and 451 mean withdrawn; 405 is npm's answer for the package named "-"."""
    failures: dict[str, str] = {}
    unavailable: dict[str, str] = {}
    attempts: dict[str, int] = {}
    for name, code in (("gone", 410), ("legal", 451), ("-", 405), ("missing", 404)):
        registry_artifact._record_failure(failures, unavailable, name, _http_error(code), attempts)
    assert set(unavailable) == {"gone", "legal", "-", "missing"}
    assert failures == {} and attempts == {}


def test_an_unreadable_artifact_stops_being_retried_but_stays_on_the_record():
    failures: dict[str, str] = {}
    unavailable: dict[str, str] = {}
    attempts: dict[str, int] = {}
    error = zipfile.BadZipFile("File is not a zip file")
    for _ in range(registry_artifact.FAILURE_ATTEMPT_LIMIT - 1):
        registry_artifact._record_failure(failures, unavailable, "broken", error, attempts)
        assert "broken" in failures and "broken" not in unavailable
    registry_artifact._record_failure(failures, unavailable, "broken", error, attempts)
    assert failures == {} and attempts == {}
    assert unavailable["broken"].startswith("gave up after 3 attempts:")


def test_network_blips_never_exhaust_the_attempt_budget():
    """A DNS outage says nothing about the package, so it must not bury one."""
    failures: dict[str, str] = {}
    unavailable: dict[str, str] = {}
    attempts: dict[str, int] = {}
    blip = urllib.error.URLError("[Errno -3] Temporary failure in name resolution")
    for _ in range(registry_artifact.FAILURE_ATTEMPT_LIMIT * 3):
        registry_artifact._record_failure(failures, unavailable, "fine", blip, attempts)
    assert set(failures) == {"fine"} and unavailable == {} and attempts == {}


def test_fetch_retries_a_lost_lookup_but_gives_up_during_an_outage(monkeypatch):
    """A lost lookup is retried locally, while every request remains bounded."""
    monkeypatch.setattr(registry_artifact.time, "sleep", lambda _seconds: None)
    calls = []

    def flaky(request, timeout=None):
        calls.append(request.full_url)
        if len(calls) < 3:
            raise urllib.error.URLError("[Errno -3] Temporary failure in name resolution")
        class _Response:
            status = 200
            def read(self): return b"ok"
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return _Response()

    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", flaky)
    body, _ = registry_artifact.fetch("https://example.invalid/a", timeout=5)
    assert body == b"ok" and len(calls) == 3  # two blips absorbed

    # A timeout gets only the bounded request budget; later attempts belong to the durable queue.
    for reason in (TimeoutError("timed out"), urllib.error.URLError(TimeoutError("timed out"))):
        attempted = []
        monkeypatch.setattr(registry_artifact.urllib.request, "urlopen",
                            lambda request, timeout=None, _r=reason: (attempted.append(1), (_ for _ in ()).throw(_r))[0])
        with pytest.raises(registry_artifact.RegistryRequestError):
            registry_artifact.fetch("https://example.invalid/slow", timeout=5)
        assert len(attempted) == registry_artifact.REQUEST_ATTEMPTS

    always_down = lambda request, timeout=None: (_ for _ in ()).throw(
        urllib.error.URLError("[Errno -2] Name or service not known"))
    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", always_down)
    with pytest.raises(registry_artifact.RegistryRequestError) as raised:
        registry_artifact.fetch("https://example.invalid/b", timeout=5)
    assert raised.value.category == "network"


def test_fetch_retries_timeouts_with_a_bounded_budget_and_context(monkeypatch):
    monkeypatch.setattr(registry_artifact, "_last_request", {})
    monkeypatch.setattr(registry_artifact.time, "sleep", lambda _seconds: None)
    attempted = []

    def timed_out(request, timeout=None):
        attempted.append((request.full_url, timeout))
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", timed_out)

    with pytest.raises(registry_artifact.RegistryRequestError) as raised:
        registry_artifact.fetch("https://center2.conan.io/slow", timeout=7, attempts=3)

    error = raised.value
    assert len(attempted) == 3
    assert all(url == "https://center2.conan.io/slow" and timeout == 7 for url, timeout in attempted)
    assert error.category == "timeout"
    assert error.url == "https://center2.conan.io/slow"
    assert error.attempts == 3
    assert "center2.conan.io/slow" in str(error)


def test_head_requests_use_the_same_bounded_retry_contract(monkeypatch):
    monkeypatch.setattr(registry_artifact.time, "sleep", lambda _seconds: None)
    responses = [TimeoutError("timed out")]

    class _Response:
        status = 200
        headers = {"Content-Length": "17"}
        def read(self): return b""
        def __enter__(self): return self
        def __exit__(self, *args): return False

    def urlopen(request, timeout=None):
        if responses:
            raise responses.pop()
        return _Response()

    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", urlopen)

    assert registry_artifact.content_length("https://example.invalid/tool.nupkg", 3) == 17


def test_transient_retry_limit_blocks_an_item_and_removes_it_from_the_queue(tmp_path, monkeypatch):
    catalog = tmp_path / "tools.txt"
    registry_artifact.write_catalog(catalog, ["alpha"])
    error = registry_artifact.RegistryRequestError(
        "https://api.nuget.org/v3-flatcontainer/alpha/index.json", "timeout", 3, 45,
        "timed out", operation="nuget.index")
    monkeypatch.setattr(registry_artifact, "_nuget_tool_commands",
                        lambda *args: (_ for _ in ()).throw(error))
    monkeypatch.setattr(registry_artifact, "fetch",
                        lambda *args, **kwargs: (b'{"versions": ["1.0.0"]}', {"downloaded_bytes": 1}))
    state = {
        "tools_file": str(catalog), "cursor": 1,
        "failures": {"alpha": str(error)}, "retry_tools": ["alpha"],
        "retry_metadata": {"alpha": {"attempts": registry_artifact.TRANSIENT_RETRY_LIMIT - 1}},
    }

    report = registry_artifact._crawl_nuget(state, tmp_path / "nuget.jsonl", 1, 1_000_000, 120)

    assert report["retry_pending"] == 0 and report["blocked"] == 1
    assert state["retry_tools"] == []
    assert state["blocked"]["alpha"]["url"].endswith("/alpha/index.json")


def test_a_pinned_catalog_cannot_resume_against_a_different_order(tmp_path):
    catalog = tmp_path / "tools.txt"
    registry_artifact.write_catalog(catalog, ["alpha"])
    state = {"tools_file": str(catalog), "catalog_digest": "sha256:wrong", "cursor": 0}

    with pytest.raises(registry_artifact.RegistryCrawlError, match="catalog changed"):
        registry_artifact._crawl_nuget(state, tmp_path / "nuget.jsonl", 1, 1_000_000, 120)


def test_a_host_is_resolved_once_per_interval_not_once_per_request(monkeypatch):
    """A lookup per package is what the container's resolver gives way under."""
    import socket as socket_module

    lookups = []
    monkeypatch.setattr(socket_module, "getaddrinfo",
                        lambda host, port, *a: lookups.append(host) or [("fam", "type", 0, "", (host, port))])
    clock = [500.0]
    monkeypatch.setattr(registry_artifact.time, "monotonic", lambda: clock[0])

    registry_artifact.install_dns_cache()
    for _ in range(20):
        socket_module.getaddrinfo("proxy.golang.org", 443)
    assert lookups == ["proxy.golang.org"], "twenty requests must cost one lookup"

    socket_module.getaddrinfo("pypi.org", 443)  # a different host is its own entry
    clock[0] += registry_artifact.DNS_CACHE_SECONDS + 1
    socket_module.getaddrinfo("proxy.golang.org", 443)
    assert lookups == ["proxy.golang.org", "pypi.org", "proxy.golang.org"]


def test_a_slow_source_still_checkpoints_on_the_clock(monkeypatch):
    """200 Go modules can outlast the pass, and a pass killed before a checkpoint wrote nothing."""
    clock = [1000.0]
    monkeypatch.setattr(registry_artifact.time, "monotonic", lambda: clock[0])
    # The clock is module state; leaving a fake reading behind makes the next test see a
    # two-minute gap against the real clock and checkpoint when it should not.
    monkeypatch.setattr(registry_artifact, "_last_checkpoint", 0.0)
    registry_artifact._start_checkpoint_clock()

    assert registry_artifact._due_for_checkpoint(1) is False
    assert registry_artifact._due_for_checkpoint(2) is False
    clock[0] += registry_artifact.CHECKPOINT_SECONDS - 1
    assert registry_artifact._due_for_checkpoint(3) is False
    clock[0] += 2
    assert registry_artifact._due_for_checkpoint(4) is True, "the clock alone must be enough"
    # And the count still fires for a fast source that never waits.
    assert registry_artifact._due_for_checkpoint(registry_artifact.CHECKPOINT_INTERVAL) is True


def test_every_crawler_that_blocks_on_failures_can_revisit_one():
    """A source that refuses `exhaustive` while a failure stands must be able to retry it.

    Otherwise the cursor walks past a package that lost a DNS lookup, nothing ever
    brings it back, and the source is `partial` for good.  Found separately in
    Multiple registry implementations needed this invariant, so it is asserted rather
    than remembered.
    """
    import inspect

    source = inspect.getsource(registry_artifact)
    for name, function in vars(registry_artifact).items():
        if not name.startswith("_crawl_") or not callable(function):
            continue
        body = inspect.getsource(function)
        if "not failures" not in body or "_record_failure(" not in body:
            continue  # cannot strand a failure it never records, or never gates on one
        # Either shape works: queue it the moment it fails, or seed the queue from the
        # outstanding failures when the next pass starts.
        requeued = re.search(r"in failures and \w+ not in retry_\w+", body)
        seeded = re.search(r"for \w+ in failures:\s*\n\s*if \w+ not in retry_\w+:", body)
        assert requeued or seeded, (
            f"{name} blocks exhaustive on failures but never queues one for retry")
    assert source.count("not in retry_") >= 3


def test_source_package_budget_overrides_the_shared_budget(tmp_path, monkeypatch):
    seen = {}

    def spy(name):
        def runner(state, output, budget, byte_budget, timeout, checkpoint=None):
            seen[name] = budget
            return {"coverage_kind": "partial", "complete": False}
        return runner

    monkeypatch.setattr(registry_artifact, "_crawl_crates", spy("crates"))
    monkeypatch.setattr(registry_artifact, "_crawl_nuget", spy("nuget"))
    report = registry_artifact.crawl_registry_sources(
        ["nuget", "crates"], tmp_path / "state.json", tmp_path / "intermediate", tmp_path / "report.json",
        package_budget=1000, source_budgets={"crates": 10_000},
    )

    assert seen == {"nuget": 1000, "crates": 10_000}
    assert report["sources"]["crates"]["package_budget"] == 10_000


def test_registry_requests_use_host_specific_pacing(monkeypatch):
    slept = []
    monkeypatch.setattr(registry_artifact.time, "sleep", slept.append)
    monkeypatch.setattr(registry_artifact, "_last_request", {})

    registry_artifact._throttle("https://crates.io/api/v1/crates?per_page=100")
    assert slept == []  # the first request never waits
    registry_artifact._throttle("https://crates.io/api/v1/crates/demo/1.0.0/download")
    assert len(slept) == 1 and 0 < slept[0] <= 1.0

    registry_artifact._throttle("https://rubygems.org/api/v1/versions/demo.json")
    registry_artifact._throttle("https://rubygems.org/api/v1/gems/demo.json")
    assert len(slept) == 2 and 0 < slept[1] <= 0.1

    registry_artifact._throttle("https://pypi.org/simple/")
    registry_artifact._throttle("https://pypi.org/pypi/demo/json")
    assert len(slept) == 3 and 0 < slept[2] <= 0.1

    registry_artifact._throttle("https://static.crates.io/crates/demo/demo-1.0.0.crate")
    assert len(slept) == 3  # CDN mirrors and other registries keep their own pace


def test_fetch_backs_off_on_rate_limiting_instead_of_failing(monkeypatch):
    monkeypatch.setattr(registry_artifact, "_last_request", {})
    monkeypatch.setattr(registry_artifact.time, "sleep", lambda seconds: None)
    responses = [urllib.error.HTTPError("https://crates.io/x", 429, "Too Many Requests",
                                        {"Retry-After": "7"}, None)]

    class _Response:
        status = 200
        def read(self): return b"ok"
        def __enter__(self): return self
        def __exit__(self, *args): return False

    def fake_urlopen(request, timeout=None):
        if responses:
            raise responses.pop(0)
        return _Response()

    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", fake_urlopen)
    body, transfer = registry_artifact.fetch("https://crates.io/x", 120)

    assert body == b"ok" and transfer["status_code"] == 200
    assert transfer["attempts"] == 2 and transfer["response_statuses"] == [429, 200]
    assert registry_artifact._retry_after_seconds(
        urllib.error.HTTPError("u", 429, "", {"Retry-After": "7"}, None), 1) == 7.0
    assert registry_artifact._retry_after_seconds(
        urllib.error.HTTPError("u", 429, "", {}, None), 3) == 8.0


def test_fetch_retries_transient_server_errors(monkeypatch):
    monkeypatch.setattr(registry_artifact, "_last_request", {})
    sleeps = []
    monkeypatch.setattr(registry_artifact.time, "sleep", sleeps.append)
    errors = [
        urllib.error.HTTPError("https://center2.conan.io/x", 503, "Unavailable", {}, None),
        urllib.error.HTTPError("https://center2.conan.io/x", 502, "Bad Gateway", {}, None),
    ]

    class _Response:
        status = 200
        def read(self): return b"ok"
        def __enter__(self): return self
        def __exit__(self, *args): return False

    def fake_urlopen(request, timeout=None):
        return _Response() if not errors else (_ for _ in ()).throw(errors.pop(0))

    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", fake_urlopen)
    body, transfer = registry_artifact.fetch("https://center2.conan.io/x")

    assert body == b"ok" and transfer["status_code"] == 200
    assert transfer["attempts"] == 3 and transfer["response_statuses"] == [503, 502, 200]
    assert sleeps == [2.0, 4.0]


def test_fetch_surfaces_rate_limiting_once_the_attempts_run_out(monkeypatch):
    monkeypatch.setattr(registry_artifact, "_last_request", {})
    monkeypatch.setattr(registry_artifact.time, "sleep", lambda seconds: None)
    attempts = []

    def always_limited(request, timeout=None):
        attempts.append(1)
        raise urllib.error.HTTPError("https://crates.io/x", 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", always_limited)
    with pytest.raises(registry_artifact.RegistryRequestError) as raised:
        registry_artifact.fetch("https://crates.io/x", 120, attempts=3)
    assert len(attempts) == 3
    assert raised.value.status_code == 429
    assert raised.value.response_statuses == (429, 429, 429)


def test_a_source_cannot_claim_exhaustive_with_nothing_on_file(tmp_path, monkeypatch):
    """A cursor alone cannot prove exhaustive coverage without observations."""
    def empty_but_confident(state, output, budget, byte_budget, timeout, checkpoint=None):
        state["catalog_fulfillment_complete"] = True
        return {"coverage_kind": "exhaustive", "complete": True, "records": 0}

    def productive(state, output, budget, byte_budget, timeout, checkpoint=None):
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text('{"command": "demo"}\n')
        return {"coverage_kind": "exhaustive", "complete": True, "records": 1}

    monkeypatch.setattr(registry_artifact, "_crawl_nuget", empty_but_confident)
    monkeypatch.setattr(registry_artifact, "_crawl_crates", productive)
    report = registry_artifact.crawl_registry_sources(
        ["nuget", "crates"], tmp_path / "state.json", tmp_path / "intermediate", tmp_path / "report.json")

    nuget = report["sources"]["nuget"]
    assert nuget["coverage_kind"] == "partial" and nuget["complete"] is False
    assert nuget["observations"] == 0 and "no observations" in nuget["error"]
    persisted = registry_artifact.load_state(tmp_path / "state.json")
    assert persisted["sources"]["nuget"]["catalog_fulfillment_complete"] is False
    assert report["status"] == "failed"
    # A source that actually collected something keeps its claim.
    assert report["sources"]["crates"]["coverage_kind"] == "exhaustive"
    assert report["sources"]["crates"]["observations"] == 1


def test_crawl_marks_source_failures_as_failed(tmp_path, monkeypatch):
    def failed_source(*args, **kwargs):
        return {"failures": 1, "coverage_kind": "partial"}

    monkeypatch.setattr(registry_artifact, "_crawl_nuget", failed_source)
    report = registry_artifact.crawl_registry_sources(
        ["nuget"], tmp_path / "state.json", tmp_path / "intermediate", tmp_path / "report.json"
    )

    assert report["status"] == "partial"
    assert json.loads((tmp_path / "report.json").read_text())["status"] == "partial"


def test_source_level_transient_failure_is_durable_and_respects_due_time(tmp_path, monkeypatch):
    error = registry_artifact.RegistryRequestError(
        "https://codeload.github.com/conan-io/conan-center-index/tar.gz/refs/heads/master",
        "timeout", 3, 135, "timed out", operation="conan.catalog")

    monkeypatch.setattr(registry_artifact, "_crawl_conan",
                        lambda *args: (_ for _ in ()).throw(error))
    state_path = tmp_path / "state.json"
    report = registry_artifact.crawl_registry_sources(
        ["conan"], state_path, tmp_path / "intermediate", tmp_path / "report.json")

    assert report["status"] == "partial"
    assert report["sources"]["conan"]["retry_pending"] == 1
    saved = load_state(state_path)["sources"]["conan"]
    assert saved["source_failure"]["url"].endswith("conan-center-index/tar.gz/refs/heads/master")

    monkeypatch.setattr(registry_artifact, "_crawl_conan",
                        lambda *args: pytest.fail("source retry is not due yet"))
    report = registry_artifact.crawl_registry_sources(
        ["conan"], state_path, tmp_path / "intermediate", tmp_path / "report.json")
    assert report["sources"]["conan"]["retry_waiting"] == 1


def test_a_retry_before_its_due_time_is_persisted_but_not_retried(tmp_path, monkeypatch):
    catalog = tmp_path / "tools.txt"
    registry_artifact.write_catalog(catalog, ["alpha"])
    state = {
        "tools_file": str(catalog), "cursor": 1,
        "failures": {"alpha": "timed out"},
        "retry_tools": ["alpha"],
        "retry_metadata": {"alpha": {"next_attempt_at": "2999-01-01T00:00:00+00:00"}},
    }

    monkeypatch.setattr(registry_artifact, "_nuget_tool_commands",
                        lambda *args: pytest.fail("a retry scheduled in the future must not run"))
    report = registry_artifact._crawl_nuget(
        state, tmp_path / "nuget.jsonl", 10, 1_000_000, 120)

    assert report["processed"] == 0
    assert report["retry_pending"] == 1
    assert report["retry_waiting"] == 1


def test_conan_commits_each_item_when_checkpoint_interval_is_one(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    registry_artifact.write_catalog(catalog, ["demotool/1.0.0"])
    monkeypatch.setattr(registry_artifact, "_conan_package_commands",
                        lambda reference, timeout: (["demotool"], "https://example.invalid/manifest", 1, reference.partition("/")[2]))
    monkeypatch.setattr(registry_artifact, "CHECKPOINT_INTERVAL", 1)
    checkpoints = []

    registry_artifact._crawl_conan(
        {"recipes_file": str(catalog)}, tmp_path / "conan.jsonl", 10, 1_000_000, 120,
        lambda **updates: checkpoints.append(updates),
    )

    assert checkpoints and checkpoints[-1]["cursor"] == 1


def test_signal_stops_after_checkpoint_and_leaves_the_next_cursor(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    registry_artifact.write_catalog(catalog, ["alpha/1.0.0", "beta/1.0.0"])
    monkeypatch.setattr(registry_artifact, "_conan_package_commands",
                        lambda reference, timeout: ([reference.split("/", 1)[0]], "manifest", 1, reference.partition("/")[2]))
    calls = []

    def stop_after_first_item():
        calls.append(1)
        return len(calls) >= 1

    monkeypatch.setattr(registry_artifact, "interrupted", stop_after_first_item)
    state = {"recipes_file": str(catalog)}
    report = registry_artifact._crawl_conan(
        state, tmp_path / "conan.jsonl", 10, 1_000_000, 120)

    assert report["processed"] == 1 and report["cursor"] == 1
    assert state["cursor"] == 1


def test_windows_command_names_drop_the_extension_users_never_type():
    """`curl.exe` has to collide with `curl` or the cross-ecosystem index is useless."""
    from global_executables.collectors import windows_command, scoop_manifests, winget_commands
    assert windows_command("curl.exe") == "curl"
    assert windows_command("BASH.EXE") == "BASH"
    assert windows_command("run.cmd") == "run"
    assert windows_command(".exe") == ".exe"  # not an extension on its own
    assert windows_command("tar") == "tar"

    manifests = [
        ("ripgrep", {"version": "1.0", "bin": "rg.exe"}),
        ("aliased", {"version": "2.0", "bin": [["bin\\tool.exe", "mytool.exe"]]}),
        ("library", {"version": "3.0"}),
    ]
    rows = scoop_manifests(manifests, "https://example.test/bucket")
    assert [(r["command"], r["package"]) for r in rows] == [("rg", "ripgrep"), ("mytool", "aliased")]
    assert rows[0]["distribution_family"] == "windows"

    # winget's index carries silent-install switches beside real commands
    pairs = [("rg", "BurntSushi.ripgrep"), ("/VERYSILENT", "Some.Installer"), ("gh.exe", "GitHub.cli")]
    assert [r["command"] for r in winget_commands(pairs, "x")] == ["gh", "rg"]


def test_msys2_reuses_the_pacman_reader_with_a_windows_identity():
    from global_executables.collectors import package_files
    text = "%NAME%\nmsys2-runtime\n%FILES%\nusr/bin/bash.exe\nusr/bin/tar.exe\n"
    rows = package_files(text, "msys2", "https://repo.msys2.org/msys.files",
                         family="windows", distribution="msys2")
    assert [r["command"] for r in rows] == ["bash", "tar"]
    assert rows[0]["distribution_family"] == "windows" and rows[0]["distribution"] == "msys2"
    # the same reader keeps Arch's identity and its extensions
    arch = package_files("%NAME%\ncoreutils\n%FILES%\nusr/bin/ls\n", "arch", "x")
    assert arch[0]["distribution"] == "archlinux"


def test_nuget_never_claims_exhaustive_from_a_truncated_catalog(tmp_path, monkeypatch):
    catalog = tmp_path / "tools.txt"
    catalog.write_text("demo.tool\n")
    def fake_fetch(url, *args, **kwargs):
        if registry_artifact.NUGET_SEARCH in url:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)
            page = [{"id": "demo.tool"}] if query.get("skip", ["0"])[0] == "0" else []
            return json.dumps({"totalHits": 8619, "data": page}).encode(), {"downloaded_bytes": 1}
        return json.dumps({"versions": ["1.0.0"]}).encode(), {"downloaded_bytes": 1}

    monkeypatch.setattr(registry_artifact, "fetch", fake_fetch)
    monkeypatch.setattr(registry_artifact, "_nuget_tool_commands", lambda url, timeout: (["demo"], 5))
    state = {"tools_file": str(catalog), "catalog_truncated": True, "catalog_advertised": 8619}

    report = registry_artifact._crawl_nuget(state, tmp_path / "nuget.jsonl", 10, 1_000_000, 120)

    assert report["cursor"] == 1 and report["records"] == 1
    assert report["complete"] is False and report["coverage_kind"] == "partial"
    assert report["catalog_truncated"] is True and "sample" in report["note"]


def test_windows_image_commands_fold_case_and_cite_the_digest(monkeypatch):
    """The image ships ARP.EXE beside attrib.exe; both fold to what a user types."""
    import gzip as gziplib, io as iolib, tarfile as tarlib
    from global_executables import production

    stream = iolib.BytesIO()
    with tarlib.open(fileobj=stream, mode="w") as archive:
        for path in ("Files/Windows/System32/ARP.EXE", "Files/Windows/System32/attrib.exe",
                     "Files/Windows/System32/drivers/etc/hosts", "Files/Windows/System32/en-US/nested.exe",
                     "Files/Windows/notepad.exe", "Files/Windows/System32/readme.txt"):
            info = tarlib.TarInfo(path); info.size = 0
            archive.addfile(info, iolib.BytesIO(b""))
    layer = gziplib.compress(stream.getvalue())

    class _Response:
        def __init__(self, payload, headers=None):
            self._stream = iolib.BytesIO(payload); self.headers = headers or {}
        def read(self, size=-1): return self._stream.read(size)
        def __enter__(self): return self
        def __exit__(self, *args): return False

    manifest = json.dumps({"layers": [{"digest": "sha256:layer", "size": len(layer)}]}).encode()
    def fake_urlopen(request, timeout=None):
        if "manifests" in request.full_url:
            return _Response(manifest, {"Docker-Content-Digest": "sha256:pinned"})
        return _Response(layer)

    monkeypatch.setattr(production.urllib.request, "urlopen", fake_urlopen)
    rows, coverage = production._windows_image_rows("windows/nanoserver", "ltsc2022-amd64", 60)

    assert [row["command"] for row in rows] == ["arp", "attrib", "notepad"]
    assert coverage["image_digest"] == "sha256:pinned"
    # the tag moves, the digest does not, so the evidence cites the digest
    assert rows[0]["source"] == "windows/nanoserver@sha256:pinned"
    assert rows[0]["shipped_as"] == "ARP.EXE" and rows[0]["version"] == "ltsc2022-amd64"


def test_base_command_observations_accumulate_across_builds(tmp_path, monkeypatch):
    """No observation of a base command set is privileged; samples widen coverage."""
    from global_executables import production

    output = tmp_path / "macos.jsonl"
    output.write_text(json.dumps({"command": "only-on-intel", "package": "macos-base",
                                  "source": "macos@14.7.1-23H222-x86_64"}) + "\n")

    def observe(root):
        rows = [{"command": name, "package": "macos-base", "source": "macos@26.5.2-25F84-arm64"}
                for name in ("ls", "launchctl")]
        return rows, {"status": "success", "coverage_kind": "exhaustive", "records": len(rows),
                      "source": "macos@26.5.2-25F84-arm64", "downloaded_bytes": 0}

    monkeypatch.setattr(production, "_macos_rows", observe)
    coverage = production.crawl_source("macos", output, 60)

    rows = [json.loads(line) for line in output.read_text().splitlines()]
    assert {row["command"] for row in rows} == {"only-on-intel", "ls", "launchctl"}
    assert sorted({row["source"] for row in rows}) == ["macos@14.7.1-23H222-x86_64",
                                                       "macos@26.5.2-25F84-arm64"]
    # the report cites the build this run observed, not the filesystem root it read
    assert coverage["source"] == "macos@26.5.2-25F84-arm64"
    assert coverage["observed"] == ["macos@26.5.2-25F84-arm64"]


def test_shell_builtins_are_pinned_to_the_release_that_defines_them(monkeypatch):
    """The set moves between releases: macOS bash 3.2 has 58, Debian bash 5.2 has 61."""
    from global_executables import production

    class _Result:
        def __init__(self, stdout): self.stdout = stdout

    def fake_run(argv, **kwargs):
        return _Result("5.2.37(1)-release" if "BASH_VERSION" in argv[-1] else ".\n..\ncd\nexport\n\n[\n")

    monkeypatch.setattr(production.__dict__["__builtins__"]["__import__"]("shutil"), "which",
                        lambda name: f"/bin/{name}")
    monkeypatch.setattr(production.__dict__["__builtins__"]["__import__"]("subprocess"), "run", fake_run)
    rows, coverage = production._shell_builtin_rows("bash")

    assert [row["command"] for row in rows] == ["[", "cd", "export"]
    assert coverage["source"] == "bash@5.2.37(1)-release"
    assert rows[0]["source_type"] == "shell_builtin" and rows[0]["shell_version"] == "5.2.37(1)-release"


def test_shells_that_cannot_be_asked_come_from_their_specification():
    from global_executables import production
    rows, coverage = production._shell_builtin_rows("cmd")
    commands = {row["command"] for row in rows}
    # exactly the names no filesystem scan reaches
    assert {"path", "dir", "set", "copy", "del", "echo"} <= commands
    assert coverage["source"].startswith("https://learn.microsoft.com/")
    posix, _ = production._shell_builtin_rows("sh")
    commands = {row["command"] for row in posix}
    assert {"cd", "export", "trap", ":"} <= commands
    assert "." not in commands and ".." not in commands


def test_a_shell_absent_from_this_machine_is_not_observed_here(tmp_path, monkeypatch):
    from global_executables import production

    def only_bash(shell, executable=None):
        if shell != "bash":
            raise production.ProductionSourceError(f"shell is not installed here: {shell}")
        return ([{"command": "cd", "ecosystem": "shell", "package": "bash", "source": "bash@5"}],
                {"status": "success", "coverage_kind": "exhaustive", "records": 1,
                 "source": "bash@5", "downloaded_bytes": 0})

    monkeypatch.setattr(production, "_shell_builtin_rows", only_bash)
    monkeypatch.setitem(production.SOURCE_INDEXES, "shell", ["bash", "fish"])
    coverage = production.crawl_source("shell", tmp_path / "shell.jsonl", 60)

    assert coverage["records"] == 1
    assert coverage["coverage_kind"] == "partial"  # an unobserved shell is not a covered one
    assert [index["status"] for index in coverage["indexes"]] == ["success", "skipped"]


def test_an_unchanged_crates_dump_is_not_downloaded_again(tmp_path, monkeypatch):
    """The dump is republished daily; re-reading it costs 1.7GB to rewrite one file."""
    output = tmp_path / "crates.jsonl"
    output.write_text('{"command": "rg", "package": "ripgrep"}\n')

    class _Head:
        headers = {"Last-Modified": "Wed, 20 Aug 2026 02:00:00 GMT", "Content-Length": "1750000000"}
        def __enter__(self): return self
        def __exit__(self, *args): return False

    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", lambda request, timeout=None: _Head())
    monkeypatch.setattr(registry_artifact, "fetch",
                        lambda *a, **k: pytest.fail("an unchanged dump must not be fetched"))
    state = {"dump_last_modified": "Wed, 20 Aug 2026 02:00:00 GMT", "catalog_size": 319466,
             "dump_timestamp": "2026-08-20T02:00:21Z"}

    report = registry_artifact._crawl_crates(state, output, 10, 5_000_000_000, 120)

    assert report["unchanged"] is True and report["downloaded_bytes"] == 0
    assert report["coverage_kind"] == "exhaustive" and report["records"] == 1
    assert report["cursor"] == 319466


def test_no_crawler_shadows_its_checkpoint_callback():
    """Every crawler must retain the checkpoint callback handed to it."""
    import inspect

    for name in ("_crawl_crates", "_crawl_nuget"):
        source = inspect.getsource(getattr(registry_artifact, name))
        assert "\n    checkpoint = " not in source, f"{name} rebinds its checkpoint parameter"


def test_the_crates_dump_clears_verdicts_the_retired_path_left(tmp_path, monkeypatch):
    """One stale IncompleteRead held a complete crates.io at partial forever."""
    class _Head:
        headers = {"Last-Modified": "Thu, 21 Aug 2026 02:00:00 GMT", "Content-Length": "10"}
        def read(self): return b""
        def __enter__(self): return self
        def __exit__(self, *args): return False

    output = tmp_path / "crates.jsonl"
    output.write_text('{"command": "rg"}\n')
    monkeypatch.setattr(registry_artifact.urllib.request, "urlopen", lambda request, timeout=None: _Head())
    state = {"dump_last_modified": "Thu, 21 Aug 2026 02:00:00 GMT", "catalog_size": 319466,
             "failures": {"civ_map_generator": "IncompleteRead(0 bytes read)"},
             "unavailable": {"yanked-crate": "all versions are yanked"}}

    report = registry_artifact._crawl_crates(state, output, 10, 5_000_000_000, 120)

    assert report["failures"] == 0 and report["coverage_kind"] == "exhaustive"
    assert "failures" not in state or not state["failures"]


def test_a_catalog_written_uncompressed_is_still_readable(tmp_path):
    """Catalogs already published as plain text must keep working after the change."""
    plain = tmp_path / "names.txt"
    plain.write_text("alpha\nbeta\n\ngamma\n")
    assert registry_artifact.read_catalog(plain) == ["alpha", "beta", "gamma"]

    registry_artifact.write_catalog(plain, ["delta", "epsilon"])
    assert not plain.exists()  # the plain copy is replaced, not left to drift
    assert registry_artifact.read_catalog(plain) == ["delta", "epsilon"]
    assert registry_artifact.read_catalog(tmp_path / "absent.txt") == []


def test_nuget_derives_truncation_for_a_catalog_built_before_the_check(tmp_path, monkeypatch):
    """The catalog carried no verdict, so the source was about to claim a sample as complete."""
    catalog = tmp_path / "tools.txt"
    registry_artifact.write_catalog(catalog, [f"tool-{i}" for i in range(4000)])
    asked = []

    def fake_fetch(url, timeout=120, attempts=4):
        asked.append(url)
        if url.startswith(registry_artifact.NUGET_SEARCH):
            return json.dumps({"totalHits": 8619, "data": []}).encode(), {"downloaded_bytes": 1}
        return json.dumps({"versions": ["1.0.0"]}).encode(), {"downloaded_bytes": 1}

    monkeypatch.setattr(registry_artifact, "fetch", fake_fetch)
    monkeypatch.setattr(registry_artifact, "_nuget_tool_commands", lambda url, timeout: ([], 1))
    state = {"tools_file": str(catalog), "cursor": 4000}  # cursor already at the end

    report = registry_artifact._crawl_nuget(state, tmp_path / "nuget.jsonl", 10, 1_000_000, 120)

    assert state["catalog_advertised"] == 8619 and state["catalog_truncated"] is True
    assert report["complete"] is False and report["coverage_kind"] == "partial"
    assert any(url.startswith(registry_artifact.NUGET_SEARCH) for url in asked)


def test_nuget_partitions_the_term_space_to_pass_the_paging_cap(tmp_path, monkeypatch):
    """One query stops at 4,000 of 9,190 tools; the cap is per query, not per catalogue."""
    universe = {f"{letter}-tool-{index}": letter
                for letter in "abc" for index in range(3000)}
    asked = []

    def fake_fetch(url, timeout=120, attempts=4):
        asked.append(url)
        # parse_qs drops blank values by default, and the empty term is a real query
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)
        term, skip = query["q"][0], int(query["skip"][0])
        matching = sorted(name for name, letter in universe.items() if not term or letter == term)
        page = matching[skip:skip + 1000][:4000 - skip] if skip < 4000 else []
        return json.dumps({"totalHits": len(universe), "data": [{"id": n} for n in page]}).encode(), \
               {"downloaded_bytes": 1}

    monkeypatch.setattr(registry_artifact, "fetch", fake_fetch)
    monkeypatch.setattr(registry_artifact, "_nuget_tool_commands", lambda url, timeout: ([], 0))
    catalog = tmp_path / "tools.txt"
    state = {"tools_file": str(catalog)}

    registry_artifact._crawl_nuget(state, tmp_path / "nuget.jsonl", 0, 1_000_000, 120)

    # the empty query alone would have stopped at 4,000 of 9,000
    assert len(registry_artifact.read_catalog(catalog)) == len(universe)
    assert state["catalog_truncated"] is False
    assert sum(1 for url in asked if "q=a&" in url or "q=a%26" in url) > 0


def test_a_built_catalogue_survives_a_later_failure_in_the_same_pass(tmp_path, monkeypatch):
    """The catalogue is the expensive part of a pass; a hiccup after it must not undo it."""
    saved = []

    def spy(buffer=None, **updates):
        saved.append(dict(updates))

    calls = {"n": 0}

    def flaky(url, timeout=120, attempts=4):
        calls["n"] += 1
        if url.startswith(registry_artifact.NUGET_SEARCH):
            term = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query, keep_blank_values=True)["q"][0]
            page = [{"id": f"{term or '(empty)'}-tool"}] if int(
                urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["skip"][0]) == 0 else []
            return json.dumps({"totalHits": 37, "data": page}).encode(), {"downloaded_bytes": 1}
        raise OSError("IncompleteRead(846266 bytes read)")   # every inspection fails

    monkeypatch.setattr(registry_artifact, "fetch", flaky)
    catalog = tmp_path / "tools.txt"
    state = {"tools_file": str(catalog)}

    registry_artifact._crawl_nuget(state, tmp_path / "nuget.jsonl", 5, 1_000_000, 120, spy)

    # the verdict was checkpointed before any tool was inspected
    assert saved and saved[0] == {}
    assert state["catalog_advertised"] == 37
    assert len(registry_artifact.read_catalog(catalog)) == 37


def test_no_crawler_builds_a_catalogue_without_persisting_it(tmp_path):
    """A catalogue costs hundreds of requests; losing it to a later hiccup is the bug
    that hit multiple registries and was still open for three more sources."""
    import inspect
    unguarded = []
    for name in ("_crawl_nuget",):
        body = inspect.getsource(getattr(registry_artifact, name))
        built = body.find("write_catalog(")
        if built < 0:
            continue
        window = body[built:built + 400]
        if "checkpoint()" not in window:
            unguarded.append(name)
    assert unguarded == [], f"catalogue discarded on failure: {unguarded}"


def test_a_declared_entry_becomes_the_command_an_install_creates():
    """Live data carried '../bin/code-labs', '/arake', '' and '@scope/tool' as commands."""
    from global_executables.collectors import declared_command
    assert declared_command("../bin/code-labs") == "code-labs"
    assert declared_command("/arake") == "arake"
    assert declared_command("@scope/ivue-cli") == "ivue-cli"
    assert declared_command("bin\\tool.exe") == "tool.exe"
    assert declared_command("rg") == "rg"
    for nothing in ("", "   ", ".", "..", "/", None, 7):
        assert declared_command(nothing) is None

    # npm bin keys are declarations, not filesystem entries.
    rows = npm_metadata({"name": "@a/b", "version": "1.0",
                         "bin": {"": "x", "@a/ivue-cli": "y", "ok": "z"}}, "s")
    assert sorted(row["command"] for row in rows) == ["ivue-cli", "ok"]

    # A malformed `bin` (npm links nothing for it) must not abort a broad batch;
    # `"bin": true` stopped the npm registry crawl from 2026-10-23.
    for malformed in (True, False, None, 7, ["x"]):
        assert npm_metadata({"name": "m", "version": "1.0", "bin": malformed}, "s") == []


def test_a_budget_for_an_unselected_source_is_rejected(tmp_path):
    """CI kept --source-package-budget go=10000 after Go moved to local containers, and
    every run then died at argument parsing rather than crawling crates."""
    import subprocess, sys
    result = subprocess.run(
        [sys.executable, "tools/registry_artifact_crawl.py", "--source", "crates",
         "--source-package-budget", "go=10000", "--state", str(tmp_path / "s.json"),
         "--output-dir", str(tmp_path), "--report", str(tmp_path / "r.json")],
        capture_output=True, text=True, cwd=pathlib.Path(__file__).resolve().parents[1],
        env={"PYTHONPATH": "src", "PATH": "/usr/bin:/bin"})
    assert result.returncode == 2
    assert "for a selected source" in result.stderr


@pytest.mark.parametrize("source", ["go", "npm", "pypi", "rubygems", "packagist"])
def test_python_registry_runtime_rejects_transactional_sources(tmp_path, source):
    """Transactional sources have one supported runtime; Python must not be selectable."""
    state_path = tmp_path / f"{source}-state.json"
    state_path.write_text(json.dumps({"version": 1, "sources": {source: {}}}))

    with pytest.raises(registry_artifact.RegistryCrawlError,
                       match=f"unsupported registry source: {source}"):
        registry_artifact.crawl_registry_sources(
            [source], state_path, tmp_path / "intermediate", tmp_path / "report.json", package_budget=0)


def test_a_finished_catalogue_still_retries_what_failed(tmp_path, monkeypatch):
    """Six DNS blips held a fully-walked NuGet at partial with nothing left to walk."""
    catalog = tmp_path / "tools.txt"
    registry_artifact.write_catalog(catalog, ["alpha", "beta"])
    attempted = []

    def fake_fetch(url, timeout=120, attempts=4):
        attempted.append(url)
        return json.dumps({"versions": ["1.0.0"]}).encode(), {"downloaded_bytes": 1}

    monkeypatch.setattr(registry_artifact, "fetch", fake_fetch)
    monkeypatch.setattr(registry_artifact, "_nuget_tool_commands", lambda url, timeout: (["cmd"], 1))
    # the catalogue is already walked and two tools failed on a transient error
    state = {"tools_file": str(catalog), "cursor": 2, "catalog_advertised": 2,
             "catalog_truncated": False,
             "failures": {"alpha": "<urlopen error [Errno -3] Temporary failure in name resolution>"}}

    report = registry_artifact._crawl_nuget(state, tmp_path / "nuget.jsonl", 10, 1_000_000, 120)

    assert any("alpha" in url for url in attempted)   # it was reachable again
    assert report["failures"] == 0 and report["retry_pending"] == 0
    assert report["complete"] is True and report["coverage_kind"] == "exhaustive"
    assert report["cursor"] == 2  # a retry does not advance the catalogue cursor


def test_nuget_continuously_refreshes_completed_catalog_and_replaces_old_commands(tmp_path, monkeypatch):
    catalog = tmp_path / "tools.txt"
    registry_artifact.write_catalog(catalog, ["alpha", "beta"])
    output = tmp_path / "nuget.jsonl"
    output.write_text(
        json.dumps({"command": "old", "ecosystem": "nuget", "package": "alpha", "source": "old"}) + "\n" +
        json.dumps({"command": "keep", "ecosystem": "nuget", "package": "beta", "source": "keep"}) + "\n"
    )

    monkeypatch.setattr(registry_artifact, "fetch", lambda *args, **kwargs:
                        (json.dumps({"versions": ["2.0.0"]}).encode(), {"downloaded_bytes": 1}))
    monkeypatch.setattr(registry_artifact, "_nuget_tool_commands", lambda url, timeout: (["new"], 1))
    state = {"tools_file": str(catalog), "cursor": 2, "refresh_cursor": 0,
             "catalog_advertised": 2, "catalog_truncated": False,
             "unavailable": {"alpha": "HTTP 404: Not Found"}}

    report = registry_artifact._crawl_nuget(state, output, 1, 1_000_000, 120)

    rows = [json.loads(line) for line in output.read_text().splitlines()]
    # beta carries only a legacy/unknown check, so the refresh worked but live-catalog
    # fulfillment remains incomplete until beta records has_commands/no_commands.
    assert report["complete"] is False and report["refreshed"] == 1
    assert state["unavailable"] == {} and report["catalog_dead"] == 0
    assert state["refresh_cursor"] == 1
    assert state["catalog_size"] == 2 and state["catalog_complete"] is True
    assert {(row["package"], row["command"]) for row in rows} == {("alpha", "new"), ("beta", "keep")}


def _conan_index_tarball(recipes: dict[str, str]) -> bytes:
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        for name, versions in recipes.items():
            payload = ("versions:\n" + versions).encode()
            info = tarfile.TarInfo(f"conan-center-index-master/recipes/{name}/config.yml")
            info.size = len(payload)
            archive.addfile(info, BytesIO(payload))
    return stream.getvalue()


def _conan_remote(manifest: str) -> dict[str, bytes]:
    base = "https://center2.conan.io/v2/conans"
    return {
        f"{base}/demotool/1.3.1/_/_/revisions":
            b'{"revisions": [{"revision": "rr0", "time": "2025-01-01T00:00:00.000+0000"},'
            b' {"revision": "rr1", "time": "2026-01-01T00:00:00.000+0000"}]}',
        f"{base}/demotool/1.3.1/_/_/revisions/rr1/search":
            b'{"winpkg": {"settings": {"os": "Windows"}}, "linpkg": {"settings": {"os": "Linux"}}}',
        f"{base}/demotool/1.3.1/_/_/revisions/rr1/packages/linpkg/revisions":
            b'{"revisions": [{"revision": "pr1", "time": "2026-01-02T00:00:00.000+0000"}]}',
        f"{base}/demotool/1.3.1/_/_/revisions/rr1/packages/linpkg/revisions/pr1/files/conanmanifest.txt":
            manifest.encode(),
        f"{base}/demolib/2.0.0/_/_/revisions":
            b'{"revisions": [{"revision": "rr9", "time": "2026-01-01T00:00:00.000+0000"}]}',
        f"{base}/demolib/2.0.0/_/_/revisions/rr9/search": b"{}",
    }


def test_conan_commands_come_from_the_built_package_not_the_recipe(tmp_path, monkeypatch):
    manifest = (pathlib.Path(__file__).parents[1] / "fixtures/collectors/conanmanifest.txt").read_text()
    index = _conan_index_tarball({"demotool": '  "1.2.0":\n    folder: all\n  "1.3.1":\n    folder: all\n',
                                  "demolib": '  "2.0.0":\n    folder: all\n'})
    responses = {registry_artifact.CONAN_INDEX: index, **_conan_remote(manifest)}

    def fake_fetch(url, timeout=120, attempts=4):
        if url not in responses:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return responses[url], {"downloaded_bytes": len(responses[url])}

    monkeypatch.setattr(registry_artifact, "fetch", fake_fetch)
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"version": 1, "sources": {
        "conan": {"recipes_file": str(tmp_path / "conan-recipes.txt")}}}))
    report = registry_artifact.crawl_registry_sources(
        ["conan"], state, tmp_path / "intermediate", tmp_path / "report.json",
        package_budget=10)
    conan = report["sources"]["conan"]
    rows = [json.loads(line) for line in (tmp_path / "intermediate/conan.jsonl").read_text().splitlines() if line.strip()]

    # The newest declared version is inspected, and a Linux build is preferred so the
    # recorded commands carry no Windows suffix.
    assert [(row["package"], row["command"], row["version"]) for row in rows] == [
        ("demotool", "demotool", "1.3.1"), ("demotool", "demotool-1.2", "1.3.1")]
    assert {row["confidence"] for row in rows} == {"filesystem"}
    assert rows[0]["source"].endswith("/conanmanifest.txt")
    assert conan["cursor"] == 2 and conan["catalog_size"] == 2 and conan["failures"] == 0
    # A recipe nobody has built states nothing about installed files, so the whole
    # catalogue being walked still does not license a negative answer.
    assert conan["uninspected"] == 1
    assert conan["coverage_kind"] == "partial" and conan["complete"] is False


def test_conan_retry_clears_the_full_recipe_failure_key(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    registry_artifact.write_catalog(catalog, ["demotool/1.0.0"])
    monkeypatch.setattr(registry_artifact, "_conan_package_commands",
                        lambda reference, timeout: (["demotool"], "https://example.invalid/manifest", 1, reference.partition("/")[2]))
    state = {"recipes_file": str(catalog), "cursor": 1, "catalog_size": 1,
             "catalog_complete": True,
             # A freshly read catalogue: this test is about the retry, not the re-read.
             "catalog_fetched_at": registry_artifact._utc_now().isoformat(),
             "failures": {"demotool/1.0.0": "HTTP Error 503: Service Unavailable"}}

    report = registry_artifact._crawl_conan(
        state, tmp_path / "conan.jsonl", 10, 1_000_000, 120)

    assert report["failures"] == 0
    assert report["retry_pending"] == 0
    # This fixture supplies no recipe revision, so the successful row cannot persist a
    # checked outcome and conservative live-catalog fulfillment remains incomplete.
    assert report["complete"] is False


def _stale_conan_state(catalog, references, days_old=8, **extra):
    registry_artifact.write_catalog(catalog, references)
    fetched = registry_artifact._utc_now() - registry_artifact.timedelta(days=days_old)
    return {"recipes_file": str(catalog), "cursor": len(references), "catalog_size": len(references),
            "catalog_complete": True, "catalog_fetched_at": fetched.isoformat(),
            "catalog_digest": registry_artifact._catalog_digest(references), **extra}


def test_conan_catalogue_is_reread_when_stale_and_rolled_over_without_restarting(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    state = _stale_conan_state(
        catalog, ["alpha/1.0", "beta/1.0", "gone/1.0"],
        unavailable={"gone/1.0": "HTTP Error 404: Not Found"},
        uninspected={"beta/1.0": "no built package published for this recipe"})
    monkeypatch.setattr(registry_artifact, "_conan_catalog",
                        lambda timeout: (["alpha/1.0", "beta/2.0", "new/0.1"], 10))
    inspected = []

    def inspect(reference, timeout):
        inspected.append(reference)
        return [reference.split("/", 1)[0]], "https://example.invalid/manifest", 1

    monkeypatch.setattr(registry_artifact, "_conan_package_commands", inspect)
    report = registry_artifact._crawl_conan(state, tmp_path / "conan.jsonl", 2, 1_000_000, 120)

    assert report["catalog_refresh"] == {"status": "refreshed", "added": 2, "removed": 2, "size": 3}
    # The new recipe and the new version are inspected first; the walk stays complete.
    assert inspected == ["beta/2.0", "new/0.1"]
    assert report["cursor"] == 3 and report["catalog_size"] == 3 and report["catalog_pending"] == 0
    assert registry_artifact.read_catalog(catalog) == ["alpha/1.0", "beta/2.0", "new/0.1"]
    # Bookkeeping for superseded references no longer holds the source back.
    assert "gone/1.0" not in state["unavailable"] and "beta/1.0" not in state["uninspected"]
    assert state["catalog_digest"] == registry_artifact._catalog_digest(registry_artifact.read_catalog(catalog))
    assert registry_artifact._conan_catalog_stale(state, registry_artifact._utc_now()) is False


def test_conan_rollover_keeps_unfinished_pending_recipes_for_the_next_run(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    state = _stale_conan_state(catalog, ["alpha/1.0"])
    monkeypatch.setattr(registry_artifact, "_conan_catalog",
                        lambda timeout: (["alpha/1.0", "beta/1.0", "gamma/1.0"], 10))
    monkeypatch.setattr(registry_artifact, "_conan_package_commands",
                        lambda reference, timeout: (["x"], "https://example.invalid/manifest", 1, reference.partition("/")[2]))

    first = registry_artifact._crawl_conan(state, tmp_path / "conan.jsonl", 1, 1_000_000, 120)
    assert first["catalog_pending"] == 1 and first["complete"] is False
    assert state["catalog_pending"] == ["gamma/1.0"]

    monkeypatch.setattr(registry_artifact, "_conan_catalog",
                        lambda timeout: pytest.fail("a fresh catalogue is not read again"))
    second = registry_artifact._crawl_conan(state, tmp_path / "conan.jsonl", 1, 1_000_000, 120)
    assert "catalog_refresh" not in second
    assert second["catalog_pending"] == 0 and state["catalog_pending"] == []


def test_conan_catalogue_is_not_reread_mid_walk_and_a_failed_reread_keeps_the_old_one(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    state = _stale_conan_state(catalog, ["alpha/1.0", "beta/1.0"], cursor=0)
    monkeypatch.setattr(registry_artifact, "_conan_catalog",
                        lambda timeout: pytest.fail("the initial walk must finish on the catalogue it counted"))
    monkeypatch.setattr(registry_artifact, "_conan_package_commands",
                        lambda reference, timeout: (["x"], "https://example.invalid/manifest", 1, reference.partition("/")[2]))
    report = registry_artifact._crawl_conan(state, tmp_path / "conan.jsonl", 1, 1_000_000, 120)
    assert report["cursor"] == 1 and "catalog_refresh" not in report

    state = _stale_conan_state(catalog, ["alpha/1.0", "beta/1.0"])
    error = registry_artifact.RegistryRequestError(
        registry_artifact.CONAN_INDEX, "timeout", 3, 135, "timed out", operation="conan.catalog")
    monkeypatch.setattr(registry_artifact, "_conan_catalog", lambda timeout: (_ for _ in ()).throw(error))
    report = registry_artifact._crawl_conan(state, tmp_path / "conan.jsonl", 1, 1_000_000, 120)
    assert report["catalog_refresh"]["status"] == "failed"
    assert registry_artifact.read_catalog(catalog) == ["alpha/1.0", "beta/1.0"]
    assert report["cursor"] == 2 and report["refreshed"] == 1
    assert registry_artifact._conan_catalog_stale(state, registry_artifact._utc_now()) is True


def test_conan_catalogue_that_differs_from_the_walked_one_restarts_the_walk(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    state = _stale_conan_state(catalog, ["alpha/1.0", "beta/1.0"], days_old=0)
    state["catalog_digest"] = "sha256:" + "0" * 64
    monkeypatch.setattr(registry_artifact, "_conan_package_commands",
                        lambda reference, timeout: (["x"], "https://example.invalid/manifest", 1, reference.partition("/")[2]))
    report = registry_artifact._crawl_conan(state, tmp_path / "conan.jsonl", 1, 1_000_000, 120)
    assert report["catalog_refresh"]["status"] == "reset"
    assert report["cursor"] == 1 and report["catalog_size"] == 2


def _conan_built(name: str, version: str, manifest: str) -> dict[str, bytes]:
    base = f"https://center2.conan.io/v2/conans/{name}/{version}/_/_/revisions"
    return {
        base: b'{"revisions": [{"revision": "rr1", "time": "2026-01-01T00:00:00.000+0000"}]}',
        f"{base}/rr1/search": b'{"linpkg": {"settings": {"os": "Linux"}}}',
        f"{base}/rr1/packages/linpkg/revisions":
            b'{"revisions": [{"revision": "pr1", "time": "2026-01-02T00:00:00.000+0000"}]}',
        f"{base}/rr1/packages/linpkg/revisions/pr1/files/conanmanifest.txt": manifest.encode(),
    }


def _conan_fake_fetch(responses):
    def fake_fetch(url, timeout=120, attempts=4):
        if url not in responses:
            raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
        return responses[url], {"downloaded_bytes": len(responses[url])}
    return fake_fetch


def test_conan_catalogue_unquotes_single_and_double_quoted_versions(monkeypatch):
    # fff's real config.yml quotes its version with single quotes, which used to reach
    # the remote as `fff/'1.1'` and come back 404.
    index = _conan_index_tarball({"fff": "  '1.1':\n    folder: all\n",
                                  "type_safe": "  '0.2.1':\n    folder: all\n  \"0.2.4\":\n    folder: all\n",
                                  "zlib": "  1.3.1:\n    folder: all\n"})
    monkeypatch.setattr(registry_artifact, "fetch", _conan_fake_fetch({registry_artifact.CONAN_INDEX: index}))
    references, _ = registry_artifact._conan_catalog(120)
    assert references == ["fff/1.1", "type_safe/0.2.4", "zlib/1.3.1"]


def test_conan_falls_back_to_an_older_built_version_when_the_newest_is_not_published(monkeypatch):
    # gcc/16.1.0 is declared in conan-center-index but the remote answered 404 for it.
    responses = {
        "https://center2.conan.io/v2/conans/search?q=gcc":
            b'{"results": ["gcc/10.2.0@_/_", "gcc/15.1.0@_/_", "gcc/15.2.0@_/_", "gcc/15.2.0@other/stable"]}',
        **_conan_built("gcc", "15.2.0", "1\nbin/gcc: aa\nbin/g++: bb\nlib/libgcc.a: cc\n"),
        # 15.1.0 is published but has no built package; 15.2.0 is newer and tried first.
        "https://center2.conan.io/v2/conans/gcc/15.1.0/_/_/revisions":
            b'{"revisions": [{"revision": "rr1", "time": "2026-01-01T00:00:00.000+0000"}]}',
        "https://center2.conan.io/v2/conans/gcc/15.1.0/_/_/revisions/rr1/search": b"{}",
    }
    monkeypatch.setattr(registry_artifact, "fetch", _conan_fake_fetch(responses))
    commands, manifest_url, _, version = registry_artifact._conan_package_commands("gcc/16.1.0", 120)
    assert (commands, version) == (["g++", "gcc"], "15.2.0")
    assert "/gcc/15.2.0/" in manifest_url


def test_conan_fallback_is_bounded_and_an_unresolved_404_is_raised(monkeypatch):
    responses = {"https://center2.conan.io/v2/conans/search?q=demo":
                 b'{"results": ["demo/1.0@_/_", "demo/2.0@_/_", "demo/3.0@_/_", "demo/4.0@_/_", "demo/5.0@_/_"]}',
                 **_conan_built("demo", "1.0", "1\nbin/demo: aa\n")}
    requested = []
    fake = _conan_fake_fetch(responses)

    def recording_fetch(url, timeout=120, attempts=4):
        requested.append(url)
        return fake(url, timeout, attempts)

    monkeypatch.setattr(registry_artifact, "fetch", recording_fetch)
    with pytest.raises(urllib.error.HTTPError):
        registry_artifact._conan_package_commands("demo/6.0", 120)
    tried = sorted({url.split("/demo/", 1)[1].split("/", 1)[0] for url in requested if "/demo/" in url})
    # The newest plus CONAN_FALLBACK_VERSIONS older versions; demo/1.0 is never reached.
    assert tried == ["3.0", "4.0", "5.0", "6.0"]


def test_conan_dead_recipes_leave_the_live_denominator(tmp_path, monkeypatch):
    catalog = tmp_path / "conan-recipes.txt"
    state = _stale_conan_state(catalog, ["gcc/16.1.0", "gone/1.0"], days_old=0, cursor=0)
    responses = {"https://center2.conan.io/v2/conans/search?q=gcc": b'{"results": ["gcc/15.2.0@_/_"]}',
                 **_conan_built("gcc", "15.2.0", "1\nbin/gcc: aa\n")}
    monkeypatch.setattr(registry_artifact, "fetch", _conan_fake_fetch(responses))
    state["unavailable"] = {"gcc/16.1.0": "HTTP Error 404: Not Found"}
    output = tmp_path / "conan.jsonl"
    report = registry_artifact._crawl_conan(state, output, 10, 1_000_000, 120)
    rows = [json.loads(line) for line in output.read_text().splitlines() if line.strip()]

    assert [(row["command"], row["version"], row["latest_version"]) for row in rows] == [
        ("gcc", "15.2.0", "16.1.0")]
    # gcc is resolved by the fallback; gone/1.0 is published nowhere and is never inspected.
    assert sorted(state["unavailable"]) == ["gone/1.0"]
    assert report["unavailable"] == 1 and report["uninspected"] == 0 and report["failures"] == 0
    assert report["catalog_dead"] == 1 and report["catalog_live"] == 1
    assert report["complete"] is True and report["coverage_kind"] == "exhaustive"
