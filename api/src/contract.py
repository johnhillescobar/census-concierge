"""HTTP models for POST /ask. One boundary; rows stay untyped dicts."""

from __future__ import annotations

import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

_CLAUSE = re.compile(r"(.+?):(\S+)")


def clause_codes(*clauses: str) -> dict[str, str]:
    return {m.group(1).strip(): m.group(2) for c in clauses for m in _CLAUSE.finditer(c)}


_AFF = {
    "010": (("us", 1),),
    "040": (("state", 2),),
    "050": (("state", 2), ("county", 3)),
    "140": (("state", 2), ("county", 3), ("tract", 6)),
    "150": (("state", 2), ("county", 3), ("tract", 6), ("block group", 1)),
    "160": (("state", 2), ("place", 5)),
    "860": (("zip code tabulation area", 5),),
}


def clauses_from_geoid(geoid: str) -> tuple[str, str, str] | None:
    text = geoid.strip().upper()
    if "US" not in text:
        return None
    head, _, rest = text.partition("US")
    parts = _AFF.get(head[:3])
    if not parts:
        return None
    if head[:3] == "010":
        return ("us", "us:1", "") if rest == "" else None
    codes: list[tuple[str, str]] = []
    index = 0
    for name, width in parts:
        chunk = rest[index : index + width]
        if len(chunk) != width or not chunk.isdigit():
            return None
        codes.append((name, chunk))
        index += width
    if index != len(rest):
        return None
    *parents, last = codes
    return last[0], f"{last[0]}:{last[1]}", "+".join(f"{n}:{v}" for n, v in parents)


class GeoSpec(BaseModel):
    """Executable geography. `for`/`in` come from metadata, not from prose."""

    level: str = ""
    name: str = ""
    geoid: str = ""
    for_spec: str = ""
    in_spec: str = ""
    dataset: str = "acs5"
    vintage: int = 0
    codes: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def fill_codes(self) -> GeoSpec:
        self.codes = clause_codes(self.in_spec, self.for_spec)
        return self


class Alternative(BaseModel):
    table_id: str = Field(description="ACS table ID.")
    title: str = Field(description="Published table title.")
    universe: str = Field(description="Published universe of this table.")
    reason: str = Field(description="How this table differs from the selection.")


class AskWarning(BaseModel):
    code: str = Field(description="Machine-readable warning code.")
    detail: str = Field(description="What was raised, in one sentence.")
    candidates: list[GeoSpec] = Field(
        default_factory=list,
        description="Ranked executable geographies when code is ambiguous_place; else empty.",
    )


class Comparison(BaseModel):
    variable: str = Field(description="Estimate variable compared.")
    geoid_a: str = Field(description="AFFGEOID of the first leg.")
    geoid_b: str = Field(description="AFFGEOID of the second leg.")
    year: str = Field(description="Vintage end year when both legs share one; else empty.")
    estimate_a: str = Field(description="Published estimate for geoid_a.")
    estimate_b: str = Field(description="Published estimate for geoid_b.")
    moe_a: str = Field(description="90% margin for estimate_a.")
    moe_b: str = Field(description="90% margin for estimate_b.")
    threshold: str = Field(description="MOE_diff = sqrt(moe_a^2 + moe_b^2).")
    distinguishable: bool = Field(
        description="True when abs(estimate_a - estimate_b) exceeds threshold."
    )
    shared_sample: bool = Field(
        description="True when the compared geographies nest and share ACS sample."
    )


class RequestLeg(BaseModel):
    year: int = Field(description="Vintage end year for this Census request.")
    url: str = Field(description="Key-redacted Census API URL for this year.")
    ok: bool = Field(description="Whether this HTTP call returned parseable rows.")
    status_code: int = Field(description="Census HTTP status; 0 on timeout or transport failure.")
    detail: str = Field(description="Redacted reason when ok is false; empty on success.")
    for_spec: str = Field(
        default="",
        description="Census for= clause for this geography leg; empty when the built URL is used.",
    )


_UNSAFE_TITLE = re.compile(r"<[^>]+>|javascript:", re.I)


class ChartSpec(BaseModel):
    """Roles over rows/moe. No duplicated data, Vega, or markup."""

    model_config = ConfigDict(extra="forbid")
    type: Literal["line", "bar"] = Field(description="line for years; bar for geographies.")
    x: Literal["year", "geography"] = Field(description="Axis from row year or GEO_ID.")
    y: Literal["estimate"] = Field(description="Estimate columns; never copied values.")
    series_by: Literal["geography", "variable"] | None = Field(
        default=None, description="Split by GEO_ID or estimate variable."
    )
    title: str = Field(description="Plain-text title.")
    show_moe: Literal[True] = Field(default=True, description="MOE display cannot be opted out.")

    @field_validator("title")
    @classmethod
    def title_is_plain_text(cls, value: str) -> str:
        if _UNSAFE_TITLE.search(value):
            raise ValueError("title must not contain markup or code")
        return value

    @model_validator(mode="after")
    def line_is_year_and_bar_is_geography(self) -> ChartSpec:
        if (self.type == "line") != (self.x == "year"):
            raise ValueError("line uses x=year; bar uses x=geography")
        return self


class ResultPlan(BaseModel):
    """Executed table, variables, years, and geographies. Not extracted from prose."""

    table_id: str = Field("", description="Selected ACS table ID.")
    variables: list[str] = Field(default_factory=list, description="Estimate IDs (E) from the URL.")
    dataset: str = Field("acs5", description="acs5 or acs1 actually requested.")
    years: list[int] = Field(default_factory=list, description="Vintages a request was issued for.")
    requested_years: list[int] = Field(default_factory=list, description="Fetch request years.")
    geographies: list[GeoSpec] = Field(default_factory=list, description="Ordered resolved geos.")
    allow_overlapping_acs5: bool = Field(False, description="Consecutive ACS5 explicitly allowed.")

    @model_validator(mode="after")
    def consistent(self) -> ResultPlan:
        from src.geo import legal_predicate

        zcta = "zip code tabulation area"
        geo = next((g for g in self.geographies if zcta in (g.level, *g.codes)), None)
        wild = bool(geo and geo.for_spec.endswith(":*"))
        if (
            self.dataset == "acs1"
            and geo
            and legal_predicate(geo.level or zcta, frozenset(), wildcard=wild, entries=[]) is None
        ):
            raise ValueError("ACS1 is not published for ZCTA")
        prefix = f"{self.table_id}_"
        if any(
            not item.endswith("E") or (self.table_id and not item.startswith(prefix))
            for item in self.variables
        ):
            raise ValueError("variable outside selected table")
        if self.requested_years and set(self.years) - set(self.requested_years):
            raise ValueError("effective years were not requested")
        return self


def plan_from_record(record: Any) -> ResultPlan:
    fetch, url = getattr(record, "fetch", None), getattr(record, "url", None)
    # nothing built: the latest refusal's table, vintage and places, no variables (a strip edit)
    refused = None if url else (getattr(record, "refusals", None) or [None])[-1]
    built = url or getattr(refused, "url", None)
    table, suffixes = url.estimate_table() if url is not None else ("", [])
    if fetch is not None:
        years = list(fetch.attempted_years)
        requested = list(fetch.requested_years)
    else:
        years = requested = [built.year] if built is not None else []
    geos = list(getattr(refused, "places", None) or getattr(record, "geographies", None) or [])
    status = getattr(record, "geo_status", None) or {}
    if status.get("compare") and refused is None:
        geos = geos[: int(status.get("compare_count") or 0)]
    dataset = str(getattr(fetch, "dataset", "") or "") or (built.dataset if built else "")
    vintages = getattr(record, "vintages", None) or []
    table_id = str(getattr(record, "table_id", "") or table)
    dataset = dataset or (vintages[0][0] if vintages else "acs5")
    overlap = bool(getattr(record, "allow_overlapping_acs5", False))
    fields = dict(
        table_id=table_id,
        variables=[f"{table}_{item}" for item in suffixes] if table else [],
        dataset=dataset,
        years=years,
        requested_years=requested,
        geographies=geos,
        allow_overlapping_acs5=overlap,
    )
    try:
        return ResultPlan.model_validate(fields)
    except ValidationError:
        try:
            return ResultPlan.model_validate({**fields, "geographies": []})
        except ValidationError:
            return ResultPlan(table_id=table_id, dataset=dataset, allow_overlapping_acs5=overlap)


def rows_with_geoid(
    rows: list[dict[str, str | None]], fallback: str
) -> list[dict[str, str | None]]:
    return [{**row, "GEO_ID": row.get("GEO_ID") or fallback} for row in rows]


def response_geoid(rows: list[dict[str, str | None]], fallback: str) -> str:
    ids = {(row.get("GEO_ID") or fallback) for row in rows} - {""}
    if len(ids) == 1:
        return next(iter(ids))
    return fallback if not rows else ""


def override_years(plan: ResultPlan | None) -> list[int]:
    if plan is None:
        return []
    return list(plan.requested_years or plan.years)


def bind_override_geographies(plan: ResultPlan) -> ResultPlan:
    if not plan.geographies:
        return plan
    bound = []
    for geo in plan.geographies:
        parsed = clauses_from_geoid(geo.geoid)
        if parsed is None:
            raise ValueError("geography override requires an executable GEOID")
        level, for_spec, in_spec = parsed
        spec = {**geo.model_dump(), "level": level, "for_spec": for_spec}
        spec.update(in_spec=in_spec, dataset=plan.dataset)
        bound.append(GeoSpec.model_validate(spec))
    return ResultPlan.model_validate({**plan.model_dump(), "geographies": bound})


def apply_override(record: Any, plan: ResultPlan | None) -> None:
    if plan is None:
        return
    if "dataset" not in plan.model_fields_set:
        from src.vintages import wants_acs1

        if wants_acs1(getattr(record, "question", "") or ""):
            plan.dataset = "acs1"
    plan = bind_override_geographies(plan)
    record.override = plan
    record.allow_overlapping_acs5 = plan.allow_overlapping_acs5
    if not plan.geographies:
        return
    record.geographies = list(plan.geographies)
    record.geography = record.geographies[0]
    record.geo_status = {
        "legal": True,
        "detail": "",
        "nested": True,
        "compare": len(plan.geographies) > 1,
        "compare_count": len(plan.geographies),
    }


def pin_tool_args(
    name: str, args: dict[str, Any], plan: ResultPlan | None, question: str = ""
) -> dict[str, Any]:
    out = dict(args)
    if name == "search_tables":
        out.pop("k", None)  # the application owns the search depth
        if question:
            out["question"] = question  # the selector reads the user's words, not the model's copy
    if plan is None:
        return out
    if name == "search_tables":
        out["dataset"] = plan.dataset
    years = override_years(plan)
    if name == "build_url":
        if plan.table_id:
            out["table_id"] = plan.table_id
        if plan.variables:
            out["variables"] = list(plan.variables)
        out["dataset"] = plan.dataset
        if years:
            out["vintage"] = max(years)
        out.pop("for_spec", None)
        out.pop("in_spec", None)
    elif name == "fetch_data" and years:
        out["years"] = years
    return out


def missing_override_table(plan: ResultPlan, lookup: Any, latest: int) -> str:
    if not plan.table_id:
        return ""
    years = override_years(plan) or [latest]
    found = [lookup(plan.dataset, year, plan.table_id) for year in years]
    if not any(found):
        return "table_id"
    suffixes = {
        item[:-1] + "E" if item.endswith("M") else item
        for facts in found
        if facts
        for item in facts.get("variables") or []
    }
    for var in plan.variables:
        suffix = var.removeprefix(f"{plan.table_id}_")
        suffix = suffix[:-1] + "E" if suffix.endswith("M") else suffix
        if suffix not in suffixes:
            return "variables"
    return ""


def reject_unknown_override(plan: ResultPlan | None) -> str:
    if plan is None or not plan.table_id:
        return ""
    try:
        from src.retrieval.availability import load

        matrix = load()
    except OSError:
        return ""

    def lookup(dataset: str, year: int, table_id: str) -> Any:
        table = matrix["datasets"].get(dataset, {}).get(str(year), {}).get(table_id)
        return table if isinstance(table, dict) else None

    latest = max((int(year) for year in matrix["datasets"].get(plan.dataset, {})), default=2024)
    return missing_override_table(plan, lookup, latest)


class AskRequest(BaseModel):
    question: str = Field(
        min_length=1,
        description="The user's question. Leading and trailing whitespace is stripped.",
    )
    plan: ResultPlan | None = Field(
        default=None,
        description="Optional typed override of table, years, geography, and overlapping ACS5.",
    )

    @field_validator("question")
    @classmethod
    def question_is_not_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank")
        return stripped

    @model_validator(mode="after")
    def bind_plan_geographies(self) -> AskRequest:
        if self.plan is not None:
            self.plan = bind_override_geographies(self.plan)
        return self


class AskResponse(BaseModel):
    answer: str = Field(description="Natural-language answer.")
    urls: list[str] = Field(description="Key-redacted Census API URLs, one per attempted request.")
    requested_years: list[int] = Field(description="Years asked of fetch_data.")
    attempted_years: list[int] = Field(description="Vintages a Census request was issued for.")
    succeeded_years: list[int] = Field(description="Attempted vintages that returned rows.")
    failed_years: list[int] = Field(description="Attempted vintages that failed or timed out.")
    omitted_years: list[int] = Field(description="Requested years that were not attempted.")
    omission_reasons: list[str] = Field(description="Reason code per omitted year.")
    legs: list[RequestLeg] = Field(description="Per-request outcome in requested order.")
    rows: list[dict[str, str | None]] = Field(description="Census rows; each carries GEO_ID.")
    moe: list[dict[str, str | None]] = Field(description="Per-row 90% margins keyed to each M.")
    geoid: str = Field(description="AFFGEOID of the selected geography; empty if many.")
    universe: str = Field(description="Published universe of the selected table.")
    table_id: str = Field(description="Selected ACS table ID.")
    alternatives: list[Alternative] = Field(description="Related tables, with why they differ.")
    comparisons: list[Comparison] = Field(description="Paired estimates with MOE_diff.")
    warnings: list[AskWarning] = Field(description="Non-blocking guards (docs/requirements.md).")
    plan: ResultPlan = Field(description="Executed table, years, and geographies for this answer.")
    combined_rows: list[dict[str, str | None]] = Field(default_factory=list)
    chart: ChartSpec | None = Field(default=None, description="Validated chart roles, or null.")
    chart_unavailable: bool = Field(default=False, description="Model chart failed validation.")
    refused_urls: list[str] = Field(
        default_factory=list, description="Key-redacted URLs over the 50-variable limit; not sent."
    )


def _warn_unverified(warnings: list[Any] | None, detail: str) -> None:
    """One answer_figures_unverified warning per response: a later notice joins the first."""
    for item in warnings or []:
        if getattr(item, "code", "") == "answer_figures_unverified":
            item.detail = f"{item.detail} {detail}"
            return
    if warnings is not None:
        warnings.append(AskWarning(code="answer_figures_unverified", detail=detail))


def take_chart(
    answer: str,
    rows: list[dict[str, str | None]],
    warnings: list[Any] | None = None,
    record: Any = None,
) -> dict[str, Any]:
    """The answer and chart in the model's reply. With a record, text and chart title that state
    a number the response does not carry are replaced, with a warning appended to `warnings` when
    given; without a record nothing is checked."""
    text = answer.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1]
        if "```" in text:
            text = text[: text.rfind("```")].strip()
    cleaned, payload, saw = answer, None, False
    try:
        body = json.loads(text)
    except json.JSONDecodeError:
        body = None
    if isinstance(body, dict) and "answer" in body:
        cleaned = str(body.get("answer") or "")
        raw = body.get("chart")
        saw = raw is not None
        payload = raw if isinstance(raw, dict) else {}
    if record is not None:
        # figures reaches vintages, which imports this module
        from src.figures import checked, stray

        cleaned, problem = checked(cleaned, rows, record)
        if problem:
            _warn_unverified(warnings, problem)
    none: dict[str, Any] = {"answer": cleaned, "chart": None, "chart_unavailable": False}
    spec: ChartSpec | None = None
    unavailable = False
    if saw:
        try:
            spec = ChartSpec.model_validate(payload)
        except ValidationError:
            unavailable = True
    table_id = str((rows[0].get("table_id") if rows else "") or "")
    years = {str(row.get("year") or row.get("vintage") or "") for row in rows} - {""}
    geos = {str(row.get("GEO_ID") or "") for row in rows} - {""}
    estimates = {key for row in rows for key in row if key.endswith("E") and "_" in key}
    if spec is None and not unavailable:
        names = sorted({str(row.get("NAME") or "") for row in rows} - {""})
        by_geo = f"{table_id}: {', '.join(names)}" if names else table_id

        def _safe(**fields: Any) -> ChartSpec:
            # A place NAME could in principle trip title_is_plain_text; fall
            # back to the always-safe table_id rather than crash the response.
            try:
                return ChartSpec(**fields)
            except ValidationError:
                return ChartSpec(**{**fields, "title": table_id})

        if len(years) > 1:
            series: Literal["geography"] | None = "geography" if len(geos) > 1 else None
            title = by_geo if series else table_id
            spec = _safe(type="line", x="year", y="estimate", title=title, series_by=series)
        elif len(geos) > 1:
            spec = _safe(type="bar", x="geography", y="estimate", title=by_geo)
    if spec is None:
        return {**none, "chart_unavailable": unavailable}
    fits = (spec.x != "year" or len(years) > 1) and (spec.x != "geography" or len(geos) > 1)
    fits = fits and (spec.series_by != "geography" or len(geos) > 1)
    fits = fits and (spec.series_by != "variable" or len(estimates) > 1)
    codes = {getattr(item, "code", "") for item in warnings or []}
    if spec.x == "year" and "overlapping_vintage" in codes:
        fits = False
    if not fits:
        return none
    if record is not None and saw and stray(spec.title, rows, record):
        spec = spec.model_copy(update={"title": table_id})
        notice = "The chart title stated a number not in the fetched data; table ID replaces it."
        _warn_unverified(warnings, notice)
    return {"answer": cleaned, "chart": spec, "chart_unavailable": False}
