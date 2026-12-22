"""Turn the saved JSON into a Markdown report, a static site and an Atom feed.

Everything that comes from the Hub (names, paths, titles) is third-party text: it is always escaped.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from observatory.run import read_json, write_json

HUB = "https://huggingface.co/datasets/"
REPO = "https://github.com/nassim2345/themis-observatory"
SHOWN = 25  # files listed per dataset on a page; the JSON has more

CSS = """
:root{--bg:#fbfaf7;--fg:#1d1f22;--dim:#62666d;--line:#dedbd3;--accent:#1f5f8b;--flag:#a3421a}
@media(prefers-color-scheme:dark){:root{--bg:#15171a;--fg:#e7e6e2;--dim:#a0a4ab;--line:#33373d;--accent:#7db8de;--flag:#eb9a72}}
*{box-sizing:border-box}
body{margin:0 auto;max-width:60rem;padding:1.5rem 1.25rem 4rem;background:var(--bg);color:var(--fg);font:1rem/1.55 system-ui,sans-serif}
a{color:var(--accent)}
nav{display:flex;flex-wrap:wrap;gap:.25rem 1.25rem;padding-bottom:1rem;border-bottom:1px solid var(--line)}
nav a:first-child{font-weight:650;color:var(--fg);text-decoration:none;margin-right:auto}
h1{font-size:1.75rem;line-height:1.2;margin:2rem 0 .5rem;overflow-wrap:anywhere}
h2{font-size:1.15rem;margin:2.5rem 0 .5rem}
.dim{color:var(--dim)}
.scroll{overflow-x:auto}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:.5rem .75rem .5rem 0;border-bottom:1px solid var(--line);vertical-align:top}
th{font-weight:600;font-size:.875rem;color:var(--dim)}
.n{text-align:right;white-space:nowrap}
td:first-child{overflow-wrap:anywhere;min-width:12rem}
th.n{white-space:normal}
@media(max-width:40rem){th,td{padding-right:.5rem;font-size:.875rem}th{font-size:.75rem}td:first-child{min-width:7rem}}
.flag{color:var(--flag);font-weight:650}
details{margin:.5rem 0}
summary{cursor:pointer}
code{font-size:.875rem;overflow-wrap:anywhere}
input{width:100%;max-width:28rem;padding:.55rem .7rem;font:inherit;color:inherit;background:transparent;border:1px solid var(--dim);border-radius:4px}
li{margin:.2rem 0}
"""

FILTER = """
const box=document.getElementById('q'),rows=[...document.querySelectorAll('#all tbody tr')],none=document.getElementById('none');
box.addEventListener('input',()=>{const q=box.value.trim().toLowerCase();let n=0;
for(const r of rows){r.hidden=!r.dataset.id.includes(q);n+=!r.hidden}none.hidden=n>0});
"""


def esc(x: object) -> str:
    return html.escape(str(x), quote=True)


def md(x: object) -> str:
    """Third-party text inside a Markdown code span in a table."""
    return "`" + re.sub(r"[`|\r\n]", " ", str(x)) + "`"


def commit_url(repo: str, sha: str) -> str:
    return f"{HUB}{quote(repo)}/commit/{quote(sha)}"


def slug(repo: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]", "_", repo.replace("/", "--"))


def commits_text(r: dict[str, Any]) -> str:
    if r["history"] == "rewritten":
        return "history rewritten"
    return f"{r['new_commits']}+" if r["history"] != "kept" else str(r["new_commits"])


def note(r: dict[str, Any]) -> str:
    """What the reader must know to read the numbers of this row correctly."""
    if not r["compared"]:
        return "The previous commit no longer exists, so files could not be compared."
    parts = []
    if (r["data_replaced"] or r["data_removed"]) and not r["card_changed"]:
        parts.append("The README did not change in the same period.")
    if r["storage_rules_changed"] and r["data_replaced"]:
        parts.append("Storage rules changed too: some replaced files may hold the same content.")
    return " ".join(parts)


def touched(r: dict[str, Any]) -> int:
    return int(r.get("data_replaced", 0) + r.get("data_removed", 0))


def groups(run: dict[str, Any]) -> list[tuple[str, int, list[dict[str, Any]]]]:
    """(title, how many are tracked, those that changed), well-known datasets first."""
    known = set(run["well_known"])
    first = [r for r in run["changed"] if r["id"] in known]
    rest = [r for r in run["changed"] if r["id"] not in known]
    return [
        ("Well-known datasets", len(known), first),
        ("Most downloaded datasets", run["tracked"] - len(known), rest),
    ]


def headline(run: dict[str, Any]) -> str:
    hit = sum(touched(r) > 0 for r in run["changed"])
    return (
        f"{len(run['changed'])} of {run['tracked']} tracked datasets have new commits; "
        f"{hit} replaced or removed data files."
    )


def markdown(run: dict[str, Any]) -> str:
    lines = [
        f"# Dataset changes, {run['observed_at'][:10]}",
        "",
        headline(run),
        "",
        "A change is not a fault: most are fixes and updates. This page says what changed, not why.",
        "",
    ]
    for title, total, changed in groups(run):
        lines += [f"## {title}", "", f"{len(changed)} of {total} have new commits.", ""]
        if changed:
            lines += [
                "| Dataset | Since | Commits | Data files replaced | Data files removed | README changed | Notes |",
                "|---|---|---:|---:|---:|---|---|",
            ]
        for r in changed:
            nums = (
                f"{r['data_replaced']} | {r['data_removed']} | {'yes' if r['card_changed'] else 'no'}"
                if r["compared"]
                else "? | ? | ?"
            )
            lines.append(
                f"| [{md(r['id'])}]({commit_url(r['id'], r['new'])}) | {r['since'][:10]} "
                f"| {commits_text(r)} | {nums} | {note(r)} |"
            )
        lines.append("")
    for key, label in (
        ("unavailable", "Not readable any more"),
        ("errors", "Not checked (will be retried)"),
        ("first_seen", "Tracked from this run on"),
    ):
        if run[key]:
            lines += ["", f"**{label}:** " + ", ".join(md(i) for i in run[key])]
    return "\n".join(lines) + "\n"


def page(title: str, body: str, up: str = "") -> str:
    # The site is also shown inside a frame (Hugging Face Space), where other sites refuse to load.
    body = body.replace('<a href="https://', '<a target="_blank" rel="noopener" href="https://')
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(title)}</title><link rel="alternate" type="application/atom+xml" title="Themis Observatory" href="{up}feed.xml">
<style>{CSS}</style></head><body>
<nav><a href="{up}index.html">Themis Observatory</a><a href="{up}index.html#lookup">Find a dataset</a><a href="{up}about.html">Method</a><a href="{up}feed.xml">Feed</a></nav>
<main>{body}</main></body></html>
"""


def num(n: int) -> str:
    return f'<td class="n flag">{n}</td>' if n else '<td class="n">0</td>'


def run_tables(run: dict[str, Any], up: str) -> str:
    return "".join(
        f"<h2>{title}</h2><p>{len(changed)} of {total} have new commits.</p>" + table(changed, up)
        for title, total, changed in groups(run)
    )


def table(changed: list[dict[str, Any]], up: str) -> str:
    if not changed:
        return ""
    rows = []
    for r in changed:
        extra = note(r)
        cells = (
            num(r["data_replaced"])
            + num(r["data_removed"])
            + f"<td>{'yes' if r['card_changed'] else 'no'}</td>"
            if r["compared"]
            else '<td class="n">?</td><td class="n">?</td><td>?</td>'
        )
        small = f'<br><small class="dim">{esc(extra)}</small>' if extra else ""
        rows.append(
            f'<tr><td><a href="{up}datasets/{esc(slug(r["id"]))}.html">{esc(r["id"])}</a>{small}</td>'
            f'<td class="n">{esc(commits_text(r))}</td>{cells}</tr>'
        )
    return (
        '<div class="scroll"><table><thead><tr><th>Dataset</th><th class="n">Commits</th>'
        '<th class="n">Data files replaced</th><th class="n">Data files removed</th><th>README changed</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></div>"
    )


def file_list(r: dict[str, Any]) -> str:
    shown = [f for f in r.get("files", []) if f["data"]][:SHOWN]
    if not shown:
        return ""
    total = sum(r[f"data_{k}"] for k in ("replaced", "removed", "moved"))
    items = "".join(
        f"<li>{esc(f['change'])}: <code>{esc(f['path'])}</code>"
        + (f" to <code>{esc(f['moved_to'])}</code>" if f["moved_to"] else "")
        + "</li>"
        for f in shown
    )
    return f"<details><summary>Data files ({len(shown)} of {total} shown)</summary><ul>{items}</ul></details>"


def dataset_page(repo: str, events: list[tuple[dict[str, Any], dict[str, Any]]], sha: str | None) -> str:
    out = [
        f'<h1>{esc(repo)}</h1><p><a href="{esc(HUB + quote(repo))}">Open on Hugging Face</a> · '
        f'<a href="{esc(slug(repo))}.xml">Follow this dataset (feed)</a></p>'
    ]
    if sha:
        out.append(
            f"<p>Last commit checked: <code>{esc(sha)}</code></p><p>To load exactly this version: "
            f"<code>load_dataset({esc(json.dumps(repo))}, revision=&quot;{esc(sha)}&quot;)</code></p>"
        )
    if not events:
        out.append("<p>No change recorded since tracking began.</p>")
    for run, r in events:
        out.append(
            f'<h2 id="{esc(run["name"])}">{esc(r["since"][:10])} to {esc(run["observed_at"][:10])}</h2>'
        )
        out.append(f"<p>{esc(summary(r))}</p>")
        if extra := note(r):
            out.append(f'<p class="dim">{esc(extra)}</p>')
        out.append(
            f'<p>From <a href="{esc(commit_url(repo, r["old"]))}">{esc(r["old"][:10])}</a> '
            f'to <a href="{esc(commit_url(repo, r["new"]))}">{esc(r["new"][:10])}</a></p>' + file_list(r)
        )
    return page(f"{repo} | Themis Observatory", "".join(out), "../")


def about(cfg: dict[str, Any]) -> str:
    excluded = "".join(f"<li><code>{esc(k)}</code>: {esc(v)}</li>" for k, v in cfg["exclude"].items())
    return page(
        "Method | Themis Observatory",
        f"""<h1>Method</h1>
<p>Once a week a script reads the current commit of each tracked dataset on Hugging Face and compares its file
tree with the one of the previous check. It asks git for the list of files
only, downloads no data and uses no AI model.</p>
<h2>What the words mean</h2>
<ul><li><strong>Replaced:</strong> same path, different content identifier.</li>
<li><strong>Removed:</strong> the path is gone and the same content was not found among the new files.</li>
<li><strong>Moved:</strong> the same content is now under another path.</li>
<li><strong>Data file:</strong> decided from the file extension only.</li></ul>
<h2>Which datasets</h2>
<p>Two groups. First, {len(cfg["well_known"])} well-known benchmarks and corpora chosen by hand. Then the
{cfg["tracked"]} most downloaded other public datasets without access restrictions, chosen again every month, at most
{cfg["max_per_account"]} per account. Left out on purpose:</p><ul>{excluded}</ul>
<h2>Limits</h2>
<ul><li>A change is not a fault. Many datasets are meant to be updated.</li>
<li>Only the two ends of the period are compared. A file changed and restored in between is not seen.</li>
<li>A replaced file may hold the same records in another order or format.</li>
<li>Some data files are support files, such as test samples or images for the README. In the
<a href="https://github.com/nassim2345/themis-audit">Themis study</a> they were about a quarter of the flagged changes.</li>
<li>Download counts include automated downloads, so popular does not mean widely used by people.</li></ul>
<h2>Corrections</h2>
<p>If you maintain a dataset and something here is wrong, or you want it left out, open an issue on
<a href="{REPO}/issues">GitHub</a>. This project is independent and not affiliated with Hugging Face.</p>""",
    )


def feed(title: str, home: str, self_url: str, items: list[tuple[str, str, str, str]]) -> str:
    """Atom feed. Items are (title, url, updated, html), newest first."""
    entries = "".join(
        f'<entry><title>{esc(t)}</title><id>{esc(url)}</id><link href="{esc(url)}"/>'
        f'<updated>{esc(when)}</updated><content type="html">{esc(text)}</content></entry>'
        for t, url, when, text in items[:20]
    )
    updated = items[0][2] if items else "1970-01-01T00:00:00Z"
    return (
        '<?xml version="1.0" encoding="utf-8"?><feed xmlns="http://www.w3.org/2005/Atom">'
        f'<title>{esc(title)}</title><id>{esc(self_url)}</id><link href="{esc(home)}"/>'
        f'<link rel="self" href="{esc(self_url)}"/><author><name>Themis Observatory</name></author>'
        f"<updated>{esc(updated)}</updated>{entries}</feed>\n"
    )


def summary(r: dict[str, Any]) -> str:
    if not r["compared"]:
        return f"Commits: {commits_text(r)}."
    return (
        f"Commits: {commits_text(r)}. Data files replaced: {r['data_replaced']}, removed: {r['data_removed']}, "
        f"moved: {r['data_moved']}, added: {r['data_added']}. "
        f"README changed: {'yes' if r['card_changed'] else 'no'}."
    )


def build(root: Path) -> None:
    cfg = read_json(root / "config.json", {})
    state = read_json(root / "data/state.json", {})
    paths = sorted((root / "data/changes").glob("*.json"), reverse=True)
    runs = [json.loads(p.read_text(encoding="utf-8")) | {"name": p.stem} for p in paths]
    site = root / "site"
    base = cfg["site_url"]
    for folder in ("runs", "datasets"):
        (site / folder).mkdir(parents=True, exist_ok=True)

    def save(name: str, text: str) -> None:
        (site / name).write_text(text, encoding="utf-8")

    events: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {repo: [] for repo in state}
    for run in runs:
        for r in run["changed"]:
            events.setdefault(r["id"], []).append((run, r))
        body = f"<h1>Changes seen on {esc(run['observed_at'][:10])}</h1><p>{esc(headline(run))}</p>"
        save(f"runs/{run['name']}.html", page("Themis Observatory", body + run_tables(run, "../"), "../"))
    for repo, evs in events.items():
        save(f"datasets/{slug(repo)}.html", dataset_page(repo, evs, state.get(repo, {}).get("sha")))
        url = f"{base}datasets/{slug(repo)}"
        items = [
            (f"{repo}: {summary(r)}", f"{url}.html#{run['name']}", run["observed_at"], esc(note(r)))
            for run, r in evs
        ]
        save(
            f"datasets/{slug(repo)}.xml",
            feed(f"{repo} | Themis Observatory", f"{url}.html", f"{url}.xml", items),
        )

    top = "<h1>What changed in popular Hugging Face datasets</h1>"
    if runs:
        top += (
            f"<p>{esc(headline(runs[0]))} Checked on {esc(runs[0]['observed_at'][:10])}.</p>"
            '<p class="dim">A change is not a fault: most are fixes and updates. This page says what changed, '
            'not why. <a href="about.html">How it works</a></p>' + run_tables(runs[0], "")
        )
        (root / "REPORT.md").write_text(markdown(runs[0]), encoding="utf-8")
    else:
        top += "<p>No check has run yet.</p>"
    rows = "".join(
        f'<tr data-id="{esc(repo.lower())}"><td><a href="datasets/{esc(slug(repo))}.html">{esc(repo)}</a></td>'
        f"<td>{esc(evs[0][0]['observed_at'][:10]) if evs else 'none recorded'}</td></tr>"
        for repo, evs in sorted(events.items(), key=lambda kv: kv[0].lower())
    )
    older = "".join(
        f'<li><a href="runs/{esc(r["name"])}.html">{esc(r["observed_at"][:10])}</a>: {esc(headline(r))}</li>'
        for r in runs
    )
    save(
        "index.html",
        page(
            "Themis Observatory",
            top + '<h2 id="lookup">Find a dataset</h2><p><label for="q">Name of a tracked dataset</label><br>'
            '<input id="q" type="search" autocomplete="off" placeholder="openai/gsm8k"></p>'
            '<p id="none" hidden>Not tracked. Only the most downloaded datasets are.</p>'
            '<div class="scroll"><table id="all"><thead><tr><th>Dataset</th><th>Last change seen</th></tr></thead>'
            f"<tbody>{rows}</tbody></table></div><h2>All checks</h2><ul>{older}</ul><script>{FILTER}</script>",
        ),
    )
    save("about.html", about(cfg))
    items = [
        (headline(r), f"{base}runs/{r['name']}.html", r["observed_at"], run_tables(r, base)) for r in runs
    ]
    save("feed.xml", feed("Themis Observatory", base, f"{base}feed.xml", items))
    write_json(site / "latest.json", runs[0] if runs else {})
