"""One observation: find the datasets that moved, compare them, then save results and state.

Rule that keeps the record honest: a dataset's saved commit advances only after its comparison was made. If
the Hub fails, the old commit stays and the next run covers the longer period, so no change is lost.
"""

from __future__ import annotations

import json
import os
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any

from observatory.diff import parse, raw_diff
from observatory.hub import Hub, HubError, RevisionGone, TooManyCommits, Unavailable

MAX_LISTED = 200  # files written per dataset; the counts always cover all of them
MAX_TITLES = 20


@dataclass(frozen=True)
class Config:
    tracked: int
    max_per_account: int
    exclude: dict[str, str]  # pattern -> reason
    well_known: list[str]  # always tracked, whatever their position in the ranking
    site_url: str
    workers: int = 4

    @classmethod
    def load(cls, path: Path) -> Config:
        return cls(**json.loads(path.read_text(encoding="utf-8")))


def read_json(path: Path, default: Any) -> Any:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)  # atomic: a crash never leaves half a file


def choose_tracked(listing: list[dict[str, Any]], cfg: Config) -> list[str]:
    """The well-known list, then the most downloaded public datasets not in it.

    A cap per account keeps one uploader from filling the ranking.
    """
    chosen: list[str] = []
    per_account: Counter[str] = Counter()
    for d in listing:
        repo = d["id"]
        account = repo.split("/")[0]
        if (
            d.get("gated")
            or repo in cfg.well_known
            or any(fnmatchcase(repo, pattern) for pattern in cfg.exclude)
        ):
            continue
        if per_account[account] >= cfg.max_per_account:
            continue
        per_account[account] += 1
        chosen.append(repo)
        if len(chosen) == cfg.tracked:
            break
    return cfg.well_known + chosen


def commits_between(hub: Hub, repo: str, old: str, new: str) -> dict[str, Any]:
    """Count the commits after ``old``. If ``old`` is not an ancestor, the history was rewritten."""
    titles: list[str] = []
    count = 0
    try:
        for c in hub.commits(repo, new):
            if c["id"] == old:
                return {"new_commits": count, "history": "kept", "titles": titles}
            count += 1
            if len(titles) < MAX_TITLES:
                titles.append(str(c.get("title", ""))[:200])
    except TooManyCommits:
        return {"new_commits": count, "history": "too long to check", "titles": titles}
    return {"new_commits": None, "history": "rewritten", "titles": titles}


def observe(
    hub: Hub, repo: str, old: str, new: str, differ: Callable[[str, str, str], bytes]
) -> dict[str, Any]:
    record: dict[str, Any] = {"id": repo, "old": old, "new": new, **commits_between(hub, repo, old, new)}
    try:
        d = parse(differ(repo, old, new))
    except RevisionGone:
        return record | {"history": "rewritten", "compared": False}
    return record | {
        "compared": True,
        "card_changed": d.card_changed,
        "storage_rules_changed": d.storage_rules_changed,
        "data_replaced": d.count("replaced"),
        "data_removed": d.count("removed"),
        "data_moved": d.count("moved"),
        "data_added": d.data_added,
        "files_total": len(d.files),
        "files": [asdict(f) for f in d.files[:MAX_LISTED]],
    }


def commit_at(hub: Hub, repo: str, head: str, since: str) -> str:
    """Newest commit dated before ``since``; the head itself if there is none (young dataset)."""
    try:
        return next((c["id"] for c in hub.commits(repo, head) if c["date"] < since), head)
    except TooManyCommits:
        return head


def run(
    root: Path,
    hub: Hub,
    cfg: Config,
    now: datetime | None = None,
    since: str | None = None,
    differ: Callable[[str, str, str], bytes] = raw_diff,
) -> int:
    now = now or datetime.now(UTC)
    stamp = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    state_path, tracked_path = root / "data/state.json", root / "data/tracked.json"
    state: dict[str, dict[str, str]] = read_json(state_path, {})
    tracked = read_json(tracked_path, {"month": None, "datasets": []})

    listing = hub.top()
    heads = {d["id"]: d["sha"] for d in listing}
    if tracked["month"] != stamp[:7]:
        tracked = {"month": stamp[:7], "refreshed_at": stamp, "datasets": choose_tracked(listing, cfg)}

    def one(repo: str) -> tuple[str, str, Any]:
        """Return (repo, outcome, detail). Runs in a worker thread and touches no shared state."""
        try:
            head = heads.get(repo) or hub.head(repo)
            if repo in state:
                old, seen = state[repo]["sha"], state[repo]["checked_at"]
            elif since:
                old, seen = commit_at(hub, repo, head, since), since
            else:
                return repo, "baseline", head
            if old == head:
                return repo, "unchanged", head
            return repo, "changed", observe(hub, repo, old, head, differ) | {"since": seen}
        except Unavailable as exc:
            return repo, "unavailable", str(exc)
        except (HubError, KeyError, TypeError) as exc:  # the last two: an answer in an unexpected shape
            return repo, "error", f"{type(exc).__name__}: {exc}"

    done = 0
    lock = threading.Lock()

    def one_with_progress(repo: str) -> tuple[str, str, Any]:
        nonlocal done
        result = one(repo)
        with lock:
            done += 1
            print(f"[{done}/{len(tracked['datasets'])}] {repo}: {result[1]}", flush=True)
        return result

    with ThreadPoolExecutor(cfg.workers) as pool:
        results = list(pool.map(one_with_progress, tracked["datasets"]))

    by: dict[str, dict[str, Any]] = {}
    new_state: dict[str, dict[str, str]] = {}
    for repo, outcome, detail in results:
        by.setdefault(outcome, {})[repo] = detail
        if outcome in ("unavailable", "error"):
            if repo in state:
                new_state[repo] = state[repo]
        else:
            sha = detail["new"] if outcome == "changed" else detail
            new_state[repo] = {"sha": sha, "checked_at": stamp}
    print({k: len(v) for k, v in by.items()}, f"{hub.requests} requests")
    errors = by.get("error", {})
    for repo, message in errors.items():
        print(f"error: {repo}: {message}")
    if len(errors) * 2 > len(results) or not results:
        print("most datasets failed: nothing saved")
        return 1

    write_json(
        root / "data/changes" / f"{now:%Y-%m-%dT%H%M%SZ}.json",
        {
            "observed_at": stamp,
            "tracked": len(results),
            "well_known": cfg.well_known,
            "unchanged": len(by.get("unchanged", {})),
            "first_seen": sorted(by.get("baseline", {})),
            "unavailable": sorted(by.get("unavailable", {})),
            "errors": sorted(errors),
            "changed": sorted(
                by.get("changed", {}).values(),
                key=lambda r: (-(r.get("data_replaced", 0) + r.get("data_removed", 0)), r["id"]),
            ),
        },
    )  # results first, state last: a crash in between repeats a comparison, never skips one
    write_json(tracked_path, tracked)
    write_json(state_path, dict(sorted(new_state.items())))
    return 0
