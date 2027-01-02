import json
import sqlite3
from datetime import date
from pathlib import Path

ROOT = Path(__file__).parents[1]


def test_bootstrap_snapshot_has_bounded_real_package_graph():
    path = ROOT / "playground/probes/universe/snapshot.json"
    assert 0 < path.stat().st_size <= 1024 * 1024
    snapshot = json.loads(path.read_text())
    assert snapshot["version"] == 1
    as_of = date.fromisoformat(snapshot["snapshot"])
    assert len(snapshot["revision"]) == 40
    galaxies = snapshot["galaxies"]
    assert len({galaxy["name"] for galaxy in galaxies}) == len(galaxies) == 26
    assert any(galaxy["edges"] for galaxy in galaxies)
    for galaxy in galaxies:
        stars = galaxy["stars"]
        assert len({(star[0], star[1]) for star in stars}) == len(stars)
        for name, registry, first, latest, version, cluster in stars:
            assert name and registry
            assert date.fromisoformat(first) <= as_of
            assert latest is None or date.fromisoformat(first) <= date.fromisoformat(latest)
            assert cluster >= 0
        dependency_details = galaxy.get("dependencies")
        if galaxy.get("source") == "go-index":
            assert dependency_details is None
            assert not galaxy["edges"]
        else:
            assert len(dependency_details) == len(galaxy["stars"])
            for details in dependency_details:
                if details is not None:
                    version, kinds = details
                    assert version is None or isinstance(version, str)
                    assert set(kinds) <= {"runtime", "development", "build", "peer",
                                          "optional", "accepted", "unknown"}
                    assert all(isinstance(count, int) and count > 0 for count in kinds.values())
        assert len({tuple(edge) for edge in galaxy["edges"]}) == len(galaxy["edges"])
        assert all(0 <= a < b < len(stars) for a, b in galaxy["edges"])


def test_universe_daily_counter_retains_aggregate_days():
    db = sqlite3.connect(":memory:")
    db.executescript((ROOT / "deploy/usage/universe-view.sql").read_text())
    db.execute("INSERT INTO universe_view_daily VALUES(date('now', '-91 days'), 'view', 3)")
    write = (
        "INSERT INTO universe_view_daily VALUES(date('now'), 'view', 1) "
        "ON CONFLICT(day, result) DO UPDATE SET count = count + 1"
    )
    db.execute(write)
    db.execute(write)
    assert db.execute("SELECT result, count FROM universe_view_daily").fetchall() == [("view", 2)]
