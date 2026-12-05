from __future__ import annotations

import importlib.util
import inspect
import json
import sys
from datetime import date
from pathlib import Path


ROOT = Path(__file__).parents[1]
SCRIPT = ROOT / "tools/replay_policy_compare.py"


def load_replay():
    spec = importlib.util.spec_from_file_location("replay_policy_compare", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_labels_distinguish_appearance_disappearance_and_revival():
    replay = load_replay()
    initial = {"a", "x"}
    deltas = [
        replay.SnapshotDelta(date(2026, 1, 2), ("b",), ("a",)),
        replay.SnapshotDelta(date(2026, 1, 3), ("a",), ("b",)),
    ]

    labels = replay.build_evaluation_labels(deltas, initial)

    assert [(item.kind, item.name, item.day.isoformat()) for item in labels] == [
        ("appearance", "b", "2026-01-02"),
        ("disappearance", "a", "2026-01-02"),
        ("revival", "a", "2026-01-03"),
        ("disappearance", "b", "2026-01-03"),
    ]


def test_simulation_has_no_label_input_and_matches_daily_budgets():
    replay = load_replay()
    initial = {f"name-{index:02d}" for index in range(30)}
    deltas = [
        replay.SnapshotDelta(date(2026, 1, 2), ("new",), ("name-00",)),
        replay.SnapshotDelta(date(2026, 1, 3), (), ()),
        replay.SnapshotDelta(date(2026, 1, 4), ("name-00",), ("new",)),
        replay.SnapshotDelta(date(2026, 1, 5), (), ()),
    ]

    assert "labels" not in inspect.signature(replay.simulate_budget_pair).parameters
    adaptive, fixed, daily = replay.simulate_budget_pair(
        initial, date(2026, 1, 1), deltas, fixed_interval=2
    )

    assert adaptive.total_checks == fixed.total_checks == sum(
        item["checks"] for item in daily
    )
    assert [(item.name, item.status) for item in adaptive.observations if item.name == "new"] == [
        ("new", "present"),
        ("new", "absent"),
    ]


def test_evaluation_uses_later_labels_only_after_simulation():
    replay = load_replay()
    labels = [
        replay.EventLabel("appearance", "b", date(2026, 1, 2)),
        replay.EventLabel("disappearance", "a", date(2026, 1, 2)),
        replay.EventLabel("revival", "a", date(2026, 1, 4)),
    ]
    observations = [
        replay.Observation("b", "present", date(2026, 1, 2)),
        replay.Observation("a", "absent", date(2026, 1, 3)),
        replay.Observation("a", "present", date(2026, 1, 4)),
    ]

    metrics = replay.evaluate(labels, observations)

    assert metrics["overall"] == {
        "events": 3,
        "detected": 3,
        "missed": 0,
        "miss_rate": 0.0,
        "median_days": 0,
        "p90_days": 1,
    }
    assert metrics["by_event_type"]["disappearance"]["median_days"] == 1
    assert metrics["false_dead_evaluation"] == {
        "counterfactual_dead_declarations": 1,
        "later_revivals": 1,
        "false_dead_rate": 1.0,
    }


def test_committed_result_has_fixed_commits_and_equal_pair_budgets():
    report = json.loads(
        (ROOT / "playground/probes/policy-compare/result.json").read_text()
    )

    assert len(report["commits"]) == report["window"]["snapshot_count"] == 42
    assert report["source_ref"] == report["commits"][-1]["sha"]
    assert report["layout_check"]["oldest_available_commit"] == {
        "date": "2026-10-20",
        "sha": "fb69536f941f4258ab6eeb694a9bb484aa8ade7f",
    }
    assert report["commits"][0] == {
        "date": "2026-10-20",
        "sha": "96e53c73da472cb944b9d7419ac297b6a8ed7320",
    }
    assert report["commits"][-1] == {
        "date": "2026-12-02",
        "sha": "453a3108836b57f53a9d04f7749bb5678f218b2a",
    }
    for budget in report["budgets"]:
        totals = {
            policy["total_checks"]
            for policy in report["policies"]
            if policy["comparison"] == budget["comparison"]
        }
        assert totals == {budget["total_checks_per_policy"]}


def test_study_tables_are_derived_from_the_committed_result():
    report = json.loads(
        (ROOT / "playground/probes/policy-compare/result.json").read_text()
    )
    study = (ROOT / "docs/POLICY_REPLAY_STUDY.md").read_text()
    labels = {
        "current-policy@fixed-7d-budget": "Current policy",
        "fixed-7d": "Fixed 7 days",
        "current-policy@fixed-14d-budget": "Current policy",
        "fixed-14d": "Fixed 14 days",
        "current-policy@fixed-30d-budget": "Current policy",
        "fixed-30d": "Fixed 30 days",
    }

    def shown(value):
        return f"{value:,}" if isinstance(value, int) else str(value)

    for policy in report["policies"]:
        metrics = policy["metrics"]
        overall = metrics["overall"]
        gone = metrics["by_event_type"]["disappearance"]
        revived = metrics["by_event_type"]["revival"]
        dead = metrics["false_dead_evaluation"]
        row = (
            f"| {labels[policy['id']]} | {shown(overall['median_days'])} / {shown(overall['p90_days'])} "
            f"| {shown(overall['miss_rate'])} | {shown(gone['detected'])} / {shown(gone['missed'])} "
            f"| {shown(gone['median_days'])} / {shown(gone['p90_days'])} | {shown(gone['miss_rate'])} "
            f"| {shown(revived['detected'])} / {shown(revived['missed'])} "
            f"| {shown(revived['median_days'])} / {shown(revived['p90_days'])} "
            f"| {shown(revived['miss_rate'])} | {shown(dead['later_revivals'])} / "
            f"{shown(dead['counterfactual_dead_declarations'])} / {shown(dead['false_dead_rate'])} |"
        )
        assert row in study


def test_probe_page_reads_result_numbers_and_issue_form_uses_p4_prefix():
    script = (
        ROOT / "playground/probes/policy-compare/policy-compare.js"
    ).read_text()
    page = (ROOT / "playground/probes/policy-compare/index.html").read_text()
    issue_form = (
        ROOT / ".github/ISSUE_TEMPLATE/probe-policy-compare.yml"
    ).read_text()

    assert 'fetch("./result.json")' in script
    assert "policy.metrics.overall" in script
    assert "policy.metrics.by_event_type[kind]" in script
    assert script.index('body.append(metricRow("Overall"') > script.index(
        'body.append(metricRow(kind, policy.metrics.by_event_type[kind]))'
    )
    assert "false_dead_evaluation" in script
    assert "Math." not in script and ".reduce(" not in script
    assert "title=%5BP4%5D%20" in page
    assert 'title: "[P4] "' in issue_form
    assert issue_form.count("- type: textarea") == 3
