"""Which files changed between two commits of a dataset, asked to git itself, without downloading any data.

``git fetch --depth=1 --filter=blob:none`` transfers only the two commits and their file listings. Git stores
an id of the content next to each path, so comparing the listings is enough to know which files differ.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from observatory.classify import is_data
from observatory.hub import HOST, HubError, RevisionGone

FETCH_TIMEOUT = 900
RETRY_WAITS = (20, 90)

# Ignore the user's configuration and credentials (the check is anonymous), never ask for a password, and never
# fetch a missing file: it fails loudly instead of downloading data.
_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_LAZY_FETCH": "1",
    "LC_ALL": "C",
}


@dataclass
class FileChange:
    path: str
    change: str  # replaced | removed | moved
    data: bool
    moved_to: str | None = None


@dataclass
class TreeDiff:
    files: list[FileChange] = field(default_factory=list)  # everything except added files
    data_added: int = 0
    card_changed: bool = False
    storage_rules_changed: bool = False

    def count(self, change: str) -> int:
        """Data files with this kind of change."""
        return sum(f.data and f.change == change for f in self.files)


def _git(folder: str, *args: str) -> bytes:
    cmd = ["git", "-C", folder, "-c", "gc.auto=0", *args]
    env = os.environ | _ENV
    return subprocess.run(cmd, env=env, capture_output=True, check=True, timeout=FETCH_TIMEOUT).stdout  # noqa: S603


def raw_diff(repo: str, old: str, new: str, sleep: Callable[[float], None] = time.sleep) -> bytes:
    """Output of ``git diff --raw -z`` between two commits of a Hub dataset."""
    problem = ""
    for wait in (*RETRY_WAITS, None):
        # Each attempt starts clean; the folder is deleted at the end in every case.
        with tempfile.TemporaryDirectory(prefix="observatory-") as folder:
            try:
                _git(folder, "init", "-q", "--bare")
                _git(folder, "remote", "add", "origin", f"{HOST}/datasets/{repo}")
                _git(
                    folder, "fetch", "-q", "--depth=1", "--no-tags", "--filter=blob:none", "origin", old, new
                )
                return _git(folder, "diff", "--raw", "--no-renames", "--no-abbrev", "-z", old, new)
            except subprocess.TimeoutExpired:
                problem = "timeout"
            except subprocess.CalledProcessError as exc:
                problem = exc.stderr.decode(errors="replace").strip()[-300:]
                if "not our ref" in problem:
                    raise RevisionGone(problem) from exc
        if wait is not None:
            sleep(wait)
    raise HubError(f"git could not compare {repo}: {problem}")


def parse(raw: bytes) -> TreeDiff:
    """Records are ``:<mode> <mode> <old id> <new id> <status>`` NUL ``<path>`` NUL."""
    parts = raw.decode("utf-8", errors="replace").split("\0")[:-1]
    out = TreeDiff()
    gone: list[tuple[str, str]] = []  # path, content id
    places: dict[str, str] = {}  # content id -> path where that content newly appears
    for meta, path in zip(parts[::2], parts[1::2], strict=True):
        _, _, old_id, new_id, status = meta.split(" ")
        if path == "README.md":
            out.card_changed = True
        if path == ".gitattributes":
            out.storage_rules_changed = True
        if status == "D":
            gone.append((path, old_id))
            continue
        places.setdefault(new_id, path)
        if status == "A":
            out.data_added += is_data(path)
        elif old_id != new_id:  # equal ids: only the permissions changed
            out.files.append(FileChange(path, "replaced", is_data(path)))
    for path, content in gone:  # a file is removed only if its content did not reappear under another path
        to = places.get(content)
        out.files.append(FileChange(path, "moved" if to else "removed", is_data(path), to))
    out.files.sort(key=lambda f: (not f.data, f.path))
    return out
