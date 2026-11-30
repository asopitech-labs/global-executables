import importlib.util
import io
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlparse

import pytest

SCRIPT = Path(__file__).parents[1] / "tools/npm_critical_catalog.py"
spec = importlib.util.spec_from_file_location("npm_critical_catalog", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class FakeFetcher:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []
        self.request_counts = {}

    def get_json(self, url, *, stage, headers=None, allow_not_found=False):
        self.calls.append((url, stage, headers or {}, allow_not_found))
        self.request_counts[stage] = self.request_counts.get(stage, 0) + 1
        response = self.responses(url, stage, headers or {})
        if response is FileNotFoundError:
            return None if allow_not_found else (_ for _ in ()).throw(response())
        return response


def test_select_packages_ranks_downloads_breaks_ties_caps_and_sorts_output():
    selected = module.select_packages({
        "zeta": 9,
        "alpha": 9,
        "beta": 10,
        "gamma": None,
    }, cap=3)

    assert selected == ["alpha", "beta", "zeta"]


def test_discovery_sweeps_each_segment_and_fixed_offset_without_weight_overrides():
    def responses(url, stage, _headers):
        assert stage == "stage_a_search"
        query = parse_qs(urlparse(url).query)
        assert set(query) == {"text", "size", "from"}
        name = f'{query["text"][0]}-{query["from"][0]}'
        return {
            "objects": [{"package": {"name": name}, "downloads": {"monthly": 123}}],
            "total": 1000,
        }

    fetcher = FakeFetcher(responses)
    pool = module.discover_packages(
        fetcher,
        segments=("a", "@a"),
        offsets=(0, 250),
        page_size=250,
    )

    assert pool == {"a*-0": 123, "a*-250": 123, "@a*-0": 123, "@a*-250": 123}
    assert len(fetcher.calls) == 4


def test_dependency_expansion_uses_frequency_threshold_and_two_rounds():
    packuments = {
        "root-a": {"dependencies": {"bridge-a": "1", "bridge-b": "1", "only-once": "1"}},
        "root-b": {"peerDependencies": {"bridge-a": "1", "bridge-b": "1"}},
        "bridge-a": {"dependencies": {"lodash": "1"}},
        "bridge-b": {"peerDependencies": {"lodash": "1"}},
    }

    def responses(url, stage, headers):
        path = unquote(urlparse(url).path)
        if stage == "stage_b_packument":
            assert headers["Accept"] == "application/vnd.npm.install-v1+json"
            name = path.removeprefix("/")
            return {"dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": packuments[name]}}
        assert stage == "stage_b_downloads"
        requested = path.rsplit("/", 1)[-1].split(",")
        if len(requested) == 1:
            return {"package": requested[0], "downloads": 700_000}
        return {name: {"downloads": 700_000} for name in requested}

    fetcher = FakeFetcher(responses)
    expanded = module.expand_dependencies(
        {"root-a": 800_000, "root-b": 900_000},
        fetcher,
        rounds=2,
        expansion_threshold=500_000,
        frequency_threshold=2,
    )

    assert expanded["bridge-a"] == 700_000
    assert expanded["bridge-b"] == 700_000
    assert expanded["lodash"] == 700_000
    assert expanded["only-once"] is None
    packument_names = [unquote(urlparse(url).path).removeprefix("/")
                       for url, stage, _headers, _allow in fetcher.calls
                       if stage == "stage_b_packument"]
    assert packument_names == ["root-a", "root-b", "bridge-a", "bridge-b"]


def test_download_lookup_batches_unscoped_but_fetches_scoped_individually():
    def responses(url, stage, _headers):
        assert stage == "stage_b_downloads"
        requested = unquote(urlparse(url).path.rsplit("/", 1)[-1])
        if "," in requested:
            return {name: {"downloads": index + 10} for index, name in enumerate(requested.split(","))}
        if requested == "@scope/missing":
            return FileNotFoundError
        return {"package": requested, "downloads": 33}

    fetcher = FakeFetcher(responses)
    downloads = module.fetch_download_counts(
        ["zeta", "alpha", "@scope/pkg", "@scope/missing"], fetcher, batch_size=128
    )

    assert downloads == {"alpha": 10, "zeta": 11, "@scope/missing": 0, "@scope/pkg": 33}
    paths = [urlparse(call[0]).path for call in fetcher.calls]
    assert paths == [
        "/downloads/point/last-month/alpha,zeta",
        "/downloads/point/last-month/%40scope%2Fmissing",
        "/downloads/point/last-month/%40scope%2Fpkg",
    ]


def test_fetch_catalog_is_deterministic_with_monkeypatched_fetch_layer():
    def responses(url, stage, headers):
        query = parse_qs(urlparse(url).query)
        if stage == "stage_a_search":
            segment = query["text"][0]
            return {"total": 1, "objects": [
                {"package": {"name": f"{segment}-root"}, "downloads": {"monthly": 600_000}},
            ]}
        assert headers["Accept"] == "application/vnd.npm.install-v1+json"
        return {"dist-tags": {"latest": "1"}, "versions": {"1": {"dependencies": {}}}}

    first = module.fetch_catalog(
        fetcher=FakeFetcher(responses), segments=("b", "a"), offsets=(0,), cap=2
    )[0]
    second = module.fetch_catalog(
        fetcher=FakeFetcher(responses), segments=("b", "a"), offsets=(0,), cap=2
    )[0]

    assert first == second == ["a*-root", "b*-root"]


@pytest.mark.parametrize(("status", "retry_after", "expected_delay"), [
    (429, "2", 2.0),
    (503, None, 0.5),
])
def test_fetcher_retries_transient_http_errors_with_backoff(
    monkeypatch, status, retry_after, expected_delay
):
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    headers = {} if retry_after is None else {"Retry-After": retry_after}
    error = HTTPError("https://registry.npmjs.org/test", status, "retry", headers, io.BytesIO())

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{"ok": true}'

    responses = iter((error, Response()))

    def open_response(*_args, **_kwargs):
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setattr(module, "urlopen", open_response)
    fetcher = module.NpmFetcher(clock=lambda: now[0], sleep=sleep)

    assert fetcher.get_json("https://registry.npmjs.org/test", stage="test") == {"ok": True}
    assert sleeps == [expected_delay]
    assert fetcher.request_counts == {"test": 2}


def test_fetcher_paces_requests_to_same_host(monkeypatch):
    now = [0.0]
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        now[0] += seconds

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def read(self):
            return b'{}'

    monkeypatch.setattr(module, "urlopen", lambda *_args, **_kwargs: Response())
    fetcher = module.NpmFetcher(clock=lambda: now[0], sleep=sleep)

    fetcher.get_json("https://registry.npmjs.org/one", stage="test")
    fetcher.get_json("https://registry.npmjs.org/two", stage="test")
    fetcher.get_json("https://api.npmjs.org/three", stage="test")

    assert sleeps == [0.25]


def test_write_catalog_sorts_deduplicates_and_adds_trailing_newline(tmp_path):
    output = tmp_path / "catalog.txt"

    module.write_catalog(output, ["zeta", "alpha", "zeta", "beta"], minimum=3)

    assert output.read_text() == "alpha\nbeta\nzeta\n"


def test_write_catalog_refuses_fewer_than_minimum_names(tmp_path):
    output = tmp_path / "catalog.txt"

    with pytest.raises(RuntimeError, match="2 < 1000"):
        module.write_catalog(output, ["one", "two"])

    assert not output.exists()
