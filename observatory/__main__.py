"""Command line: ``python -m observatory run`` checks the Hub, ``python -m observatory build`` makes the site."""

from __future__ import annotations

import argparse
import re
from pathlib import Path

from observatory.hub import Hub
from observatory.report import build
from observatory.run import Config, run


def day(text: str) -> str:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        raise argparse.ArgumentTypeError("use YYYY-MM-DD")
    return text


def main() -> int:
    p = argparse.ArgumentParser(prog="observatory", description=__doc__)
    p.add_argument("--root", type=Path, default=Path(), help="folder with config.json and data/")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("run", help="check the tracked datasets and save what changed")
    r.add_argument("--since", type=day, help="for datasets never seen before, compare with this date")
    sub.add_parser("build", help="write site/ and REPORT.md from the saved data")
    args = p.parse_args()
    if args.command == "run":
        return run(args.root, Hub(), Config.load(args.root / "config.json"), since=args.since)
    build(args.root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
