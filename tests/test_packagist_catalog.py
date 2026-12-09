import gzip
import importlib.util
import json
from datetime import datetime, timedelta, timezone
from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

from global_executables.registry_state import load_state, save_state


SCRIPT = Path(__file__).parents[1] / "tools/packagist_catalog.py"
spec = importlib.util.spec_from_file_location("packagist_catalog", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class Response:
    status = 200

    def __init__(self, *names, etag='"next"'):
        self.payload = json.dumps({"packageNames": list(names)}).encode()
        self.headers = Message()
        self.headers["ETag"] = etag

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def read(self, *_args):
        return self.payload


def setup_catalog(tmp_path, names=("existing/package", "keep/package"), **state_values):
    catalog = tmp_path / "packagist-packages.txt"
    companion = tmp_path / "packagist-packages.txt.gz"
    catalog.write_text("".join(f"{name}\n" for name in names), encoding="utf-8")
    companion.write_bytes(gzip.compress(catalog.read_bytes(), mtime=0))
    state = tmp_path / "registry-state"
    save_state(state, {"version": 1, "sources": {"packagist": {"cursor": len(names), **state_values}}})
    return catalog, companion, state


def test_refresh_appends_new_names_and_records_live_catalog_metadata(tmp_path):
    catalog, companion, state = setup_catalog(
        tmp_path, ("existing/package", "keep/package", "stay/package", "removed/package")
    )
    now = datetime(2026, 12, 9, 1, 2, 3, tzinfo=timezone.utc)
    requests = []

    def open_response(request, *, timeout):
        requests.append((request, timeout))
        return Response("keep/package", "new/zeta", "existing/package", "stay/package", "new/alpha")

    result = module.refresh_catalog(
        catalog, companion, state, opener=open_response, now=now, contact="ops@example.test"
    )

    assert result.added == 2 and result.missing == 1
    assert catalog.read_text(encoding="utf-8") == (
        "existing/package\nkeep/package\nstay/package\nremoved/package\nnew/alpha\nnew/zeta\n"
    )
    assert gzip.decompress(companion.read_bytes()) == catalog.read_bytes()
    entry = load_state(state)["sources"]["packagist"]
    assert entry["catalog_size"] == 6
    assert entry["catalog_live_size"] == 5 and entry["catalog_missing"] == 1
    assert entry["catalog_snapshot"] == "2026-12-09"
    assert entry["catalog_source"] == module.CATALOG_URL
    assert entry["catalog_refresh_error"] == ""
    request, timeout = requests[0]
    assert request.headers["Accept"] == "application/json"
    assert "mailto=ops@example.test" in request.headers["User-agent"]
    assert timeout == 120


def test_not_modified_keeps_files_and_defers_next_fetch(tmp_path):
    catalog, companion, state = setup_catalog(tmp_path, catalog_etag='"old"')
    before = (catalog.read_bytes(), companion.read_bytes(), catalog.stat().st_mtime_ns)
    now = datetime(2026, 12, 9, tzinfo=timezone.utc)
    calls = []

    def not_modified(request, *, timeout):
        calls.append((request, timeout))
        raise HTTPError(request.full_url, 304, "Not Modified", Message(), None)

    result = module.refresh_catalog(catalog, companion, state, opener=not_modified, now=now)
    again = module.refresh_catalog(
        catalog,
        companion,
        state,
        opener=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("fetched twice")),
        now=now + timedelta(hours=23, minutes=59),
    )

    assert result.not_modified and again.skipped
    assert (catalog.read_bytes(), companion.read_bytes(), catalog.stat().st_mtime_ns) == before
    assert calls[0][0].headers["If-none-match"] == '"old"'


def test_refresh_rejects_shrink_growth_and_malformed_names_without_rewriting(tmp_path):
    cases = [
        (tuple(f"vendor/name-{index}" for index in range(94)), "shrunk"),
        (("valid/name", "invalid"), "invalid"),
        (tuple(f"vendor/name-{index}" for index in range(151)), "growth"),
    ]
    for index, (names, error) in enumerate(cases):
        directory = tmp_path / str(index)
        directory.mkdir()
        catalog, companion, state = setup_catalog(
            directory, tuple(f"vendor/name-{number}" for number in range(100))
        )
        before = (catalog.read_bytes(), companion.read_bytes())
        result = module.refresh_catalog(
            catalog,
            companion,
            state,
            opener=lambda *_args, names=names, **_kwargs: Response(*names),
            now=datetime(2026, 12, 9, index, tzinfo=timezone.utc),
        )
        assert result.error and error in result.error.lower()
        assert (catalog.read_bytes(), companion.read_bytes()) == before


def test_refresh_rejects_duplicate_case_folded_names(tmp_path):
    catalog, companion, state = setup_catalog(tmp_path, ("one/package",))
    result = module.refresh_catalog(
        catalog,
        companion,
        state,
        opener=lambda *_args, **_kwargs: Response("one/package", "New/Package", "new/package"),
        now=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )

    assert "duplicate" in result.error.lower()
    assert catalog.read_text(encoding="utf-8") == "one/package\n"
