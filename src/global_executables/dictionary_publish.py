"""Push gate for the two dictionary writers.

Validation of a writer's own tree happens once, before that writer commits.
After rebase, this module diffs the commits that landed underneath and
revalidates only when those paths change the writer's inputs. A package-only
commit does not, because aggregates and metadata totals do not read package records.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

from . import validation


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=False, capture_output=True, text=True,
    )


def staged_changes(root: Path, baseline: str) -> list[str]:
    """Return paths staged for commit relative to ``baseline``."""
    completed = _git(root, "diff", "--cached", "--name-only", baseline)
    if completed.returncode != 0:
        raise ValueError(completed.stderr.strip() or "git diff failed")
    return [line for line in completed.stdout.splitlines() if line]


def git_json(root: Path, revision: str, path: str) -> dict | None:
    """Load one JSON blob from ``revision``. Missing paths return None."""
    completed = _git(root, "show", f"{revision}:{path}")
    if completed.returncode != 0:
        return None
    value = json.loads(completed.stdout)
    if not isinstance(value, dict):
        raise ValueError(f"{path} at {revision} must be a JSON object")
    return value


def incoming_paths(root: Path, validated_base: str, upstream: str) -> list[str]:
    """Paths upstream added after the tree that was already validated."""
    completed = _git(root, "diff", "--name-only", validated_base, upstream)
    if completed.returncode != 0:
        raise ValueError(completed.stderr.strip() or "git diff failed")
    return [line for line in completed.stdout.splitlines() if line]


def run_publish_gate(
    root: Path,
    schema_root: Path,
    writer: str,
    validated_base: str,
    upstream: str,
    *,
    workers: int = 1,
) -> dict:
    """Return a push decision, revalidating only scopes the rebase invalidated.

    ``validated_base`` is the parent of the commit that was validated. ``upstream``
    is the parent after rebase. The diff between them is the other writer's work.
    """
    incoming = incoming_paths(root, validated_base, upstream)
    scopes = validation.revalidation_scopes(writer, incoming)
    if not scopes:
        return {"status": "push", "revalidate": [], "incoming": len(incoming)}
    baseline_metadata = git_json(root, validated_base, "data/metadata.json")
    baseline_aggregates = git_json(root, validated_base, "data/aggregates.json")
    validation.validate_writer_delta(
        root, schema_root,
        writer=writer, changed_paths=incoming, scopes=scopes,
        baseline_metadata=baseline_metadata,
        baseline_aggregates=baseline_aggregates,
        workers=workers,
    )
    return {
        "status": "revalidated",
        "revalidate": list(scopes),
        "incoming": len(incoming),
    }
