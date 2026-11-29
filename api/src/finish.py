"""Finish the four-tool contract when the model stops short of a URL."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

from langchain_core.tools import BaseTool

from src.contract import clauses_from_geoid
from src.geo import ResolveGeographyTool
from src.geo_level import GeoIntent, geo_status, intent_of, level_name
from src.geo_list import fips_state, state_of

Dispatch = Callable[..., Awaitable[str]]
Complete = Callable[[list[dict[str, Any]], list[dict[str, Any]]], Awaitable[dict[str, Any]]]

_SPLIT_PARENTS = (
    'Reply with only JSON {"parents": [...], "unit": ..., "listing": bool, "parent_level": ..., '
    '"level": ..., "named": [...], "numbered": [...], "given": [...], "asks_for": ..., '
    '"pointing": bool, "county_named": bool, "dataset": ..., "years": [...], "trend": bool, '
    '"states_named": [...]}. parents are the '
    "places the user names, one entry "
    "each. Write 'Name, State' only when the user supplies that state for that place. "
    "Keep an unqualified place bare. List a state requested on its own separately. "
    "unit is county, tract, block group, zcta or place: the kind of row the user wants. "
    "listing is true when they want a row for every unit inside the parents, false when they want "
    "the parents themselves. parent_level is the level the parents are (county or place), null "
    "for states. level is the geography level the question asks about (state, county, place, "
    "tract, block group, zcta, or us only when it asks about the whole nation), or null "
    "when it names no place or asks about none; a "
    "tract, block group or county "
    "identified by number asks about that level. named lists each code that identifies a place "
    "on its own, as the user wrote it ('FIPS 39049', 'GEOID 06037', a ZIP code); never replace a "
    "code with a name. given lists which of state, county and tract the question itself states, "
    "by name or code; one you supplied from your own knowledge is not given. numbered lists the "
    "level (tract, block group or county) of each place the question identifies only by a "
    "number inside another place, such as 'tract 12'; a state, ZIP "
    "code or GEOID is never numbered. asks_for is 'tables' when the question asks which table or "
    "variable holds something or where to find it, and 'data' when it asks for figures. pointing "
    "is true when a phrase stands in for a place by pointing at it ('my county', 'where I "
    "live'). county_named is true when the question names a specific county, by name or by a "
    "five-digit FIPS code. dataset is acs1 when the question asks for the 1-year product, else "
    "acs5. years lists the end year of every vintage the question asks for: a period such as "
    "2015-2019 is the vintage ending 2019, a span of years lists each year in it, and an "
    "open-ended period lists each year through {latest}; empty when it names none. trend is true "
    "when the question asks how something changed or covers several years or periods. "
    "states_named lists the states the question itself writes, each as its two-letter USPS code "
    "(a nickname, abbreviation or typo becomes the code); never one you supplied from your own "
    "knowledge."
)

_SPLIT_UNITS = frozenset({"county", "tract", "block group", "zcta", "place"})
_PRODUCTS = ("acs1", "acs5")  # a tuple: a model can send a list, and a set would need it hashable
SPLIT_WAIT_SECONDS = 6.0  # the call normally finishes beside the loop; never delay an answer more


def degraded_answer(record: Any) -> str:
    names = sorted({str(row.get("NAME") or "") for row in record.rows} - {""})
    place = f" for {', '.join(names)}" if names else ""
    return f"Recovered {record.table_id} data{place} after a retry; see the table and URL below."


def _all_wild(geos: list[Any]) -> bool:
    return bool(geos) and all(g.for_spec.endswith(":*") for g in geos)


_SNAPSHOT = ("geographies", "geo_status", "geography", "url", "rows") + (
    "fetch",
    "table_id",
    "universe",
    "vintages",
    "retained_urls",
)


async def plan_split(
    question: str, complete: Complete | None, latest: int | None = None
) -> GeoIntent | None:
    """Ask the model to split the question's parents; return its validated report or None.

    Needs only the question, so run_ask starts it beside the loop as a task.
    """
    if complete is None:
        return None
    try:
        turn = await complete(
            [
                {
                    "role": "system",
                    "content": _SPLIT_PARENTS.replace(
                        "{latest}", str(latest or "the latest published year")
                    ),
                },
                {"role": "user", "content": question},
            ],
            [],
        )
        raw = str(turn.get("content") or "")
        found = json.loads(raw[raw.index("{") : raw.rindex("}") + 1])
        names, unit = found.get("parents"), str(found.get("unit") or "")
    except Exception:  # noqa: BLE001 - a failed repair must never fail the answer
        return None
    named, numbered = found.get("named"), found.get("numbered")
    names = names if isinstance(names, list) else []  # a model can send anything; use only lists
    names = list(
        {
            n.strip().casefold(): n.strip() for n in names if isinstance(n, str) and n.strip()
        }.values()
    )
    wants_rows = found.get("listing") is True  # a string or a number is not the model saying yes
    listing = bool(names) and wants_rows and unit in _SPLIT_UNITS
    up, years = found.get("parent_level"), found.get("years")
    states = found.get("states_named")
    return GeoIntent(
        reported=True,
        dataset=found["dataset"] if found.get("dataset") in _PRODUCTS else None,
        years=[y for y in years if type(y) is int and 2000 <= y <= 2100]
        if isinstance(years, list)
        else [],
        level=found.get("level"),
        named=[*(named if isinstance(named, list) else []), *names],
        numbered=numbered if isinstance(numbered, list) else [],
        given=found["given"] if isinstance(found.get("given"), list) else None,
        asks_for=found.get("asks_for") if isinstance(found.get("asks_for"), str) else None,
        county_named=found.get("county_named") is True,
        pointing=found.get("pointing") is True,
        places=names if names and not wants_rows else [],
        parents=names if listing else [],
        unit=unit if listing else None,
        parent_level=up if listing and isinstance(up, str) else None,
        answered_places=isinstance(found.get("parents"), list),
        trend=found.get("trend") is True,
        states_named=[x for x in states if isinstance(x, str)]
        if isinstance(states, list)
        else None,
    )


@asynccontextmanager
async def split_beside(
    question: str, complete: Complete | None, enabled: bool, latest: int | None = None
) -> AsyncIterator[asyncio.Task[GeoIntent | None] | None]:
    """Run plan_split beside the caller's work; always cancel and reap it on exit."""

    async def report() -> GeoIntent | None:
        for _ in range(2):  # retry one missing or malformed structured report
            found = await plan_split(question, complete, latest)
            if found and found.has_geography_report:
                return found
        return None

    task = asyncio.create_task(report()) if enabled and complete else None
    try:
        yield task
    finally:
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


MAX_REPORTED = 25  # a question names a handful of places; a longer report is not read past this


# The minimum the Census API accepts for the kind of question asked, measured against the live API
# (ACS 5-year 2023). A "single" unit is one identified by its number, which repeats across its
# parent, and a county wildcard is refused for it ("wildcard mismatch"), so its parents must be
# real. A listing needs only what the wildcards cannot supply: every tract or block group in a
# state needs the state, if the URL writes `county:*` itself (leaving it out is HTTP 400).
# Anything not listed needs nothing: all counties and all places list with no parent at all.
# It is geography.json `requires` less the parents `wildcard` lets a listing leave to the URL.
_NEEDS: dict[tuple[str, bool], tuple[str, ...]] = {
    ("tract", False): ("state",),
    ("block group", False): ("state",),
    ("county", True): ("state",),
    ("place", True): ("state",),
    ("tract", True): ("state", "county"),
    ("block group", True): ("state", "county", "tract"),
}
_ORDER = ("state", "county", "place", "tract", "block group")


def _unit(entry: Any) -> str | None:
    """The level an entry of `numbered` states: "tract", or "tract 12" as the model wrote it."""
    words = entry.split() if isinstance(entry, str) else []
    hits = [
        (i + n, n, lv)  # the level word that ends last is the one its number follows
        for n in (3, 2, 1)
        for i in range(len(words) - n + 1)
        if (lv := level_name(" ".join(words[i : i + n]))) in _ORDER
    ]
    return max(hits)[2] if hits else None


def _join(parts: list[str]) -> str:
    return ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1]


def unanswered(record: Any) -> str | None:
    """Why nothing was built, when the loop and the repair ended with no URL: never a silent end."""
    if getattr(record, "url", None) or intent_of(record).tables_only:
        return None
    if (getattr(record, "geo_status", None) or {}).get("ambiguous"):
        return (
            "Nothing was fetched: the question needs more geographic detail, because a place "
            "name matches several places. Name the state and ask again; the candidates are "
            "listed with the warning."
        )
    tried = any(t.get("tool") in {"build_url", "fetch_data"} for t in record.timings)
    if tried and not getattr(record, "geographies", None):  # a which-table answer has no URL
        return (
            "Nothing was fetched because no place was resolved. "
            "Name the place, with its state, and ask again."
        )
    return None


def _stop(record: Any, why: str, fix: str) -> str:
    """The answer for a question that cannot be searched: what is missing, and no URL."""
    record.geo_status = {"legal": False, "detail": why, "nested": True}
    return f"This question is incomplete and cannot be searched: {why}. {fix} and ask again."


async def incomplete(
    record: Any, split: asyncio.Task[GeoIntent | None] | None, geo: BaseTool | None = None
) -> str | None:
    """Check the structured request before table search. A plan with pinned places skips this."""
    if split is None:
        return None
    try:
        found = await asyncio.wait_for(split, SPLIT_WAIT_SECONDS)
    except Exception:  # noqa: BLE001 - report unavailability is a recoverable request failure
        found = None
    if found is None or not found.has_geography_report:
        return "The geography of this request could not be verified. Please try again."
    intent = intent_of(record)
    intent.adopt(found)
    if intent.tables_only:
        return None  # which table holds something is not a search by geography
    if intent.pointing:
        return _stop(
            record, "it is about a place it does not name", "Name the place, with its state,"
        )
    if intent.trend and not intent.years:
        return _stop(
            record,
            "it asks about several years and names none",
            "Name the years, a start year and an end year,",
        )
    reported = [n for n in intent.named if isinstance(n, str)][:MAX_REPORTED]
    units = [lv for n in intent.numbered if (lv := _unit(n)) in _ORDER][:MAX_REPORTED]
    level = level_name(intent.level) or next(iter(units), None)
    need = _NEEDS.get((level or "", False), ())
    if units:  # each number is judged at its own unit's level
        need = tuple(p for p in _ORDER if any(p in _NEEDS.get((lv, True), ()) for lv in units))
    # A place the model names gives the state, with or without it written ("Los Angeles"): the
    # lookup finds it. An entry with a digit is a code, so it must ground itself (a number filed
    # under named is not a place). The county and tract are what the model reports apart.
    words = [p for p in reported if any(c.isalpha() for c in p) and not any(c.isdigit() for c in p)]
    named = [p for p in reported if state_of(p) or fips_state(p) or p in words]
    given = intent.given
    if units and isinstance(given, list):  # a number needs parents the question itself states
        have = {lv for g in given if (lv := level_name(g)) in _ORDER}
    else:
        have = {"state"} if named else set()
    if intent.county_named or "county" in units:
        have.add("county")
    if "tract" in units:
        have.add("tract")
    for part in reported:  # a GEOID in the report carries the hierarchy it encodes (parsing only)
        coded = clauses_from_geoid(part)
        if coded:
            have |= {coded[0], *(clause.split(":")[0] for clause in coded[2].split("+") if clause)}
    missing = [part for part in need if part not in have]
    if not missing:
        said = intent.places or intent.parents or intent.named or level_name(intent.level)
        if (
            intent.answered_places and not said
        ):  # no place and no level: nothing says what is wanted
            return _stop(record, "it names no place", "Name a state, county, city or other place,")
        if isinstance(geo, ResolveGeographyTool):
            return await _check_names(record, geo, intent, named)
        return None
    unit = level if level in units else next(iter(units), None)
    asked = f"a {level} identified by its number" if unit == level else f"every {level}"
    if unit and unit != level:
        asked += f" in a {unit} identified by its number"
    given = [lv for lv in _ORDER if lv in have and lv != unit]  # the unit itself is no parent
    names = f"only the {_join(given)}" if given else "no geography"
    detail = f"{asked} needs {_join(list(need))}; the question names {names}"
    record.geo_status = {"legal": False, "detail": detail, "nested": True}
    return (
        f"This question is incomplete and cannot be searched: {asked} needs "
        f"{_join(list(need))}, and it names {names}. Name the {_join(missing)} and ask again."
    )


async def _check_names(
    record: Any, geo: ResolveGeographyTool, intent: GeoIntent, named: list[str]
) -> str | None:
    """Use the all-geography ACS5 NAME listing before searching for tables."""
    level = level_name(intent.parent_level if intent.parents else intent.level)
    if level not in {None, "county", "place"}:
        return None
    written = {state_of(s) for s in intent.states_named or []}
    for entity in dict.fromkeys((intent.parents or intent.places or named)[:MAX_REPORTED]):
        state = state_of(entity)
        if state and (
            ("," not in entity and level not in {"county", "place"})
            or ("," in entity and state in written)
        ):
            continue
        try:
            _, hit = await geo._arun(places=[entity], level=level, dataset="acs5")
        except (OSError, ValueError, RuntimeError):
            hit = None
        if hit is None or not hit.legal:
            return "The Census geography listing could not be checked. Please try again."
        if hit.ambiguous:
            record.geographies = hit.specs
            record.geo_status = geo_status(hit.model_dump().get)
            return unanswered(record)
    return None


async def _split_parents(
    dispatch: Dispatch, geo: BaseTool | None, record: Any, intent: GeoIntent, acs1: bool
) -> bool:
    """Re-resolve a listing the loop got wrong, with the parents and unit the model reported."""
    geos = list(getattr(record, "geographies", []) or [])
    if not (intent.parents and geo):
        return False
    parents, unit = intent.parents, intent.unit
    built = getattr(getattr(record, "url", None), "dataset", None)  # what the model itself built
    right = [
        g.level == level_name(unit) and built in {None, g.dataset} for g in geos[: len(parents)]
    ]
    want = {s[1] for p in parents if (s := state_of(p))}  # the states the model says it lies in
    inside = want <= {g.codes.get("state") for g in geos}
    asked = level_name(intent.level)
    served = bool(geos) and (asked is None or any(g.level == asked for g in geos))
    stood = len(parents) < 2 and served and any(intent.levels) and not intent.unserved()
    if stood and inside and intent.parent_level in {None, "state"}:
        return False  # the state the loop asked for and got stands over a lone report's listing
    shallow = intent.parent_level not in {None, "state"} and not all(
        " " in g.in_spec for g in geos[: len(parents)]
    )  # a county or place parent needs more than the state in the loop's `in=`
    if _all_wild(geos) and len(parents) <= len(geos) and all(right) and inside and not shallow:
        return False
    before = {name: getattr(record, name) for name in _SNAPSHOT}
    legs = list(intent.legs)
    args: dict[str, Any] = {
        "parents": parents,
        "parent_level": intent.parent_level,
        "level": unit,  # the model's own unit from the split call
    }
    if acs1:
        args["dataset"] = "acs1"
    try:
        await dispatch(geo, {"id": "resolve_geography", "origin": "repair", "args": args}, record)
    except Exception:  # noqa: BLE001 - keep the loop's own resolution
        record.geographies = []
    record.consecutive_failures.pop("resolve_geography", None)
    after = getattr(record, "geo_status", None) or {}
    nested = after.get("nested") is not False  # an unsupported candidate is still what was asked
    chosen = record.geographies[: len(parents)]  # the rest are ambiguity candidates
    if nested and len(chosen) == len(parents) and _all_wild(chosen):
        record.url, record.rows, record.fetch = None, [], None  # never show the old parent's data
        return True
    if not before["geographies"]:  # the loop had nothing to protect: keep what the repair found
        return False  # and why it failed; the normal checks and resolve step still apply
    for name, value in before.items():
        if name != "geo_status" or nested:  # keep why it cannot be nested: it is the warning
            setattr(record, name, value)
    intent.legs = legs
    return False


async def finish_tools(
    dispatch: Dispatch,
    tools: dict[str, BaseTool],
    record: Any,
    split: Awaitable[GeoIntent | None] | None = None,
) -> None:
    """Search, resolve, build, and fetch when the loop stopped without a URL.

    Geography comes only from what the model reported (the loop's own calls and the split call);
    a question the model reported nothing for gets no guessed place.
    """
    question = str(getattr(record, "question", "") or "")
    record.consecutive_failures.clear()
    geo = tools.get("resolve_geography")
    url = getattr(record, "url", None)
    plan = getattr(record, "override", None)
    status0 = getattr(record, "geo_status", None) or {}
    refused = bool(status0.get("refused") or status0.get("ambiguous"))  # never re-guess either
    try:
        found = await asyncio.wait_for(split, SPLIT_WAIT_SECONDS) if split is not None else None
    except TimeoutError:
        found = None
    intent = intent_of(record)
    intent.adopt(found)
    acs1 = intent.dataset == "acs1"  # the model's report; the question's words are never read
    redone = plan is None and await _split_parents(dispatch, geo, record, intent, acs1)
    status = getattr(record, "geo_status", None) or {}
    queries = list(intent.legs)
    places = list(intent.places)
    short = len(places) >= 2 and int(status.get("compare_count", 0) or 0) < len(places)
    redo = redone or short or (len(queries) >= 2 and not status.get("compare"))
    redo = redo or bool(acs1 and url is None)  # a URL the loop built stands; the guard warns
    if plan is not None and plan.geographies:
        redo = False
    if not url or redo:
        search = tools.get("search_tables")
        if search is not None and not record.pool:
            asked = {"question": question, "dataset": "acs1" if acs1 else "acs5"}
            await dispatch(search, {"id": "search_tables", "args": asked}, record)
        if geo is not None and not redone and not refused and (redo or not record.geographies):
            legs = places or queries
            stated = list(intent.levels)
            stated = stated if len(stated) == len(legs) else []  # the model's own, if any
            level = (stated or [intent.level if len(legs) < 2 else None])[0]  # legs differ: none
            args: dict[str, Any] = {"places": legs, "level": level}
            if len(legs) >= 2:
                args["levels"] = stated
            if acs1:
                args["dataset"] = "acs1"
            if legs or level_name(level) == "us":  # nothing reported means nothing to resolve
                await dispatch(
                    geo, {"id": "resolve_geography", "origin": "repair", "args": args}, record
                )
        status = getattr(record, "geo_status", None) or {}
        table = (plan.table_id if plan is not None else "") or (
            str(record.pool[0]["table_id"]) if record.pool else ""
        )
        build = tools.get("build_url")
        if (
            build is not None
            and table
            and record.geographies
            and (not record.url or redo)
            and status.get("nested") is not False
        ):
            args = {"table_id": table}
            if acs1:
                args["dataset"] = "acs1"
            await dispatch(build, {"id": "build_url", "args": args}, record)
    fetch = tools.get("fetch_data")
    fetch_failed = record.fetch is not None and not record.fetch.ok
    if fetch is not None and record.url is not None and (record.fetch is None or fetch_failed):
        await dispatch(fetch, {"id": "fetch_data", "args": {"years": intent.years}}, record)
