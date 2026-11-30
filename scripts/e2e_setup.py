#!/usr/bin/env python3
"""Stop an E2E before its first API call when the index or the metadata cache is missing.

index_store/ and data/raw/ are gitignored, so a fresh worktree has neither. Without them a run
still goes to the end and looks like a measurement: the eval scores nothing, and the demo answers
every question `geography_unsupported`.

    uv run python scripts/e2e_setup.py check --for eval     # first line of make eval
    uv run python scripts/e2e_setup.py check --for demo     # make demo, e2e, run_demo, run_grid
    uv run python scripts/e2e_setup.py provision [--from PATH]

The index is read where the app reads it: $INDEX_STORE when set, else index_store/.
`provision` copies both from .e2e-reference/ in the main checkout (found from any linked worktree)
or from --from. It refuses an incomplete source or one whose index_hash is not the reference runs'
hash before touching the destination, empties the destination's index_store/ and data/raw/, copies
them, and checks every copied file's sha256 against the source. Rebuilding is not a way to
provision: a build embeds its build time, so its hash never matches, and it costs paid embeddings.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

from src.retrieval.index import index_hash

ROOT = Path(__file__).resolve().parent.parent
# The index every stored reference run was scored against (evidence/metrics/runs/).
REFERENCE_HASH = "377cd59fe62a"
REFERENCE = ".e2e-reference"  # in the main checkout: index_store/ and data/raw/, gitignored
PROVISION = "uv run python scripts/e2e_setup.py provision [--from PATH]"
INDEX = (
    "index_store/lexical.json.gz",
    "index_store/semantic.npz",
    "index_store/availability.json.gz",
)
# make eval never reads data/raw/; the demo serves from it, and run_grid reads counties.zip mid-run.
CACHE = ("data/raw/acs5/", "data/raw/acs1/", "data/raw/census_ref/counties.zip")
NEEDS = ("eval", "demo")
COPIED = ("index_store", "data/raw")


def filled(path: Path) -> bool:
    """A non-empty file, or a directory holding at least one non-empty file."""
    if path.is_dir():
        return any(f.is_file() and f.stat().st_size for f in path.rglob("*"))
    return path.is_file() and path.stat().st_size > 0


def index_store(root: Path) -> Path:
    """Where the app reads the index (api/src/retrieval/index.py): $INDEX_STORE when set."""
    return Path(os.environ.get("INDEX_STORE", root / "index_store"))


def missing(root: Path, run: str, store: Path | None = None) -> list[str]:
    """The paths `run` needs that are absent or empty: the index in `store`, the cache in `root`."""
    store = index_store(root) if store is None else store
    files = {rel: store / Path(rel).name for rel in INDEX}
    named = store == root / "index_store"  # else name the $INDEX_STORE path itself
    paths = {rel if named else path.as_posix(): path for rel, path in files.items()}
    if run == "demo":
        paths |= {rel: root / rel for rel in CACHE}
    return [label for label, path in paths.items() if not filled(path)]


def check(root: Path, run: str) -> int:
    gaps = missing(root, run)
    if not gaps:
        return 0
    print(f"E2E setup incomplete for make {run}: stopping before any API call.", file=sys.stderr)
    for rel in gaps:
        print(f"  missing or empty: {rel}", file=sys.stderr)
    print(f"Provide them with: {PROVISION}", file=sys.stderr)
    return 1


def main_checkout(root: Path) -> Path:
    """The main checkout of the repository `root` belongs to, from it or any linked worktree."""
    common = subprocess.run(
        ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(common).parent


def digests(base: Path) -> dict[str, str]:
    """sha256 of every file under base's index_store/ and data/raw/, by relative path."""
    found: dict[str, str] = {}
    for rel in COPIED:
        for path in sorted((base / rel).rglob("*")):
            if path.is_file():
                with path.open("rb") as handle:
                    digest = hashlib.file_digest(handle, "sha256").hexdigest()
                found[path.relative_to(base).as_posix()] = digest
    return found


def provision(root: Path, source: Path) -> int:
    gaps = missing(source, "demo", source / "index_store")
    if gaps:
        print(f"source {source} lacks: {', '.join(gaps)}: nothing copied", file=sys.stderr)
        return 1
    found = index_hash(source / "index_store")
    if found != REFERENCE_HASH:
        print(
            f"index_hash {found} at {source}, not {REFERENCE_HASH}: nothing copied", file=sys.stderr
        )
        return 1
    here = [(root / rel).resolve() for rel in ("", *COPIED)]
    if source.resolve() == here[0] or any(source.resolve().is_relative_to(d) for d in here[1:]):
        print(f"source {source} is this checkout or inside it: nothing copied", file=sys.stderr)
        return 1
    for rel in COPIED:
        if (root / rel).exists():
            shutil.rmtree(root / rel)
        shutil.copytree(source / rel, root / rel)
    want, got = digests(source), digests(root)
    copied = index_hash(root / "index_store")
    print(f"index_hash {copied}")
    differ = sorted(set(want.items()) ^ set(got.items()))
    if differ or copied != REFERENCE_HASH:
        names = sorted({name for name, _ in differ})
        print(f"copy does not match the source ({REFERENCE_HASH}): {names}", file=sys.stderr)
        return 1
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("check").add_argument("--for", dest="run", choices=NEEDS, required=True)
    verbs.add_parser("provision").add_argument("--from", dest="source", type=Path)
    args = parser.parse_args(argv)
    if args.verb == "check":
        return check(ROOT, args.run)
    return provision(ROOT, args.source or main_checkout(ROOT) / REFERENCE)


if __name__ == "__main__":
    sys.exit(main())
