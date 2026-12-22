# Themis Observatory

A weekly, neutral changelog of popular Hugging Face datasets: which ones have new commits, and which ones
replaced or removed data files, with links to the exact commits.

- **Latest check:** [REPORT.md](REPORT.md)
- **Site:** https://nassim2345.github.io/themis-observatory/ (search by dataset, history, one Atom feed
  for everything and one per dataset)
- **Raw data:** [`data/changes/`](data/changes), one JSON file per check

It follows from the [Themis study](https://github.com/nassim2345/themis-audit), where 39% of 100 sampled datasets
had replaced or removed data files after the first upload (22% when counting only changes of content, as judged by
AI models), and only 10% used version tags or branches. If you train or evaluate on a dataset, pin the revision:

```python
load_dataset("openai/gsm8k", revision="<commit>")
```

## How it works

1. The Hub API returns the current commit of each tracked dataset, most of them in one request. Tracked means a
   hand-picked list of well-known benchmarks and corpora, plus the 100 most downloaded other datasets.
2. Where the commit differs from last time, `git fetch --depth=1 --filter=blob:none` gets the two commits and their
   file listings only. Git keeps an id of the content next to each path, so the listings show what changed.
3. The result is saved as JSON, and a static site is built from it.

No data is downloaded, no AI model is called, no token is needed, and there are no dependencies beyond
Python 3.11 and git.

## Run it

```bash
python -m observatory run --since 2026-12-15   # first run: compare with that date
python -m observatory run                      # later runs: compare with the previous check
python -m observatory build                    # write site/ and REPORT.md
```

`config.json` holds the well-known list, the size of the ranking, the cap per account and the exclusions with reasons.

| Path | Content |
|---|---|
| `data/tracked.json` | datasets followed, chosen again every month |
| `data/state.json` | last commit compared for each dataset |
| `data/changes/*.json` | what changed at each check |

A saved commit advances only after its comparison was made. If the Hub fails, the next check covers the longer period.

## What the words mean, and limits

- **Replaced:** same path, different content id. The records may still be the same, in another order or format.
- **Removed:** the path is gone and the same content is not among the new files. Otherwise it counts as **moved**.
- **Data file:** decided by extension only, so some are support files (about a quarter in the study).
- Only the two ends of the period are compared: a file changed and restored in between is not seen.
- If a dataset's storage rules (`.gitattributes`) changed too, some replaced files may hold the same content. The page says so.
- Download counts include automated downloads, so popular does not mean widely used by people.

A change is not a fault: most are fixes and updates. If you maintain a dataset and something is wrong, or you want
it left out, please open an issue.

## Development

```bash
pip install -e ".[dev]"
ruff check . && ruff format --check . && mypy && pytest
```

Independent project, not affiliated with Hugging Face. Code under Apache-2.0.
