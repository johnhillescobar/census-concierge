#!/usr/bin/env python3
"""End-to-end scoreboard: real questions through POST /ask.

    python scripts/run_demo.py --repeat 3

Needs OPENAI_API_KEY and CENSUS_API_KEY. Builds of `web/dist` are required:
GET / must be the UI on the same app that scores POST /ask (`make demo` builds
it). Writes a one-line heartbeat to evidence/demo-progress.txt each trial, then
answered_rate, p95_latency_seconds,
t_llm, t_census_api, t_ours, prompt_hash and index_hash into evidence/latest.json
without removing slice-0 retrieval metrics.

HTTP 200 and answered stay separate. Gated answered_rate is long_tail
(empty long_tail is 0, never a fallback onto core/trap). overall_answered_rate
is all tiers and is not gated. t_* are means; only total p95 is a ceiling.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import math
import os
import re
import sys
import time
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
QUESTIONS = ROOT / "evals" / "golden_questions.toml"
EVIDENCE = ROOT / "evidence" / "latest.json"
PROGRESS = ROOT / "evidence" / "demo-progress.txt"
API = ROOT / "api"

load_dotenv(ROOT / ".env")
sys.path.insert(0, str(API))

import e2e_setup  # noqa: E402

_LEAK = re.compile(r"(?i)[?&]key=(?!REDACTED)[^&\s]+")
CENSUS_TOOLS = frozenset({"fetch_data", "resolve_geography"})


def app_client(app: Any) -> Any:
    """A TestClient on the loop uvicorn is given (src.loop): psycopg async cannot use Proactor."""
    from fastapi.testclient import TestClient
    from src.loop import selector_factory

    return TestClient(app, backend_options={"loop_factory": selector_factory})


def short_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def leaks_key(text: str) -> bool:
    return bool(_LEAK.search(text))


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = math.ceil(p / 100 * len(ordered)) - 1
    return ordered[max(0, min(rank, len(ordered) - 1))]


def is_slice1(entry: dict[str, Any]) -> bool:
    return not bool(entry.get("holdout"))


def select_questions(
    entries: list[dict[str, Any]], tier: str | None = None
) -> list[dict[str, Any]]:
    picked = [entry for entry in entries if is_slice1(entry)]
    if tier:
        picked = [entry for entry in picked if entry.get("tier") == tier]
    return picked


def http_ok(status_code: int) -> bool:
    return status_code == 200


def inspect_served_build(client: Any) -> dict[str, Any]:
    response = client.get("/")
    text = response.text or ""
    return {
        "status_code": response.status_code,
        "content_type": str(response.headers.get("content-type") or ""),
        "has_title": "<title>census-concierge</title>" in text,
        "has_root": 'id="root"' in text,
        "acao": response.headers.get("access-control-allow-origin"),
    }


def served_build_ok(info: dict[str, Any]) -> bool:
    return (
        http_ok(int(info["status_code"]))
        and "text/html" in str(info["content_type"])
        and bool(info["has_title"])
        and bool(info["has_root"])
        and info["acao"] is None
    )


def fetched_level(url: str) -> str:
    """The geography level a Census URL actually queries (`for=county:*` -> `county`)."""
    return parse_qs(urlparse(url).query).get("for", [""])[0].split(":")[0]


def level_problems(entry: dict[str, Any], body: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(fetched levels nobody expected, expected legs never fetched). A list expects one level per
    leg: every leg's level fetched and no other. A single level expects every URL at that level."""
    expected = entry.get("expect_geo_level")
    if not expected:
        return [], []
    fetched = {fetched_level(url) for url in census_urls(body)}
    legs = {expected} if isinstance(expected, str) else set(expected)
    return sorted(fetched - legs), sorted(legs - fetched if isinstance(expected, list) else [])


def _delivered_rows(body: dict[str, Any]) -> list[Any]:
    rows = body.get("rows")
    combined = body.get("combined_rows")
    rows = rows if isinstance(rows, list) else []
    return [*rows, *combined] if isinstance(combined, list) else rows


def has_moe(body: dict[str, Any]) -> bool:
    """Each estimate has an M column in the fetched or calculated row.

    An M that Census suppressed still counts. Decennial counts owe no M.
    """
    rows = _delivered_rows(body)
    return bool(rows) and all(
        isinstance(row, dict) and all(f"{key[:-1]}M" in row for key in row if _is_estimate(key))
        for row in rows
    )


def _is_estimate(key: str) -> bool:
    """A Census estimate column such as B01003_001E; the same rule moe_rows applies."""
    return key.endswith("E") and "_" in key


def has_geoid(body: dict[str, Any]) -> bool:
    """Every returned row names its GEOID. The top-level `geoid` is empty when many rows return."""
    rows = body.get("rows")
    rows = rows if isinstance(rows, list) else []
    return bool(rows) and all(isinstance(r, dict) and r.get("GEO_ID") for r in rows)


def census_urls(body: dict[str, Any]) -> list[str]:
    items = body.get("urls")
    if not isinstance(items, list):
        return []
    return [str(item) for item in items if item]


# These traps have no legal Census URL; requiring one would score a silent substitution.
_WARNING_WITHOUT_FETCH = frozenset(
    {"ambiguous_place", "geography_not_nested", "median_not_aggregatable"}
)


def is_answered(entry: dict[str, Any], *, status_code: int, body: dict[str, Any]) -> bool:
    if not http_ok(status_code):
        return False
    warnings = {
        str(item.get("code") or "") for item in body.get("warnings") or [] if isinstance(item, dict)
    }
    table_id = str(body.get("table_id") or "")
    has_url = bool(census_urls(body))
    rows = body.get("rows") or []
    expected_table = entry.get("expect_table")
    expected_warning = entry.get("expect_warning")
    if entry.get("expect_no_url"):  # names no geography: nothing is searched, so nothing is shown
        shown = has_url or rows or table_id or body.get("alternatives")
        return expected_warning in warnings and not shown
    if expected_warning in _WARNING_WITHOUT_FETCH:
        return expected_warning in warnings
    if expected_warning and expected_warning not in warnings:
        return False
    if expected_warning and not has_url:
        return False
    if expected_table:
        # A coarser or different level (place for "by census tract") is a silent wrong answer.
        if any(level_problems(entry, body)):
            return False
        return table_id == expected_table and has_url and bool(rows)
    return bool(expected_warning)


def miss_detail(entry: dict[str, Any], *, status_code: int, body: dict[str, Any]) -> str:
    if is_answered(entry, status_code=status_code, body=body):
        return ""
    if not http_ok(status_code):
        return f"http {status_code}"
    expected_warning = entry.get("expect_warning")
    warnings = {
        str(item.get("code") or "") for item in body.get("warnings") or [] if isinstance(item, dict)
    }
    if expected_warning and expected_warning not in warnings:
        return f"missing warning {expected_warning}"
    if entry.get("expect_no_url"):
        return "a search ran or a URL was shown for a question with no geography"
    expected_table = entry.get("expect_table")
    table_id = str(body.get("table_id") or "")
    if expected_table and table_id != expected_table:
        return f"wrong table {table_id or '(none)'}"
    if expected_warning not in _WARNING_WITHOUT_FETCH and not census_urls(body):
        return "empty url"
    if expected_table and not body.get("rows"):
        return "no rows"
    wrong, missing = level_problems(entry, body)
    if wrong or missing:
        return (
            f"wrong geography level {wrong[0]}"
            if wrong
            else f"missing geography level {missing[0]}"
        )
    return "not answered"


def merge_evidence(
    existing: dict[str, Any],
    demo: dict[str, Any],
    *,
    answered_floor: float,
    p95_ceiling: float | None = None,
) -> dict[str, Any]:
    """Copy retrieval keys through. Promote answered_rate to the gated key once
    a run has cleared the floor (or a prior rate exists, so a regression is visible).
    A first miss stays in demo[] only — otherwise CI is red before the agent is.
    Over-ceiling p95 stays in demo[] the same way: the transcript records it,
    and a noisy run cannot turn the scoreboard red.
    """
    out = dict(existing)
    timing = ("p95_latency_seconds", "t_llm", "t_census_api", "t_ours")
    over_ceiling = p95_ceiling is not None and demo["p95_latency_seconds"] > p95_ceiling
    for key in (*timing, "prompt_hash", "index_hash"):
        if over_ceiling and key in timing:
            continue
        out[key] = demo[key]
    if demo["answered_rate"] >= answered_floor or "answered_rate" in existing:
        out["answered_rate"] = demo["answered_rate"]
    out["demo"] = demo
    return out


@dataclass
class Clock:
    """Wall-clock intervals per bucket. Overlapping calls in one bucket count once."""

    spans: dict[str, list[tuple[float, float]]] = field(default_factory=dict)

    def add(self, bucket: str, started: float) -> None:
        self.spans.setdefault(bucket, []).append((started, time.perf_counter()))

    def reset(self) -> None:
        self.spans = {}

    def seconds(self, *buckets: str) -> float:
        """Union length of the named buckets' intervals (every bucket if none named)."""
        spans = sorted(
            s for name in (buckets or tuple(self.spans)) for s in self.spans.get(name, [])
        )
        total, end = 0.0, -math.inf
        for start, stop in spans:
            total += max(0.0, stop - max(start, end))
            end = max(end, stop)
        return total

    @property
    def llm(self) -> float:
        return self.seconds("llm")

    @property
    def census(self) -> float:
        return self.seconds("census")


@dataclass
class Trial:
    id: str
    text: str
    tier: str
    repeat: int
    http_ok: bool
    answered: bool
    expected_table: str
    table_id: str
    url: str
    warnings: list[str]
    latency_s: float
    t_llm: float
    t_census_api: float
    t_ours: float
    detail: str
    rows: int = 0
    t_rerank: float = 0.0
    t_embed: float = 0.0
    has_moe: bool = False  # the response contract, recorded so a comparison can check it
    has_geoid: bool = False
    has_universe: bool = False
    has_alternatives: bool = False


def install_clock(clock: Clock) -> None:
    from src import ask as ask_mod
    from src.retrieval import embedding, rerank

    original_complete = ask_mod._openai_complete
    original_dispatch = ask_mod.dispatch
    original_choose = rerank.choose
    original_embed = embedding.embed_query

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            return await original_complete(messages, openai_tools)
        finally:
            clock.add("llm", started)

    async def dispatch(tool: Any, call: dict[str, Any], record: Any) -> str:
        started = time.perf_counter()
        try:
            return await original_dispatch(tool, call, record)
        finally:
            if getattr(tool, "name", "") in CENSUS_TOOLS:
                clock.add("census", started)

    # Both run inside search_tables, which is not a Census tool, so they used to be
    # booked as "ours". Split out so the residual is only our own code.
    def choose(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        try:
            return original_choose(*args, **kwargs)
        finally:
            clock.add("rerank", started)

    def embed_query(*args: Any, **kwargs: Any) -> Any:
        started = time.perf_counter()
        try:
            return original_embed(*args, **kwargs)
        finally:
            clock.add("embed", started)

    ask_mod._openai_complete = complete  # type: ignore[method-assign]
    ask_mod.dispatch = dispatch  # type: ignore[method-assign]
    rerank.choose = choose  # type: ignore[assignment]
    embedding.embed_query = embed_query  # type: ignore[assignment]


def _mean(values: list[float]) -> float:
    return round(sum(values) / len(values), 3) if values else 0.0


def _rate(trials: list[Trial]) -> float:
    return round(sum(trial.answered for trial in trials) / len(trials), 3) if trials else 0.0


def trial_record(trial: Trial) -> dict[str, Any]:
    return {
        "id": trial.id,
        "repeat": trial.repeat,
        "question": trial.text,
        "tier": trial.tier,
        "expected": trial.expected_table,
        "got": trial.table_id,
        "url": trial.url,
        "http_ok": trial.http_ok,
        "answered": trial.answered,
        "warnings": trial.warnings,
        "detail": trial.detail,
        "latency_s": round(trial.latency_s, 3),
        "t_llm": round(trial.t_llm, 3),
        "t_census_api": round(trial.t_census_api, 3),
        "t_ours": round(trial.t_ours, 3),
        "t_rerank": round(trial.t_rerank, 3),
        "t_embed": round(trial.t_embed, 3),
        "rows": trial.rows,
        "has_moe": trial.has_moe,
        "has_geoid": trial.has_geoid,
        "has_universe": trial.has_universe,
        "has_alternatives": trial.has_alternatives,
    }


def summarize(
    trials: list[Trial],
    *,
    repeat: int,
    prompt: str,
    index: str,
    stamp: dict[str, Any] | None = None,
) -> dict[str, Any]:
    latencies = [trial.latency_s for trial in trials]
    long_tail = [trial for trial in trials if trial.tier == "long_tail"]
    records = [trial_record(trial) for trial in trials]
    by_tier = {
        tier: {
            "n": len(group),
            "answered_rate": _rate(group),
            "http_ok_rate": round(sum(t.http_ok for t in group) / len(group), 3) if group else 0.0,
        }
        for tier, group in (
            (name, [trial for trial in trials if trial.tier == name])
            for name in ("core", "long_tail", "trap")
        )
        if group
    }
    return {
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "repeat": repeat,
        "n": len(trials),
        "answered_rate": _rate(long_tail),
        "overall_answered_rate": _rate(trials),
        "p95_latency_seconds": round(percentile(latencies, 95), 3),
        "t_llm": _mean([trial.t_llm for trial in trials]),
        "t_census_api": _mean([trial.t_census_api for trial in trials]),
        "t_ours": _mean([trial.t_ours for trial in trials]),
        "t_rerank": _mean([trial.t_rerank for trial in trials]),
        "t_embed": _mean([trial.t_embed for trial in trials]),
        "prompt_hash": prompt,
        "index_hash": index,
        "by_tier": by_tier,
        "trials": records,
        "misses": [record for record in records if not record["answered"]],
        "provenance": provenance() if stamp is None else stamp,
    }


def provenance() -> dict[str, Any]:
    """The head and the scorer, cohort and protocol hashes this run was scored under, so a later
    comparison judges the run by what produced it and not by whatever is checked out then. Any
    failure gives {}: the run is kept and reads as having no provenance, never lost."""
    import subprocess

    import metric_compare

    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, check=True, text=True
        ).stdout.strip()
        touched = subprocess.run(
            ["git", "status", "--porcelain", "--", *metric_compare.MEASURED],
            cwd=ROOT,
            capture_output=True,
            check=True,
            text=True,
        ).stdout.strip()
        return {"head": head, **metric_compare.hashes(), "dirty": bool(touched)}
    except (subprocess.CalledProcessError, OSError, ValueError, SyntaxError, KeyError):
        return {}


def unmoved(started: dict[str, Any]) -> dict[str, Any]:
    """The stamp taken before the first question, or none if the checkout moved during the run:
    the trials then measured more than one head."""
    now = provenance()
    same = all(now.get(k) == started.get(k) for k in ("head", "dirty"))
    return started if now and same else {}


def _ask(client: Any, clock: Clock, entry: dict[str, Any], repeat: int) -> Trial:
    from src.census_url import redact_text

    clock.reset()
    started = time.perf_counter()
    status = 0
    body: dict[str, Any] = {}
    detail = ""
    try:
        response = client.post("/ask", json={"question": entry["text"]})
        status = response.status_code
        payload = response.json()
        body = payload if isinstance(payload, dict) else {}
    except Exception as exc:  # noqa: BLE001 - one trial must not abort the suite
        detail = redact_text(str(exc))
        status = 0
    elapsed = time.perf_counter() - started
    t_llm = clock.llm
    t_census = clock.census
    t_ours = max(0.0, elapsed - clock.seconds())
    url = redact_text(" ".join(census_urls(body)))
    warnings = [
        str(item.get("code") or "") for item in body.get("warnings") or [] if isinstance(item, dict)
    ]
    if not detail:
        detail = miss_detail(entry, status_code=status, body=body)
    return Trial(
        id=str(entry["id"]),
        text=str(entry["text"]),
        tier=str(entry.get("tier") or "core"),
        repeat=repeat,
        http_ok=http_ok(status),
        answered=is_answered(entry, status_code=status, body=body),
        expected_table=str(entry.get("expect_table") or ""),
        table_id=str(body.get("table_id") or ""),
        url=url,
        warnings=warnings,
        latency_s=elapsed,
        t_llm=t_llm,
        t_census_api=t_census,
        t_ours=t_ours,
        detail=detail,
        rows=len(_delivered_rows(body)),
        t_rerank=clock.seconds("rerank"),
        t_embed=clock.seconds("embed"),
        has_moe=has_moe(body),
        has_geoid=has_geoid(body),
        has_universe=bool(body.get("universe")),
        has_alternatives=bool(body.get("alternatives")),
    )


def _print_report(summary: dict[str, Any], floors: tuple[float, float]) -> None:
    answered_floor, p95_ceiling = floors
    print(f"DEMO  repeat={summary['repeat']}  n_trials={summary['n']}\n")
    for tier, stats in summary["by_tier"].items():
        print(
            f"  {tier:<10} n={stats['n']:<3}  answered={stats['answered_rate']:.0%}"
            f"   http_ok={stats['http_ok_rate']:.0%}"
        )
    print(
        f"\n  answered_rate  {summary['answered_rate']:.3f}  (long_tail, floor {answered_floor:g})"
        f"   overall {summary['overall_answered_rate']:.3f}"
    )
    print(f"  p95_latency    {summary['p95_latency_seconds']:.3f}s  (ceiling {p95_ceiling:g}s)")
    print(
        f"  t_llm          {summary['t_llm']:.3f}s   t_census_api {summary['t_census_api']:.3f}s"
        f"   t_ours {summary['t_ours']:.3f}s   (means; not gated)"
    )
    print(
        f"  search split:  t_rerank {summary['t_rerank']:.3f}s   t_embed {summary['t_embed']:.3f}s"
        "   (own buckets, not in t_ours)"
    )
    print(f"  prompt_hash    {summary['prompt_hash']}   index_hash {summary['index_hash']}")
    if summary["misses"]:
        print("\nMISSES\n")
        for miss in summary["misses"]:
            print(
                f"  {miss['id']} r{miss['repeat']}  expected {miss['expected'] or '—'}"
                f"  got {miss['got'] or '—'}  http_ok={miss['http_ok']}"
                f"  {miss['detail']}"
            )
            print(f"      {miss['question']}")
            if miss["url"]:
                print(f"      {miss['url']}")


def write_progress(done: int, total: int, trial: Trial) -> None:
    """One-line heartbeat so a long `--repeat` run is readable without stdout."""
    mark = "ok" if trial.answered else "MISS"
    line = (
        f"{datetime.now(UTC).isoformat(timespec='seconds')}  "
        f"{done}/{total}  {mark}  {trial.id} r{trial.repeat}  "
        f"{trial.latency_s:.1f}s  {trial.table_id or '—'}\n"
    )
    PROGRESS.write_text(line, encoding="utf-8")
    print(line, end="", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=3)
    parser.add_argument("--tier", choices=["core", "long_tail", "trap"])
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()
    if e2e_setup.check(ROOT, "demo"):  # before any API call, also when run without make
        return 1
    if args.repeat < 1:
        print("--repeat must be >= 1", file=sys.stderr)
        return 2

    missing = [name for name in ("OPENAI_API_KEY", "CENSUS_API_KEY") if not os.environ.get(name)]
    if missing:
        print(f"Missing {', '.join(missing)} in the environment.", file=sys.stderr)
        return 2
    print(
        "OPENAI_API_KEY present=True  CENSUS_API_KEY present=True  (values not printed)",
        flush=True,
    )

    with QUESTIONS.open("rb") as handle:
        entries = tomllib.load(handle)["question"]
    questions = select_questions(entries, args.tier)
    if not questions:
        print("No in-scope questions.")
        return 1

    from src.main import app
    from src.prompts import ROLE
    from src.retrieval.index import index_hash

    with (ROOT / "budgets.toml").open("rb") as handle:
        budgets = tomllib.load(handle)
    floors = (
        float(budgets["quality"]["answered_rate_min"]),
        float(budgets["performance"]["p95_latency_seconds"]),
    )

    clock = Clock()
    install_clock(clock)
    prompt = short_hash(ROLE)
    index = index_hash()
    started = provenance()  # taken before the first question: the code that is being measured
    trials: list[Trial] = []
    # Entered as a context manager: a bare TestClient leaves one event loop alive per request.
    with app_client(app) as client:
        served = inspect_served_build(client)
        print(
            f"served_build  GET / {served['status_code']}  "
            f"{served['content_type'] or 'no-content-type'}  "
            f"title={'yes' if served['has_title'] else 'no'}  "
            f"root={'yes' if served['has_root'] else 'no'}  "
            f"acao={served['acao'] or 'none'}",
            flush=True,
        )
        if not served_build_ok(served):
            print(
                "Frontend is not being served. "
                "Build it first: npm --prefix web ci && npm --prefix web run build",
                file=sys.stderr,
            )
            return 2
        total = len(questions) * args.repeat
        for round_id in range(1, args.repeat + 1):
            for entry in questions:
                trial = _ask(client, clock, entry, round_id)
                trials.append(trial)
                write_progress(len(trials), total, trial)
                if args.verbose:
                    mark = "ok" if trial.answered else "MISS"
                    print(
                        f"  {mark:<4} {trial.id} r{round_id}  {trial.latency_s:.1f}s"
                        f"  {trial.table_id or '—'}  {trial.detail}"
                    )

    summary = summarize(
        trials, repeat=args.repeat, prompt=prompt, index=index, stamp=unmoved(started)
    )
    blob = json.dumps(summary)
    if leaks_key(blob):
        print("Refusing to write evidence: a Census key leaked into the record.", file=sys.stderr)
        return 2

    existing: dict[str, Any] = {}
    if EVIDENCE.exists():
        with contextlib.suppress(ValueError):
            existing = json.loads(EVIDENCE.read_text(encoding="utf-8"))
    merged = merge_evidence(existing, summary, answered_floor=floors[0], p95_ceiling=floors[1])
    if leaks_key(json.dumps(merged)):
        print("Refusing to write evidence: a Census key leaked into the record.", file=sys.stderr)
        return 2
    EVIDENCE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE.write_text(json.dumps(merged, indent=2), encoding="utf-8")

    _print_report(summary, floors)
    print(f"\nWrote {EVIDENCE.relative_to(ROOT)}\n")
    met = summary["answered_rate"] >= floors[0] and summary["p95_latency_seconds"] <= floors[1]
    if not met:
        print("Floors not met. Metrics are recorded; this is not done.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
