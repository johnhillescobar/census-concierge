"""Shared fakes for ask-loop and guard tests.

Not a package — `api/tests/` has no `__init__.py`, so pytest's prepend import mode
puts this directory on `sys.path` and `from ask_fixtures import ...` resolves.
The type checker will not treat `test_*.py` files as importable modules; keep
shared helpers here instead, same pattern as `docs_helpers.py`.
"""

from __future__ import annotations

from typing import Any

from src.ask import ExecutionRecord, _allowed
from src.census_url import CensusURL
from src.contract import (
    AskResponse,
    AskWarning,
    ChartSpec,
    GeoSpec,
    RequestLeg,
    ResultPlan,
    override_years,
)
from src.fetch import FetchDataTool
from src.geo import ResolveGeographyTool
from src.geo_list import STATES
from src.retrieval.metadata import GeoLevel
from src.tools import BuildUrlTool, SearchTablesTool

ENTRIES = [
    GeoLevel("state", "040", (), (), ""),
    GeoLevel("county", "050", ("state",), ("state",), "state"),
    GeoLevel(
        "county",
        "324",
        (
            "state",
            "metropolitan statistical area/micropolitan statistical area (or part)",
            "metropolitan division (or part)",
        ),
        (),
        "",
    ),
    GeoLevel("place", "160", ("state",), ("state",), "state"),
    GeoLevel("tract", "140", ("state", "county"), ("county",), "county"),
    GeoLevel("zip code tabulation area", "860", (), (), ""),
]


def _search(question: str, k: int = 10) -> list[str]:
    q = question.casefold()
    if "bike" in q or "bicycle" in q:
        return ["B08301"][:k]
    if "poverty" in q:
        return ["B17001"][:k]
    if "rent" in q:
        return ["B25064"][:k]
    if "households" in q and "families" in q:
        return ["B19013"][:k]
    if "broadband" in q:
        return ["B28002"][:k]
    if "health insurance" in q:
        return ["B27001"][:k]
    if "cell phone" in q or "mobile phone" in q or "households with a computer" in q:
        return ["B28001"][:k]
    if "income" in q:
        return ["B19013"][:k]
    if "population" in q:
        return ["B01003"][:k]
    return []


def _describe(table_id: str) -> dict[str, object] | None:
    catalog = {
        "B01003": {"title": "Total Population", "universe": "Total population", "members": []},
        "B08301": {
            "title": "Means of Transportation to Work",
            "universe": "Workers 16 years and over",
            "members": [],
        },
        "B19013": {
            "title": "Median Household Income",
            "universe": "Households",
            "members": ["B19013A", "B19013B"],
        },
        "B19013B": {
            "title": "Median Household Income (Black or African American)",
            "universe": "Black or African American householders",
            "members": [],
        },
        "B17001": {
            "title": "Poverty Status in the Past 12 Months",
            "universe": "Population for whom poverty status is determined",
            "members": [],
        },
        "B25064": {
            "title": "Median Gross Rent",
            "universe": "Renter-occupied housing units paying cash rent",
            "members": [],
        },
        "B19113": {
            "title": "Median Family Income",
            "universe": "Families",
            "members": [],
        },
        "B19001": {
            "title": "Household Income",
            "universe": "Households",
            "members": [],
        },
        "B28002": {
            "title": "Internet Subscriptions",
            "universe": "Households",
            "members": [],
        },
        "B28001": {
            "title": "Types of Computers and Internet Subscriptions",
            "universe": "Households",
            "members": [],
        },
        "B28003": {
            "title": "Presence of a Computer and Type of Internet Subscription",
            "universe": "Households",
            "members": [],
        },
        "B28010": {
            "title": "Computers in Household",
            "universe": "Households",
            "members": [],
        },
        "B27001": {
            "title": "Health Insurance Coverage Status by Sex by Age",
            "universe": "Civilian noninstitutionalized population",
            "members": [],
        },
    }
    return catalog.get(table_id)


def _list_geographies(
    level: str,
    in_parts: dict[str, str],
    dataset: str = "acs5",
    vintage: int = 2024,
) -> list[dict[str, str]]:
    counties = [
        {
            "name": "Harris County, Texas",
            "level": "county",
            "for": "county:201",
            "in": "state:48",
            "geoid": "0500000US48201",
            "population": "4731145",
        },
        {
            "name": "Wayne County, North Carolina",
            "level": "county",
            "for": "county:191",
            "in": "state:37",
            "geoid": "0500000US37191",
            "population": "117333",
        },
        {
            "name": "Wayne County, Michigan",
            "level": "county",
            "for": "county:163",
            "in": "state:26",
            "geoid": "0500000US26163",
            "population": "1770644",
        },
        {
            "name": "Harrison County, Texas",
            "level": "county",
            "for": "county:203",
            "in": "state:48",
            "geoid": "0500000US48203",
            "population": "69091",
        },
        {
            "name": "Cook County, Georgia",
            "level": "county",
            "for": "county:075",
            "in": "state:13",
            "geoid": "0500000US13075",
            "population": "17532",
        },
        {
            "name": "Cook County, Illinois",
            "level": "county",
            "for": "county:031",
            "in": "state:17",
            "geoid": "0500000US17031",
            "population": "5182090",
        },
        {
            "name": "Cook County, Minnesota",
            "level": "county",
            "for": "county:031",
            "in": "state:27",
            "geoid": "0500000US27031",
            "population": "5635",
        },
        {
            "name": "Fresno County, California",
            "level": "county",
            "for": "county:019",
            "in": "state:06",
            "geoid": "0500000US06019",
            "population": "1017162",
        },
        {
            "name": "Queens County, New York",
            "level": "county",
            "for": "county:081",
            "in": "state:36",
            "geoid": "0500000US36081",
            "population": "2323052",
        },
    ]
    if level == "place":
        places = [
            {
                "name": "New York city, New York",
                "level": "place",
                "for": "place:3651000",
                "in": "state:36",
                "geoid": "1600000US3651000",
                "population": "8336817",
            },
            {
                "name": "Chicago city, Illinois",
                "level": "place",
                "for": "place:1714000",
                "in": "state:17",
                "geoid": "1600000US1714000",
                "population": "2665039",
            },
            {
                "name": "Los Angeles city, California",
                "level": "place",
                "for": "place:0644000",
                "in": "state:06",
                "geoid": "1600000US0644000",
                "population": "3820914",
            },
            {
                "name": "Albany city, New York",
                "level": "place",
                "for": "place:3601000",
                "in": "state:36",
                "geoid": "1600000US3601000",
                "population": "99224",
            },
            {
                "name": "Austin city, Texas",
                "level": "place",
                "for": "place:4805000",
                "in": "state:48",
                "geoid": "1600000US4805000",
                "population": "974447",
            },
            {
                "name": "Dallas city, Texas",
                "level": "place",
                "for": "place:19000",
                "in": "state:48",
                "geoid": "1600000US4819000",
                "population": "1304379",
            },
            {
                "name": "Lake Dallas city, Texas",
                "level": "place",
                "for": "place:40516",
                "in": "state:48",
                "geoid": "1600000US4840516",
                "population": "6499",
            },
            {
                "name": "Houston city, Texas",
                "level": "place",
                "for": "place:35000",
                "in": "state:48",
                "geoid": "1600000US4835000",
                "population": "2304580",
            },
            {
                "name": "San Antonio city, Texas",
                "level": "place",
                "for": "place:65000",
                "in": "state:48",
                "geoid": "1600000US4865000",
                "population": "1495295",
            },
            {
                "name": "Ann Arbor city, Michigan",
                "level": "place",
                "for": "place:03000",
                "in": "state:26",
                "geoid": "1600000US2603000",
                "population": "122036",
            },
            {
                "name": "Detroit city, Michigan",
                "level": "place",
                "for": "place:22000",
                "in": "state:26",
                "geoid": "1600000US2622000",
                "population": "638530",
            },
            {
                "name": "Detroit city, Oregon",
                "level": "place",
                "for": "place:19100",
                "in": "state:41",
                "geoid": "1600000US4119100",
                "population": "111",
            },
            {
                "name": "Phoenix city, Arizona",
                "level": "place",
                "for": "place:55000",
                "in": "state:04",
                "geoid": "1600000US0455000",
                "population": "1642323",
            },
            {
                "name": "Portland city, Maine",
                "level": "place",
                "for": "place:60545",
                "in": "state:23",
                "geoid": "1600000US2360545",
                "population": "68854",
            },
            {
                "name": "Portland city, Oregon",
                "level": "place",
                "for": "place:59000",
                "in": "state:41",
                "geoid": "1600000US4159000",
                "population": "641165",
            },
            {
                "name": "Springfield CDP, Virginia",
                "level": "place",
                "for": "place:75344",
                "in": "state:51",
                "geoid": "1600000US5175344",
                "population": "31882",
            },
            {
                "name": "Springfield city, Illinois",
                "level": "place",
                "for": "place:72000",
                "in": "state:17",
                "geoid": "1600000US1772000",
                "population": "114394",
            },
            {
                "name": "Springfield city, Missouri",
                "level": "place",
                "for": "place:70000",
                "in": "state:29",
                "geoid": "1600000US2970000",
                "population": "169954",
            },
            {
                "name": "Queens Gate CDP, Pennsylvania",
                "level": "place",
                "for": "place:63116",
                "in": "state:42",
                "geoid": "1600000US4263116",
                "population": "1602",
            },
        ]
        state = in_parts.get("state")
        if state and state != "*":
            return [row for row in places if row["in"] == f"state:{state}"]
        return places
    if level == "zip code tabulation area":
        return [
            {
                "name": "ZCTA5 90210",
                "level": "zip code tabulation area",
                "for": "zip code tabulation area:90210",
                "in": "",
                "geoid": "860Z200US90210",
                "population": "19316",
            },
            {
                "name": "ZCTA5 10001",
                "level": "zip code tabulation area",
                "for": "zip code tabulation area:10001",
                "in": "",
                "geoid": "860Z200US10001",
                "population": "24117",
            },
        ]
    if level != "county":
        return []
    state = in_parts.get("state")
    if state and state != "*":
        return [row for row in counties if row["in"] == f"state:{state}"]
    return counties


def _geo_tool(
    listing: Any = _list_geographies,
    table: list[GeoLevel] | None = None,
    geo_table: Any = None,
) -> ResolveGeographyTool:
    rows = ENTRIES if table is None else table
    return ResolveGeographyTool(
        list_geographies=listing,
        geo_table=geo_table or (lambda dataset, year: rows),
        latest_vintage=lambda dataset: 2024,
        states_named=lambda entry: [
            name for name, _usps, _fips in STATES
        ],  # a report that wrote them all
    )


def _harris(**fields: object) -> GeoSpec:
    payload: dict[str, object] = {
        "level": "county",
        "name": "Harris County, Texas",
        "geoid": "0500000US48201",
        "for_spec": "county:201",
        "in_spec": "state:48",
        "dataset": "acs5",
        "vintage": 2024,
    }
    payload.update(fields)
    return GeoSpec.model_validate(payload)


# A county that no golden question names, with a resolver that knows only it.
DANE = GeoSpec(
    level="county",
    name="Dane County, Wisconsin",
    geoid="0500000US55025",
    for_spec="county:025",
    in_spec="state:55",
    dataset="acs5",
    vintage=2024,
)


def only_dane(
    level: str, in_parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
) -> list[dict[str, str]]:
    row = {
        "name": DANE.name,
        "level": "county",
        "for": DANE.for_spec,
        "in": DANE.in_spec,
        "geoid": DANE.geoid,
        "population": "561504",
    }
    return [row] if level == "county" else []


def _tools(record: ExecutionRecord) -> dict[str, Any]:
    yearly = {
        "B01003": {"universe": "Total population", "variables": ["001E"]},
        "B19013": {"universe": "Households", "variables": ["001E"]},
        "B19013B": {
            "universe": "Black or African American householders",
            "variables": ["001E"],
        },
        "B17001": {
            "universe": "Population for whom poverty status is determined",
            "variables": ["001E", "002E"],
        },
        "B25064": {
            "universe": "Renter-occupied housing units paying cash rent",
            "variables": ["001E"],
        },
        "B19113": {"universe": "Families", "variables": ["001E"]},
        "B19001": {"universe": "Households", "variables": ["001E"]},
        "B28001": {"universe": "Households", "variables": ["001E"]},
        "B27001": {
            "universe": "Civilian noninstitutionalized population",
            "variables": ["001E"],
        },
        "B28002": {"universe": "Households", "variables": ["001E"]},
    }
    facts = {"acs5": {year: yearly for year in range(2016, 2025)}}
    facts["acs1"] = facts["acs5"]

    return {
        "search_tables": SearchTablesTool(search=_search, describe=_describe),
        "resolve_geography": _geo_tool(),
        "build_url": BuildUrlTool(
            allowed_tables=lambda: _allowed(record),
            latest_vintage=lambda dataset: 2024,
            table_facts=lambda dataset, year, table_id: (
                facts.get(dataset, {}).get(year, {}).get(table_id)
            ),
            last_geography=lambda: record.geography,
            allowed_geographies=lambda: {
                (geo.for_spec, geo.in_spec, geo.dataset) for geo in record.geographies
            },
        ),
        "fetch_data": FetchDataTool(
            last_url=lambda: record.url,
            last_geographies=lambda: (
                record.geographies[: int((record.geo_status or {}).get("compare_count") or 2)]
                if (record.geo_status or {}).get("compare")
                else []
            ),
            census_key=lambda: "secret",
            question_years=lambda: override_years(record.override),
            published=lambda dataset: (
                set(range(2016, 2025)) - ({2020} if dataset == "acs1" else set())
            ),
            allow_overlapping_acs5=bool(record.allow_overlapping_acs5),
            http_get=lambda url: (
                200,
                [
                    ["NAME", "B01003_001E", "B01003_001M", "GEO_ID", "state", "county"],
                    ["Harris County, Texas", "4838303", "123", "0500000US48201", "48", "201"],
                ],
            ),
        ),
    }


def populated_response() -> AskResponse:
    geo = GeoSpec(
        level="place",
        name="Detroit city, Michigan",
        geoid="1600000US2622000",
        for_spec="place:22000",
        in_spec="state:26",
        vintage=2023,
    )
    url = str(CensusURL("https://api.census.gov/data/2023/acs/acs5?get=B17001_002E&key=SECRET"))
    return AskResponse(
        answer="a",
        urls=[url],
        requested_years=[2023],
        attempted_years=[2023],
        succeeded_years=[2023],
        failed_years=[],
        omitted_years=[],
        omission_reasons=[],
        legs=[RequestLeg(year=2023, url=url, ok=True, status_code=200, detail="")],
        rows=[
            {"GEO_ID": "1600000US2622000", "B17001_002E": "1"},
            {"GEO_ID": "1600000US2622001", "B17001_002E": "2"},
        ],
        moe=[
            {"GEO_ID": "1600000US2622000", "B17001_002M": "5"},
            {"GEO_ID": "1600000US2622001", "B17001_002M": "6"},
        ],
        geoid="1600000US2622000",
        universe="Population for whom poverty status is determined",
        table_id="B17001",
        alternatives=[],
        comparisons=[],
        warnings=[AskWarning(code="ambiguous_place", detail="d", candidates=[geo])],
        plan=ResultPlan(
            table_id="B17001",
            variables=["B17001_002E"],
            years=[2023],
            requested_years=[2023],
            geographies=[geo],
        ),
        chart=ChartSpec(type="bar", x="geography", y="estimate", title="Poverty"),
    )
