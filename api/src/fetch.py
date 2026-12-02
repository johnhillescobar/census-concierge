"""fetch_data: one tool, optional years, bounded concurrent Census GETs."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field

from src import census_http, figures
from src.census_url import CensusURL, redact_text
from src.contract import GeoSpec, RequestLeg
from src.tools import MAX_ESTIMATES, ToolInput, ToolResult
from src.vintages import (
    REASON_NO_URL,
    VintagePlan,
    apply_variable_plan,
    is_series,
    plan_years,
    span_years,
)

MAX_IN_FLIGHT = 5
MAX_YEARS = 12
LastUrl = Callable[[], CensusURL | None]
LastGeographies = Callable[[], list[GeoSpec]]
QuestionYears = Callable[[], list[int]]


class FetchDataInput(ToolInput):
    years: list[int] = Field(
        default_factory=list,
        description=(
            "Vintage end years to fetch, in order. Empty uses the URL already built. "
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
    labels: dict[str, dict[str, str]] = Field(default_factory=dict)


def unique_years(years: list[int]) -> list[int]:
    return list(dict.fromkeys(years))


def _kept_urls(record: Any) -> list[str]:
    artifact = getattr(record, "fetch", None)
    built = str(getattr(record, "url", None) or "")
    urls = [*record.retained_urls, *getattr(artifact, "urls", []), built]
    kept = list(dict.fromkeys(str(CensusURL(url)) for url in urls if url))
    record.retained_urls = kept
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
        and record.rows
        and url is not None
        and built.table_id == record.table_id
        and built.vintage == url.year
        and _clause(built.url, "for") == _clause(url, "for")
        and _clause(built.url, "in") == _clause(url, "in")
    ):
        record.fetch = None
        return
    _kept_urls(record)
    record.url, record.rows, record.fetch, record.table_id = None, [], None, ""
    record.universe = "" if built is not None else record.universe
    record.built_table = "" if built is not None and not built.ok else record.built_table


def _estimate_ids(row: dict[str, str | None]) -> set[str]:
    return {k for k in row if "_" in k and k.endswith("E")}


def join_rows(
    prior: list[dict[str, str | None]],
    incoming: list[dict[str, str | None]],
    dataset: str = "",
    selected: set[str] | None = None,
) -> list[dict[str, str | None]]:
    # A full capped selection continues; a smaller rebuild replaces estimate columns.
    tagged = [{**row, "dataset": str(row.get("dataset") or dataset or "")} for row in incoming]
    same = [row for row in prior if not dataset or row.get("dataset") in (None, "", dataset)]
    other = [row for row in prior if dataset and row.get("dataset") not in (None, "", dataset)]
    chosen = selected if selected is not None else (_estimate_ids(tagged[0]) if tagged else set())
    prior_ids = _estimate_ids(same[0]) if same else set()
    chunk = bool(chosen) and len(prior_ids) >= MAX_ESTIMATES and chosen.isdisjoint(prior_ids)
    if not tagged or not same:
        return [*same, *other] if chunk and not tagged else [*tagged, *other]
    merged = {(row.get("GEO_ID"), row.get("year")): dict(row) for row in tagged}
    for row in same:
        key = (row.get("GEO_ID"), row.get("year"))
        base = row if chunk else {k: v for k, v in row.items() if "_" not in k or k[-1] not in "EM"}
        if key in merged:
            merged[key] = {**base, **merged[key]}
    return [*merged.values(), *other]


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
    rows: list[dict[str, str | None]] = []
    for row in body:
        if not isinstance(row, list):
            return None
        rows.append(
            {
                str(key): (None if value is None else str(value))
                for key, value in zip(header, row, strict=False)
            }
        )
    return rows


def _tag_year(rows: list[dict[str, str | None]], year: int) -> list[dict[str, str | None]]:
    return [{**row, "year": str(year)} for row in rows]


def _pack(
    *,
    ok: bool,
    legs: list[RequestLeg],
    rows: list[dict[str, str | None]],
    requested: list[int],
    omitted: list[int],
    reasons: list[str],
    detail: str,
    dataset: str = "",
    acs1_ineligible: bool = False,
) -> FetchDataResult:
    urls = [leg.url for leg in legs]
    attempted = unique_years([leg.year for leg in legs])
    succeeded = unique_years([leg.year for leg in legs if leg.ok])
    failed = unique_years([leg.year for leg in legs if not leg.ok])
    chosen = [leg for leg in legs if not leg.ok] or [leg for leg in legs if leg.ok]
    status = chosen[0].status_code if chosen else 0
    return FetchDataResult(
        ok=ok,
        url=urls[0] if urls else "",
        urls=urls,
        rows=rows,
        status_code=status,
        detail=detail,
        legs=legs,
        requested_years=requested,
        attempted_years=attempted,
        succeeded_years=succeeded,
        failed_years=failed,
        omitted_years=omitted,
        omission_reasons=reasons,
        dataset=dataset,
        acs1_ineligible=acs1_ineligible,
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
) -> bool | None:
    """Whether this one place has 1-year rows. The probe is NAME and GEO_ID only."""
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
    description: str = (
        "Fetch the built URL. Pass years to fan out across vintages; "
        "omit years for the one already built."
    )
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
    prior_rows: Callable[[], list[dict[str, str | None]]] | None = None
    allow_overlapping_acs5: bool = False
    recovery: bool = False

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("fetch_data is async-only")

    def _get(self, live: str) -> tuple[int, Any]:
        return self.http_get(live) if self.http_get is not None else _census_get(live)

    @staticmethod
    def census(url: CensusURL, key: str) -> tuple[int, Any]:
        return _census_get(url.with_key(key))

    def _published(self) -> dict[str, set[int]] | None:
        pub = self.published
        return None if pub is None else {"acs5": pub("acs5"), "acs1": pub("acs1")}

    def _acs1_ok(self, template: CensusURL, published: dict[str, set[int]] | None) -> bool | None:
        key = self.census_key()
        return acs1_eligible(template, published, lambda url: self._get(url.with_key(key)))

    def _fetch_one(
        self, template: CensusURL, year: int, for_spec: str = ""
    ) -> tuple[RequestLeg, list[dict[str, str | None]]]:
        census_url = template.with_year(year)
        parsed: list[dict[str, str | None]] | None = None
        try:
            status, payload = self._get(census_url.with_key(self.census_key()))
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
        rows = _tag_year(parsed, year) if parsed else []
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

    async def _arun(self, years: list[int] | None = None) -> tuple[str, FetchDataResult]:
        requested = unique_years(list(years or []))
        built = self.last_url()
        if built is None:
            result = _pack(
                ok=False,
                legs=[],
                rows=[],
                requested=requested,
                omitted=requested,
                reasons=[REASON_NO_URL] * len(requested),
                detail="call build_url before fetch_data",
            )
            return result.detail, result
        suggested = [] if self.recovery or self.question_years is None else self.question_years()
        asked = unique_years(suggested)
        if not requested:
            year = built.year
            requested = asked or ([year] if year is not None else [])
        elif asked:
            requested = unique_years([*requested, *asked])
        if not requested:
            result = _pack(
                ok=False,
                legs=[],
                rows=[],
                requested=[],
                omitted=[],
                reasons=[],
                detail="call build_url before fetch_data",
            )
            return result.detail, result
        published = self._published()
        series = is_series(requested, published) and not self.allow_overlapping_acs5
        if series:
            requested = span_years(requested)
        acs1_ok: bool | None = None
        if series and built.dataset != "acs1":
            acs1_ok = await asyncio.to_thread(self._acs1_ok, built, published)

        def planned(dataset: str, eligible: bool | None) -> VintagePlan:
            return apply_variable_plan(
                plan_years(
                    dataset=dataset,
                    years=requested,
                    published=published,
                    acs1_ok=eligible,
                    allow_overlapping_acs5=self.allow_overlapping_acs5,
                    cap=MAX_YEARS,
                ),
                built,
                self.table_facts,
                requested,
                published,
            )

        plan = planned(built.dataset or "acs5", acs1_ok)
        sem = asyncio.Semaphore(MAX_IN_FLIGHT)
        specs = list(self.last_geographies() or []) if self.last_geographies else []
        geos: list[GeoSpec | None] = list(specs) if specs else [None]

        async def fanout(
            planned: VintagePlan,
        ) -> list[tuple[RequestLeg, list[dict[str, str | None]]]]:
            template = built.with_dataset(planned.dataset)

            async def one(
                year: int, spec: GeoSpec | None
            ) -> tuple[RequestLeg, list[dict[str, str | None]]]:
                async with sem:
                    url = (
                        template
                        if spec is None
                        else template.with_geography(spec.for_spec, spec.in_spec)
                    )
                    clause = spec.for_spec if spec is not None else ""
                    return await asyncio.to_thread(self._fetch_one, url, year, clause)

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
        rows = [row for leg, part in gathered if leg.ok for row in part]
        if self.prior_rows is not None:
            ident = built.estimate_table()
            picked = {f"{ident[0]}_{item}" for item in ident[1]}
            rows = join_rows(list(self.prior_rows()), rows, plan.dataset, picked)
        ok = any(leg.ok for leg in legs)
        detail = next((leg.detail for leg in legs if not leg.ok), "")
        result = _pack(
            ok=ok,
            legs=legs,
            rows=rows,
            requested=requested,
            omitted=plan.omitted,
            reasons=plan.reasons,
            detail=detail,
            dataset=plan.dataset,
            acs1_ineligible=plan.acs1_ineligible or (self.recovery and unavailable_acs1),
        )
        result.labels = await figures.labels_for(rows, plan.dataset)
        return _tool_content(result), result
