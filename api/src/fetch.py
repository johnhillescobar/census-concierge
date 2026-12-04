"""fetch_data: one tool, optional years, bounded concurrent Census GETs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import batched
from threading import BoundedSemaphore
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from src import census_http, figures
from src.census_url import CensusURL, redact_text
from src.contract import GeoSpec, RequestLeg
from src.tools import EndYear, ToolInput, ToolResult
from src.vintages import (
    REASON_NO_URL,
    VintagePlan,
    fetch_plan,
    is_series,
    span_years,
)

MAX_IN_FLIGHT = 5
MAX_YEARS = 12
LastUrl = Callable[[], CensusURL | None]
LastGeographies = Callable[[], list[GeoSpec]]
QuestionYears = Callable[[], list[int]]


class FetchDataInput(ToolInput):
    append: bool | None = Field(
        None,
        description="Append this variable chunk to the previous one. False replaces the selection.",
    )
    years: list[EndYear] | None = Field(
        default=None,
        description=(
            "Vintage end years to fetch, in order. Omit or pass null to inherit the build years. "
            "An empty list uses the year in the built URL. "
            f"At most {MAX_YEARS}; extras are omitted."
        ),
    )


class FetchDataResult(ToolResult):
    ok: bool
    url: str
    urls: list[str]
    rows: list[dict[str, str | None]]
    status_code: int
    detail: str
    legs: list[RequestLeg]
    requested_years: list[int]
    attempted_years: list[int]
    succeeded_years: list[int]
    failed_years: list[int]
    omitted_years: list[int]
    omission_reasons: list[str]
    dataset: str = ""
    acs1_ineligible: bool = False
    _chunks: dict[tuple[int, str], list[dict[str, str | None]]] = PrivateAttr(default_factory=dict)
    _defaulted: bool = PrivateAttr(default=False)
    _selection: set[str] = PrivateAttr(default_factory=set)
    _append: bool = PrivateAttr(default=False)
    _universes: dict[str, str] = PrivateAttr(default_factory=dict)
    labels: dict[str, dict[str, str]] = Field(default_factory=dict)


def absorb_fetch(record: Any, artifact: FetchDataResult) -> None:
    record.retained_legs.extend(artifact.legs)

    previous = record.previous_fetch._selection if record.previous_fetch else set()
    lost = previous - artifact._selection
    record.replaced = (record.replaced | lost) - artifact._selection
    goal = record.pending_refusal
    if goal and (lost or not artifact._selection < goal.variables):
        record.pending_refusal = None
    record.rows = artifact.rows
    record.previous_fetch = record.fetch = artifact
    dataset = artifact.dataset or (record.url.dataset if record.url else "acs5")
    if record.url is not None and artifact.ok and artifact.dataset:
        record.url = record.url.with_dataset(artifact.dataset)
    if artifact.attempted_years:
        record.vintages = [(dataset, year) for year in artifact.attempted_years]
    if record.table_facts and artifact.rows:
        for year in dict.fromkeys(str(row["year"]) for row in artifact.rows):
            facts = record.table_facts(dataset, int(year), record.table_id) or {}
            artifact._universes[year] = facts.get("universe") or "unpublished"
        record.universe = "; ".join(figures.by_vintage(artifact._universes.items()))


def unique_years(years: list[int]) -> list[int]:
    return list(dict.fromkeys(years))


def _kept_urls(record: Any) -> list[str]:
    urls = [*record.retained_urls, *getattr(record.fetch, "urls", []), record.url]
    kept = record.retained_urls = list(dict.fromkeys(str(CensusURL(str(u))) for u in urls if u))
    return kept


def _clause(url: Any, key: str) -> str:
    return str(url).partition(f"&{key}=")[2].split("&", 1)[0]


def clear_series(record: Any, built: Any = None) -> None:
    url, fetched = getattr(record, "url", None), getattr(record, "fetch", None)
    # Dataset is decided after fetch planning. A failed rebuild leaves a fetched answer in place.
    if built is not None and not built.ok and getattr(fetched, "ok", False):
        return
    if (
        built is not None
        and built.ok
        and record.previous_fetch
        and url is not None
        and built.table_id == record.table_id
        and built.vintage == url.year
        and _clause(built.url, "for") == _clause(url, "for")
        and _clause(built.url, "in") == _clause(url, "in")
    ):
        record.fetch = None
        return
    if record.previous_fetch:
        record.replaced = record.replaced | record.previous_fetch._selection
        record.previous_fetch = record.pending_refusal = None
    _kept_urls(record)
    record.url, record.rows, record.fetch, record.table_id = None, [], None, ""
    record.universe = "" if built is not None else record.universe
    record.built_table = "" if built is not None and not built.ok else record.built_table


_SERIES = (  # noqa: SIM905  year keys, kept to two lines for the file budget
    "requested_years attempted_years succeeded_years failed_years "
    "omitted_years omission_reasons legs"
).split()


def compared(record: Any) -> list[GeoSpec]:
    """The places fetch_data fans one URL out to: a comparison's, else none (sent as built)."""
    status, geos = record.geo_status or {}, record.geographies
    return geos[: int(status.get("compare_count") or 0)] if status.get("compare") else []


def series_from_record(record: Any) -> dict[str, Any]:
    kept = _kept_urls(record)
    artifact = getattr(record, "fetch", None)
    built = getattr(record, "url", None)
    urls = [str(built)] if built else kept
    years: dict[str, Any] = {key: [] for key in _SERIES}
    if isinstance(artifact, FetchDataResult):
        urls = list(artifact.urls) or urls
        years = {key: list(getattr(artifact, key)) for key in _SERIES}
    elif not built and (failed := record.failed_selection):
        years.update(
            requested_years=failed.years,
            omitted_years=failed.years,
            omission_reasons=failed.omission_reasons(record.published_vintages),
        )
    if record.retained_legs:
        urls = [leg.url for leg in record.retained_legs]
        if built and not years["legs"] and str(built) not in urls:
            urls.append(str(built))
        years["legs"] = list(record.retained_legs)
    return {"urls": [str(CensusURL(url)) for url in urls if url], **years}


def _census_get(url: str) -> tuple[int, Any]:
    response = census_http.census_get(url)
    try:
        payload: Any = response.json()
    except json.JSONDecodeError:
        payload = response.text
    return response.status_code, payload


def _rows_from_payload(payload: Any) -> list[dict[str, str | None]] | None:
    if not isinstance(payload, list) or not payload:
        return None
    header, *body = payload
    if not isinstance(header, list):
        return None
    if not all(isinstance(row, list) for row in body):
        return None
    return [
        {str(k): None if v is None else str(v) for k, v in zip(header, row, strict=False)}
        for row in body
    ]


def _pack(
    legs: list[RequestLeg],
    rows: list[dict[str, str | None]],
    requested: list[int],
    plan: VintagePlan,
    *,
    detail: str = "",
    acs1_ineligible: bool = False,
) -> FetchDataResult:
    urls = [leg.url for leg in legs]
    succeeded = unique_years([leg.year for leg in legs if leg.ok])
    failed = unique_years([leg.year for leg in legs if not leg.ok])
    chosen = next((leg for leg in legs if not leg.ok), next(iter(legs), None))
    return FetchDataResult(
        ok=bool(succeeded),
        url=urls[0] if urls else "",
        urls=urls,
        rows=rows,
        status_code=chosen.status_code if chosen else 0,
        detail=chosen.detail if chosen else detail,
        legs=legs,
        requested_years=requested,
        attempted_years=unique_years([leg.year for leg in legs]),
        succeeded_years=succeeded,
        failed_years=failed,
        omitted_years=plan.omitted,
        omission_reasons=plan.reasons,
        dataset=plan.dataset,
        acs1_ineligible=plan.acs1_ineligible or acs1_ineligible,
    )


def _tool_content(result: FetchDataResult) -> str:
    joined = ", ".join(result.urls)
    n_ok = sum(1 for leg in result.legs if leg.ok)
    n_legs = len(result.legs)
    bits: list[str] = []
    if result.ok:
        bits.append(f"{len(result.rows)} rows; {n_ok}/{n_legs} legs")
    else:
        bits.append("fetch failed")
    if result.failed_years:
        years = ",".join(str(year) for year in result.failed_years)
        bits.append(f"failed {years} HTTP {result.status_code}")
        if result.detail and not result.ok:
            bits.append(result.detail)
    if result.omitted_years:
        pairs = ",".join(
            f"{year}:{reason}"
            for year, reason in zip(result.omitted_years, result.omission_reasons, strict=True)
        )
        bits.append(f"omitted {pairs}")
    if joined:
        bits.append(f"URLs {joined}")
    return "; ".join(bits)


def acs1_eligible(
    template: CensusURL,
    published: dict[str, set[int]] | None,
    http_get: Callable[[CensusURL], tuple[int, Any]],
    places: list[GeoSpec] | None = None,
) -> bool | None:
    """Whether this one place has 1-year rows. The probe is NAME and GEO_ID only."""
    if places:
        pool = ThreadPoolExecutor(max_workers=MAX_IN_FLIGHT)
        try:
            probes = (template.with_geography(p.for_spec, p.in_spec) for p in places)
            eligible: bool | None = True
            for batch in batched(probes, MAX_IN_FLIGHT):
                futures = [pool.submit(acs1_eligible, url, published, http_get) for url in batch]
                for future in as_completed(futures):
                    result = future.result()
                    if result is False:
                        return False
                    if result is None:
                        eligible = None
            return eligible
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
    if template.for_is_wildcard():
        return False
    years = (published or {}).get("acs1") or set()
    if not years:
        return None
    parts = urlsplit(str(template.with_dataset("acs1").with_year(max(years))))
    query = [
        (key, "NAME,GEO_ID" if key == "get" else value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
    ]
    probe = CensusURL(
        urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query, safe=":,* "), ""))
    )
    try:
        status, payload = http_get(probe)
        parsed = _rows_from_payload(payload)
    except (httpx.HTTPError, ValueError, TypeError, json.JSONDecodeError):
        return None
    if status == 200:
        return None if parsed is None else bool(parsed)
    return False if status in {204, 404} else None


class FetchDataTool(BaseTool):
    name: str = "fetch_data"
    description: str = "Fetch the built URL, optionally across multiple vintages."
    args_schema: type[BaseModel] = FetchDataInput
    response_format: Literal["content_and_artifact"] = "content_and_artifact"
    model_config = ConfigDict(arbitrary_types_allowed=True)

    last_url: LastUrl
    last_geographies: LastGeographies | None = None
    census_key: Callable[[], str]
    http_get: Callable[[str], tuple[int, Any]] | None = None
    published: Callable[[str], set[int]] | None = None
    table_facts: Callable[[str, int, str], dict[str, Any] | None] | None = None
    question_years: QuestionYears | None = None
    prior_fetch: Callable[[], FetchDataResult | None] | None = None
    allow_overlapping_acs5: bool = False
    recovery: bool = False
    _slots: BoundedSemaphore = PrivateAttr(default_factory=lambda: BoundedSemaphore(MAX_IN_FLIGHT))

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("fetch_data is async-only")

    def census(self, url: CensusURL) -> tuple[int, Any]:
        with self._slots:
            return (self.http_get or _census_get)(url.with_key(self.census_key()))

    def _fetch_one(
        self, template: CensusURL, year: int, for_spec: str = ""
    ) -> tuple[RequestLeg, list[dict[str, str | None]]]:
        census_url = template.with_year(year)
        parsed: list[dict[str, str | None]] | None = None
        try:
            status, payload = self.census(census_url)
            parsed = _rows_from_payload(payload) if status == 200 else None
            detail = (
                ""
                if parsed
                else redact_text(
                    str(payload if isinstance(payload, str) else f"HTTP {status}")[:300]
                )
            )
        except (httpx.HTTPError, ValueError, TypeError, json.JSONDecodeError) as exc:
            status, detail = 0, redact_text(str(exc))
        rows = [dict(row, year=str(year)) for row in parsed or []]
        return (
            RequestLeg(
                year=year,
                url=str(census_url),
                ok=bool(parsed),
                status_code=status,
                detail=detail,
                for_spec=for_spec,
            ),
            rows,
        )

    async def _arun(
        self, years: list[int] | None = None, append: bool | None = None
    ) -> tuple[str, FetchDataResult]:
        requested = unique_years(list(years or []))
        built = self.last_url()
        if built and years is None and self.question_years:
            requested = unique_years(self.question_years())
        defaulted = years is None and not requested
        if not requested and built and built.year:
            requested = [built.year]
        if built is None or not requested:
            plan = VintagePlan("", [], requested, [REASON_NO_URL] * len(requested))
            result = _pack([], [], requested, plan, detail="call build_url before fetch_data")
            return result.detail, result
        published = {d: self.published(d) for d in ("acs5", "acs1")} if self.published else None
        series = is_series(requested, published) and not self.allow_overlapping_acs5
        if series:
            requested = span_years(requested)
        specs = self.last_geographies() if self.last_geographies else []
        eligible = None
        if series and built.dataset != "acs1":
            eligible = await asyncio.to_thread(acs1_eligible, built, published, self.census, specs)

        def planned(dataset: str, eligible: bool | None) -> VintagePlan:
            return fetch_plan(
                built,
                dataset,
                requested,
                published,
                eligible,
                self.allow_overlapping_acs5,
                self.table_facts,
            )

        plan = planned(built.dataset or "acs5", eligible)
        sem = asyncio.Semaphore(MAX_IN_FLIGHT)
        geos: list[GeoSpec | None] = list(specs) if specs else [None]

        async def fanout(
            planned: VintagePlan,
        ) -> list[tuple[RequestLeg, list[dict[str, str | None]]]]:
            template = built.with_dataset(planned.dataset)

            async def one(
                year: int, spec: GeoSpec | None
            ) -> tuple[RequestLeg, list[dict[str, str | None]]]:
                async with sem:
                    url = template.with_geography(spec.for_spec, spec.in_spec) if spec else template
                    return await asyncio.to_thread(
                        self._fetch_one, url, year, spec.for_spec if spec else ""
                    )

            return list(
                await asyncio.gather(
                    *(one(year, spec) for spec in geos for year in planned.attempted)
                )
            )

        gathered = await fanout(plan)
        unavailable_acs1 = plan.dataset == "acs1" and any(
            not leg.ok and leg.status_code in {204, 404} for leg, _rows in gathered
        )
        if unavailable_acs1 and not self.recovery:
            plan = planned("acs5", False)
            gathered = await fanout(plan)
        legs = [item[0] for item in gathered]
        prior = self.prior_fetch() if self.prior_fetch else None
        current_table, current_variables = built.estimate_table()
        selected = {f"{current_table}_{suffix}" for suffix in current_variables}
        if prior and prior.url:
            table, variables = CensusURL(prior.url).estimate_table()
            if table != current_table:
                prior = None
            elif append is None:
                append = prior._append and set(variables) == set(current_variables)
        previous = {}
        if append and prior and prior.dataset == plan.dataset:
            previous = prior._chunks
            selected.update(prior._selection)
        chunks = {}
        for leg, part in gathered:
            key = (leg.year, leg.url.partition("&for=")[2])
            held = {row.get("GEO_ID"): row for row in previous.get(key, [])}
            updated = [{**held.pop(row.get("GEO_ID"), {}), **row} for row in part]
            chunks[key] = updated + list(held.values())
        rows = [row for part in chunks.values() for row in part]
        result = _pack(
            legs, rows, requested, plan, acs1_ineligible=self.recovery and unavailable_acs1
        )
        result._chunks, result._append, result._selection = chunks, bool(append), selected
        result._defaulted = defaulted
        result.labels = await figures.labels_for(rows, plan.dataset)
        return _tool_content(result), result
