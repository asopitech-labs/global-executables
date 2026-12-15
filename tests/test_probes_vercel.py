from __future__ import annotations

import json
import re
import shutil
import struct
import subprocess
from pathlib import Path


ROOT = Path(__file__).parents[1]
PROBES = ROOT / "playground/probes"
DEPLOY_CONFIG = ROOT / "deploy/probes/vercel.json"
STAGE_SCRIPT = ROOT / "tools/stage_probes_deploy.sh"
PAGES = (
    PROBES / "index.html",
    PROBES / "map/index.html",
    PROBES / "playground/index.html",
    PROBES / "preflight/index.html",
    PROBES / "policy-compare/index.html",
)
PUBLIC_PAGE_CANONICALS = {
    Path("index.html"): "https://executables.asopi.tech/",
    Path("playground/index.html"): "https://executables.asopi.tech/playground/",
    Path("map/index.html"): "https://executables.asopi.tech/map/",
    Path("policy-compare/index.html"): (
        "https://executables.asopi.tech/policy-compare/"
    ),
}
OG_IMAGE_URL = "https://executables.asopi.tech/og-image.png"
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


def load_deploy_config() -> dict[str, object]:
    return json.loads(DEPLOY_CONFIG.read_text(encoding="utf-8"))


def test_vercel_config_declares_the_dependency_free_static_build():
    config = load_vercel_config()

    assert config["$schema"] == "https://openapi.vercel.sh/vercel.json"
    assert config["framework"] is None
    assert config["buildCommand"] == (
        "rm -rf dist-probes && mkdir -p dist-probes "
        "&& cp -R playground/probes/. dist-probes/"
    )
    assert config["outputDirectory"] == "dist-probes"
    assert config["redirects"] == [
        {
            "source": "/preflight/",
            "has": [{"type": "host", "value": "probes.asopi.tech"}],
            "destination": "https://executables.asopi.tech/",
            "statusCode": 301,
        },
        {"source": "/preflight/", "destination": "/", "statusCode": 301},
        {
            "source": "/:path(.*)",
            "has": [{"type": "host", "value": "probes.asopi.tech"}],
            "destination": "https://executables.asopi.tech/:path*",
            "statusCode": 301,
        },
    ]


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
        Path("hero-illustration.png"),
        Path("og-image.png"),
        Path("map/index.html"),
        Path("playground/index.html"),
        Path("playground/app.js"),
        Path("playground/styles.css"),
        Path("playground/openapi.json"),
        Path("preflight/index.html"),
        Path("policy-compare/index.html"),
        Path("policy-compare/result.json"),
    } <= actual_files
    for relative_path in actual_files:
        assert (output / relative_path).read_bytes() == (PROBES / relative_path).read_bytes()


def test_og_image_is_a_1200_by_630_png():
    header = (PROBES / "og-image.png").read_bytes()[:24]

    assert header[:8] == b"\x89PNG\r\n\x1a\n"
    assert header[12:16] == b"IHDR"
    assert struct.unpack(">II", header[16:24]) == (1200, 630)


def test_publish_output_contains_social_image_and_public_page_metadata(tmp_path: Path):
    stage = tmp_path / "stage"
    subprocess.run(["bash", str(STAGE_SCRIPT), str(stage)], cwd=ROOT, check=True)

    image = stage / "og-image.png"
    assert image.is_file()
    assert image.read_bytes() == (PROBES / "og-image.png").read_bytes()

    for relative_path, canonical_url in PUBLIC_PAGE_CANONICALS.items():
        contents = (stage / relative_path).read_text(encoding="utf-8")
        assert contents.count(
            f'<link rel="canonical" href="{canonical_url}">'
        ) == 1
        assert contents.count(
            f'<meta property="og:url" content="{canonical_url}">'
        ) == 1
        assert contents.count(
            f'<meta property="og:image" content="{OG_IMAGE_URL}">'
        ) == 1
        assert contents.count(
            f'<meta name="twitter:image" content="{OG_IMAGE_URL}">'
        ) == 1
        assert contents.count(
            '<meta name="twitter:card" content="summary_large_image">'
        ) == 1
        assert '<meta property="og:image:width" content="1200">' in contents
        assert '<meta property="og:image:height" content="630">' in contents
        assert '<meta property="og:image:type" content="image/png">' in contents
        assert '<meta property="og:image:alt" content="' in contents
        assert '<meta name="twitter:image:alt" content="' in contents


def test_root_page_embeds_the_name_check_and_links_to_secondary_surfaces():
    contents = (PROBES / "index.html").read_text(encoding="utf-8")

    assert 'id="check-form"' in contents
    assert 'id="command-name"' in contents
    assert 'id="result-heading"' in contents
    assert 'id="coverage-warning"' in contents
    assert 'href="./playground/"' in contents
    assert 'href="./map/"' in contents
    assert 'href="./policy-compare/"' in contents
    assert 'href="./preflight/"' not in contents
    assert "Index Playground" in contents
    assert "Browse and search the index itself" in contents
    assert "Is that command name taken?" in contents
    assert "Search executable names across package ecosystems." in contents
    assert '<dd id="indexed-count">1,044,765</dd>' in contents
    assert '<dd id="ecosystem-count">20</dd>' in contents
    assert '<dd id="snapshot">2026-12-07</dd>' in contents


def test_root_page_places_the_hero_art_beside_and_behind_the_title():
    contents = (PROBES / "index.html").read_text(encoding="utf-8")
    header = (PROBES / "hero-illustration.png").read_bytes()[:24]

    assert '<div class="hero-title">' in contents
    assert '<div class="hero-copy">' in contents
    assert '<div class="hero-lower">' in contents
    assert '<figure class="hero-art">' in contents
    assert '<img class="hero-art-image" src="./hero-illustration.png"' in contents
    assert '<img class="hero-art-image" src="./og-image.png"' not in contents
    assert contents.count('src="./hero-illustration.png"') == 1
    assert 'width="1536" height="1024"' in contents
    assert (
        'alt="A network of connected terminal icons."' in contents
    )
    assert ".hero-title { display: grid; grid-template-columns:" in contents
    assert ".hero-lower { display: grid; grid-template-columns:" in contents
    assert ".hero-art { width: 100%; margin: 0;" in contents
    assert ".hero-art-image { display: block; width: 100%; height: auto;" in contents
    assert "aspect-ratio: 3 / 2;" in contents
    mobile_styles = contents.split("@media (max-width: 760px)", 1)[1]
    assert ".hero-title { grid-template-columns: 1fr;" in mobile_styles
    assert ".hero-title > * { grid-area: 1 / 1; }" in mobile_styles
    assert "width: calc(100% + 24px);" in mobile_styles
    assert "margin-inline: -12px;" in mobile_styles
    mobile_title = re.search(r"\.hero-title\s*\{(?P<body>[^}]*)\}", mobile_styles)
    assert mobile_title is not None
    assert "border:" not in mobile_title["body"]
    assert "border-radius:" not in mobile_title["body"]
    mobile_copy = re.search(r"\.hero-copy\s*\{(?P<body>[^}]*)\}", mobile_styles)
    assert mobile_copy is not None
    assert "background: linear-gradient(" in mobile_copy["body"]
    assert "border:" not in mobile_copy["body"]
    assert "border-radius:" not in mobile_copy["body"]
    assert "backdrop-filter:" not in mobile_copy["body"]
    assert ".hero-art { height: 100%; border-radius: 0; }" in mobile_styles
    assert (
        ".hero-art-image { height: 100%; object-fit: cover; object-position: center; }"
        in mobile_styles
    )
    assert ".hero-lower { grid-template-columns: 1fr;" in mobile_styles
    assert header[:8] == b"\x89PNG\r\n\x1a\n"
    assert header[12:16] == b"IHDR"
    assert struct.unpack(">II", header[16:24]) == (1536, 1024)


def test_root_page_embeds_copyable_mcp_setup_from_the_readme():
    contents = (PROBES / "index.html").read_text(encoding="utf-8")
    script = (PROBES / "index.js").read_text(encoding="utf-8")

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
    assert contents.count('data-mcp-surface="') == 3
    assert 'data-mcp-surface="command"' in contents
    assert 'data-mcp-surface="config"' in contents
    assert 'data-mcp-surface="prompt"' in contents
    assert "navigator.clipboard.writeText(source.textContent)" in script
    assert 'name: "mcp_copy", data: { surface }' in script


def test_playground_port_keeps_the_pages_data_sources_and_moves_control_room_down():
    page = (PROBES / "playground/index.html").read_text(encoding="utf-8")
    script = (PROBES / "playground/app.js").read_text(encoding="utf-8")
    styles = (PROBES / "playground/styles.css").read_text(encoding="utf-8")

    assert "https://raw.githubusercontent.com/asopitech-labs/global-executables/dictionary" in script
    assert "https://asopitech-labs.github.io/global-executables/status.json" in script
    assert 'id="playground"' in page
    assert 'id="status"' in page
    assert 'id="ecosystem-progress"' in page
    assert "coverageGroups(state.metadata, state.status)" in script
    assert ".playground-layout { order: 4; }" in styles
    assert ".status-panel { order: 5;" in styles


def test_readme_promotes_the_single_home_and_new_playground_route():
    contents = (ROOT / "README.md").read_text(encoding="utf-8")
    top = contents[:2500]

    assert "https://executables.asopi.tech/" in top
    assert "https://executables.asopi.tech/map/" in top
    assert "https://probes.asopi.tech" not in contents
    assert contents.count("https://executables.asopi.tech/playground/") == 3


def test_publish_workflow_stages_the_whole_probe_tree():
    workflow = (ROOT / ".github/workflows/publish-probes.yml").read_text(
        encoding="utf-8"
    )

    assert 'bash tools/stage_probes_deploy.sh "$stage_dir"' in workflow
    assert '- "playground/probes/**"' in workflow
    assert '- "deploy/probes/vercel.json"' in workflow
    assert '- "tools/stage_probes_deploy.sh"' in workflow
    assert '- ".github/workflows/publish-probes.yml"' in workflow


def test_deploy_branch_config_keeps_the_root_redirect_contract():
    root_config = load_vercel_config()
    deploy_config = load_deploy_config()

    assert deploy_config == {
        "$schema": "https://openapi.vercel.sh/vercel.json",
        "framework": None,
        "outputDirectory": ".",
        "redirects": root_config["redirects"],
    }


def test_stage_script_builds_the_final_deploy_tree(tmp_path: Path):
    stage = tmp_path / "stage"

    subprocess.run(["bash", str(STAGE_SCRIPT), str(stage)], cwd=ROOT, check=True)

    expected_files = {
        path.relative_to(PROBES) for path in PROBES.rglob("*") if path.is_file()
    } | {Path("vercel.json")}
    actual_files = {
        path.relative_to(stage) for path in stage.rglob("*") if path.is_file()
    }
    assert actual_files == expected_files
    assert json.loads((stage / "vercel.json").read_text(encoding="utf-8")) == (
        load_deploy_config()
    )


def test_probe_custom_events_use_only_the_privacy_bounded_dictionary():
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
    assert event_names == {
        "cta_click",
        "feedback_click",
        "map_cell_select",
        "mcp_copy",
        "name_check",
        "playground_op",
    }
    index_script = sources[Path("playground/probes/index.js")]
    assert (
        'CTA_DESTINATIONS = new Set(["playground", "map", "mcp_docs", "method"])'
    ) in index_script
    assert 'MCP_SURFACES = new Set(["command", "config", "prompt"])' in index_script
    assert 'NAME_CHECK_RESULTS = new Set(["collision", "clear_in_index", "unknown", "error"])' in index_script
    playground_script = sources[Path("playground/probes/playground/app.js")]
    assert (
        'PLAYGROUND_OPERATIONS = new Set(["check_executable", '
        '"check_executables", "resolve_installation", "resolve_installations", '
        '"get_executable", "search_executables", '
        '"search_similar_executables", "assess_executable", "get_coverage"])'
    ) in playground_script
    assert 'CTA_DESTINATIONS = new Set(["home", "query", "map", "metadata"])' in playground_script
    assert 'NAME_CHECK_RESULTS = new Set(["collision", "clear_in_index", "unknown", "error"])' in playground_script
    assert 'result.results.forEach((item) => trackNameCheck(item.status))' in playground_script

    for _, name, payload in parsed_calls:
        if name == "map_cell_select":
            assert "data:" not in payload
        elif name == "name_check":
            assert "data: { result" in payload
        elif name == "playground_op":
            assert "data: { op }" in payload
        elif name == "mcp_copy":
            assert "data: { surface }" in payload
        elif name == "cta_click":
            assert "data: { destination" in payload
        elif name == "feedback_click":
            assert "data: { surface:" in payload

    joined_payloads = "\n".join(payload for _, _, payload in parsed_calls)
    assert "command-name" not in joined_payloads
    assert "selectedName" not in joined_payloads
    assert "query" not in joined_payloads


def test_provider_grouping_renderer_contract():
    subprocess.run(
        ["node", "--test", str(ROOT / "tests/provider-groups.test.mjs")],
        cwd=ROOT,
        check=True,
    )

    shared = (PROBES / "provider-groups.mjs").read_bytes()
    assert shared == (ROOT / "playground/provider-groups.mjs").read_bytes()

    top_script = (PROBES / "index.js").read_text(encoding="utf-8")
    legacy_script = (PROBES / "preflight/preflight.js").read_text(encoding="utf-8")
    playground_script = (PROBES / "playground/app.js").read_text(encoding="utf-8")
    assert 'from "./provider-groups.mjs"' in top_script
    assert 'from "../provider-groups.mjs"' in legacy_script
    assert 'import("../provider-groups.mjs")' in playground_script

    card_styles = (
        (PROBES / "index.html").read_text(encoding="utf-8"),
        (PROBES / "preflight/preflight.css").read_text(encoding="utf-8"),
        (PROBES / "playground/styles.css").read_text(encoding="utf-8"),
        (ROOT / "playground/styles.css").read_text(encoding="utf-8"),
    )
    for styles in card_styles:
        heading = re.search(r"\.provider-heading strong\s*\{(?P<body>[^}]*)\}", styles)
        assert heading is not None
        assert "min-width: 0" in heading["body"]
        assert "overflow-wrap: anywhere" in heading["body"]
