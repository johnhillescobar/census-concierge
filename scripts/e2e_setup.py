#!/usr/bin/env python3
"""Stop an E2E before its first API call when the index or the metadata cache is missing.

index_store/ and data/raw/ are gitignored, so a fresh worktree has neither. Without them a run
still goes to the end and looks like a measurement: the eval scores nothing, and the demo answers
every question `geography_unsupported`.

    uv run python scripts/e2e_setup.py check --for eval     # first line of make eval
    uv run python scripts/e2e_setup.py check --for demo     # first line of make demo (and make e2e)
    uv run python scripts/e2e_setup.py provision [--from PATH]

`provision` copies both byte for byte from a built checkout and fails unless the copy's index_hash
is the reference runs' hash. Rebuilding is not a way to provision: a build embeds its build time,
so its hash never matches, and it costs paid embeddings.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

from src.retrieval.index import index_hash

ROOT = Path(__file__).resolve().parent.parent
# The index every stored reference run was scored against (evidence/metrics/runs/).
REFERENCE_HASH = "377cd59fe62a"
DEFAULT_SOURCE = Path(".worktrees") / "cc-104"
PROVISION = "uv run python scripts/e2e_setup.py provision [--from PATH]"
INDEX = (
    "index_store/lexical.json.gz",
    "index_store/semantic.npz",
    "index_store/availability.json.gz",
)
# make eval never reads data/raw/; the demo serves from it, and run_grid reads counties.zip mid-run.
CACHE = ("data/raw/acs5/", "data/raw/acs1/", "data/raw/census_ref/counties.zip")
NEEDS = {"eval": INDEX, "demo": INDEX + CACHE}
COPIED = ("index_store", "data/raw")


def filled(path: Path) -> bool:
    """A non-empty file, or a directory holding at least one non-empty file."""
    if path.is_dir():
        return any(f.is_file() and f.stat().st_size for f in path.rglob("*"))
    return path.is_file() and path.stat().st_size > 0


def missing(root: Path, run: str) -> list[str]:
    """The paths `run` needs that are absent or empty under `root`."""
    return [rel for rel in NEEDS[run] if not filled(root / rel)]


def check(root: Path, run: str) -> int:
    gaps = missing(root, run)
    if not gaps:
        return 0
    print(f"E2E setup incomplete for make {run}: stopping before any API call.", file=sys.stderr)
    for rel in gaps:
        print(f"  missing or empty: {rel}", file=sys.stderr)
    print(f"Provide them with: {PROVISION}", file=sys.stderr)
    return 1


def provision(root: Path, source: Path) -> int:
    gaps = missing(source, "demo")
    if gaps:
        print(f"source {source} lacks: {', '.join(gaps)}", file=sys.stderr)
        return 1
    found = index_hash(source / "index_store")
    if found != REFERENCE_HASH:
        print(
            f"index_hash {found} at {source}, not {REFERENCE_HASH}: nothing copied", file=sys.stderr
        )
        return 1
    if source.resolve() != root.resolve():
        for rel in COPIED:
            shutil.copytree(source / rel, root / rel, dirs_exist_ok=True)
    copied = index_hash(root / "index_store")
    print(f"index_hash {copied}")
    if copied != REFERENCE_HASH or missing(root, "demo"):
        print(f"copy does not match {REFERENCE_HASH}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("check").add_argument("--for", dest="run", choices=NEEDS, required=True)
    verbs.add_parser("provision").add_argument(
        "--from", dest="source", type=Path, default=ROOT / DEFAULT_SOURCE
    )
    args = parser.parse_args(argv)
    if args.verb == "check":
        return check(ROOT, args.run)
    return provision(ROOT, args.source)


if __name__ == "__main__":
    sys.exit(main())
