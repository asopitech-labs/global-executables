import importlib.util
import json
from pathlib import Path

from jsonschema import Draft202012Validator, FormatChecker

MODULE_PATH = Path(__file__).parents[1] / "tools/pypi_bigquery_import.py"
SPEC = importlib.util.spec_from_file_location("pypi_bigquery_import", MODULE_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
add_page = MODULE.add_page
finalize = MODULE.finalize
init_database = MODULE.init_database


def test_bigquery_import_intersects_simple_and_selects_pep440(tmp_path: Path):
    simple = tmp_path / "simple.json"
    simple.write_text(json.dumps({"projects": [{"name": "Demo_Pkg"}]}))
    database = tmp_path / "rows.sqlite3"
    init_database(database, simple)
    page = tmp_path / "page.json"
    page.write_text(json.dumps([
        {"name": "demo-pkg", "version": "1.0rc1",
         "upload_time": "2020-01-01T00:00:00Z", "requires_dist": ["old"]},
        {"name": "Demo.Pkg", "version": "1.0",
         "upload_time": "2020-01-02T00:00:00Z",
         "requires_dist": ["requests >=2", "coverage ; extra == 'test'"]},
        {"name": "deleted", "version": "9", "upload_time": "2020-01-03T00:00:00Z"},
    ]))
    assert add_page(database, page) == 3
    root = tmp_path / "dictionary"
    report = finalize(database, root, "2026-12-18T00:00:00Z")
    assert report["published_records"] == 1
    records = list((root / "data/packages/pypi").glob("**/*.json"))
    assert len(records) == 1
    record = json.loads(records[0].read_text())
    schema = json.loads((Path(__file__).parents[1] / "schema/package-metadata.schema.json").read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(record)
    assert record["package"] == "Demo_Pkg"
    assert record["dependency_version"] == "1.0"
    assert [item["name"] for item in record["dependencies"]] == ["coverage", "requests"]
