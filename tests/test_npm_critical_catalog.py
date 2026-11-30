import importlib.util
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import pytest


SCRIPT = Path(__file__).parents[1] / "tools/npm_critical_catalog.py"
spec = importlib.util.spec_from_file_location("npm_critical_catalog", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_select_packages_deduplicates_ranks_and_breaks_ties_by_name():
    selected = module.select_packages([
        ("zeta", 9),
        ("alpha", 9),
        ("beta", 8),
        ("beta", 10),
        ("gamma", 10),
        ("alpha", 7),
    ], cap=3)

    assert selected == ["alpha", "beta", "gamma"]


def test_fetch_catalog_pages_with_popularity_only_weights(monkeypatch):
    calls = []
    pages = {
        0: [("foo", 0.8), ("bar", 0.5)],
        2: [("bar", 0.9), ("baz", 0.9)],
    }

    class Response:
        def __init__(self, request):
            query = parse_qs(urlparse(request.full_url).query)
            calls.append(query)
            offset = int(query["from"][0])
            self.body = json.dumps({
                "total": 4,
                "objects": [
                    {"package": {"name": name}, "score": {"detail": {"popularity": score}}}
                    for name, score in pages[offset]
                ],
            }).encode()

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self):
            return self.body

    monkeypatch.setattr(module, "urlopen", lambda request, **_kwargs: Response(request))

    names, page_count = module.fetch_catalog(cap=3, page_size=2)

    assert names == ["bar", "baz", "foo"]
    assert page_count == 2
    assert [call["from"] for call in calls] == [["0"], ["2"]]
    assert all(call["text"] == ["a*"] and call["size"] == ["2"] for call in calls)
    assert all(call["popularity"] == ["1"] for call in calls)
    assert all(call["quality"] == ["0"] and call["maintenance"] == ["0"] for call in calls)


def test_fetch_catalog_rejects_exhaustion_before_cap(monkeypatch):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def read(self):
            return json.dumps({
                "total": 2,
                "objects": [
                    {"package": {"name": "one"}, "score": {"detail": {"popularity": 1}}},
                    {"package": {"name": "two"}, "score": {"detail": {"popularity": 0.5}}},
                ],
            }).encode()

    monkeypatch.setattr(module, "urlopen", lambda *_args, **_kwargs: Response())

    with pytest.raises(RuntimeError, match="yielded 2 unique packages"):
        module.fetch_catalog(cap=3, page_size=2)


def test_write_catalog_sorts_deduplicates_and_adds_trailing_newline(tmp_path):
    output = tmp_path / "catalog.txt"

    module.write_catalog(output, ["zeta", "alpha", "zeta", "beta"], minimum=3)

    assert output.read_text() == "alpha\nbeta\nzeta\n"


def test_write_catalog_refuses_fewer_than_minimum_names(tmp_path):
    output = tmp_path / "catalog.txt"

    with pytest.raises(RuntimeError, match="2 < 1000"):
        module.write_catalog(output, ["one", "two"])

    assert not output.exists()
