"""History-only merger for immutable ``crawl/*`` producer commits."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .crawl_events import EVENT_ROOT, MAX_EVENT_BYTES, validate_event

_ID = re.compile(r"^[0-9a-f]{64}$")


class CrawlMergeError(ValueError):
    """A crawl ref fails a mechanical Git-shape or event-schema check."""


def _git(root: Path, *args: str, check: bool = True,
         timeout: int = 30) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(
            ["git", "-C", str(root), *args], text=True, capture_output=True,
            timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0",
                                 "GCM_INTERACTIVE": "Never"},
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(f"git {args[0]} timed out") from error
    if check and result.returncode:
        raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip()}")
    return result


def _validate_tip(root: Path, ref: str, artifact_head: str) -> tuple[str, dict[str, Any]]:
    identifier = ref.rsplit("/", 1)[-1]
    if not _ID.fullmatch(identifier):
        raise CrawlMergeError("invalid_ref_name")
    tip = _git(root, "rev-parse", ref).stdout.strip()
    parents = _git(root, "rev-list", "--parents", "-n", "1", tip).stdout.split()
    if len(parents) != 2:
        raise CrawlMergeError("not_single_commit")
    parent = parents[1]
    if _git(root, "merge-base", "--is-ancestor", parent, artifact_head,
            check=False).returncode:
        raise CrawlMergeError("parent_outside_artifact_data")
    path = (EVENT_ROOT / f"{identifier}.json").as_posix()
    delta = _git(root, "diff", "--name-status", parent, tip).stdout.strip().splitlines()
    if delta != [f"A\t{path}"]:
        raise CrawlMergeError("unexpected_delta")
    tree = _git(root, "ls-tree", tip, path).stdout.strip()
    if not tree.startswith("100644 blob "):
        raise CrawlMergeError("not_regular_file")
    size = int(_git(root, "cat-file", "-s", f"{tip}:{path}").stdout.strip())
    if size > MAX_EVENT_BYTES:
        raise CrawlMergeError("event_too_large")
    try:
        event = validate_event(json.loads(_git(root, "show", f"{tip}:{path}").stdout))
    except (ValueError, TypeError, KeyError, json.JSONDecodeError) as error:
        raise CrawlMergeError("invalid_event") from error
    if event["event_id"] != identifier or event["artifact_base"] != parent:
        raise CrawlMergeError("event_id_or_base_mismatch")
    return tip, event


def merge_crawl_events(repository: str | Path, *, remote: str = "origin", limit: int = 20,
                       retries: int = 3, timeout: int = 30) -> dict[str, list[dict[str, str]]]:
    """Mechanically validate and merge a bounded set of crawl refs.

    This module intentionally has no discovery engine or registry client. It
    judges only Git shape and the serialized event schema.
    """
    if not 1 <= limit <= 100:
        raise ValueError("limit must be 1-100")
    root = Path(repository).resolve()
    _git(root, "fetch", "--prune", remote, "artifact-data",
         f"+refs/heads/crawl/*:refs/remotes/{remote}/crawl/*", timeout=timeout)
    report: dict[str, list[dict[str, str]]] = {"merged": [], "skipped": [], "rejected": []}
    artifact_head = _git(root, "rev-parse",
                         f"refs/remotes/{remote}/artifact-data").stdout.strip()
    refs = []
    for ref in _git(root, "for-each-ref", "--format=%(refname)",
                    f"refs/remotes/{remote}/crawl").stdout.splitlines():
        tip = _git(root, "rev-parse", ref).stdout.strip()
        if _git(root, "merge-base", "--is-ancestor", tip, artifact_head,
                check=False, timeout=timeout).returncode == 0:
            report["skipped"].append({
                "ref": "crawl/" + ref.rsplit("/", 1)[-1],
                "tip": tip,
                "reason": "already_reachable",
            })
        elif len(refs) < limit:
            refs.append(ref)
    with tempfile.TemporaryDirectory(prefix="ge-crawl-merge-") as temporary:
        worktree = Path(temporary) / "artifact"
        _git(root, "worktree", "add", "--detach", str(worktree),
             f"refs/remotes/{remote}/artifact-data", timeout=timeout)
        try:
            for ref in refs:
                public_ref = "crawl/" + ref.rsplit("/", 1)[-1]
                tip = _git(worktree, "rev-parse", ref).stdout.strip()
                merged = False
                rejection = "push_failed"
                for _attempt in range(retries):
                    _git(worktree, "merge", "--abort", check=False, timeout=timeout)
                    _git(worktree, "fetch", remote, "artifact-data", timeout=timeout)
                    head = _git(worktree, "rev-parse", "FETCH_HEAD").stdout.strip()
                    _git(worktree, "reset", "--hard", head, timeout=timeout)
                    if _git(worktree, "merge-base", "--is-ancestor", tip, head,
                            check=False, timeout=timeout).returncode == 0:
                        report["skipped"].append({"ref": public_ref, "tip": tip,
                                                  "reason": "already_reachable"})
                        merged = True
                        break
                    try:
                        tip, _event = _validate_tip(worktree, ref, head)
                    except (CrawlMergeError, RuntimeError) as error:
                        rejection = str(error)
                        break
                    merge = _git(
                        worktree, "-c", "user.name=global-executables-merge",
                        "-c", "user.email=merge@users.noreply.github.com",
                        "merge", "--no-ff", "--no-edit", tip, check=False, timeout=timeout,
                    )
                    if merge.returncode:
                        rejection = "tree_conflict"
                        break
                    push = _git(worktree, "push", remote, "HEAD:artifact-data",
                                check=False, timeout=timeout)
                    if push.returncode == 0:
                        merge_commit = _git(worktree, "rev-parse", "HEAD").stdout.strip()
                        report["merged"].append({"ref": public_ref, "tip": tip,
                                                 "merge_commit": merge_commit,
                                                 "reason": "merged_no_ff"})
                        merged = True
                        break
                    push_error = (push.stdout + push.stderr).lower()
                    if ("non-fast-forward" in push_error or "fetch first" in push_error
                            or "stale info" in push_error):
                        rejection = "non_fast_forward_push"
                        continue
                    rejection = "push_failed"
                    break
                if not merged:
                    report["rejected"].append({"ref": public_ref, "tip": tip,
                                                "reason": rejection})
        finally:
            _git(root, "worktree", "remove", "--force", str(worktree),
                 check=False, timeout=timeout)
    return report
