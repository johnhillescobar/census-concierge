#!/usr/bin/env python3
"""Stop an E2E before its first API call when the index or the metadata cache is missing.

index_store/ and data/raw/ are gitignored, so a fresh worktree has neither. Without them a run
still goes to the end and looks like a measurement: the eval scores nothing, and the demo answers
every question `geography_unsupported`.

    uv run python scripts/e2e_setup.py check --for eval     # first line of make eval
    uv run python scripts/e2e_setup.py check --for demo     # make demo, e2e, run_demo, run_grid
    uv run python scripts/e2e_setup.py provision [--from PATH]

Both load .env first, as the scripts they guard do. Each index file is looked for where the app
reads it: lexical.json.gz and semantic.npz in $INDEX_STORE when set, else index_store/
(api/src/retrieval/index.py); availability.json.gz always in index_store/ (availability.py).
`provision` copies index_store/ and data/raw/ from .e2e-reference/ in the main checkout (found from
any linked worktree) or from --from. Before touching the destination it refuses: INDEX_STORE set,
an incomplete source, an index_hash that is not anchor L's runs' (evidence/metrics/references.json,
read at run time), a source and destination that overlap once links are resolved, and a destination
that is a link. It copies into temporary siblings, checks every file's sha256 against the source,
and only then swaps them into place, so a failed copy leaves the old destination as it was.
Rebuilding is not a way to provision: a build embeds its build time, so its hash never matches, and
it costs paid embeddings.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path
from time import sleep

from dotenv import load_dotenv
from src.retrieval.index import index_hash

ROOT = Path(__file__).resolve().parent.parent
REFERENCE = ".e2e-reference"  # in the main checkout: index_store/ and data/raw/, gitignored
PROVISION = "uv run python scripts/e2e_setup.py provision [--from PATH]"
INDEX = (
    "index_store/lexical.json.gz",
    "index_store/semantic.npz",
    "index_store/availability.json.gz",
)
AVAILABILITY = INDEX[2]  # never moved by $INDEX_STORE (api/src/retrieval/availability.py)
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
    """Where the app reads lexical and semantic (api/src/retrieval/index.py): $INDEX_STORE."""
    return Path(os.environ.get("INDEX_STORE", root / "index_store"))


def missing(root: Path, run: str, store: Path | None = None) -> list[str]:
    """The paths `run` needs that are absent or empty, each where the app reads it."""
    store = index_store(root) if store is None else store
    files = {rel: root / rel if rel == AVAILABILITY else store / Path(rel).name for rel in INDEX}
    if run == "demo":
        files |= {rel: root / rel for rel in CACHE}
    # A path outside <root>/<rel> (an $INDEX_STORE file) is named in full.
    labels = {rel if path == root / rel else path.as_posix(): path for rel, path in files.items()}
    return [label for label, path in labels.items() if not filled(path)]


def check(root: Path, run: str) -> int:
    gaps = missing(root, run)
    if not gaps:
        return 0
    print(f"E2E setup incomplete for make {run}: stopping before any API call.", file=sys.stderr)
    for rel in gaps:
        print(f"  missing or empty: {rel}", file=sys.stderr)
    print(f"Provide them with: {PROVISION}", file=sys.stderr)
    return 1


def main_checkout(root: Path) -> Path | None:
    """The main checkout of the repository `root` belongs to, from it or any linked worktree."""
    try:
        common = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=root,
            check=True,
            capture_output=True,
            encoding="utf-8",
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = getattr(exc, "stderr", None) or exc
        why = str(detail).strip()
        print(f"no git repository at {root} ({why}): pass --from PATH", file=sys.stderr)
        return None
    return Path(common).parent


def tree(top: Path, rel: str) -> dict[str, str]:
    """sha256 of every file under `top`, keyed `rel/<path inside top>`."""
    found: dict[str, str] = {}
    for path in sorted(top.rglob("*")):
        if path.is_file():
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            found[f"{rel}/{path.relative_to(top).as_posix()}"] = digest
    return found


def digests(base: Path) -> dict[str, str]:
    """sha256 of every file under base's index_store/ and data/raw/, by relative path."""
    return {name: d for rel in COPIED for name, d in tree(base / rel, rel).items()}


def reference_hash() -> str:
    """The index_hash of anchor L's runs, read now from evidence/metrics/references.json: the index
    every comparison is judged against. ValueError when L is absent or its runs disagree."""
    import metric_compare  # here, as in run_demo: `check` must not depend on it

    anchor = metric_compare.anchored([])[0]
    entry = metric_compare.load_refs().get(anchor)
    if not entry:
        raise ValueError(f"anchor {anchor} is not in evidence/metrics/references.json")
    runs = [metric_compare.load_run(item["run"]) for item in metric_compare.entry_runs(entry)]
    found = sorted({run.index_hash for run in runs})
    if len(found) != 1 or not found[0]:
        raise ValueError(f"anchor {anchor}'s runs do not share one index_hash: {found}")
    return found[0]


def refusal(root: Path, source: Path, expected: str) -> str | None:
    """Why provisioning `root` from `source` must not start, or None."""
    if "INDEX_STORE" in os.environ:
        where = os.environ["INDEX_STORE"]
        return f"INDEX_STORE is set ({where}): a run would not read what provision writes; unset it"
    gaps = missing(source, "demo", source / "index_store")
    if gaps:
        return (
            f"source {source} lacks: {', '.join(gaps)}. Create or restore {REFERENCE}/ in the "
            "main checkout by copying index_store/ and data/raw/ from a checkout whose index_hash "
            f"is {expected} (anchor L's), or pass --from PATH"
        )
    found = index_hash(source / "index_store")
    if found != expected:
        return f"index_hash {found} at {source}, not anchor L's {expected}"
    real = root.resolve()
    for rel in COPIED:
        if (root / rel).resolve() != real / rel:
            return f"{root / rel} is a link (or under one): replace it with a directory"
    sources = [(source / rel).resolve() for rel in COPIED]
    dests = [real / rel for rel in COPIED]
    for a in sources:
        for b in dests:
            if a == b or a.is_relative_to(b) or b.is_relative_to(a):
                return f"source {a} overlaps destination {b} once links are resolved"
    return None


def move(src: Path, dst: Path) -> None:
    """Path.rename, retried while Windows holds a freshly written directory (Dropbox or antivirus:
    WinError 5 or 32), about 13 s in all. Any other OSError, or the last attempt's, is raised."""
    for wait in (0.1, 0.2, 0.4, 0.8, 1.6, 2.0, 2.0, 2.0, 2.0):
        try:
            src.rename(dst)
            return
        except PermissionError:
            sleep(wait)
    src.rename(dst)


def swap(root: Path, staged: dict[str, Path]) -> None:
    """Move each staged copy to root/rel. On an error every destination is put back as it was."""
    aside: list[tuple[Path, Path]] = []
    placed: list[tuple[Path, Path]] = []
    try:
        for rel, new in staged.items():
            dest = root / rel
            if dest.exists():
                old = new.with_name(new.name + ".old")
                move(dest, old)
                aside.append((old, dest))
        for rel, new in staged.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            move(new, root / rel)
            placed.append((root / rel, new))
    except OSError:
        for dest, new in reversed(placed):
            move(dest, new)
        for old, dest in reversed(aside):
            move(old, dest)
        raise
    for old, _ in aside:
        shutil.rmtree(old, ignore_errors=True)


def provision(root: Path, source: Path) -> int:
    try:
        expected = reference_hash()
    except (OSError, ValueError, KeyError, TypeError) as exc:  # PlanError: ValueError
        print(f"no reference index_hash ({exc}): nothing copied", file=sys.stderr)
        return 1
    why = refusal(root, source, expected)
    if why:
        print(f"{why}: nothing copied", file=sys.stderr)
        return 1
    staged = {rel: (root / rel).with_name(f".{Path(rel).name}.provisioning") for rel in COPIED}
    try:
        for rel, new in staged.items():
            for left in (new, new.with_name(new.name + ".old")):  # an earlier run's leftovers
                if left.exists():
                    shutil.rmtree(left)
            new.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source / rel, new)
        got = {name: d for rel, new in staged.items() for name, d in tree(new, rel).items()}
        copied = index_hash(staged["index_store"])
        print(f"index_hash {copied}")
        differ = sorted(set(digests(source).items()) ^ set(got.items()))
        if differ or copied != expected:
            names = sorted({name for name, _ in differ})
            print(f"copy does not match the source ({expected}): {names}", file=sys.stderr)
            print("the destination was left as it was", file=sys.stderr)
            return 1
        swap(root, staged)
    except OSError as exc:
        print(f"provision failed, destination left as it was: {exc}", file=sys.stderr)
        return 1
    finally:
        for new in staged.values():
            shutil.rmtree(new, ignore_errors=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    verbs = parser.add_subparsers(dest="verb", required=True)
    verbs.add_parser("check").add_argument("--for", dest="run", choices=NEEDS, required=True)
    verbs.add_parser("provision").add_argument("--from", dest="source", type=Path)
    args = parser.parse_args(argv)
    load_dotenv(ROOT / ".env")  # as eval_retrieval, run_demo, run_grid and e2e_capture do
    if args.verb == "check":
        return check(ROOT, args.run)
    if args.source:
        return provision(ROOT, args.source)
    checkout = main_checkout(ROOT)
    return 1 if checkout is None else provision(ROOT, checkout / REFERENCE)


if __name__ == "__main__":
    sys.exit(main())
