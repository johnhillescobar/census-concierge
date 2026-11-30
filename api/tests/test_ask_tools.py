"""Four ask tools: search, geography legality, URL construction, fetch.

No live Census or model. Fakes vary by input — a stub that always returns
B01003 would hide a broken search, which is the predecessor's failure.
"""

from __future__ import annotations

import gzip
import json
import os
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from ask_fixtures import ENTRIES, _describe, _geo_tool, _harris, _list_geographies, _search
from pydantic import ValidationError
from src import fetch
from src.ask import ExecutionRecord, dispatch
from src.census_url import CensusURL
from src.contract import GeoSpec, clause_codes
from src.fetch import FetchDataTool
from src.geo import (
    filter_rows,
    find_state,
    legal_predicate,
    named_rows,
    nests_in,
    place_token,
    rank_matches,
    split_comparison,
)
from src.geo_list import list_census_names
from src.retrieval.metadata import GeoLevel, geo_entries, geo_levels
from src.tools import (
    GET_LIMIT,
    MAX_ESTIMATES,
    BuildUrlTool,
    ResolveGeographyInput,
    SearchTablesTool,
    pair_margins,
)


@pytest.fixture
def search_tool() -> SearchTablesTool:
    return SearchTablesTool(search=_search, describe=_describe)


async def test_different_questions_reach_different_tables(search_tool: SearchTablesTool) -> None:
    bike = await search_tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "bike to work"},
            "id": "c1",
        }
    )
    net = await search_tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "worst broadband access"},
            "id": "c2",
        }
    )
    assert bike.artifact.hits[0]["table_id"] == "B08301"
    assert net.artifact.hits[0]["table_id"] == "B28002"
    assert bike.artifact.hits[0]["table_id"] != net.artifact.hits[0]["table_id"]


async def test_search_carries_universe_and_family_members(search_tool: SearchTablesTool) -> None:
    message = await search_tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "median household income", "k": 10},
            "id": "c1",
        }
    )
    hit = message.artifact.hits[0]
    assert hit["table_id"] == "B19013"
    assert hit["universe"] == "Households"
    assert hit["members"] == ["B19013A", "B19013B"]
    assert [h["table_id"] for h in message.artifact.hits] == ["B19013"]
    assert "Median Household Income" in message.content


async def test_unknown_vocabulary_does_not_invent_a_table(search_tool: SearchTablesTool) -> None:
    message = await search_tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "zzzz nonexistent vocabulary"},
            "id": "c1",
        }
    )
    assert message.artifact.hits == []


def _pool_search(question: str, k: int = 10) -> list[str]:
    del question
    return ["B27010", "B27001"][:k]


async def test_selector_pick_is_first_hit() -> None:
    tool = SearchTablesTool(
        search=_pool_search,
        describe=_describe,
        select=lambda question, hits: "B27001",
    )
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "health insurance by age"},
            "id": "c1",
        }
    )
    ids = [hit["table_id"] for hit in message.artifact.hits]
    assert ids[0] == "B27001"
    assert ids == ["B27001", "B27010"]
    assert "B27001" in message.content
    assert "B27010" not in message.content


async def test_empty_search_does_not_call_selector() -> None:
    def boom(question: str, hits: list[dict[str, object]]) -> str:
        raise AssertionError(f"selector called: {question!r} {hits!r}")

    tool = SearchTablesTool(search=_search, describe=_describe, select=boom)
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "zzzz nonexistent vocabulary"},
            "id": "c1",
        }
    )
    assert message.artifact.hits == []


async def test_same_question_does_not_reselect() -> None:
    calls: list[str] = []

    def select(question: str, hits: list[dict[str, object]]) -> str:
        del hits
        calls.append(question)
        return "B27001"

    tool = SearchTablesTool(search=_pool_search, describe=_describe, select=select)
    payload = {
        "type": "tool_call",
        "name": "search_tables",
        "args": {"question": "health insurance by age"},
        "id": "c1",
    }
    first = await tool.ainvoke(payload)
    second = await tool.ainvoke({**payload, "id": "c2"})
    assert calls == ["health insurance by age"]
    assert [hit["table_id"] for hit in first.artifact.hits][0] == "B27001"
    assert [hit["table_id"] for hit in second.artifact.hits][0] == "B27001"


async def test_selector_reads_the_deep_pool_and_the_answer_stays_ten_wide() -> None:
    ranked = [f"B{90000 + n}" for n in range(1, 41)]
    seen: list[list[str]] = []

    def select(_question: str, hits: list[dict[str, object]]) -> str:
        seen.append([str(hit["table_id"]) for hit in hits])
        return ranked[26]

    tool = SearchTablesTool(
        search=lambda _question, k=10: ranked[:k], describe=_describe, select=select
    )
    result = await tool.ainvoke(
        {"type": "tool_call", "name": "search_tables", "args": {"question": "x"}, "id": "c1"}
    )
    shown = [hit["table_id"] for hit in result.artifact.hits]
    assert seen == [ranked[:30]]
    assert shown == [ranked[26], *ranked[:9]]


async def test_a_shallow_search_does_not_fix_the_pick_for_a_deeper_one() -> None:
    ranked = [f"B{90000 + n}" for n in range(1, 31)]
    reads: list[int] = []

    def select(_question: str, hits: list[dict[str, object]]) -> str:
        reads.append(len(hits))
        return str(hits[-1]["table_id"])

    tool = SearchTablesTool(
        search=lambda _question, k=10: ranked[:k], describe=_describe, select=select
    )
    for call, k in (("c1", 5), ("c2", 30)):
        result = await tool.ainvoke(
            {
                "type": "tool_call",
                "name": "search_tables",
                "args": {"question": "x", "k": k},
                "id": call,
            }
        )
    assert reads == [5, 30]
    assert result.artifact.hits[0]["table_id"] == ranked[-1]


async def test_search_uses_the_topic_and_the_selector_still_reads_the_question() -> None:
    queries: list[str] = []
    read: list[str] = []

    def search(query: str, k: int = 10) -> list[str]:
        queries.append(query)
        return ["B01003", "B08301"][:k]

    def select(question: str, _hits: list[dict[str, object]]) -> str:
        read.append(question)
        return "B08301"

    tool = SearchTablesTool(search=search, describe=_describe, select=select)
    asked = "How many people live here in 2023 from the 1-year ACS"
    for call, args in (
        ("c1", {"question": asked, "topic": "population"}),
        ("c2", {"question": asked}),
        ("c3", {"question": asked, "topic": "  "}),
        ("c4", {"question": asked, "topic": "total population"}),
        ("c5", {"question": asked, "topic": None}),
        ("c6", {"question": asked, "topic": "p" * 500}),
    ):
        await tool.ainvoke({"type": "tool_call", "name": "search_tables", "args": args, "id": call})
    assert queries == ["population", asked, asked, "total population", asked, "p" * 200]
    assert read == [asked] * 4  # blank and null topics share the question-only pick


async def test_the_selector_never_sees_a_table_the_vintage_does_not_publish() -> None:
    published = {("acs5", "B25064"), ("acs5", "B19013B"), ("acs1", "B17001")}
    asked: list[int] = []
    read: list[list[str]] = []

    def search(_query: str, k: int = 10) -> list[str]:
        asked.append(k)
        return ["B17001", "B19013", "B25064", "B01003"][:k]

    def select(_question: str, hits: list[dict[str, object]]) -> str:
        read.append([str(hit["table_id"]) for hit in hits])
        return str(hits[-1]["table_id"])

    tool = SearchTablesTool(
        search=search,
        describe=_describe,
        select=select,
        published=lambda dataset, table_id: (dataset, table_id) in published,
    )
    results = {}
    for call, args in (
        ("c1", {"question": "x"}),
        ("c2", {"question": "x", "dataset": "acs1"}),
        ("c3", {"question": "x", "k": 1}),
    ):
        out = await tool.ainvoke(
            {"type": "tool_call", "name": "search_tables", "args": args, "id": call}
        )
        results[call] = [hit["table_id"] for hit in out.artifact.hits]
    assert results == {"c1": ["B25064", "B19013"], "c2": ["B17001"], "c3": ["B19013"]}
    assert read == [["B19013", "B25064"]]
    assert asked == [50, 50, 21]


@pytest.mark.parametrize(
    "question",
    [
        "poverty in Fresno County",
        "median gross rent in Austin",
        "Number of cell phones in Denver since 2017",
        "how did the poverty of attention change after the merger",
    ],
)
async def test_search_never_adds_a_table_the_index_did_not_return(question: str) -> None:
    tool = SearchTablesTool(
        search=lambda _question, k=10: ["B01003", "B08301"][:k],
        describe=_describe,
        select=lambda _question, _hits: "B08301",
    )
    result = await tool.ainvoke(
        {"type": "tool_call", "name": "search_tables", "args": {"question": question}, "id": "c1"}
    )
    assert [hit["table_id"] for hit in result.artifact.hits] == ["B08301", "B01003"]


async def test_broadband_is_not_pinned_to_b28001(search_tool: SearchTablesTool) -> None:
    message = await search_tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "worst broadband access"},
            "id": "c1",
        }
    )
    assert message.artifact.hits[0]["table_id"] == "B28002"


async def test_unknown_selector_id_keeps_retrieval_order() -> None:
    tool = SearchTablesTool(
        search=_pool_search,
        describe=_describe,
        select=lambda question, hits: "B99999",
    )
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "search_tables",
            "args": {"question": "health insurance by age"},
            "id": "c1",
        }
    )
    assert [hit["table_id"] for hit in message.artifact.hits] == ["B27010", "B27001"]


def test_county_in_state_uses_summary_level_050_not_last_wins() -> None:
    chosen = legal_predicate("county", frozenset({"state"}), wildcard=True, entries=ENTRIES)
    assert chosen is not None
    assert chosen.code == "050"
    last_wins = next(entry for entry in ENTRIES if entry.code == "324")
    assert last_wins.name == "county"
    assert chosen != last_wins


def test_place_wildcard_does_not_accept_an_extra_county_parent() -> None:
    chosen = legal_predicate(
        "place", frozenset({"state", "county"}), wildcard=True, entries=ENTRIES
    )
    assert chosen is None


def test_zcta_nested_in_county_is_not_legal() -> None:
    assert (
        legal_predicate(
            "zip code tabulation area",
            frozenset({"county"}),
            wildcard=True,
            entries=ENTRIES,
        )
        is None
    )


async def test_year_question_with_no_place_resolves_to_the_united_states() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "How has the share of households with a computer changed since 2013?",
            },
            "id": "c1",
        }
    )
    assert message.artifact.legal is True
    assert [spec.for_spec for spec in message.artifact.specs] == ["us:1"]
    overlap = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "Compare median household income between 2015-2019 and 2018-2022",
            },
            "id": "c2",
        }
    )
    assert [spec.for_spec for spec in overlap.artifact.specs] == ["us:1"]


async def test_named_place_with_a_year_is_not_replaced_by_the_united_states() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Number of cell phones in Denver since 2017"},
            "id": "c1",
        }
    )
    assert [spec.for_spec for spec in message.artifact.specs] != ["us:1"]


async def test_all_zctas_in_a_county_is_rejected_not_rewritten() -> None:
    # Without the county parent in the legality check this becomes a national
    # zcta:* wildcard — a silent substitution the Census API would 400.
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all zctas in Harris County"},
            "id": "c1",
        }
    )
    assert message.artifact.legal is False
    assert message.artifact.wildcard is True
    assert message.artifact.nested is False
    assert message.artifact.specs == []


def test_tract_nests_in_county_not_place() -> None:
    assert nests_in("tract", "county", ENTRIES)
    assert not nests_in("tract", "place", ENTRIES)
    assert not nests_in("zip code tabulation area", "county", ENTRIES)
    assert not nests_in("zip code tabulation area", "place", ENTRIES)


@pytest.mark.parametrize(
    "query",
    [
        "Median household income for ZCTA 90210",
        "population above 10000 for ZCTA 90210",
    ],
)
async def test_named_zcta_resolves_without_a_parent(query: str) -> None:
    called: list[object] = []

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        called.append((level, parts, dataset, vintage))
        return _list_geographies(level, parts)

    tool = _geo_tool(listing)
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    spec = message.artifact.specs[0]
    assert message.artifact.legal is True
    assert message.artifact.nested is True
    assert spec.for_spec == "zip code tabulation area:90210"
    assert spec.in_spec == ""
    assert spec.name == "ZCTA5 90210"
    assert called == []


async def test_acs1_zcta_is_rejected_before_listing() -> None:
    called: list[str] = []

    def table(dataset: str, year: int) -> list[GeoLevel]:
        _ = year
        if dataset == "acs1":
            return [GeoLevel("state", "040", (), (), "")]
        return ENTRIES

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        _ = level, parts, vintage
        called.append(dataset)
        return []

    tool = _geo_tool(listing, geo_table=table)
    query = "Median household income for ZCTA 90210"
    acs1 = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query, "dataset": "acs1"},
            "id": "c1",
        }
    )
    acs5 = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query, "dataset": "acs5"},
            "id": "c2",
        }
    )
    assert acs1.artifact.legal is False
    assert acs1.artifact.specs == []
    assert acs5.artifact.legal is True
    assert acs5.artifact.specs[0].for_spec == "zip code tabulation area:90210"
    assert acs5.artifact.specs[0].in_spec == ""
    assert called == []


@pytest.mark.parametrize(
    "query",
    [
        "the part of ZIP 80202 inside Denver",
        "ZCTA 80202 inside Denver",
        "ZIP 80202 inside Denver",
        "the part of ZIP 80202 in Denver",
        "ZCTA 80202 in Denver",
        "ZIP 80202 in Denver",
    ],
)
async def test_named_zcta_inside_a_place_is_not_nested(query: str) -> None:
    called: list[object] = []

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        called.append((level, parts, dataset, vintage))
        return _list_geographies(level, parts)

    tool = _geo_tool(listing)
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    assert message.artifact.legal is False
    assert message.artifact.nested is False
    assert message.artifact.specs == []
    assert called == []


@pytest.mark.parametrize(
    "query",
    ["ZCTA 90210 Oregon", "Median household income for ZCTA 90210 in Oregon"],
)
async def test_named_zcta_with_a_state_is_not_nested(query: str) -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    assert message.artifact.legal is False
    assert message.artifact.nested is False
    assert message.artifact.specs == []


def test_harris_does_not_match_harrison() -> None:
    rows = _list_geographies("county", {"state": "48"})
    hits = filter_rows("harris", rows)
    assert [row["for"] for row in hits] == ["county:201"]


def test_leading_token_does_not_match_a_longer_name() -> None:
    rows = [
        {
            "name": "Queens Gate CDP, Pennsylvania",
            "level": "place",
            "for": "place:63116",
            "geoid": "1600000US4263116",
        },
        {
            "name": "Queens County, New York",
            "level": "county",
            "for": "county:081",
            "in": "state:36",
            "geoid": "0500000US36081",
        },
        {
            "name": "West Springfield Town city, Massachusetts",
            "level": "place",
            "for": "place:77890",
            "geoid": "1600000US2577890",
        },
    ]
    assert [row["for"] for row in filter_rows("queens", rows)] == ["county:081"]
    assert [row["for"] for row in filter_rows("springfield", rows)] == ["place:77890"]


def test_unpublished_region_does_not_match_a_valley_county() -> None:
    rows = [
        {
            "name": "Naugatuck Valley Planning Region, Connecticut",
            "level": "county",
            "for": "county:140",
            "in": "state:09",
            "geoid": "0500000US09140",
            "population": "454969",
        },
        {
            "name": "Valley County, Idaho",
            "level": "county",
            "for": "county:085",
            "in": "state:16",
            "geoid": "0500000US16085",
            "population": "11746",
        },
        {
            "name": "Harris County, Texas",
            "level": "county",
            "for": "county:201",
            "in": "state:48",
            "geoid": "0500000US48201",
            "population": "4731145",
        },
    ]
    assert named_rows("silicon valley", rows) == []
    assert [row["for"] for row in named_rows("harris", rows)] == ["county:201"]


def test_duplicate_names_rank_by_class_then_population() -> None:
    rows = [
        {
            "name": "Riverton CDP, Wyoming",
            "level": "place",
            "for": "place:2",
            "in": "state:56",
            "geoid": "1600000US5600002",
            "population": "999999",
        },
        {
            "name": "Riverton town, Wyoming",
            "level": "place",
            "for": "place:3",
            "in": "state:56",
            "geoid": "1600000US5600003",
            "population": "500000",
        },
        {
            "name": "Riverton city, Wyoming",
            "level": "place",
            "for": "place:1",
            "in": "state:56",
            "geoid": "1600000US5600001",
            "population": "100",
        },
    ]
    assert [row["for"] for row in rank_matches(rows)] == ["place:1", "place:3", "place:2"]


def test_missing_population_sorts_last_then_geoid() -> None:
    rows = [
        {
            "name": "Alpha city, X",
            "level": "place",
            "for": "place:1",
            "geoid": "z",
            "population": "nope",
        },
        {
            "name": "Beta city, X",
            "level": "place",
            "for": "place:2",
            "geoid": "m",
            "population": "10",
        },
        {
            "name": "Gamma city, X",
            "level": "place",
            "for": "place:3",
            "geoid": "a",
            "population": "10",
        },
    ]
    assert [row["for"] for row in rank_matches(rows)] == ["place:3", "place:2", "place:1"]


def test_county_rank_ignores_place_class() -> None:
    rows = [
        {
            "name": "Cook County, Georgia",
            "level": "county",
            "for": "county:075",
            "geoid": "0500000US13075",
            "population": "17532",
        },
        {
            "name": "Cook County, Illinois",
            "level": "county",
            "for": "county:031",
            "geoid": "0500000US17031",
            "population": "5182090",
        },
    ]
    assert rank_matches(rows)[0]["for"] == "county:031"


@pytest.mark.parametrize(
    "query",
    ["all counties in Washington state", "all counties in the state of Washington"],
)
async def test_state_descriptor_is_still_a_county_wildcard(query: str) -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.wildcard is True
    assert artifact.legal is True
    spec = artifact.specs[0]
    assert spec.for_spec == "county:*"
    assert spec.in_spec == "state:53"


async def test_all_places_in_oregon_is_a_state_wildcard() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all places in Oregon"},
            "id": "c1",
        }
    )
    spec = message.artifact.specs[0]
    assert message.artifact.legal is True
    assert spec.for_spec == "place:*"
    assert spec.in_spec == "state:41"


async def test_all_places_in_washington_state_is_a_state_wildcard() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all places in Washington state"},
            "id": "c1",
        }
    )
    spec = message.artifact.specs[0]
    assert message.artifact.legal is True
    assert spec.for_spec == "place:*"
    assert spec.in_spec == "state:53"


@pytest.mark.parametrize("query", ["all ZCTAs in Oregon", "ZCTAs within Oregon"])
async def test_zctas_in_a_state_are_not_nested(query: str) -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    assert message.artifact.legal is False
    assert message.artifact.nested is False
    assert message.artifact.specs == []


async def test_all_counties_in_oregon_is_one_wildcard_request() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all counties in Oregon"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.wildcard is True
    assert artifact.legal is True
    spec = artifact.specs[0]
    assert spec.level == "county"
    assert spec.name == "all counties in Oregon"
    assert spec.for_spec == "county:*"
    assert spec.in_spec == "state:41"
    assert spec.geoid == ""
    assert spec.codes == {"county": "*", "state": "41"}
    assert spec.dataset == "acs5"
    assert spec.vintage == 2024


async def test_tracts_in_wayne_county_are_one_wildcard_not_a_listing() -> None:
    called: list[tuple[str, dict[str, str]]] = []

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        _ = dataset, vintage
        called.append((level, dict(parts)))
        return _list_geographies(level, parts)

    tool = _geo_tool(listing)
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "All tracts in Wayne County, Michigan"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.legal is True
    assert artifact.wildcard is True
    assert artifact.compare is False
    assert len(artifact.specs) == 1
    spec = artifact.specs[0]
    assert spec.for_spec == "tract:*"
    assert spec.in_spec == "state:26 county:163"
    assert spec.codes == {"tract": "*", "state": "26", "county": "163"}
    assert [level for level, _parts in called] == ["county"]
    assert called[0][1] == {"state": "26"}


async def test_tracts_in_wayne_without_a_state_pick_michigan() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "every tract in Wayne County"},
            "id": "c1",
        }
    )
    spec = message.artifact.specs[0]
    assert message.artifact.legal is True
    assert spec.for_spec == "tract:*"
    assert spec.in_spec == "state:26 county:163"
    assert [row.name for row in message.artifact.specs[1:]] == ["Wayne County, North Carolina"]


async def test_all_tracts_in_michigan_stay_illegal() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all tracts in Michigan"},
            "id": "c1",
        }
    )
    assert message.artifact.legal is False
    assert [row.for_spec for row in message.artifact.specs] == ["tract:*"]
    assert message.artifact.specs[0].in_spec == "state:26"


async def test_multi_state_wildcard_resolves_every_named_parent() -> None:
    """CC-101: "all counties in Texas and Louisiana" used to silently collapse
    to Louisiana only (find_state's last-match tie-break). Both parents must
    come back as their own leg."""
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "all counties in Texas and Louisiana",
                "parents": ["Texas", "Louisiana"],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.legal is True
    assert artifact.compare is True
    assert artifact.compare_count == 2
    assert [(row.for_spec, row.in_spec) for row in artifact.specs[:2]] == [
        ("county:*", "state:48"),
        ("county:*", "state:22"),
    ]


async def test_three_state_wildcard_resolves_every_named_parent() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "all counties in Texas, Louisiana, and Oklahoma",
                "parents": ["Texas", "Louisiana", "Oklahoma"],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.legal is True
    assert artifact.compare_count == 3
    assert [row.in_spec for row in artifact.specs[:3]] == ["state:48", "state:22", "state:40"]


async def test_counties_within_two_states_also_resolves_both() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "counties within Texas and Louisiana",
                "parents": ["Texas", "Louisiana"],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.legal is True
    assert [row.in_spec for row in artifact.specs[:2]] == ["state:48", "state:22"]


async def test_multi_state_wildcard_fails_explicitly_not_silently() -> None:
    """One bad parent name must not make the good one silently stand in for
    it -- an explicit failure naming only the parent that actually failed."""
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "all counties in Texas and Atlantis",
                "parents": ["Texas", "Atlantis"],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.legal is False
    assert artifact.specs == []
    assert "Atlantis" in artifact.detail
    assert "Texas" not in artifact.detail


async def test_wildcard_blank_parent_fails_explicitly_not_via_old_collapse() -> None:
    """A blank parent name must not drop out of the 2+ count and reroute
    through the single-query path, which would silently collapse to one state."""
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "all counties in Texas and Louisiana",
                "parents": ["Texas", ""],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.legal is False
    assert artifact.specs == []
    assert "(blank)" in artifact.detail
    assert "Texas" not in artifact.detail


async def test_single_parent_wildcard_is_unaffected_by_the_parents_field() -> None:
    """CC-73 regression guard: a single-state wildcard must resolve exactly
    as before even when the model also populates `parents` with one entry."""
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all counties in Oregon", "parents": ["Oregon"]},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.compare is False
    assert artifact.specs[0].for_spec == "county:*"
    assert artifact.specs[0].in_spec == "state:41"


async def test_versus_query_ignores_a_mistaken_parents_field() -> None:
    """AC14: a genuine comparison must never be routed into wildcard-parent
    handling, even if `parents` is (wrongly) populated alongside it."""
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "Austin versus Dallas",
                "parents": ["Texas", "Louisiana"],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.compare is True
    assert artifact.wildcard is False
    assert artifact.specs[0].for_spec == "place:4805000"
    assert artifact.specs[1].for_spec == "place:19000"


async def test_wildcard_parents_win_over_a_stale_places_field() -> None:
    """AC14: a wildcard-phrased query with 2+ `parents` must never fall into
    the `sides = legs if len(legs) >= 2 ...` comparison branch, even if
    `places` is also (wrongly) populated."""
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "level": None,
                "query": "all counties in Texas and Louisiana",
                "places": ["Chicago, IL", "Los Angeles, CA"],
                "parents": ["Texas", "Louisiana"],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.compare is True
    assert [row.for_spec for row in artifact.specs[:2]] == ["county:*", "county:*"]
    assert [row.in_spec for row in artifact.specs[:2]] == ["state:48", "state:22"]


@pytest.mark.parametrize(
    "query",
    [
        "Median gross rent in Austin versus the Texas average",
        "Compare median gross rent in Austin to the Texas average",
        "Austin compared to the Texas average",
        "Austin vs the Texas average",
    ],
)
async def test_versus_emits_austin_then_texas_as_comparison_legs(query: str) -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.legal is True
    assert artifact.compare is True
    assert artifact.wildcard is False
    assert [row.level for row in artifact.specs] == ["place", "state"]
    assert artifact.specs[0].for_spec == "place:4805000"
    assert artifact.specs[0].in_spec == "state:48"
    assert artifact.specs[1].for_spec == "state:48"
    assert artifact.specs[1].in_spec == ""


async def test_versus_splits_even_when_level_is_passed() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {
                "query": "Compare median gross rent in Austin to the Texas average",
                "level": None,
                "levels": ["place", "state"],
            },
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.compare is True
    assert [row.level for row in artifact.specs] == ["place", "state"]


async def test_springfield_versus_texas_keeps_place_alternatives() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Springfield versus the Texas average"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.compare is True
    assert artifact.specs[0].for_spec == "place:70000"
    assert artifact.specs[1].for_spec == "state:48"
    assert {row.in_spec for row in artifact.specs[2:]} == {"state:17", "state:51"}


async def test_tenure_versus_still_resolves_the_place() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Renter versus owner households in Springfield"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.compare is False
    assert artifact.legal is True
    assert artifact.specs[0].name == "Springfield city, Missouri"


async def test_compared_to_a_year_still_resolves_the_place() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "population of Austin compared to 2017"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.compare is False
    assert artifact.legal is True
    assert artifact.specs[0].for_spec == "place:4805000"


async def test_springfield_alternatives_are_not_comparison_legs() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Population of Springfield"},
            "id": "c1",
        }
    )
    assert message.artifact.compare is False
    assert len(message.artifact.specs) == 3


async def test_cook_county_selects_illinois_and_keeps_every_match() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Cook County"},
            "id": "c1",
        }
    )
    specs = message.artifact.specs
    assert [row.in_spec for row in specs] == ["state:17", "state:13", "state:27"]
    assert len(specs) == 3
    assert "selected county:031 state:17" in message.content
    assert "2 alternatives" in message.content
    assert "state:13" not in message.content


async def test_queens_resolves_as_the_county_not_the_gate_cdp() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Queens"},
            "id": "c1",
        }
    )
    specs = message.artifact.specs
    assert [row.for_spec for row in specs] == ["county:081"]
    assert specs[0].in_spec == "state:36"
    assert specs[0].geoid == "0500000US36081"
    assert specs[0].dataset == "acs5"
    assert specs[0].vintage == 2024
    assert "alternatives" not in message.content


async def test_named_city_does_not_fall_back_to_the_county() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Harris city, Texas"},
            "id": "c1",
        }
    )
    assert message.artifact.specs == []
    assert "no place matched" in message.artifact.detail


async def test_portland_selects_oregon_over_maine() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "bike to work in Portland"},
            "id": "c1",
        }
    )
    specs = message.artifact.specs
    assert specs[0].in_spec == "state:41"
    assert {row.in_spec for row in specs} == {"state:41", "state:23"}
    assert "alternatives" in message.content


async def test_springfield_selects_missouri_and_keeps_every_match() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Population of Springfield"},
            "id": "c1",
        }
    )
    specs = message.artifact.specs
    assert specs[0].in_spec == "state:29"
    assert {row.name for row in specs} == {
        "Springfield city, Missouri",
        "Springfield city, Illinois",
        "Springfield CDP, Virginia",
    }
    assert "alternatives" in message.content
    assert "Springfield city, Illinois" not in message.content


async def test_state_qualified_place_stays_exact() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Portland, Maine"},
            "id": "c1",
        }
    )
    assert [row.in_spec for row in message.artifact.specs] == ["state:23"]
    assert "alternatives" not in message.content


@pytest.mark.parametrize(
    "query",
    [
        "Harris County, Texas",
        "population of Harris County, Texas",
        "what is harris county",
        "what is harris county, texas",
    ],
)
async def test_harris_county_texas_resolves_to_codes(query: str) -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    assert [row.for_spec for row in message.artifact.specs] == ["county:201"]
    assert message.artifact.specs[0].in_spec == "state:48"


async def test_informal_region_counties_do_not_become_a_valley_county() -> None:
    extra = [
        {
            "name": "Naugatuck Valley Planning Region, Connecticut",
            "level": "county",
            "for": "county:140",
            "in": "state:09",
            "geoid": "0500000US09140",
            "population": "454969",
        },
        {
            "name": "Valley County, Idaho",
            "level": "county",
            "for": "county:085",
            "in": "state:16",
            "geoid": "0500000US16085",
            "population": "11746",
        },
    ]

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        rows = _list_geographies(level, parts, dataset, vintage)
        return [*rows, *extra] if level == "county" else rows

    query = "Occupation breakdown for workers in Silicon Valley counties"
    assert place_token(query, None) == "silicon valley"
    assert named_rows("silicon valley", extra) == []
    tool = _geo_tool(listing)
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    assert message.artifact.specs == []
    assert "county:140" not in message.content


def test_pair_margins_adds_m_beside_every_e() -> None:
    assert pair_margins(["B01003_001E"]) == ["B01003_001E", "B01003_001M"]
    assert pair_margins(["B01003_001E", "B01003_001M"]) == ["B01003_001E", "B01003_001M"]


def _url_tool() -> BuildUrlTool:
    facts = {
        "acs5": {
            2024: {
                "B01003": {"universe": "Total population", "variables": ["001E"]},
                "B19013A": {"universe": "Households", "variables": ["001E"]},
            }
        }
    }
    allowed = {"B01003", "B19013", "B19013A"}
    return BuildUrlTool(
        allowed_tables=lambda: allowed,
        allowed_geographies=lambda: {("county:201", "state:48", "acs5")},
        latest_vintage=lambda dataset: 2024,
        table_facts=lambda dataset, year, table_id: (
            facts.get(dataset, {}).get(year, {}).get(table_id)
        ),
        last_geography=lambda: _harris(),
    )


async def test_build_url_pairs_margins_and_redacts_the_key() -> None:
    message = await _url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B01003", "variables": ["B01003_001E"]},
            "id": "c1",
        }
    )
    url = message.artifact.url
    assert "B01003_001E" in url
    assert "B01003_001M" in url
    assert "for=county:201" in url or "for=county%3A201" in url
    assert "in=state:48" in url or "in=state%3A48" in url
    assert "key=" not in url
    assert message.artifact.ok is True


async def test_build_url_rejects_a_table_outside_the_pool() -> None:
    message = await _url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B99999"},
            "id": "c1",
        }
    )
    assert message.artifact.ok is False
    assert message.artifact.url == ""
    assert "not in the search pool" in message.artifact.detail


async def test_build_url_accepts_a_recorded_family_member() -> None:
    message = await _url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B19013A"},
            "id": "c1",
        }
    )
    assert message.artifact.ok is True
    assert message.artifact.table_id == "B19013A"
    assert message.artifact.universe == "Households"


async def test_build_url_rejects_a_geography_that_was_not_resolved() -> None:
    message = await _url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B01003", "for_spec": "county:999", "in_spec": "state:48"},
            "id": "c1",
        }
    )
    assert message.artifact.ok is False
    assert message.artifact.url == ""


async def test_build_url_rejects_geography_resolved_for_a_different_dataset() -> None:
    facts = {
        "acs5": {2024: {"B01003": {"universe": "Total population", "variables": ["001E"]}}},
        "acs1": {2024: {"B01003": {"universe": "Total population", "variables": ["001E"]}}},
    }
    tool = BuildUrlTool(
        allowed_tables=lambda: {"B01003"},
        allowed_geographies=lambda: {("county:201", "state:48", "acs5")},
        latest_vintage=lambda dataset: 2024,
        table_facts=lambda dataset, year, table_id: (
            facts.get(dataset, {}).get(year, {}).get(table_id)
        ),
        last_geography=lambda: _harris(),
    )
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {
                "table_id": "B01003",
                "dataset": "acs1",
                "for_spec": "county:201",
                "in_spec": "state:48",
            },
            "id": "c1",
        }
    )
    assert message.artifact.ok is False
    assert message.artifact.url == ""


async def test_empty_in_spec_does_not_drop_the_resolved_parent() -> None:
    message = await _url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B01003", "in_spec": ""},
            "id": "c1",
        }
    )
    assert message.artifact.ok is True
    assert "in=state:48" in message.artifact.url


async def test_fetch_keeps_the_url_when_census_returns_400() -> None:
    built = CensusURL("https://api.census.gov/data/2024/acs/acs5?get=NAME&for=county:*&in=state:41")

    def http_get(url: str) -> tuple[int, str]:
        assert "key=secret" in url
        return 400, "error: unknown/unsupported geography hierarchy"

    tool = FetchDataTool(last_url=lambda: built, census_key=lambda: "secret", http_get=http_get)
    message = await tool.ainvoke(
        {"type": "tool_call", "name": "fetch_data", "args": {}, "id": "c1"}
    )
    assert message.artifact.ok is False
    assert message.artifact.status_code == 400
    assert "key=" not in message.artifact.url
    assert "2024/acs/acs5" in message.artifact.url
    assert str(built) == message.artifact.url


async def test_fetch_error_detail_does_not_carry_the_census_key() -> None:
    import httpx

    built = CensusURL("https://api.census.gov/data/2024/acs/acs5?get=NAME&for=state:11")

    def http_get(url: str) -> tuple[int, str]:
        raise httpx.HTTPError(f"connect failed for {url}")

    tool = FetchDataTool(last_url=lambda: built, census_key=lambda: "secret", http_get=http_get)
    message = await tool.ainvoke(
        {"type": "tool_call", "name": "fetch_data", "args": {}, "id": "c1"}
    )
    assert message.artifact.ok is False
    assert "secret" not in message.artifact.detail
    assert "key=secret" not in message.content
    assert "key=" not in message.artifact.url


async def test_fetch_without_a_built_url_does_not_invent_one() -> None:
    tool = FetchDataTool(last_url=lambda: None, census_key=lambda: "secret")
    message = await tool.ainvoke(
        {"type": "tool_call", "name": "fetch_data", "args": {}, "id": "c1"}
    )
    assert message.artifact.ok is False
    assert message.artifact.url == ""
    assert message.artifact.rows == []


def test_census_url_reattaches_the_key_only_at_with_key() -> None:
    url = CensusURL("https://api.census.gov/data/2024/acs/acs5?get=NAME&for=state:41&key=secret")
    assert "key=" not in str(url)
    assert "key=" not in repr(url)
    live = url.with_key("secret")
    assert live.endswith("key=secret") or "key=secret" in live


def test_census_url_strips_key_regardless_of_case() -> None:
    url = CensusURL("https://api.census.gov/data/2024/acs/acs5?get=NAME&for=state:41&KEY=secret")
    assert "secret" not in str(url)
    assert "secret" not in repr(url)
    assert "key=" not in str(url).casefold()


async def test_build_url_rejects_a_margin_with_no_estimate() -> None:
    message = await _url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B01003", "variables": ["B01003_999M"]},
            "id": "c1",
        }
    )
    assert message.artifact.ok is False
    assert message.artifact.url == ""
    assert "B01003_999M" in message.artifact.detail


def _wide_url_tool(*, include_total: bool = True) -> BuildUrlTool:
    start = 1 if include_total else 2
    suffixes = [f"{i:03d}E" for i in range(start, start + 26)]
    facts = {"acs5": {2024: {"B99999": {"universe": "Synthetic universe", "variables": suffixes}}}}
    return BuildUrlTool(
        allowed_tables=lambda: {"B99999"},
        allowed_geographies=lambda: {("county:201", "state:48", "acs5")},
        latest_vintage=lambda dataset: 2024,
        table_facts=lambda dataset, year, table_id: (
            facts.get(dataset, {}).get(year, {}).get(table_id)
        ),
        last_geography=lambda: _harris(),
    )


async def test_omitted_variables_request_the_table_total() -> None:
    message = await _wide_url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B99999"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.ok is True
    assert artifact.variables == ["B99999_001E", "B99999_001M"]
    assert "get=NAME,GEO_ID,B99999_001E,B99999_001M" in artifact.url
    assert "B99999_002E" not in artifact.url
    assert "B99999_002M" not in artifact.url


async def test_explicit_estimate_does_not_expand_to_the_table() -> None:
    message = await _wide_url_tool().ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B99999", "variables": ["B99999_002E"]},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.ok is True
    assert artifact.variables == ["B99999_002E", "B99999_002M"]
    assert "B99999_001E" not in artifact.url
    assert "B99999_001M" not in artifact.url


async def test_missing_table_total_does_not_expand_to_every_cell() -> None:
    message = await _wide_url_tool(include_total=False).ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": "B99999"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.ok is False
    assert artifact.url == ""
    assert "B99999_001E" in artifact.detail
    assert "B99999_002E" not in artifact.variables


async def test_fetch_error_body_does_not_carry_the_census_key() -> None:
    built = CensusURL("https://api.census.gov/data/2024/acs/acs5?get=NAME&for=state:11")

    def http_get(url: str) -> tuple[int, str]:
        return 400, f"unknown geography for {url}"

    tool = FetchDataTool(last_url=lambda: built, census_key=lambda: "secret", http_get=http_get)
    message = await tool.ainvoke(
        {"type": "tool_call", "name": "fetch_data", "args": {}, "id": "c1"}
    )
    assert message.artifact.ok is False
    assert "secret" not in message.artifact.detail
    assert "key=secret" not in message.content


async def test_all_counties_in_the_us_keeps_the_state_wildcard() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all counties in the US"},
            "id": "c1",
        }
    )
    artifact = message.artifact
    assert artifact.wildcard is True
    assert artifact.legal is True
    assert artifact.specs[0].for_spec == "county:*"
    assert artifact.specs[0].in_spec == "state:*"


async def test_all_places_in_a_county_is_rejected_not_broadened() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all places in Harris County"},
            "id": "c1",
        }
    )
    assert message.artifact.legal is False
    assert message.artifact.nested is False
    assert message.artifact.specs == []
    assert "does not nest" in message.artifact.detail
    assert "state:*" not in message.content


async def test_unknown_level_does_not_list_census_names() -> None:
    called: list[tuple[str, dict[str, str]]] = []

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        _ = dataset, vintage
        called.append((level, parts))
        return []

    tool = _geo_tool(listing)
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"query": "Harris County, Texas", "level": "county:*&get=NAME"},
            "id": "c1",
        }
    )
    assert called == []
    assert message.artifact.specs == []
    assert message.artifact.legal is False
    assert "unknown geography level" in message.artifact.detail


async def test_unknown_place_keeps_predicate_legality() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Atlantis, Texas"},
            "id": "c1",
        }
    )
    assert message.artifact.legal is True
    assert message.artifact.specs == []
    assert "no place matched" in message.artifact.detail


def test_listing_keeps_population_off_the_in_clause(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, str] = {}

    class _Resp:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> list[list[str]]:
            return [
                ["NAME", "GEO_ID", "B01003_001E", "state", "county"],
                ["Cook County, Illinois", "0500000US17031", "5182090", "17", "031"],
            ]

    def fake_get(url: str, **_kwargs: object) -> object:
        captured["url"] = url
        return _Resp()

    monkeypatch.setattr("src.census_http.census_get", fake_get)
    rows = list_census_names("county", {"state": "*"}, key="")
    assert "B01003_001E" in captured["url"]
    assert rows[0]["population"] == "5182090"
    assert rows[0]["in"] == "state:17"
    assert "B01003" not in rows[0]["in"]


def test_listing_error_does_not_carry_the_census_key(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    from src.census_url import redact_text

    def boom(url: str, **_kwargs: object) -> object:
        raise httpx.HTTPError(f"boom {url}")

    monkeypatch.setattr("src.census_http.census_get", boom)
    with pytest.raises(RuntimeError, match="geography listing failed") as caught:
        list_census_names("county", {"state": "48"}, key="secret")
    assert "secret" not in str(caught.value)
    assert "key=" not in str(caught.value)
    assert "key=secret" not in redact_text("https://api.census.gov/data?key=secret")


def test_washington_dc_is_not_washington_state() -> None:
    assert find_state("Washington, DC") == ("district of columbia", "11")
    assert find_state("Washington DC") == ("district of columbia", "11")
    assert find_state("Washington, D.C.") == ("district of columbia", "11")
    assert find_state("Washington") == ("washington", "53")
    assert find_state("all counties in Washington") == ("washington", "53")
    assert find_state("Washington County, Oregon") == ("oregon", "41")
    assert find_state("Washington County, OR") == ("oregon", "41")
    assert find_state("Kansas City, Missouri") == ("missouri", "29")
    assert find_state("West Virginia") == ("west virginia", "54")
    assert find_state("Virginia") == ("virginia", "51")


def test_new_york_city_token_keeps_new_york() -> None:
    assert place_token("New York City", "new york") == "new york"
    assert place_token("Austin, Texas", "texas") == "austin"
    assert place_token("State College, Pennsylvania", "pennsylvania") == "state college"


def test_sentence_place_token_is_the_published_name() -> None:
    rows = [
        {
            "name": "Detroit city, Michigan",
            "level": "place",
            "for": "place:22000",
            "population": "638530",
        },
        {
            "name": "Detroit city, Oregon",
            "level": "place",
            "for": "place:19100",
            "population": "111",
        },
        {
            "name": "Phoenix city, Arizona",
            "level": "place",
            "for": "place:55000",
            "population": "1642323",
        },
        {
            "name": "Ann Arbor city, Michigan",
            "level": "place",
            "for": "place:03000",
            "population": "122036",
        },
    ]
    cases = [
        ("Why are so many homes in Detroit sitting empty?", "detroit", "place:22000"),
        ("Population of Phoenix in 2024 from the 1-year ACS", "phoenix", "place:55000"),
        ("What did people in Ann Arbor study in college?", "ann arbor", "place:03000"),
    ]
    for query, token, code in cases:
        assert place_token(query, None) == token
        assert filter_rows(query.casefold(), rows) == []
        hits = rank_matches(filter_rows(token, rows))
        assert hits[0]["for"] == code
    assert place_token("population of Harris County, Texas", "texas") == "harris"
    assert place_token("what is harris county", None) == "harris"
    assert place_token("1-year ACS poverty for Fresno County, 2018 through 2022", None) == "fresno"
    assert place_token("vacancy in Isle of Palms", None) == "isle of palms"
    assert (
        place_token("Population in District of Columbia", "district of columbia")
        == "district of columbia"
    )
    assert (
        place_token("in the District of Columbia", "district of columbia") == "district of columbia"
    )


def test_empty_place_token_matches_nothing() -> None:
    rows = [{"name": "Albany city, New York", "for": "place:1"}]
    assert filter_rows("", rows) == []
    assert filter_rows("new york", rows) == []


@pytest.mark.parametrize(
    "query",
    [
        "Washington, DC",
        "Washington DC",
        "Washington, D.C.",
        "Population in District of Columbia",
        "in the District of Columbia",
    ],
)
async def test_washington_dc_resolves_as_district_of_columbia(query: str) -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    assert [row.for_spec for row in message.artifact.specs] == ["state:11"]
    assert message.artifact.specs[0].geoid == "0400000US11"


async def test_new_york_city_does_not_return_every_new_york_place() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "New York City"},
            "id": "c1",
        }
    )
    assert [row.for_spec for row in message.artifact.specs] == ["place:3651000"]


@pytest.mark.parametrize(
    ("query", "for_spec", "in_spec"),
    [
        ("Why are so many homes in Detroit sitting empty?", "place:22000", "state:26"),
        ("Population of Phoenix in 2024 from the 1-year ACS", "place:55000", "state:04"),
        ("What did people in Ann Arbor study in college?", "place:03000", "state:26"),
    ],
)
async def test_sentence_question_resolves_the_published_place(
    query: str, for_spec: str, in_spec: str
) -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query},
            "id": "c1",
        }
    )
    specs = message.artifact.specs
    assert specs
    assert specs[0].for_spec == for_spec
    assert specs[0].in_spec == in_spec
    assert specs[0].level == "place"


async def test_bare_state_query_resolves_as_the_state() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "population of Texas"},
            "id": "c1",
        }
    )
    assert [row.for_spec for row in message.artifact.specs] == ["state:48"]


def _write_geo(root: Path, dataset: str, year: int, fips: list[dict[str, object]]) -> None:
    path = root / dataset / str(year) / "geography.json.gz"
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump({"fips": fips}, handle)


_STATE_FIPS: dict[str, object] = {
    "name": "state",
    "geoLevelDisplay": "040",
    "requires": [],
    "wildcard": [],
}
_ZCTA_FIPS: dict[str, object] = {
    "name": "zip code tabulation area",
    "geoLevelDisplay": "860",
    "requires": [],
    "wildcard": [],
}
_COUNTY_FIPS: dict[str, object] = {
    "name": "county",
    "geoLevelDisplay": "050",
    "requires": ["state"],
    "wildcard": ["state"],
    "optionalWithWCFor": "state",
}


async def test_removing_county_row_from_fixture_fails_before_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.retrieval import metadata

    monkeypatch.setattr(metadata, "CACHE", tmp_path)
    called: list[tuple[str, dict[str, str]]] = []

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        _ = dataset, vintage
        called.append((level, parts))
        return _list_geographies(level, parts)

    tool = _geo_tool(listing, geo_table=metadata.geo_entries)
    args = {
        "type": "tool_call",
        "name": "resolve_geography",
        "args": {"level": None, "query": "all counties in Oregon"},
        "id": "c1",
    }
    _write_geo(tmp_path, "acs5", 2024, [_STATE_FIPS, _COUNTY_FIPS])
    allowed = await tool.ainvoke(args)
    assert allowed.artifact.legal is True
    assert allowed.artifact.specs[0].for_spec == "county:*"
    called.clear()
    _write_geo(tmp_path, "acs5", 2024, [_STATE_FIPS])
    denied = await tool.ainvoke(args)
    assert called == []
    assert denied.artifact.legal is False
    assert denied.artifact.specs == []


async def test_zcta_row_in_geography_json_authorizes_acs5_not_acs1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.retrieval import metadata

    monkeypatch.setattr(metadata, "CACHE", tmp_path)
    called: list[tuple[str, dict[str, str]]] = []

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        _ = dataset, vintage
        called.append((level, parts))
        return _list_geographies(level, parts)

    tool = _geo_tool(listing, geo_table=metadata.geo_entries)
    query = "Median household income for ZCTA 90210"
    _write_geo(tmp_path, "acs5", 2024, [_STATE_FIPS, _ZCTA_FIPS])
    _write_geo(tmp_path, "acs1", 2023, [_STATE_FIPS])
    acs5 = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query, "dataset": "acs5", "vintage": 2024},
            "id": "c1",
        }
    )
    acs1 = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query, "dataset": "acs1", "vintage": 2023},
            "id": "c2",
        }
    )
    assert acs5.artifact.legal is True
    assert acs5.artifact.specs[0].for_spec == "zip code tabulation area:90210"
    assert acs5.artifact.specs[0].in_spec == ""
    assert acs1.artifact.legal is False
    assert acs1.artifact.specs == []
    assert called == []
    called.clear()
    _write_geo(tmp_path, "acs5", 2024, [_STATE_FIPS])
    denied = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": query, "dataset": "acs5", "vintage": 2024},
            "id": "c3",
        }
    )
    assert called == []
    assert denied.artifact.legal is False
    assert denied.artifact.specs == []


async def test_acs1_table_without_county_refuses_the_acs5_wildcard() -> None:
    called: list[str] = []

    def table(dataset: str, year: int) -> list[GeoLevel]:
        _ = year
        if dataset == "acs1":
            return [GeoLevel("state", "040", (), (), "")]
        return ENTRIES

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        _ = level, parts, vintage
        called.append(dataset)
        return []

    tool = _geo_tool(listing, geo_table=table)
    acs5 = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all counties in Oregon", "dataset": "acs5"},
            "id": "c1",
        }
    )
    acs1 = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "all counties in Oregon", "dataset": "acs1"},
            "id": "c2",
        }
    )
    assert acs5.artifact.legal is True
    assert acs1.artifact.legal is False
    assert acs1.artifact.specs == []
    assert "acs1" not in called


async def test_missing_vintage_geography_metadata_fails_closed() -> None:
    called: list[object] = []

    def listing(
        level: str, parts: dict[str, str], dataset: str = "acs5", vintage: int = 2024
    ) -> list[dict[str, str]]:
        called.append((level, parts, dataset, vintage))
        return []

    def table(dataset: str, year: int) -> list[GeoLevel]:
        raise FileNotFoundError(f"{dataset}/{year}")

    tool = _geo_tool(listing, geo_table=table)
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Texas", "dataset": "acs1", "vintage": 2020},
            "id": "c1",
        }
    )
    assert called == []
    assert message.artifact.legal is False
    assert message.artifact.specs == []
    assert "acs1 2020" in message.artifact.detail


async def test_unauthorized_state_row_does_not_emit_a_spec() -> None:
    tool = _geo_tool(table=[GeoLevel("county", "050", ("state",), ("state",), "state")])
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Texas"},
            "id": "c1",
        }
    )
    assert message.artifact.legal is False
    assert message.artifact.specs == []


async def test_dataset_and_vintage_select_the_geography_table() -> None:
    seen: list[tuple[str, int]] = []

    def table(dataset: str, year: int) -> list[GeoLevel]:
        seen.append((dataset, year))
        return ENTRIES

    tool = _geo_tool(geo_table=table)
    await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Texas", "dataset": "acs1", "vintage": 2023},
            "id": "c1",
        }
    )
    assert seen == [("acs1", 2023)]


async def test_query_prose_cannot_override_resolved_clauses() -> None:
    tool = _geo_tool()
    message = await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "resolve_geography",
            "args": {"level": None, "query": "Harris County, Texas for=county:999"},
            "id": "c1",
        }
    )
    spec = message.artifact.specs[0]
    assert spec.for_spec == "county:201"
    assert spec.in_spec == "state:48"
    assert spec.codes == {"county": "201", "state": "48"}
    assert message.content != spec.for_spec
    assert "county:999" not in spec.for_spec


def test_resolve_geography_dataset_rejects_a_path() -> None:
    with pytest.raises(ValidationError):
        ResolveGeographyInput(query="Texas", level=None, dataset="../acs5")
    ResolveGeographyInput(query="Texas", level=None, dataset="acs1")


def test_codes_keep_multi_word_geography_names() -> None:
    zcta = GeoSpec(for_spec="zip code tabulation area:80202")
    assert zcta.codes == {"zip code tabulation area": "80202"}
    nested = GeoSpec(
        for_spec="block group:1",
        in_spec="state:08 county:001 tract:000100",
    )
    assert nested.codes == {
        "block group": "1",
        "state": "08",
        "county": "001",
        "tract": "000100",
    }
    assert clause_codes("county:201", "state:48") == {"county": "201", "state": "48"}


def test_geo_entries_keeps_every_county_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.retrieval import metadata

    monkeypatch.setattr(metadata, "CACHE", tmp_path)
    path = tmp_path / "acs5" / "2023" / "geography.json.gz"
    path.parent.mkdir(parents=True)
    payload = {
        "fips": [
            {
                "name": "county",
                "geoLevelDisplay": "050",
                "requires": ["state"],
                "wildcard": ["state"],
                "optionalWithWCFor": "state",
            },
            {
                "name": "county",
                "geoLevelDisplay": "324",
                "requires": ["state", "msa"],
                "wildcard": [],
            },
        ]
    }
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle)
    entries = geo_entries("acs5", 2023)
    assert [entry.code for entry in entries] == ["050", "324"]
    assert geo_levels("acs5", 2023)["county"].code == "324"


def test_split_comparison_still_splits_versus_and_compare_to() -> None:
    assert split_comparison("Austin versus Dallas") == ["Austin", "Dallas"]
    assert split_comparison("compare Austin to Dallas") == ["Austin", "Dallas"]


def test_split_comparison_ignores_wildcard_and_within_listing_queries() -> None:
    assert split_comparison("all counties in Texas and Louisiana") is None
    assert split_comparison("tracts within Harris County, Texas and Travis County, Texas") is None


def test_split_comparison_returns_none_for_a_single_place() -> None:
    assert split_comparison("population of Harris County, Texas") is None
    assert split_comparison("population of Austin city, Texas") is None
    assert split_comparison("population of Washington, DC") is None


def test_split_comparison_does_not_segment_and_or_comma_lists() -> None:
    """Retired (AC9 CC-100): segmenting an arbitrary list of places by inferring
    prose boundaries is the model's job now (see `places` on
    ResolveGeographyInput), not a regex clause-boundary anchor here."""
    assert (
        split_comparison(
            "Compare the population of Kansas City, Kansas and St. Louis city, Missouri."
        )
        is None
    )
    assert split_comparison("Compare the population of Georgia and Alabama since 2019.") is None


def _limit_tool(table_id: str = "B01001", width: int = 49) -> BuildUrlTool:
    suffixes = [f"{i:03d}E" for i in range(1, width + 1)]
    facts = {"acs5": {2024: {table_id: {"universe": "Total population", "variables": suffixes}}}}
    return BuildUrlTool(
        allowed_tables=lambda: {table_id},
        allowed_geographies=lambda: {("county:201", "state:48", "acs5")},
        latest_vintage=lambda dataset: 2024,
        table_facts=lambda dataset, year, tid: facts.get(dataset, {}).get(year, {}).get(tid),
        last_geography=lambda: _harris(),
    )


def _get_columns(url: str) -> list[str]:
    return parse_qs(urlsplit(url).query)["get"][0].split(",")


async def _build(tool: BuildUrlTool, table_id: str, variables: list[str]) -> Any:
    return await tool.ainvoke(
        {
            "type": "tool_call",
            "name": "build_url",
            "args": {"table_id": table_id, "variables": variables},
            "id": "c1",
        }
    )


def _numbers(text: str) -> set[int]:
    return {int(word) for word in "".join(c if c.isdigit() else " " for c in text).split()}


def _estimates(table_id: str, first: int, last: int, kind: str = "E") -> list[str]:
    return [f"{table_id}_{i:03d}{kind}" for i in range(first, last + 1)]


async def test_twenty_four_estimates_fill_the_fifty_variable_get() -> None:
    message = await _build(_limit_tool(), "B01001", _estimates("B01001", 1, 24))
    assert message.artifact.ok is True
    assert message.artifact.detail == ""
    assert len(_get_columns(message.artifact.url)) == 50
    assert message.content == message.artifact.url


@pytest.mark.parametrize(("count", "sent"), [(25, 52), (30, 62)])
async def test_more_than_twenty_four_estimates_fail_and_keep_the_url(count: int, sent: int) -> None:
    message = await _build(_limit_tool(), "B01001", _estimates("B01001", 1, count))
    artifact = message.artifact
    assert artifact.ok is False
    assert (GET_LIMIT, MAX_ESTIMATES) == (50, 24)
    assert {count, sent, 50, 24} <= _numbers(artifact.detail)
    assert message.content == artifact.detail
    assert len(_get_columns(artifact.url)) == sent
    assert "key=" not in artifact.url
    assert artifact.url.startswith("https://api.census.gov/data/2024/acs/acs5?get=NAME,GEO_ID,")


async def test_a_second_table_hits_the_same_limit_at_twenty_five() -> None:
    tool = _limit_tool("B15003", width=25)
    over = await _build(tool, "B15003", _estimates("B15003", 1, 25))
    assert over.artifact.ok is False
    assert len(_get_columns(over.artifact.url)) == 52
    assert {25, 52, 50, 24} <= _numbers(over.artifact.detail)
    under = await _build(tool, "B15003", _estimates("B15003", 1, 24))
    assert under.artifact.ok is True
    assert len(_get_columns(under.artifact.url)) == 50


@pytest.mark.parametrize(
    "variables",
    [
        _estimates("B01001", 1, 24) + _estimates("B01001", 1, 24, "M"),
        _estimates("B01001", 1, 24, "M"),
        _estimates("B01001", 1, 24) * 2,
        [f"{i:03d}E" for i in range(1, 25)],
    ],
    ids=["e-and-m", "m-only", "e-twice", "bare-suffixes"],
)
async def test_the_limit_counts_unique_columns_not_requested_ones(variables: list[str]) -> None:
    message = await _build(_limit_tool(), "B01001", variables)
    assert message.artifact.ok is True
    columns = _get_columns(message.artifact.url)
    assert len(columns) == len(set(columns)) == 50


@pytest.mark.parametrize(
    ("variables", "sent", "ok"),
    [
        (_estimates("B01001", 1, 12) + _estimates("B01001", 13, 24, "M"), 50, True),
        (_estimates("B01001", 1, 12) + _estimates("B01001", 1, 12, "M"), 26, True),
        (_estimates("B01001", 1, 12) + _estimates("B01001", 13, 25, "M"), 52, False),
    ],
    ids=["twelve-e-twelve-other-m", "twelve-e-their-own-m", "twelve-e-thirteen-other-m"],
)
async def test_explicit_margins_count_as_estimate_pairs(
    variables: list[str], sent: int, ok: bool
) -> None:
    message = await _build(_limit_tool(), "B01001", variables)
    assert message.artifact.ok is ok
    assert len(_get_columns(message.artifact.url)) == sent


async def test_one_variable_request_is_unchanged_by_the_limit() -> None:
    message = await _build(_limit_tool(), "B01001", ["B01001_001E"])
    assert message.artifact.ok is True
    assert message.artifact.url == (
        "https://api.census.gov/data/2024/acs/acs5"
        "?get=NAME,GEO_ID,B01001_001E,B01001_001M&for=county:201&in=state:48"
    )


@pytest.mark.integration
async def test_live_census_serves_24_estimates_and_answers_400_to_the_25_the_loop_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key = os.environ.get("CENSUS_API_KEY")
    if not key:
        pytest.skip("CENSUS_API_KEY unset")
    sent: list[int] = []
    live_get = fetch._census_get

    def counting_get(url: str) -> tuple[int, Any]:
        sent.append(len(_get_columns(url)))
        return live_get(url)

    monkeypatch.setattr(fetch, "_census_get", counting_get)
    record = ExecutionRecord(geography=_harris(), geographies=[_harris()])
    tool = _limit_tool()
    fetch_tool = FetchDataTool(last_url=lambda: record.url, census_key=lambda: key)
    for count in (24, 25):  # build then fetch each, as the loop does; fetch reads record.url
        variables = _estimates("B01001", 1, count)
        await dispatch(
            tool, {"id": "b", "args": {"table_id": "B01001", "variables": variables}}, record
        )
        await dispatch(fetch_tool, {"id": "f", "args": {"years": [2024]}}, record)
        if count == 24:
            assert record.fetch is not None and record.fetch.ok, record.fetch
            assert record.fetch.status_code == 200
            assert record.rows
    # the refusal left the 24-estimate URL standing: fetch_data re-sent it, never the 52
    assert sent == [50, 50] and record.rows
    refused = record.refusals[-1].url
    assert record.url is not None and len(_get_columns(str(record.url))) == 50
    assert refused is not None
    status, _payload = live_get(refused.with_key(key))  # outside the loop: Census refuses 52
    assert (len(_get_columns(str(refused))), status) == (52, 400)
