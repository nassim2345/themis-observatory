import email.message
import io
import json
import shutil
import subprocess
import threading
import urllib.error
import xml.etree.ElementTree as ET
from dataclasses import asdict, replace
from datetime import UTC, datetime

import pytest

from observatory import diff as diff_module
from observatory.classify import is_data
from observatory.diff import parse
from observatory.hub import Hub, HubError, RevisionGone, TooManyCommits, Unavailable
from observatory.report import build, md, slug
from observatory.run import Config, choose_tracked, commits_between
from observatory.run import run as real_run

# --- comparison, on real git commits ------------------------------------------------------------------------


@pytest.fixture
def git_diff(tmp_path):
    """Return the raw diff between two folders {path: content}, made by git itself."""

    def git(*args):
        who = ["-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", "-C", tmp_path, *who, *args], check=True, capture_output=True).stdout

    def commit(files):
        for p in tmp_path.iterdir():
            if p.name != ".git":
                shutil.rmtree(p) if p.is_dir() else p.unlink()
        for name, content in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(content)
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "x")
        return git("rev-parse", "HEAD").decode().strip()

    def diff(a, b):
        git("init", "-q")
        old, new = commit(a), commit(b)
        return git("diff", "--raw", "--no-renames", "--no-abbrev", "-z", old, new)

    return diff


@pytest.mark.parametrize(
    ("before", "after", "expected", "added"),
    [
        (
            {"x.csv": "1", "y.csv": "2", "k": "3"},
            {"x.csv": "9", "z.csv": "4", "k": "3"},
            {"x.csv": "replaced", "y.csv": "removed"},
            1,
        ),
        ({"a.csv": "1"}, {"new/deep/b.csv": "1"}, {"a.csv": "moved"}, 1),
        ({"a.csv": "1", "b.csv": "2"}, {"b.csv": "1"}, {"a.csv": "moved", "b.csv": "replaced"}, 0),
        ({"d/e/a.csv": "1", "d/b.csv": "2"}, {}, {"d/e/a.csv": "removed", "d/b.csv": "removed"}, 0),
        ({"a.csv": "1"}, {"a.csv/part.csv": "2"}, {"a.csv": "removed"}, 1),
        ({"a.csv": "1"}, {"a.csv": "1"}, {}, 0),
        ({"é \n\t.csv": "1"}, {"é \n\t.csv": "2"}, {"é \n\t.csv": "replaced"}, 0),
    ],
)
def test_parse(git_diff, before, after, expected, added):
    d = parse(git_diff(before, after))
    assert {f.path: f.change for f in d.files} == expected
    assert d.data_added == added


def test_card_storage_rules_and_support_files(git_diff):
    a = {"README.md": "1", "x.py": "1", ".gitattributes": "1", "s/README.md": "1"}
    d = parse(git_diff(a, {k: "2" for k in a}))
    assert d.card_changed and d.storage_rules_changed and d.count("replaced") == 0 and len(d.files) == 4


def test_permission_change_is_not_a_replacement():
    i = "a" * 40
    assert parse(f":100644 100755 {i} {i} M\0a.csv\0".encode()).files == []


def failing_git(monkeypatch, message):
    calls = []

    def fake(folder, *args):
        calls.append(args[0])
        if args[0] == "fetch":
            raise subprocess.CalledProcessError(128, "git", stderr=message)
        return b""

    monkeypatch.setattr(diff_module, "_git", fake)
    return calls


def test_missing_commit_is_not_retried(monkeypatch):
    calls = failing_git(monkeypatch, b"fatal: remote error: upload-pack: not our ref 123")
    with pytest.raises(RevisionGone):
        diff_module.raw_diff("u/d", "1", "2", sleep=lambda s: None)
    assert calls.count("fetch") == 1


def test_network_failure_is_retried_then_reported(monkeypatch):
    calls = failing_git(monkeypatch, b"fatal: unable to access: 429")
    with pytest.raises(HubError, match="429"):
        diff_module.raw_diff("u/d", "1", "2", sleep=lambda s: None)
    assert calls.count("fetch") == 3


@pytest.mark.parametrize(
    ("path", "expected"),
    [("a/b.PARQUET", True), ("README.md", False), ("x/dataset_info.json", False), ("l.py", False)],
)
def test_is_data(path, expected):
    assert is_data(path) is expected


# --- client -------------------------------------------------------------------------------------------------


def http_error(code, **headers):
    h = email.message.Message()
    for k, v in headers.items():
        h[k.replace("_", "-")] = v
    return urllib.error.HTTPError("u", code, "", h, io.BytesIO(b""))


def hub_of(*answers, **kw):
    todo, urls = list(answers), []

    def fetch(url):
        urls.append(url)
        a = todo.pop(0)
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, tuple) else (json.dumps(a).encode(), {})

    h = Hub(fetch, sleep=lambda s: None, pace=0, **kw)
    h.urls = urls
    return h


def test_next_page_on_another_host_is_refused():
    h = hub_of((b"[]", {"link": '<https://evil.example/api/x>; rel="next"'}))
    with pytest.raises(HubError, match="refusing"):
        list(h.commits("u/d", "s"))


def test_commit_list_follows_pages_and_never_stops_silently():
    nxt = {"link": '<https://huggingface.co/api/n>; rel="next"'}
    one = json.dumps(commits("a")).encode()
    assert len(list(hub_of((one, nxt), (one, {})).commits("u/d", "s"))) == 2
    with pytest.raises(TooManyCommits):
        list(hub_of((one, nxt), (one, nxt)).commits("u/d", "s", max_pages=2))


def test_retries_then_succeeds():
    h = hub_of(
        http_error(429, RateLimit='"api";r=0;t=17'), http_error(503), TimeoutError(), (b"{", {}), {"sha": "z"}
    )
    assert h.head("u/d") == "z"


def test_rate_limit_holds_every_thread():
    waits = []
    todo = [http_error(429, RateLimit='"api";r=0;t=17'), (b'{"sha":"z"}', {})]

    def fetch(url):
        a = todo.pop(0)
        if isinstance(a, Exception):
            raise a
        return a

    Hub(fetch, pace=0, sleep=waits.append).head("u/d")
    assert 17 < max(waits) <= 18


@pytest.mark.parametrize(
    ("error", "kind"),
    [
        (http_error(404, X_Error_Code="RevisionNotFound"), RevisionGone),
        (http_error(401), Unavailable),
        (http_error(400), HubError),
    ],
)
def test_error_kinds(error, kind):
    with pytest.raises(kind) as e:
        hub_of(error).head("u/d")
    assert type(e.value) is kind


def test_pacer_is_shared_between_threads():
    waits = []
    h = Hub(lambda u: (b'{"sha":"z"}', {}), pace=10, sleep=waits.append)
    ts = [threading.Thread(target=h.head, args=("u/d",)) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert [round(w / 10) for w in sorted(waits)] == [0, 1, 2, 3]


def commits(*ids):
    return [{"id": i, "title": "t " + i, "date": "2026-01-01"} for i in ids]


def test_commit_count_and_rewritten_history():
    assert commits_between(hub_of(commits("c", "b", "a")), "u/d", "a", "c")["new_commits"] == 2
    r = commits_between(hub_of(commits("z", "y")), "u/d", "a", "z")
    assert r["history"] == "rewritten" and r["new_commits"] is None


# --- whole runs ---------------------------------------------------------------------------------------------

CFG = Config(
    tracked=10,
    max_per_account=2,
    exclude={"bot/*": "not data"},
    well_known=[],
    site_url="https://x/",
    workers=2,
)


def test_choose_tracked():
    names = ["bot/a", "u/1", "u/2", "u/3", "g/x", "v/1"]
    listing = [{"id": n, "sha": "s", "gated": "auto" if n == "g/x" else False} for n in names]
    assert choose_tracked(listing, CFG) == ["u/1", "u/2", "v/1"]
    known = replace(CFG, well_known=["u/2", "z/z"])
    assert choose_tracked(listing, known) == ["u/2", "z/z", "u/1", "u/3", "v/1"]


class FakeHub:
    """heads: {repo: sha or Exception}; trees: {sha: {path: content}}"""

    requests = 0

    def __init__(self, heads, trees, history):
        self.heads, self.trees, self.history = heads, trees, history

    def top(self):
        return [{"id": r, "sha": s, "gated": False} for r, s in self.heads.items() if isinstance(s, str)]

    def head(self, repo):
        raise self.heads.get(repo, Unavailable("gone"))

    def commits(self, repo, sha):
        return iter([{"id": s, "title": "<b>", "date": d} for s, d in self.history.get(repo, []) if s <= sha])

    def differ(self, repo, old, new):
        """One fake raw record per file whose content differs."""
        for sha in (old, new):
            if isinstance(self.trees[sha], Exception):
                raise self.trees[sha]
        a, b = self.trees[old], self.trees[new]
        return "".join(f":1 1 {a[p]} {b[p]} M\0{p}\0" for p in a if a[p] != b.get(p)).encode()


def run(root, hub, cfg, now, since=None):
    return real_run(root, hub, cfg, now, since, differ=hub.differ)


def last(root):
    return json.loads(sorted((root / "data/changes").glob("*.json"))[-1].read_text())


def at(d):
    return datetime(2026, 12, d, 6, tzinfo=UTC)


HIST = {
    "u/d": [("s3", "2026-12-20"), ("s2", "2026-12-10"), ("s1", "2026-12-01")],
    "v/e": [("e1", "2026-01-01")],
}
TREES = {"s1": {"a.csv": "1"}, "s2": {"a.csv": "2"}, "s3": {"a.csv": "3"}, "e1": {}}


def test_full_cycle(tmp_path):
    assert run(tmp_path, FakeHub({"u/d": "s1", "v/e": "e1"}, TREES, HIST), CFG, at(1)) == 0
    assert last(tmp_path)["first_seen"] == ["u/d", "v/e"] and last(tmp_path)["changed"] == []
    assert run(tmp_path, FakeHub({"u/d": "s2", "v/e": "e1"}, TREES, HIST), CFG, at(8)) == 0
    r = last(tmp_path)
    assert r["unchanged"] == 1
    assert (r["changed"][0]["data_replaced"], r["changed"][0]["new_commits"]) == (1, 1)
    assert r["changed"][0]["since"].startswith("2026-12-01")


def test_failed_comparison_keeps_the_old_commit(tmp_path):
    run(tmp_path, FakeHub({"u/d": "s1", "v/e": "e1", "w/f": "e1"}, TREES, HIST), CFG, at(1))
    broken = TREES | {"s2": HubError("down")}
    assert run(tmp_path, FakeHub({"u/d": "s2", "v/e": "e1", "w/f": "e1"}, broken, HIST), CFG, at(8)) == 0
    assert last(tmp_path)["errors"] == ["u/d"]
    assert json.loads((tmp_path / "data/state.json").read_text())["u/d"]["sha"] == "s1"
    run(tmp_path, FakeHub({"u/d": "s3", "v/e": "e1", "w/f": "e1"}, TREES, HIST), CFG, at(15))
    r = last(tmp_path)["changed"][0]
    assert (r["old"], r["new"], r["new_commits"]) == ("s1", "s3", 2)  # the longer period, nothing lost


def test_nothing_is_saved_when_most_fail(tmp_path):
    run(tmp_path, FakeHub({"u/d": "s1"}, TREES, HIST), CFG, at(1))
    before = (tmp_path / "data/state.json").read_text()
    assert run(tmp_path, FakeHub({"u/d": "s2"}, TREES | {"s2": HubError("x")}, HIST), CFG, at(8)) == 1
    assert (tmp_path / "data/state.json").read_text() == before
    assert len(list((tmp_path / "data/changes").glob("*.json"))) == 1


def test_missing_old_commit_and_missing_dataset(tmp_path):
    run(tmp_path, FakeHub({"u/d": "s1", "v/e": "e1"}, TREES, HIST), CFG, at(1))
    hub = FakeHub(
        {"u/d": "s2", "v/e": Unavailable("401")}, TREES | {"s1": RevisionGone("s1")}, {"u/d": [("s2", "x")]}
    )
    assert run(tmp_path, hub, CFG, at(8)) == 0
    r = last(tmp_path)
    assert r["unavailable"] == ["v/e"]
    assert (r["changed"][0]["compared"], r["changed"][0]["history"]) == (False, "rewritten")
    (tmp_path / "config.json").write_text(json.dumps(asdict(CFG)))
    build(tmp_path)
    assert "history rewritten" in (tmp_path / "REPORT.md").read_text()


def test_since_builds_a_first_report(tmp_path):
    run(tmp_path, FakeHub({"u/d": "s3", "v/e": "e1"}, TREES, HIST), CFG, at(22), since="2026-12-15")
    r = last(tmp_path)
    assert (r["changed"][0]["old"], r["unchanged"]) == ("s2", 1)


def test_hostile_names_are_escaped(tmp_path):
    evil = '<script>alert(1)</script>`|\n".csv'
    trees = {"s1": {evil: "1"}, "s2": {evil: "2"}}
    for d, s in ((1, "s1"), (8, "s2")):
        run(tmp_path, FakeHub({"u/d": s}, trees, HIST), CFG, at(d))
    (tmp_path / "config.json").write_text(json.dumps(asdict(CFG)))
    build(tmp_path)
    text = (tmp_path / "site/datasets/u--d.html").read_text()
    assert "<script>alert" not in text and "&lt;script&gt;" in text
    assert '<a target="_blank" rel="noopener" href="https://huggingface.co/datasets/u/d"' in text
    ET.parse(tmp_path / "site/feed.xml")
    entry = ET.parse(tmp_path / "site/datasets/u--d.xml").find("{*}entry/{*}title")
    assert "Data files replaced: 1" in entry.text
    assert md("a`|\nb") == "`a   b`"
    assert "/" not in slug("../../x")
