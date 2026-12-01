from global_executables.catalog_coverage import catalog_accounting, dead_reason


def test_dead_reason_requires_positive_non_transient_evidence():
    assert dead_reason("HTTP 404: Not Found")
    assert dead_reason("origin HTTP Error 410: Gone")
    assert dead_reason("gem is yanked")
    assert not dead_reason("gave up after 3 attempts: context deadline exceeded")
    assert not dead_reason("gave up after 3 attempts: HTTP 503: Service Unavailable")
    assert not dead_reason("module example.com/network-policy declares module example.net/x")
    assert not dead_reason("HTTP 405: Method Not Allowed")
    assert not dead_reason("HTTP 451: Unavailable For Legal Reasons")


def test_mixed_reason_is_not_dead():
    assert not dead_reason("HTTP 404: Not Found; retry timed out")
    assert not dead_reason("HTTP 404: Not Found; rate limited")
    assert not dead_reason("HTTP 404: Not Found; connection error")
    assert not dead_reason("HTTP 404: Not Found; origin HTTP 403: Forbidden")
    assert not dead_reason("HTTP 404: Not Found; HTTP 451")
    assert not dead_reason("HTTP 404: Not Found; permission denied")
    assert dead_reason("HTTP 404 at https://example.test/rate-limit/module: Not Found")
    assert dead_reason("HTTP 404 at https://example.test/forbidden/module: Not Found")


def test_catalog_accounting_uses_live_denominator():
    counts = catalog_accounting(
        ["gone", "slow", "a", "b", "c", "d", "e", "unreadable", "unknown", "z"],
        10,
        {"gone": "HTTP 404: Not Found", "slow": "context deadline exceeded"},
        checks={
            "a": "has_commands", "b": "has_commands", "c": "has_commands",
            "d": "no_commands", "e": "no_commands", "z": "no_commands",
            "unknown": "no_commands", "unreadable": "unreadable",
        },
    )
    assert counts == {
        "catalog_discovered": 10,
        "catalog_dead": 1,
        "catalog_live": 9,
        "catalog_checked": 7,
        "catalog_resolved": 8,
        "catalog_unresolved": 2,
        "fulfillment": 7 / 9,
    }


def test_catalog_accounting_without_outcomes_uses_cursor_state():
    counts = catalog_accounting(
        ["gone", "ambiguous", "a", "b", "c", "d", "e", "f", "g", "h"],
        8,
        {"gone": "HTTP 404", "ambiguous": "gave up after 3 attempts: bad archive"},
        unresolved_names={"f"},
    )
    assert counts["catalog_checked"] == 5
    assert counts["catalog_live"] == 9
    assert counts["catalog_unresolved"] == 4


def test_stale_checks_cannot_cancel_live_unresolved_entries():
    counts = catalog_accounting(
        ["ambiguous", "current"],
        2,
        {"ambiguous": "gave up after 3 attempts: bad archive"},
        checks={"ambiguous": "has_commands", "current": "has_commands", "old": "has_commands"},
    )

    assert counts["catalog_checked"] == 1
    assert counts["catalog_unresolved"] == 1
    assert counts["fulfillment"] == .5


def test_success_after_dead_is_counted_live_again():
    before = catalog_accounting(
        ["revived", "other"], 2, {"revived": "HTTP 404"}, checks={"other": "no_commands"}
    )
    after = catalog_accounting(
        ["revived", "other"], 2, {}, checks={"revived": "no_commands", "other": "no_commands"}
    )
    assert before["catalog_dead"] == 1
    assert after["catalog_dead"] == 0
    assert after["catalog_live"] == 2
    assert after["catalog_unresolved"] == 0


def test_entries_outside_current_catalog_do_not_affect_accounting():
    counts = catalog_accounting(
        ["current"],
        1,
        {"old-dead": "HTTP 404"},
        checks={"old-checked": "no_commands"},
    )

    assert counts["catalog_discovered"] == 1
    assert counts["catalog_dead"] == 0
    assert counts["catalog_checked"] == 0
    assert counts["catalog_unresolved"] == 1


def test_invalid_encoded_checks_are_not_resolved():
    counts = catalog_accounting(
        ["bad-day", "negative-day", "negative-streak", "wrong-type"],
        4,
        {},
        checks={
            "bad-day": "x:0c:v",
            "negative-day": "-1:0c:v",
            "negative-streak": "0:-1c:v",
            "wrong-type": [],
        },
    )

    assert counts["catalog_checked"] == 0
    assert counts["catalog_unresolved"] == 4


def test_unavailable_entry_without_a_reason_remains_unresolved():
    counts = catalog_accounting(
        ["ambiguous"], 1, {"ambiguous": None}, checks={"ambiguous": "no_commands"}
    )

    assert counts["catalog_dead"] == 0
    assert counts["catalog_checked"] == 0
    assert counts["catalog_unresolved"] == 1
