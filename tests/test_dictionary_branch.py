import json
from pathlib import Path

import pytest

import subprocess

from global_executables.dictionary_publish import run_publish_gate
from global_executables.pipeline import rebuild
from global_executables.package_metadata import npm_package, publish_package_records
from global_executables.validation import (
    aggregates_and_metadata_inputs,
    package_changes_affect_aggregates_or_metadata,
    revalidation_scopes,
    validate_dictionary,
    validate_writer_delta,
)


ROOT = Path(__file__).parents[1]
RAW_DICTIONARY = (
    "https://raw.githubusercontent.com/"
    "asopitech-labs/global-executables/dictionary"
)


def _read(relative: str) -> str:
    return (ROOT / relative).read_text()


def test_public_readers_use_the_dictionary_branch():
    assert f'const RAW_BASE = "{RAW_DICTIONARY}"' in _read("playground/app.js")
    assert f'"url": "{RAW_DICTIONARY}"' in _read("playground/openapi.json")
    assert f'{RAW_DICTIONARY}/data/metadata.json' in _read("playground/index.html")


def test_refresh_restores_and_publishes_only_the_dictionary_branch():
    workflow = _read(".github/workflows/refresh.yml")
    restore = workflow.index("Restore published dictionary")
    rebuild_step = workflow.index("Rebuild from production and registry inputs")
    publish = workflow.index("Publish generated dictionary")

    assert restore < rebuild_step < publish
    assert "set -o pipefail" in workflow[restore:rebuild_step]
    assert "origin/dictionary" in workflow
    assert "push origin HEAD:dictionary" in workflow
    assert "push origin HEAD:main" not in workflow
    assert "gh workflow run pages.yml --ref main" in workflow
    publish_body = workflow[publish:]
    copied = publish_body.index("cp -a data/executables")
    validated = publish_body.index("python tools/validate_dictionary.py")
    committed = publish_body.index(
        'git -C /tmp/dictionary-publish commit -m "Refresh generated dictionary"'
    )
    pushed = publish_body.index("push origin HEAD:dictionary")
    assert copied < validated < committed < pushed
    assert "--writer refresh" in publish_body
    assert "--baseline HEAD" in publish_body
    assert publish_body.count("python tools/validate_dictionary.py") == 1
    retry_body = publish_body.split("for attempt in 1 2 3; do", 1)[1]
    assert "tools/validate_dictionary.py" not in retry_body
    fetched = retry_body.index("fetch origin dictionary")
    rebased = retry_body.index("rebase origin/dictionary")
    gated = retry_body.index("python tools/dictionary_publish_gate.py")
    retried_push = retry_body.index("push origin HEAD:dictionary")
    assert fetched < rebased < gated < retried_push
    assert "--writer refresh" in retry_body
    assert "rebase --abort" in retry_body
    assert "Unable to publish generated dictionary after three attempts" in retry_body
    assert "data/aggregates.json" in publish_body
    assert "steps.publish_dictionary.outputs.changed == 'true'" in publish_body


def test_refresh_appends_change_feed_after_dictionary_publish_without_failing_refresh():
    workflow = _read(".github/workflows/refresh.yml")
    publish = workflow.index("Publish generated dictionary")
    change_feed = workflow.index("Append dictionary change feed")
    reconcile = workflow.index("Mark on-demand observations indexed")

    assert publish < change_feed < reconcile
    publish_body = workflow[publish:change_feed]
    previous = publish_body.index(
        'previous_dictionary=$(git -C /tmp/dictionary-publish rev-parse HEAD)'
    )
    stage = publish_body.index("git -C /tmp/dictionary-publish add")
    validated = publish_body.index("python tools/validate_dictionary.py")
    refresh_commit = publish_body.index(
        'git -C /tmp/dictionary-publish commit -m "Refresh generated dictionary"'
    )
    published = publish_body.index(
        'published_dictionary=$(git -C /tmp/dictionary-publish rev-parse HEAD)'
    )
    assert previous < stage < validated < refresh_commit < published
    assert "published_dictionary=$previous_dictionary" in publish_body
    assert 'echo "previous_dictionary=$previous_dictionary" >> "$GITHUB_OUTPUT"' in publish_body
    assert 'echo "published_dictionary=$published_dictionary" >> "$GITHUB_OUTPUT"' in publish_body

    feed_body = workflow[change_feed:reconcile]
    assert "if: steps.publish_dictionary.outputs.changed == 'true'" in feed_body
    assert "continue-on-error: true" in feed_body
    assert "python tools/build_change_feed.py" in feed_body
    assert 'steps.publish_dictionary.outputs.previous_dictionary' in feed_body
    assert 'steps.publish_dictionary.outputs.published_dictionary' in feed_body
    assert "--output-dir /tmp/dictionary-publish/reports/change-feed" in feed_body
    assert 'feed_path=$(python tools/build_change_feed.py' in feed_body
    assert 'git -C /tmp/dictionary-publish add -- "$feed_relative"' in feed_body
    assert "git -C /tmp/dictionary-publish add -- reports/change-feed" not in feed_body
    assert "push origin HEAD:dictionary" in feed_body
    retry_body = feed_body.split("for attempt in 1 2 3; do", 1)[1]
    fetched = retry_body.index("fetch origin dictionary")
    rebased = retry_body.index("rebase origin/dictionary")
    retried_push = retry_body.index("push origin HEAD:dictionary")
    assert fetched < rebased < retried_push
    assert "rebase --abort" in retry_body
    assert "Unable to publish dictionary change feed after three attempts" in retry_body


def test_ci_validation_restores_the_dictionary_without_replacing_pr_code():
    freshness = _read(".github/workflows/freshness.yml")
    validate = _read(".github/workflows/validate.yml")

    # The fixture freshness scenario never reads canonical dictionary data.
    assert "origin/dictionary" not in freshness
    assert "origin/dictionary" in validate
    assert "/tmp/published-dictionary" in validate
    assert "tools/validate_dictionary.py" in validate
    assert "--integrity-only" in validate
    assert "fixtures/intermediate/*.jsonl" in validate


def test_pages_reads_dictionary_and_has_a_report_fallback():
    pages = _read(".github/workflows/pages.yml")
    assert "git fetch --shallow-since='7 days ago' origin artifact-data" in pages
    assert "git fetch --depth=1 origin dictionary" in pages
    assert "origin/dictionary:reports/production-crawl.json" in pages
    assert '"status":"unavailable"' in pages
    assert '--dictionary-commit "$DICTIONARY_COMMIT"' in pages


def test_program_branch_ignores_generated_dictionary_artifacts():
    ignored = _read(".gitignore").splitlines()
    assert {
        "data/executables/",
        "data/packages/",
        "data/indexes/",
        "data/metadata.json",
        "data/history.json",
        "data/aggregates.json",
        "reports/production-crawl.json",
        "reports/production-refresh.json",
    } <= set(ignored)


def test_container_sources_the_dataset_from_dictionary():
    dockerfile = _read("Dockerfile")
    assert "COPY data ./data" not in dockerfile
    assert "tar.gz/refs/heads/dictionary" in dockerfile
    assert "GLOBAL_EXECUTABLES_DATASET_ROOT=/dictionary" in dockerfile


def test_published_dictionary_validator_checks_generated_contract(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")),
            "2026-08-14")
    assert validate_dictionary(tmp_path, ROOT)["executables"] > 0

    metadata_path = tmp_path / "data/metadata.json"
    metadata = json.loads(metadata_path.read_text())
    metadata["unique_executables"] += 1
    metadata_path.write_text(json.dumps(metadata))
    with pytest.raises(ValueError, match="canonical file count"):
        validate_dictionary(tmp_path, ROOT)


def test_published_dictionary_validator_checks_optional_package_records(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")),
            "2026-08-14")
    record = npm_package({
        "name": "@scope/demo", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
        "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
    }, "https://registry.npmjs.org/@scope%2Fdemo", "2026-12-11T08:10:00Z")
    publish_package_records(tmp_path, [record])
    assert validate_dictionary(tmp_path, ROOT)["packages"] == 1

    path = next((tmp_path / "data/packages").glob("**/*.json"))
    value = json.loads(path.read_text())
    value["ecosystem"] = "pypi"
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError, match="path mismatch"):
        validate_dictionary(tmp_path, ROOT)


def test_published_dictionary_validator_rejects_inconsistent_aggregates(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")),
            "2026-08-14")
    aggregates_path = tmp_path / "data/aggregates.json"
    aggregates = json.loads(aggregates_path.read_text())
    aggregates["shard_counts"][next(iter(aggregates["shard_counts"]))] += 1
    aggregates_path.write_text(json.dumps(aggregates))

    with pytest.raises(ValueError, match="shard_counts does not match canonical records"):
        validate_dictionary(tmp_path, ROOT)


def test_published_dictionary_validator_accepts_legacy_aggregates(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")),
            "2026-08-14")
    aggregates_path = tmp_path / "data/aggregates.json"
    aggregates = json.loads(aggregates_path.read_text())
    for field in ("shard_length_stats", "length_counts", "length_mean", "length_sd"):
        aggregates.pop(field)
    aggregates_path.write_text(json.dumps(aggregates))

    assert validate_dictionary(tmp_path, ROOT)["aggregates"] == 1


def test_published_dictionary_validator_rejects_inconsistent_length_stats(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")),
            "2026-08-14")
    aggregates_path = tmp_path / "data/aggregates.json"
    aggregates = json.loads(aggregates_path.read_text())
    aggregates["length_mean"] += 1
    aggregates_path.write_text(json.dumps(aggregates))

    with pytest.raises(ValueError, match="length_mean does not match canonical records"):
        validate_dictionary(tmp_path, ROOT)


@pytest.mark.parametrize(
    ("field", "mutate"),
    [
        (
            "shard_counts",
            lambda aggregate: _redistribute(aggregate["shard_counts"]),
        ),
        (
            "length_by_ecosystem",
            lambda aggregate: _redistribute(aggregate["length_by_ecosystem"]["npm"]),
        ),
        (
            "commands_by_provider_count",
            lambda aggregate: _redistribute(aggregate["commands_by_provider_count"]),
        ),
    ],
)
def test_published_dictionary_validator_rejects_redistributed_aggregate_counts(
    tmp_path, field, mutate
):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")),
            "2026-08-14")
    aggregates_path = tmp_path / "data/aggregates.json"
    aggregates = json.loads(aggregates_path.read_text())
    mutate(aggregates)
    aggregates_path.write_text(json.dumps(aggregates))

    with pytest.raises(ValueError, match=rf"{field} does not match canonical records"):
        validate_dictionary(tmp_path, ROOT)


def _redistribute(counts):
    populated = next(key for key, value in counts.items() if value > 0)
    destination = next(key for key in counts if key != populated)
    counts[populated] -= 1
    counts[destination] += 1


def test_published_dictionary_validator_accepts_shell_builtins(tmp_path):
    source = tmp_path / "shell.jsonl"
    source.write_text(json.dumps({
        "command": "printf",
        "confidence": "direct",
        "ecosystem": "shell",
        "package": "bash",
        "repository": None,
        "source": "bash builtin",
        "source_type": "shell_builtin",
        "version": "5.2",
    }) + "\n")
    rebuild(tmp_path, [source], "2026-08-24")

    result = validate_dictionary(tmp_path, ROOT)
    assert result["executables"] == 1
    assert result["indexes"] > 0


def test_published_dictionary_validator_rejects_corruption_and_empty_data(tmp_path):
    populated = tmp_path / "populated"
    rebuild(populated, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")),
            "2026-08-14")
    index = next((populated / "data/indexes").glob("**/*.json"))
    index.write_text("[]\n")
    with pytest.raises(ValueError, match="index digest mismatch"):
        validate_dictionary(populated, ROOT, validate_schema=False)

    empty_input = tmp_path / "empty.jsonl"
    empty_input.write_text("")
    empty = tmp_path / "empty"
    empty.mkdir()
    rebuild(empty, [empty_input], "2026-08-14")
    (empty / "data/executables").mkdir()
    (empty / "data/indexes").mkdir()
    with pytest.raises(ValueError, match="at least one executable"):
        validate_dictionary(empty, ROOT)


def test_package_universe_validates_once_before_commit_and_gates_the_push():
    workflow = _read(".github/workflows/package-universe.yml")
    publish = workflow.index("Atomically publish package records to the dictionary")
    body = workflow[publish:]
    added = body.index("git -C /tmp/package-universe-dictionary add -A data/packages")
    validated = body.index("python tools/validate_dictionary.py")
    committed = body.index('commit -m "Refresh package universe metadata"')
    assert added < validated < committed
    assert "--writer package-universe" in body[:committed]
    assert workflow.count("python tools/validate_dictionary.py") == 1
    assert "Validate the complete dictionary before publication" not in workflow
    retry = body.split("for attempt in 1 2 3; do", 1)[1]
    assert "tools/validate_dictionary.py" not in retry
    fetched = retry.index("fetch origin dictionary")
    rebased = retry.index("rebase origin/dictionary")
    gated = retry.index("python tools/dictionary_publish_gate.py")
    pushed = retry.index("push origin HEAD:dictionary")
    assert fetched < rebased < gated < pushed
    assert "rebase --abort" in retry
    assert "--writer package-universe" in retry


def test_package_records_are_not_aggregate_or_metadata_inputs(tmp_path):
    assert aggregates_and_metadata_inputs() == ("data/executables/",)
    assert package_changes_affect_aggregates_or_metadata() is False
    package = "data/packages/npm/np/@scope/demo.json"
    executable = "data/executables/gi/git.json"
    assert revalidation_scopes("refresh", [package, "reports/production-refresh.json"]) == ()
    refresh_scopes = revalidation_scopes("refresh", [executable])
    assert "executables" in refresh_scopes
    assert "aggregates" in refresh_scopes
    assert "metadata" in refresh_scopes
    assert revalidation_scopes("package-universe", [
        executable, "data/metadata.json", "data/aggregates.json", "data/indexes/gi/git.json",
        "data/history.json", "reports/production-refresh.json",
    ]) == ()
    assert revalidation_scopes("package-universe", [package]) == ("packages",)
    assert "schema" in revalidation_scopes("refresh", ["schema/executable.schema.json"])
    assert "packages" in revalidation_scopes(
        "package-universe", ["schema/package-metadata.schema.json"]
    )

    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")), "2026-08-14")
    before = (tmp_path / "data/aggregates.json").read_text()
    validated = validate_dictionary(tmp_path, ROOT)
    record = npm_package({
        "name": "@scope/demo", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
        "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
    }, "https://registry.npmjs.org/@scope%2Fdemo", "2026-12-11T08:10:00Z")
    publish_package_records(tmp_path, [record])
    assert validate_dictionary(tmp_path, ROOT)["executables"] == validated["executables"]
    assert (tmp_path / "data/aggregates.json").read_text() == before


def _executable_relative(root: Path) -> str:
    return next((root / "data/executables").glob("**/*.json")).relative_to(root).as_posix()


def test_writer_delta_checks_changed_records_and_skips_the_other_tree(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")), "2026-08-14")
    metadata = json.loads((tmp_path / "data/metadata.json").read_text())
    aggregates = json.loads((tmp_path / "data/aggregates.json").read_text())
    executable = tmp_path / _executable_relative(tmp_path)
    executable.write_text("{")
    validate_writer_delta(
        tmp_path, ROOT, writer="refresh",
        changed_paths=["reports/production-refresh.json"],
        baseline_metadata=metadata, baseline_aggregates=aggregates,
    )

    record = npm_package({
        "name": "@scope/demo", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
        "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
    }, "https://registry.npmjs.org/@scope%2Fdemo", "2026-12-11T08:10:00Z")
    other = npm_package({
        "name": "other-demo", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
        "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
    }, "https://registry.npmjs.org/other-demo", "2026-12-11T08:10:00Z")
    publish_package_records(tmp_path, [record, other])
    packages = sorted((tmp_path / "data/packages").glob("**/*.json"))
    untouched, changed = packages
    untouched.write_text("{")
    changed_relative = changed.relative_to(tmp_path).as_posix()
    assert validate_writer_delta(
        tmp_path, ROOT, writer="package-universe", changed_paths=[changed_relative],
    )["packages"] == 1
    changed.write_text("{")
    with pytest.raises(ValueError, match="invalid JSON"):
        validate_writer_delta(
            tmp_path, ROOT, writer="package-universe", changed_paths=[changed_relative],
        )


def test_refresh_delta_recomputes_aggregates_for_a_changed_executable(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")), "2026-08-14")
    relative = _executable_relative(tmp_path)
    path = tmp_path / relative
    record = json.loads(path.read_text())
    record["extra"] = True
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="schema mismatch"):
        validate_writer_delta(
            tmp_path, ROOT, writer="refresh", changed_paths=[relative], workers=2,
        )

    record.pop("extra")
    path.write_text(json.dumps(record))
    aggregates_path = tmp_path / "data/aggregates.json"
    aggregates = json.loads(aggregates_path.read_text())
    aggregates["shard_counts"][next(iter(aggregates["shard_counts"]))] += 1
    aggregates_path.write_text(json.dumps(aggregates))
    with pytest.raises(ValueError, match="shard_counts does not match canonical records"):
        validate_writer_delta(
            tmp_path, ROOT, writer="refresh", changed_paths=[relative], workers=2,
        )
    aggregates["shard_counts"][next(iter(aggregates["shard_counts"]))] -= 1
    aggregates_path.write_text(json.dumps(aggregates))
    serial = validate_writer_delta(
        tmp_path, ROOT, writer="refresh", changed_paths=[relative], workers=1,
    )
    parallel = validate_writer_delta(
        tmp_path, ROOT, writer="refresh", changed_paths=[relative], workers=2,
    )
    assert serial == parallel
    assert serial["executables"] == validate_dictionary(tmp_path, ROOT)["executables"]


def test_snapshot_roll_does_not_reread_executable_records(tmp_path):
    rebuild(tmp_path, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")), "2026-08-14")
    metadata_path = tmp_path / "data/metadata.json"
    aggregates_path = tmp_path / "data/aggregates.json"
    baseline_metadata = json.loads(metadata_path.read_text())
    baseline_aggregates = json.loads(aggregates_path.read_text())
    metadata = json.loads(metadata_path.read_text())
    aggregates = json.loads(aggregates_path.read_text())
    metadata["snapshot"] = "2026-12-25"
    aggregates["snapshot"] = "2026-12-25"
    metadata_path.write_text(json.dumps(metadata))
    aggregates_path.write_text(json.dumps(aggregates))
    next((tmp_path / "data/executables").glob("**/*.json")).write_text("{")

    result = validate_writer_delta(
        tmp_path, ROOT, writer="refresh",
        changed_paths=["data/metadata.json", "data/aggregates.json"],
        baseline_metadata=baseline_metadata, baseline_aggregates=baseline_aggregates,
    )
    assert result["aggregates"] == 1

    aggregates["shard_counts"][next(iter(aggregates["shard_counts"]))] += 1
    aggregates_path.write_text(json.dumps(aggregates))
    with pytest.raises(ValueError, match="shard_counts does not match canonical records"):
        validate_writer_delta(
            tmp_path, ROOT, writer="refresh",
            changed_paths=["data/metadata.json", "data/aggregates.json"],
            baseline_metadata=baseline_metadata, baseline_aggregates=baseline_aggregates,
        )


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True, capture_output=True, text=True,
    )
    return completed.stdout.strip()


def _dictionary_with_rebased_writer(tmp_path: Path, mutate) -> tuple[Path, str, str]:
    repo = tmp_path / "dictionary"
    rebuild(repo, sorted((ROOT / "fixtures/intermediate").glob("*.jsonl")), "2026-08-14")
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "dictionary@example.com")
    _git(repo, "config", "user.name", "dictionary test")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "base")
    _git(repo, "checkout", "-b", "writer")
    note = repo / "reports" / "writer.json"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text('{"writer": true}\n')
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "writer")
    validated_base = _git(repo, "rev-parse", "HEAD^")
    _git(repo, "checkout", "main")
    mutate(repo)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "other writer")
    _git(repo, "checkout", "writer")
    _git(repo, "rebase", "main")
    return repo, validated_base, _git(repo, "rev-parse", "HEAD^")


def test_package_commit_after_validation_pushes_without_revalidation(tmp_path):
    def mutate(repo: Path) -> None:
        publish_package_records(repo, [npm_package({
            "name": "@scope/demo", "time": {"1.0.0": "2020-01-01T00:00:00Z"},
            "dist-tags": {"latest": "1.0.0"}, "versions": {"1.0.0": {}},
        }, "https://registry.npmjs.org/@scope%2Fdemo", "2026-12-11T08:10:00Z")])
        next((repo / "data/packages").glob("**/*.json")).write_text("{")

    repo, validated_base, upstream = _dictionary_with_rebased_writer(tmp_path, mutate)
    result = run_publish_gate(repo, ROOT, "refresh", validated_base, upstream)
    assert result["status"] == "push"
    assert result["revalidate"] == []


def test_changed_validation_target_after_rebase_is_revalidated(tmp_path):
    def mutate(repo: Path) -> None:
        path = next((repo / "data/executables").glob("**/*.json"))
        record = json.loads(path.read_text())
        record["extra"] = True
        path.write_text(json.dumps(record))

    repo, validated_base, upstream = _dictionary_with_rebased_writer(tmp_path, mutate)
    with pytest.raises(ValueError, match="schema mismatch"):
        run_publish_gate(repo, ROOT, "refresh", validated_base, upstream)
    package_writer = run_publish_gate(
        repo, ROOT, "package-universe", validated_base, upstream,
    )
    assert package_writer["status"] == "push"
    assert package_writer["revalidate"] == []
