"""Slice-1 guards: pure functions over the execution record.

Evaluated once, at assemble time. None of them blocks — docs/requirements.md.
"""

from __future__ import annotations

import math
import re
from typing import Any, Protocol

from src.compare import comparison_rows, comparison_too_large, shared_sample, significance_warning
from src.contract import Alternative, AskWarning, Comparison, GeoSpec
from src.geo_level import geography_level_mismatch, geography_level_unverified
from src.vintages import (
    CENSUS_MISSING as _MISSING,
)
from src.vintages import period_for, variable_not_in_vintage, year_span

_ACS5_SPAN = 5
_RANGE = re.compile(r"\b((?:19|20)\d{2})\s*[-–]\s*((?:19|20)\d{2})\b")
_UNIVERSES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("households", ("households", "household")),
    ("families", ("families", "family")),
    ("population", ("population",)),
    ("housing units", ("housing units", "housing unit")),
)
MOE_COMBINE_FORMULA = "sqrt(sum(MOE_i^2))"
_BRACKET_TABLE = "B19001"
_DEGRADED_AFTER = 5
_COMBINE = re.compile(
    r"\baggregat(?:e|ed|ion|ing)\b|"
    r"\bacross every\b|\bacross these\b|"
    r"\btotal\b.{0,80}\bacross\b|\bacross\b.{0,80}\btotal\b|"
    r"\bcombin(?:e|ed|ing)\b(?!\s+statistical\s+area)",
    re.IGNORECASE,
)
_DERIVED = re.compile(
    r"\b(?:mean|average|percent(?:age)?|rate|share|ratio|"
    r"index(?:es)?|densit(?:y|ies)|per[\s-]?capita)\b",
    re.IGNORECASE,
)
_ZIP = re.compile(r"\bzip codes?\b(?!\s+tabulation)|\bzip\b(?!\s+code)", re.IGNORECASE)
_ZCTA_CODE = re.compile(r"\b(\d{5})\b")


class GuardRecord(Protocol):
    question: str
    vintages: list[tuple[str, int]]
    geo_status: dict[str, str | bool | int] | None
    geographies: list[GeoSpec]
    rows: list[dict[str, str | None]]
    table_id: str


def _acs5_end_years(question: str) -> list[int]:
    years: list[int] = []
    for start_text, end_text in _RANGE.findall(question):
        start, end = int(start_text), int(end_text)
        if end - start == _ACS5_SPAN - 1:
            years.append(end)
    return years


def _overlaps(years: list[int]) -> bool:
    ordered = sorted(set(years))
    return any(b - a < _ACS5_SPAN for a, b in zip(ordered, ordered[1:], strict=False))


def acs1_geography_ineligible(record: GuardRecord) -> AskWarning | None:
    artifact = getattr(record, "fetch", None)
    if not getattr(artifact, "acs1_ineligible", False):
        return None
    detail = "ACS1 is not published for this geography, or not for every member of this listing."
    if getattr(artifact, "dataset", "") == "acs5" and getattr(artifact, "rows", None):
        detail += " ACS5 data was returned instead."
    return AskWarning(code="acs1_geography_ineligible", detail=detail)


def vintage_gap_2020(record: GuardRecord) -> AskWarning | None:
    artifact = getattr(record, "fetch", None)
    reasons = list(getattr(artifact, "omission_reasons", []) or [])
    requested = list(getattr(artifact, "requested_years", []) or [])
    attempted = list(getattr(artifact, "attempted_years", []) or [])
    dataset = str(getattr(artifact, "dataset", "") or "")
    if "vintage_gap_2020" not in reasons and (
        dataset != "acs1" or 2020 not in requested or 2020 in attempted
    ):
        return None
    return AskWarning(
        code="vintage_gap_2020",
        detail="the standard 2020 ACS1 release was never issued; 2020 is a gap, not interpolated",
    )


def boundary_change_2020(record: GuardRecord) -> AskWarning | None:
    level = ""
    for spec in record.geographies:
        if spec.level in {"tract", "block group"}:
            level = spec.level
            break
        if spec.for_spec.startswith("tract:"):
            level = "tract"
            break
        if spec.for_spec.startswith("block group:"):
            level = "block group"
            break
    if not level:
        prefixes = {str(row.get("GEO_ID") or "")[:3] for row in record.rows}
        level = "tract" if "140" in prefixes else "block group" if "150" in prefixes else ""
    if not level:
        return None
    artifact = getattr(record, "fetch", None)
    years = [
        int(year)
        for attr in ("requested_years", "attempted_years")
        for year in getattr(artifact, attr, None) or []
    ]
    years.extend(year for _dataset, year in record.vintages)
    years.extend(int(raw) for row in record.rows if (raw := str(row.get("year") or "")).isdigit())
    pre = list(dict.fromkeys(year for year in years if year < 2020))
    post = list(dict.fromkeys(year for year in years if year >= 2020))
    if not pre or not post:
        return None
    dataset = str(
        getattr(artifact, "dataset", "") or (record.vintages[0][0] if record.vintages else "acs5")
    )
    geo = next((spec.name for spec in record.geographies if spec.name), level)
    return AskWarning(
        code="boundary_change_2020",
        detail=(
            f"{level} geometry was redrawn for the 2020 census; {geo} "
            f"{', '.join(period_for(dataset, year) for year in pre)} versus "
            f"{', '.join(period_for(dataset, year) for year in post)} compare different polygons"
        ),
    )


def overlapping_vintage(record: GuardRecord) -> AskWarning | None:
    years = _acs5_end_years(record.question)
    if re.search(r"\bevery year\b", record.question, re.IGNORECASE):
        years.extend(year_span(record.question))
    years.extend(year for dataset, year in record.vintages if dataset == "acs5")
    if not _overlaps(years):
        return None
    labeled = ", ".join(str(year) for year in sorted(set(years)))
    return AskWarning(
        code="overlapping_vintage",
        detail=f"ACS5 vintages {labeled} share sample years and are not comparable",
    )


def _numeric(row: dict[str, str | None], key: str) -> float | None:
    raw = row.get(key)
    if not isinstance(raw, str) or raw in _MISSING:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


def moe_not_significant(record: GuardRecord) -> AskWarning | None:
    # Leftover last-fetch rows are not a vintage pair. Slice 3 keeps series.
    if overlapping_vintage(record) is not None:
        return None
    return significance_warning(record)


def geography_unsupported(record: GuardRecord) -> AskWarning | None:
    status = record.geo_status
    if getattr(record, "tables_only", False):
        return None  # a table question wants no geography, so none can be unsupported
    if not status or status.get("legal") is not False or status.get("nested") is False:
        return None
    detail = str(status.get("detail") or "").strip()
    return AskWarning(
        code="geography_unsupported",
        detail=detail or "requested geography is not a legal combination for this dataset",
    )


def zcta_not_zip(record: GuardRecord) -> AskWarning | None:
    if not _ZIP.search(record.question):
        return None
    match = _ZCTA_CODE.search(record.question)
    code = match.group(1) if match else ""
    named = f"ZIP {code} / ZCTA {code}" if code else "ZIP / ZCTA"
    return AskWarning(
        code="zcta_not_zip",
        detail=(
            f"{named} is a USPS delivery route versus a block-built Census approximation "
            "(~10% of ZIPs have no ZCTA); ZCTAs nest in nothing, ACS1 does not publish them, "
            "and 2020 ZCTA definitions differ from 2010"
        ),
    )


def geography_not_nested(record: GuardRecord) -> AskWarning | None:
    status = record.geo_status
    if not status or not (status.get("nested") is False or status.get("wider")):
        return None
    detail = str(status.get("detail") or "").strip()
    if not detail:
        detail = "requested containment is not expressible in Census for/in grammar"
    return AskWarning(
        code="geography_not_nested",
        detail=(
            f"{detail}; splitting it needs block-level areal allocation, which is out of scope"
        ),
    )


def ambiguous_place(record: GuardRecord) -> AskWarning | None:
    matches = record.geographies
    status = record.geo_status or {}
    if status.get("compare") and len(matches) <= int(status.get("compare_count", 0) or 0):
        return None
    if len(matches) <= 1:
        return None
    names = [row.name or f"{row.for_spec} {row.in_spec}".strip() for row in matches]
    listing = "; ".join(names)
    return AskWarning(
        code="ambiguous_place",
        detail=f"{len(names)} matching geographies: {listing}",
        candidates=list(matches),
    )


def _named_universes(text: str) -> list[str]:
    folded = text.casefold()
    found: list[str] = []
    for label, needles in _UNIVERSES:
        if any(re.search(rf"\b{re.escape(needle)}\b", folded) for needle in needles):
            found.append(label)
    return found


def universe_mismatch(record: GuardRecord) -> AskWarning | None:
    named = _named_universes(record.question)
    if len(named) < 2:
        return None
    return AskWarning(
        code="universe_mismatch",
        detail=f"question crosses universes: {' × '.join(named)}",
    )


def _wants_combination(question: str) -> bool:
    return _COMBINE.search(question) is not None


def response_pool(record: GuardRecord) -> list[dict[str, Any]]:
    built = getattr(record, "built_pool", None) if getattr(record, "url", None) else None
    return [hit for hit in (built or getattr(record, "pool", None) or []) if isinstance(hit, dict)]


def selected_hit(pool: list[dict[str, Any]], selected: str) -> dict[str, Any]:
    if not selected:
        return {}
    for hit in pool:
        if str(hit.get("table_id") or "") == selected:
            return hit
    return next((hit for hit in pool if selected in map(str, hit.get("members") or [])), {})


def _selected_title(record: GuardRecord) -> str:
    return str(selected_hit(response_pool(record), record.table_id or "").get("title") or "")


def _median_measure(record: GuardRecord) -> bool:
    if re.search(r"\bmedian\b", record.question, re.IGNORECASE):
        return True
    return "median" in _selected_title(record).casefold()


def _additive_measure(record: GuardRecord) -> bool:
    title = _selected_title(record).casefold()
    if record.table_id.startswith(("B", "C")):
        # These detailed poverty-ratio tables count people or families in each bracket.
        title = title.replace("ratio of income to poverty level", "")
    derived = _DERIVED.search(record.question) or _DERIVED.search(title)
    return not (derived or _median_measure(record))


def _format_number(value: float) -> str:
    rounded = round(value)
    if math.isclose(value, rounded, abs_tol=1e-9):
        return str(rounded)
    return f"{value:.10g}"


def _area_id(row: dict[str, str | None], index: int) -> str:
    return str(row.get("GEO_ID") or "") or f"#{index}"


def _combine_group(
    rows: list[dict[str, str | None]],
) -> tuple[int, dict[str, str | None] | None]:
    estimate_keys: list[str] = []
    for row in rows:
        for key in row:
            if key.endswith("E") and "_" in key and key not in estimate_keys:
                estimate_keys.append(key)
    combined: dict[str, str | None] = {}
    contributing: set[str] = set()
    pair_counts: list[int] = []
    for estimate in estimate_keys:
        margin = f"{estimate[:-1]}M"
        pairs: list[tuple[float, float, str]] = []
        for index, row in enumerate(rows):
            value, error = _numeric(row, estimate), _numeric(row, margin)
            if value is None or error is None:
                continue
            pairs.append((value, error, _area_id(row, index)))
        if len(pairs) < 2:
            continue
        pair_counts.append(len(pairs))
        for _value, _error, area in pairs:
            contributing.add(area)
        combined[estimate] = _format_number(sum(value for value, _error, _area in pairs))
        combined[margin] = _format_number(
            math.sqrt(sum(error * error for _value, error, _area in pairs))
        )
    count = len(contributing)
    if count < 2 or not combined or any(n != count for n in pair_counts):
        return count, None
    combined["GEO_ID"] = ""
    combined["NAME"] = f"combined ({count} areas)"
    combined["MOE_formula"] = MOE_COMBINE_FORMULA
    combined["component_count"] = str(count)
    return count, combined


def combine_additive(
    rows: list[dict[str, str | None]],
) -> tuple[int, list[dict[str, str | None]]]:
    """Sum additive estimates within one dataset and vintage; RSS the matching MOEs."""
    groups: dict[tuple[str, str], list[dict[str, str | None]]] = {}
    for row in rows:
        groups.setdefault((row.get("dataset") or "", row.get("year") or ""), []).append(row)
    combined_rows: list[dict[str, str | None]] = []
    max_count = 0
    for (dataset, year), group in groups.items():
        count, combined = _combine_group(group)
        max_count = max(max_count, count)
        if combined is None:
            continue
        if year:
            combined["year"] = year
        if dataset:
            combined["dataset"] = dataset
        combined_rows.append(combined)
    return max_count, combined_rows


def _household_income_median(record: GuardRecord) -> bool:
    return (getattr(record, "table_id", "") or "") == "B19013"


def median_not_aggregatable(record: GuardRecord) -> AskWarning | None:
    if not _wants_combination(record.question) or not _median_measure(record):
        return None
    detail = "published medians cannot be averaged or population-weighted"
    if _household_income_median(record):
        detail += (
            "; B19001 household income brackets summed across areas approximate a combined median"
        )
    return AskWarning(code="median_not_aggregatable", detail=detail)


def moe_aggregation_degraded(record: GuardRecord) -> AskWarning | None:
    if not _wants_combination(record.question) or not _additive_measure(record):
        return None
    count, combined_rows = combine_additive(record.rows)
    if not combined_rows or count <= _DEGRADED_AFTER:
        return None
    return AskWarning(
        code="moe_aggregation_degraded",
        detail=(
            f"combined MOE uses {MOE_COMBINE_FORMULA} over {count} component areas; "
            "the approximation degrades past a handful of areas"
        ),
    )


def finish_aggregation(
    record: GuardRecord,
    rows: list[dict[str, str | None]],
    already: set[str],
) -> tuple[list[AskWarning], list[dict[str, str | None]], list[Alternative], list[Comparison]]:
    warnings = evaluate(record)
    compared = [] if overlapping_vintage(record) is not None else comparison_rows(record, rows)
    if overlapping_vintage(record) is None and (big := comparison_too_large(record, rows)):
        warnings.append(big)
    extra: list[Alternative] = []
    if any(item.code == "median_not_aggregatable" for item in warnings):
        if _household_income_median(record) and _BRACKET_TABLE not in already:
            extra.append(
                Alternative(
                    table_id=_BRACKET_TABLE,
                    title="Household Income",
                    universe="Households",
                    reason="distribution versus median",
                )
            )
        return warnings, [], extra, compared
    if not _wants_combination(record.question) or not _additive_measure(record):
        return warnings, [], extra, compared
    return warnings, combine_additive(rows)[1], extra, compared


def evaluate(record: GuardRecord) -> list[AskWarning]:
    warnings: list[AskWarning] = []
    for guard in (
        overlapping_vintage,
        variable_not_in_vintage,
        acs1_geography_ineligible,
        vintage_gap_2020,
        boundary_change_2020,
        moe_not_significant,
        shared_sample,
        geography_unsupported,
        ambiguous_place,
        universe_mismatch,
        median_not_aggregatable,
        moe_aggregation_degraded,
        zcta_not_zip,
        geography_not_nested,
        geography_level_mismatch,
        geography_level_unverified,
    ):
        warning = guard(record)
        if warning is not None:
            warnings.append(warning)
    if getattr(record, "fetch", None) and (dropped := getattr(record, "replaced", None)):
        warnings.append(
            AskWarning(
                code="selection_replaced",
                detail="Later fetch replaced earlier estimates: " + ", ".join(sorted(dropped)),
            )
        )
    artifact = getattr(record, "fetch", None)
    if (
        artifact
        and getattr(artifact, "_defaulted", False)
        and getattr(record, "frame_years", None) is None
    ):
        detail = f"Vintage unconfirmed. The URL defaults to {artifact.requested_years[0]}."
        warnings.append(AskWarning(code="vintage_unverified", detail=detail))
    if artifact is not None and getattr(artifact, "_append", False):
        expected = artifact._selection
        for (year, geo), rows in artifact._chunks.items():
            missing = sorted({v for v in expected if not rows or any(v not in row for row in rows)})
            if missing:
                detail = f"{year}, {geo}: the fetched chunks lack estimates {', '.join(missing)}."
                warnings.append(AskWarning(code="selection_incomplete", detail=detail))
    refusals = getattr(record, "refusals", [])
    for refusal in refusals:
        for reason in dict.fromkeys(reason for _, reason in refusal.omissions):
            years = ", ".join(str(y) for y, why in refusal.omissions if why == reason)
            detail = f"Refused {refusal.table_id}: omitted {years} ({reason})."
            if not refusal.urls:
                detail += f" No fetch leg was planned. Displayed as built for {refusal.url.year}."
            code = "refusal_years_omitted" if reason == "overlapping_vintage" else reason
            warnings.append(AskWarning(code=code, detail=detail))
    told = dict.fromkeys(r.detail for r in refusals)
    if told:  # one warning per answer: counts only; the URLs are `refused_urls`, never `urls`
        warnings.append(AskWarning(code="variable_limit_exceeded", detail=" | ".join(told)))
    return warnings
