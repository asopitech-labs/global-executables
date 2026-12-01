"""Conservative live-catalog accounting derived from recorded terminal reasons."""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any


_HTTP_STATUS = re.compile(r"(?:\bHTTP(?: Error)?[ :]|\bhttp_)(404|410)\b", re.IGNORECASE)
_ANY_HTTP_STATUS = re.compile(r"(?:\bHTTP(?: Error)?[ :]|\bhttp_)([1-5][0-9]{2})\b", re.IGNORECASE)
_ACCESS_DENIED = re.compile(
    r"(?:^|[;:]\s)(?:forbidden|unauthorized|permission denied|access denied|"
    r"authentication required|authorization required)",
    re.IGNORECASE,
)
_TRANSIENT = re.compile(
    r"(?:context deadline exceeded|i/o timeout|timed out|timeout|"
    r"TLS handshake timeout|connection (?:reset|refused|aborted|closed|error|failed)|"
    r"network is unreachable|no such host|server misbehaving|"
    r"temporary failure|temporarily unavailable|unexpected EOF|IncompleteRead|"
    r"(?:^|[;:]\s)(?:rate[ -]?limit(?:ed|ing)?|too many requests|service unavailable|"
    r"bad gateway|gateway timeout|internal server error|try again)|"
    r"(?:\bHTTP(?: Error)?[ :]|\bhttp_)(?:429|5[0-9]{2})\b)",
    re.IGNORECASE,
)
_NOT_FOUND = re.compile(
    r"(?:^|:\s)(?:(?:artifact|module|package|project|release|version)\s+)?"
    r"(?:not[ _-]?found|gone|retracted)(?:\s|[.:;]|$)",
    re.IGNORECASE,
)
_PERMANENT_PREFIXES = (
    "gem is yanked",
    "crate has no non-yanked version:",
    "module has no latest version:",
)


def dead_reason(reason: Any) -> bool:
    """Return whether a stored reason positively establishes permanent absence.

    Transient evidence wins when a reason contains both shapes. Package names are not
    searched for loose words such as ``network`` or ``retract``: only structured HTTP
    statuses, anchored not-found verdicts, and exact known terminal phrases qualify.
    """
    text = str(reason).strip()
    statuses = {match.group(1) for match in _ANY_HTTP_STATUS.finditer(text)}
    if (not text or _TRANSIENT.search(text) or _ACCESS_DENIED.search(text)
            or any(status not in {"404", "410"} for status in statuses)):
        return False
    lowered = text.casefold()
    return (
        _HTTP_STATUS.search(text) is not None
        or _NOT_FOUND.search(text) is not None
        or lowered.startswith(_PERMANENT_PREFIXES)
    )


def _resolved_check(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if value in {"has_commands", "no_commands", "c", "n"}:
        return True
    parts = value.split(":", 2)
    if len(parts) != 3 or len(parts[1]) <= 1 or parts[1][-1] not in {"c", "n"}:
        return False
    try:
        day, streak = int(parts[0]), int(parts[1][:-1])
    except ValueError:
        return False
    return day >= 0 and streak >= 0


def catalog_accounting(
    catalog_names: Iterable[str],
    cursor: int,
    unavailable: Mapping[str, Any] | None,
    *,
    checks: Mapping[str, Any] | None = None,
    unresolved_names: Iterable[str] = (),
) -> dict[str, int | float]:
    """Compute auditable discovered/dead/live catalog counts.

    Every category is determined while iterating the current catalog, so stale checks,
    unavailable reasons, and retries for names outside that catalog cannot affect the
    result. Sources without per-name checks (currently npm-registry) conservatively infer
    successful checks from names before the source cursor.
    """
    cursor = max(int(cursor), 0)
    unavailable = unavailable if isinstance(unavailable, Mapping) else {}
    unresolved_set = set(unresolved_names)
    discovered = dead = checked = 0
    for index, name in enumerate(catalog_names):
        discovered += 1
        if name in unavailable:
            if dead_reason(unavailable[name]):
                dead += 1
            continue
        if name in unresolved_set:
            continue
        if checks is not None:
            if name in checks and _resolved_check(checks[name]):
                checked += 1
        elif index < cursor:
            checked += 1
    live = discovered - dead
    unresolved = live - checked
    resolved = checked + dead
    fulfillment = checked / live if live else 1.0
    return {
        "catalog_discovered": discovered,
        "catalog_dead": dead,
        "catalog_live": live,
        "catalog_checked": checked,
        "catalog_resolved": resolved,
        "catalog_unresolved": unresolved,
        "fulfillment": fulfillment,
    }


def apply_catalog_accounting(target: dict[str, Any], accounting: Mapping[str, Any]) -> None:
    """Copy the stable public accounting fields into a report or state descriptor."""
    for key in (
        "catalog_discovered",
        "catalog_dead",
        "catalog_live",
        "catalog_checked",
        "catalog_resolved",
        "catalog_unresolved",
        "fulfillment",
    ):
        target[key] = accounting[key]


def refresh_state_accounting(entry: dict[str, Any], *, keep_progress: bool) -> None:
    """Keep trusted local scalars or discard them after a membership-unknown merge."""
    if keep_progress:
        return
    accounting_keys = (
        "catalog_discovered", "catalog_dead", "catalog_live", "catalog_checked",
        "catalog_resolved", "catalog_unresolved", "fulfillment",
    )
    if not any(key in entry for key in (*accounting_keys, "catalog_fulfillment_complete")):
        return
    for key in accounting_keys:
        entry.pop(key, None)
    entry["catalog_fulfillment_complete"] = False
