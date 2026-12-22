"""Small read-only client for the public Hugging Face Hub API. Anonymous: no token is read or sent."""

from __future__ import annotations

import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from typing import Any

HOST = "https://huggingface.co"
PAGE = 1000  # entries per page
_NEXT = re.compile(r'<([^>]+)>;\s*rel="next"')
_RESET = re.compile(r"\bt=(\d+)")

Fetch = Callable[[str], tuple[bytes, dict[str, str]]]


class HubError(Exception):
    """The Hub could not answer; the caller should try again on the next run."""


class RevisionGone(HubError):
    """The commit no longer exists: the repository history was rewritten."""


class Unavailable(HubError):
    """The dataset is deleted, private or closed to anonymous readers."""


class TooManyCommits(Exception):
    """The history is longer than we are willing to page through."""


def _fetch(url: str) -> tuple[bytes, dict[str, str]]:
    req = urllib.request.Request(url, headers={"User-Agent": "themis-observatory"})  # noqa: S310
    with urllib.request.urlopen(req, timeout=60) as resp:  # noqa: S310  (https host fixed in Hub._get)
        return resp.read(), {k.lower(): v for k, v in resp.headers.items()}


class Hub:
    """Thread-safe: all threads share one pacer, so more workers never means more requests per second."""

    def __init__(
        self,
        fetch: Fetch = _fetch,
        pace: float = 0.65,  # the anonymous limit is 500 requests per 300 s, i.e. one every 0.6 s
        retries: int = 5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._fetch, self._pace, self._retries, self._sleep = fetch, pace, retries, sleep
        self._lock = threading.Lock()
        self._next_slot = 0.0
        self.requests = 0

    def _wait_turn(self) -> None:
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot)
            self._next_slot = slot + self._pace
            self.requests += 1
        self._sleep(slot - now)

    def _hold_everyone(self, seconds: float) -> None:
        with self._lock:
            self._next_slot = max(self._next_slot, time.monotonic() + seconds)

    def _get(self, url: str) -> tuple[Any, str | None]:
        if not url.startswith(HOST + "/api/"):
            raise HubError(f"refusing to leave the Hub API: {url[:100]}")
        problem = "no attempt made"
        for attempt in range(self._retries):
            self._wait_turn()
            try:
                body, headers = self._fetch(url)
                nxt = _NEXT.search(headers.get("link", ""))
                return json.loads(body), nxt.group(1) if nxt else None
            except urllib.error.HTTPError as exc:
                problem = f"HTTP {exc.code}"
                if exc.headers.get("X-Error-Code") == "RevisionNotFound":
                    raise RevisionGone(url) from exc
                if exc.code == 429:
                    reset = _RESET.search(exc.headers.get("RateLimit", ""))
                    self._hold_everyone(min(int(reset.group(1)) + 1 if reset else 60, 310))
                    continue
                if exc.code < 500:
                    kind = Unavailable if exc.code in (401, 403, 404, 410) else HubError
                    raise kind(f"{problem} for {url}") from exc
            except (OSError, http.client.HTTPException, ValueError) as exc:  # network, cut or invalid body
                problem = f"{type(exc).__name__}: {exc}"
            self._sleep(2.0**attempt)
        raise HubError(f"gave up after {self._retries} attempts ({problem}) for {url}")

    def top(self, limit: int = PAGE) -> list[dict[str, Any]]:
        """Most downloaded public datasets with their current commit, in one request."""
        fields = "&".join(f"expand[]={f}" for f in ("sha", "gated", "downloads"))
        data, _ = self._get(f"{HOST}/api/datasets?sort=downloads&direction=-1&limit={limit}&{fields}")
        return [d for d in data if d.get("sha")]

    def head(self, repo: str) -> str:
        data, _ = self._get(f"{HOST}/api/datasets/{urllib.parse.quote(repo)}?expand[]=sha")
        return str(data["sha"])

    def commits(self, repo: str, sha: str, max_pages: int = 10) -> Iterator[dict[str, Any]]:
        """Commits reachable from ``sha``, newest first. Raises TooManyCommits instead of stopping silently."""
        url: str | None = f"{HOST}/api/datasets/{urllib.parse.quote(repo)}/commits/{sha}?limit={PAGE}"
        for _ in range(max_pages):
            if not url:
                return
            page, url = self._get(url)
            yield from page
        if url:
            raise TooManyCommits(repo)
