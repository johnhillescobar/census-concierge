#!/usr/bin/env python3
"""Score the multi-parent wildcard phrasing grid (CC-103) through POST /ask.

    python scripts/run_grid.py --repeat 3 [--limit N]

A cell passes when the fetched URLs cover one distinct parent per expected parent
at the cell's level. Aggregates only; needs OPENAI_API_KEY and
CENSUS_API_KEY. Appends each trial to evidence/grid-trials.jsonl (resumable) and
writes evidence/grid-latest.json.
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import permutations
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
GRID = ROOT / "evals" / "cc103_phrasing_grid.toml"
OUT = ROOT / "evidence" / "grid-latest.json"
LOG = ROOT / "evidence" / "grid-trials.jsonl"
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT / "api"))

import e2e_setup  # noqa: E402
from label_grid_ambiguity import county_geoids  # noqa: E402
from run_demo import app_client  # noqa: E402
from src.geo_list import STATES  # noqa: E402


def geoid_of(in_value: str) -> str:
    """'state:17+county:031' (or with a space, as a parsed query gives) -> '17031'."""
    parts = dict(p.split(":", 1) for p in in_value.replace("+", " ").split() if ":" in p)
    return parts.get("state", "") + parts.get("county", "")


def tract_identity_ok(cell: dict[str, Any], in_values: list[str]) -> bool:
    """The fetched counties are the named ones: one state, each name matched by its own URL."""
    counties = county_geoids()
    names = [str(p).strip().casefold() for p in cell["expected_parents"]]
    if not all(name in counties for name in names):
        return True  # not a county list: nothing more to verify
    geoids = [geoid_of(v) for v in in_values]
    if len(geoids) != len(names) or len({g[:2] for g in geoids}) != 1:
        return False
    if "parent_state" in cell:  # the question wrote a state: the counties must be that state's
        fips = {name: code for name, _usps, code in STATES}.get(
            str(cell["parent_state"]).casefold()
        )
        if fips is None or geoids[0][:2] != fips:
            return False
    return any(
        all(g in counties[n] for g, n in zip(p, names, strict=True)) for p in permutations(geoids)
    )


def cell_passes(cell: dict[str, Any], body: dict[str, Any]) -> bool:
    """One wildcard URL per expected parent: right level, a non-empty `in`, all distinct."""
    urls = [str(url) for url in body.get("urls") or []]
    parents: set[str] = set()
    for url in urls:
        query = parse_qs(urlparse(url).query)
        level, _, code = query.get("for", [""])[0].partition(":")
        if level != cell["level"] or code != "*" or not query.get("in", [""])[0]:
            return False
        parents.add(query["in"][0])
    if not (body.get("rows") and len(urls) == len(parents) == len(cell["expected_parents"])):
        return False
    if cell["level"] == "tract":
        return tract_identity_ok(cell, sorted(parents))
    if cell["level"] != "county":
        return True
    fips = {name.casefold(): code for name, _usps, code in STATES}
    return parents == {f"state:{fips.get(str(p).casefold())}" for p in cell["expected_parents"]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--grid", type=Path, default=GRID, help="TOML file of cells")
    parser.add_argument("--tag", default="", help="suffix for the log and summary files")
    parser.add_argument("--level", choices=["county", "tract"], help="only cells of this level")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument(
        "--batch", type=int, default=0, help="run at most N pending trials and resume across calls"
    )
    parser.add_argument("--workers", type=int, default=6)
    args = parser.parse_args()
    if e2e_setup.check(ROOT, "demo"):  # before any API call, also when run without make
        return 1
    log = LOG.with_stem(LOG.stem + args.tag)
    out = OUT.with_stem(OUT.stem + args.tag)
    if not args.batch:
        log.unlink(missing_ok=True)
    with args.grid.open("rb") as handle:
        cells = tomllib.load(handle)["cell"]
    if args.level:
        cells = [c for c in cells if c["level"] == args.level]
    if args.limit:
        cells = cells[: args.limit]

    from src.main import app

    def trial(client: Any, job: tuple[int, dict[str, Any]]) -> dict[str, Any]:
        round_id, cell = job
        status, crashed, error = 0, "", ""
        try:
            response = client.post("/ask", json={"question": cell["question"]})
            status = response.status_code
            body = response.json() if status == 200 else {}
            body = body if isinstance(body, dict) else {}
        except Exception as exc:  # noqa: BLE001 - one crashed ask is a miss, not an aborted run
            body, crashed, error = {}, type(exc).__name__, str(exc)[:200]
        ok = cell_passes(cell, body)
        mark = "ok" if ok else "MISS"
        print(f"{mark}  {cell['id']} r{round_id}  {cell['question']}", flush=True)
        got = [str(u).split("?")[-1][-40:] for u in body.get("urls") or []][:6]
        warnings = [str(w.get("code")) for w in body.get("warnings") or [] if isinstance(w, dict)]
        return {
            "id": cell["id"],
            "repeat": round_id,
            "passed": ok,
            "got": got,
            "status": status,
            "crashed": crashed,
            "error": error,
            "warnings": warnings,
        }

    done = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
    seen = {(row["id"], row["repeat"]) for row in done}
    jobs = [
        (r, cell)
        for r in range(1, args.repeat + 1)
        for cell in cells
        if (cell["id"], r) not in seen
    ][: args.batch or None]
    # One client for the run, as uvicorn serves one app: the lifespan keeps one pool in app.state,
    # so a client per trial would close another trial's pool, from another loop.
    with app_client(app) as client, ThreadPoolExecutor(max_workers=args.workers) as pool:
        for row in pool.map(lambda job: trial(client, job), jobs):
            with log.open("a") as handle:
                handle.write(json.dumps(row) + chr(10))
    ids = {cell["id"] for cell in cells}
    rows = (json.loads(line) for line in log.read_text().splitlines())
    results = [r for r in rows if r["id"] in ids and r["repeat"] <= args.repeat]
    if not results:
        print("No trials recorded.", file=sys.stderr)
        return 1

    by: dict[str, list[bool]] = defaultdict(list)
    for key in ("verb", "connector", "parent_count", "level"):
        for cell in cells:
            for row in (r for r in results if r["id"] == cell["id"]):
                by[f"{key}={cell[key]}"].append(row["passed"])
    summary = {
        "cells": len(cells),
        "repeat": args.repeat,
        "trials": len(results),
        "expected_trials": len(cells) * args.repeat,
        "complete": len(results) == len(cells) * args.repeat,
        "pass_rate": round(sum(r["passed"] for r in results) / len(results), 3),
        "by_dimension": {k: round(sum(v) / len(v), 3) for k, v in sorted(by.items())},
        "misses": [r for r in results if not r["passed"]],
    }
    out.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in summary.items() if k != "misses"}, indent=2))
    if not summary["complete"]:
        done, total = summary["trials"], summary["expected_trials"]
        print(f"PARTIAL: {done} of {total} trials. Rerun the same command to continue.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
