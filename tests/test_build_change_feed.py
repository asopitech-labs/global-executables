import json
import subprocess
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, FormatChecker

from global_executables.model import filename, shard


ROOT = Path(__file__).parents[1]
TOOL = ROOT / "tools/build_change_feed.py"
SCHEMA = ROOT / "schema/change-feed.schema.json"


def _git(repository: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repository, check=True, capture_output=True, text=True
    ).stdout.strip()


def _write_snapshot(
    repository: Path,
    snapshot: str,
    names: set[str],
    history: dict[str, str],
) -> str:
    executables = repository / "data/executables"
    if executables.exists():
        for path in sorted(executables.rglob("*.json"), reverse=True):
            path.unlink()
        for path in sorted(executables.rglob("*"), reverse=True):
            if path.is_dir():
                path.rmdir()
    for name in names:
        path = executables / shard(name) / filename(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        # The feed must derive names from tree paths and history, not executable blobs.
        path.write_text("not executable JSON\n")
    (repository / "data").mkdir(exist_ok=True)
    (repository / "data/history.json").write_text(json.dumps(history) + "\n")
    (repository / "data/metadata.json").write_text(json.dumps({
        "snapshot": snapshot,
        "generated_at": f"{snapshot}T00:00:00+00:00",
        "unique_executables": len(names),
    }) + "\n")
    _git(repository, "add", "data")
    _git(repository, "commit", "-m", f"snapshot {snapshot}")
    return _git(repository, "rev-parse", "HEAD")


@pytest.fixture
def snapshots(tmp_path: Path) -> tuple[Path, str, str]:
    repository = tmp_path / "dictionary"
    repository.mkdir()
    _git(repository, "init", "-q")
    _git(repository, "config", "user.email", "feed@example.test")
    _git(repository, "config", "user.name", "Feed Test")
    history = {
        "kept": "2026-12-01",
        "missing-now": "2026-12-01",
        "new-today": "2026-12-02",
        "復活": "2026-11-30",
    }
    from_commit = _write_snapshot(
        repository, "2026-12-01", {"kept", "missing-now"}, history
    )
    to_commit = _write_snapshot(
        repository, "2026-12-02", {"kept", "new-today", "復活"}, history
    )
    return repository, from_commit, to_commit


def _run_tool(
    repository: Path,
    from_commit: str,
    to_commit: str,
    output: Path,
    *,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--repo",
            str(repository),
            "--from-commit",
            from_commit,
            "--to-commit",
            to_commit,
            "--output",
            str(output),
            "--generated-at",
            "2026-12-03T00:00:00+00:00",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=check,
    )


def _run_tool_to_directory(
    repository: Path,
    from_commit: str,
    to_commit: str,
    output_directory: Path,
    *,
    generated_at: str = "2026-12-03T00:00:00+00:00",
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(TOOL),
            "--repo",
            str(repository),
            "--from-commit",
            from_commit,
            "--to-commit",
            to_commit,
            "--output-dir",
            str(output_directory),
            "--generated-at",
            generated_at,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    )


def test_builds_schema_valid_feed_from_tree_paths_and_history(
    snapshots: tuple[Path, str, str], tmp_path: Path
):
    repository, from_commit, to_commit = snapshots
    output = tmp_path / "reports/change-feed/feed.json"

    _run_tool(repository, from_commit, to_commit, output)

    feed = json.loads(output.read_text())
    assert feed == {
        "version": 1,
        "generated_at": "2026-12-03T00:00:00+00:00",
        "observation_granularity": "day",
        "observation_kind": "sample",
        "coverage_kind": "partial",
        "comparison_scope": "two_dictionary_snapshots",
        "disappearance_definition": "absent_from_to_snapshot_not_confirmed_deleted",
        "from_commit": from_commit,
        "to_commit": to_commit,
        "from_snapshot_date": "2026-12-01",
        "to_snapshot_date": "2026-12-02",
        "counts": {"new": 1, "disappeared": 1, "revived": 1},
        "new": ["new-today"],
        "disappeared": ["missing-now"],
        "revived": ["復活"],
    }
    schema = json.loads(SCHEMA.read_text())
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(feed)
    assert (
        3 - 2
        == feed["counts"]["new"]
        + feed["counts"]["revived"]
        - feed["counts"]["disappeared"]
    )


def test_output_is_append_only_and_rerun_is_idempotent(
    snapshots: tuple[Path, str, str], tmp_path: Path
):
    repository, from_commit, to_commit = snapshots
    directory = tmp_path / "reports/change-feed"
    directory.mkdir(parents=True)
    earlier = directory / "earlier.json"
    earlier.write_text('{"kept": true}\n')
    output = directory / "feed.json"

    _run_tool(repository, from_commit, to_commit, output)
    first = output.read_bytes()
    _run_tool(repository, from_commit, to_commit, output)

    assert output.read_bytes() == first
    assert earlier.read_text() == '{"kept": true}\n'


def test_output_directory_selects_stable_pair_name_and_rerun_is_idempotent(
    snapshots: tuple[Path, str, str], tmp_path: Path
):
    repository, from_commit, to_commit = snapshots
    output_directory = tmp_path / "reports/change-feed"
    expected = output_directory / (
        f"2026-12-02-{from_commit[:8]}-{to_commit[:8]}.json"
    )

    first = _run_tool_to_directory(
        repository, from_commit, to_commit, output_directory
    )
    original = expected.read_bytes()
    second = _run_tool_to_directory(
        repository,
        from_commit,
        to_commit,
        output_directory,
        generated_at="2026-12-03T01:00:00+00:00",
    )

    assert first.stdout.strip() == str(expected)
    assert second.stdout.strip() == str(expected)
    assert expected.read_bytes() == original
    assert list(output_directory.iterdir()) == [expected]


def test_output_directory_skips_when_dictionary_head_did_not_move(
    snapshots: tuple[Path, str, str], tmp_path: Path
):
    repository, _, to_commit = snapshots
    output_directory = tmp_path / "reports/change-feed"

    result = _run_tool_to_directory(
        repository, to_commit, to_commit, output_directory
    )

    assert result.stdout.strip() == "No dictionary change; skipping change feed"
    assert not output_directory.exists()


def test_rejects_non_ancestor_input(
    snapshots: tuple[Path, str, str], tmp_path: Path
):
    repository, from_commit, to_commit = snapshots
    result = _run_tool(
        repository, to_commit, from_commit, tmp_path / "feed.json", check=False
    )

    assert result.returncode != 0
    assert "ancestor" in result.stderr


def test_refuses_to_replace_a_different_existing_entry(
    snapshots: tuple[Path, str, str], tmp_path: Path
):
    repository, from_commit, to_commit = snapshots
    output = tmp_path / "feed.json"
    original = b'{"different": true}\n'
    output.write_bytes(original)

    result = _run_tool(repository, from_commit, to_commit, output, check=False)

    assert result.returncode != 0
    assert "refusing to replace" in result.stderr
    assert output.read_bytes() == original


def test_rejects_tree_paths_that_history_cannot_resolve(
    snapshots: tuple[Path, str, str], tmp_path: Path
):
    repository, from_commit, _ = snapshots
    unknown = repository / "data/executables/zz/unmapped.json"
    unknown.parent.mkdir(parents=True)
    unknown.write_text("unknown\n")
    metadata = json.loads((repository / "data/metadata.json").read_text())
    metadata["unique_executables"] += 1
    (repository / "data/metadata.json").write_text(json.dumps(metadata) + "\n")
    _git(repository, "add", "data")
    _git(repository, "commit", "-m", "unresolvable path")
    to_commit = _git(repository, "rev-parse", "HEAD")

    result = _run_tool(
        repository, from_commit, to_commit, tmp_path / "feed.json", check=False
    )

    assert result.returncode != 0
    assert "history" in result.stderr
