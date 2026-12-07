from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]
PROBES = ROOT / "playground/probes"
PAGES = (
    PROBES / "index.html",
    PROBES / "map/index.html",
    PROBES / "preflight/index.html",
    PROBES / "policy-compare/index.html",
)
ANALYTICS_SNIPPET = """<script>
  window.va = window.va || function () { (window.vaq = window.vaq || []).push(arguments); };
</script>
<script defer src="/_vercel/insights/script.js"></script>"""
EVENT_START = re.compile(r"(?:window\.)?va\(\s*(['\"])event\1\s*,")
EVENT_CALL = re.compile(
    r"window\.va\(\s*(['\"])event\1\s*,\s*(?P<payload>\{.*?\})\s*\);",
    re.DOTALL,
)
EVENT_NAME = re.compile(r"name:\s*(['\"])(?P<name>[a-z_]+)\1")


def load_vercel_config() -> dict[str, object]:
    return json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))


def test_vercel_config_declares_the_dependency_free_static_build():
    config = load_vercel_config()

    assert config == {
        "framework": None,
        "buildCommand": (
            "rm -rf dist-probes && mkdir -p dist-probes "
            "&& cp -R playground/probes/. dist-probes/"
        ),
        "outputDirectory": "dist-probes",
    }


def test_each_probe_page_has_the_web_analytics_snippet_exactly_once():
    for page in PAGES:
        contents = page.read_text(encoding="utf-8")
        assert contents.count(ANALYTICS_SNIPPET) == 1, page.relative_to(ROOT)


def test_vercel_build_output_matches_only_the_probe_tree(tmp_path: Path):
    source = tmp_path / "playground/probes"
    shutil.copytree(PROBES, source)

    config = load_vercel_config()
    subprocess.run(
        ["sh", "-c", str(config["buildCommand"])],
        cwd=tmp_path,
        check=True,
    )

    output = tmp_path / str(config["outputDirectory"])
    expected_files = {
        path.relative_to(PROBES) for path in PROBES.rglob("*") if path.is_file()
    }
    actual_files = {
        path.relative_to(output) for path in output.rglob("*") if path.is_file()
    }
    assert actual_files == expected_files
    assert {
        Path("index.html"),
        Path("map/index.html"),
        Path("preflight/index.html"),
        Path("policy-compare/index.html"),
        Path("policy-compare/result.json"),
    } <= actual_files
    for relative_path in actual_files:
        assert (output / relative_path).read_bytes() == (PROBES / relative_path).read_bytes()


def test_root_page_links_to_each_probe_with_relative_urls():
    contents = (PROBES / "index.html").read_text(encoding="utf-8")

    assert 'href="https://asopitech-labs.github.io/global-executables/"' in contents
    assert 'href="./map/"' in contents
    assert 'href="./preflight/"' in contents
    assert 'href="./policy-compare/"' in contents
    assert "Index Playground" in contents
    assert "Browse and search the index itself" in contents
    assert "Is that command name taken?" in contents
    assert "Search executable names across package ecosystems." in contents
    assert '<dd id="indexed-count">1,044,765</dd>' in contents
    assert '<dd id="ecosystem-count">20</dd>' in contents
    assert '<dd id="snapshot">2026-12-07</dd>' in contents


def test_root_page_embeds_copyable_mcp_setup_from_the_readme():
    contents = (PROBES / "index.html").read_text(encoding="utf-8")
    script = (PROBES / "index.js").read_text(encoding="utf-8")

    assert 'href="#mcp-setup"' in contents
    assert "Automate candidate checks before recommendations" in contents
    assert "uvx global-executables mcp" in contents
    assert '"mcpServers": {' in contents
    assert '"args": ["global-executables", "mcp"]' in contents
    assert (
        "Check `envc`, `evcr`, `evpk`, and `envcp` as possible CLI names. "
        "Do not show rejected candidates; explain the dataset coverage for the "
        "survivors."
    ) in contents
    assert contents.count('data-copy-target="') == 3
    assert contents.count('data-mcp-setup aria-live="polite"') == 3
    assert "navigator.clipboard.writeText(source.textContent)" in script
    assert "window.va('event', { name: 'mcp_setup_click' });" in script


def test_readme_promotes_preflight_and_namespace_map_near_the_top():
    contents = (ROOT / "README.md").read_text(encoding="utf-8")
    top = contents[:2500]

    assert "https://probes.asopi.tech/preflight/" in top
    assert "https://probes.asopi.tech/map/" in top


def test_publish_workflow_stages_the_whole_probe_tree():
    workflow = (ROOT / ".github/workflows/publish-probes.yml").read_text(
        encoding="utf-8"
    )

    assert 'cp -a playground/probes/. "$stage_dir/"' in workflow


def test_probe_custom_events_are_limited_and_preflight_sends_no_data():
    sources = {
        path.relative_to(ROOT): path.read_text(encoding="utf-8")
        for path in PROBES.rglob("*")
        if path.suffix in {".html", ".js"}
    }
    raw_calls = [
        (path, match.group(0))
        for path, contents in sources.items()
        for match in EVENT_START.finditer(contents)
    ]
    calls = [
        (path, EVENT_NAME.search(match.group("payload")), match.group("payload"))
        for path, contents in sources.items()
        for match in EVENT_CALL.finditer(contents)
    ]

    assert len(calls) == len(raw_calls)
    assert all(name_match is not None for _, name_match, _ in calls)
    parsed_calls = [
        (path, name_match.group("name"), payload)
        for path, name_match, payload in calls
    ]
    event_names = {name for _, name, _ in parsed_calls}
    assert event_names <= {
        "cta_click",
        "feedback_click",
        "map_cell_select",
        "map_search_click",
        "mcp_setup_click",
        "preflight_check",
    }
    assert {
        "cta_click",
        "feedback_click",
        "map_cell_select",
        "mcp_setup_click",
        "preflight_check",
    } <= event_names
    assert all(name != "map_search_click" for _, name, _ in parsed_calls)
    preflight_calls = [
        (path, payload)
        for path, name, payload in parsed_calls
        if name == "preflight_check"
    ]
    assert len(preflight_calls) == 1
    assert preflight_calls[0][0] == Path("playground/probes/preflight/preflight.js")
    assert "data:" not in preflight_calls[0][1]

    cta_calls = [
        (path, payload)
        for path, name, payload in parsed_calls
        if name == "cta_click"
    ]
    assert len(cta_calls) == 1
    assert cta_calls[0][0] == Path("playground/probes/index.js")
    assert "data: { destination }" in cta_calls[0][1]
    index_script = sources[Path("playground/probes/index.js")]
    assert (
        'CTA_DESTINATIONS = new Set(["preflight", "index_playground", "map", '
        '"mcp_setup"])'
    ) in index_script

    assert all(
        "data:" not in payload
        for _, name, payload in parsed_calls
        if name != "cta_click"
    )
