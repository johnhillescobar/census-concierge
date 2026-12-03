"""Hand-rolled ask loop: scripted model, injected tools, no live keys."""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from ask_fixtures import DANE, ENTRIES, _describe, _geo_tool, _harris, _search, _tools
from src.ask import ExecutionRecord, assemble, default_tools, dispatch, run_ask
from src.census_url import CensusURL
from src.contract import AskResponse, GeoSpec, ResultPlan
from src.fetch import FetchDataTool, clear_series, compared
from src.finish import finish_tools
from src.retrieval.metadata import GeoLevel
from src.tools import BuildUrlTool, SearchTablesTool
from test_ask_route import CONTRACT_FIELDS


async def test_scripted_loop_fills_url_rows_geoid_and_universe() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    queue: list[dict[str, Any]] = [
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "name": "search_tables",
                    "args": {"question": "population of Harris County, Texas"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "2",
                    "name": "resolve_geography",
                    "args": {"level": None, "query": "Harris County, Texas"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [{"id": "3", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
        {"content": "", "tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]},
        {"content": "Harris County has data.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        names = {tool["function"]["name"] for tool in openai_tools}
        assert names == {"search_tables", "resolve_geography", "build_url", "fetch_data"}
        _ = messages
        return queue.pop(0)

    response = await run_ask(
        "population of Harris County, Texas", complete=complete, tools=tools, record=record
    )
    assert isinstance(response, AskResponse)
    assert list(response.model_dump()) == list(CONTRACT_FIELDS)
    assert response.table_id == "B01003"
    assert response.universe == "Total population"
    assert response.geoid == "0500000US48201"
    assert response.plan.table_id == "B01003"
    assert response.plan.variables == ["B01003_001E"]
    assert response.plan.dataset == "acs5"
    assert response.plan.years == [2024]
    assert response.plan.geographies[0].for_spec == "county:201"
    assert response.plan.geographies[0].in_spec == "state:48"
    assert "key=" not in response.urls[0]
    parts = urlsplit(response.urls[0])
    assert parts.path == "/data/2024/acs/acs5"
    query = parse_qs(parts.query)
    assert "B01003_001E" in query["get"][0]
    assert "B01003_001M" in query["get"][0]
    assert "GEO_ID" in query["get"][0]
    assert query["for"] == ["county:201"]
    assert query["in"] == ["state:48"]
    assert "key" not in query
    assert response.rows[0]["B01003_001E"] == "4838303"
    assert response.rows[0]["GEO_ID"] == "0500000US48201"
    assert "url" not in response.rows[0]
    assert response.moe[0]["B01003_001M"] == "123"
    assert "B01003_001E" not in response.moe[0]
    assert queue == []
    assert [tick["tool"] for tick in record.timings] == [
        "search_tables",
        "resolve_geography",
        "build_url",
        "fetch_data",
    ]


async def test_in_year_uses_that_vintage_not_latest() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    queue: list[dict[str, Any]] = [
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "name": "search_tables",
                    "args": {"question": "population of Harris County, Texas in 2022"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "2",
                    "name": "resolve_geography",
                    "args": {"level": None, "query": "Harris County, Texas"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [{"id": "3", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
        {"content": "", "tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]},
        {"content": "Harris County has data.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        if not openai_tools:
            return {"content": '{"years":[2022]}'}
        return queue.pop(0)

    response = await run_ask(
        "population of Harris County, Texas in 2022",
        complete=complete,
        tools=tools,
        record=record,
    )
    assert urlsplit(response.urls[0]).path == "/data/2022/acs/acs5"
    assert "county:201" in response.urls[0]
    assert "/2024/" not in response.urls[0]


async def test_computer_share_finishes_when_the_model_stops() -> None:
    record = ExecutionRecord()
    tools = _tools(record)

    def facts(dataset: str, year: int, table_id: str) -> dict[str, object] | None:
        del dataset
        if table_id != "B28001" or year < 2017:
            return None
        return {"title": "Types of Computers", "universe": "Households", "variables": ["001E"]}

    published = {
        "acs5": set(range(2016, 2025)),
        "acs1": {2016, 2017, 2018, 2019, 2021, 2022, 2023, 2024},
    }
    tools["fetch_data"] = FetchDataTool(
        last_url=lambda: record.url,
        last_geographies=lambda: (
            record.geographies[:2] if (record.geo_status or {}).get("compare") else []
        ),
        census_key=lambda: "secret",
        http_get=lambda _url: (
            200,
            [
                ["NAME", "B28001_001E", "B28001_001M", "GEO_ID", "us"],
                ["United States", "100", "12", "0100000US", "1"],
            ],
        ),
        published=lambda dataset: published[dataset],
        table_facts=facts,
        question_years=lambda: record.build_years,
    )

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        if not openai_tools:
            return {"content": json.dumps({"years": list(range(2013, 2025))})}
        return {"content": "stopped", "tool_calls": []}

    response = await run_ask(
        "How has the share of households with a computer changed since 2013?",
        complete=complete,
        tools=tools,
        record=record,
    )
    assert response.table_id == "B28001"
    assert any(item.code == "variable_not_in_vintage" for item in response.warnings)
    assert response.urls
    assert response.rows
    assert "us:1" in response.urls[0]


async def test_overlapping_income_finishes_when_the_model_stops() -> None:
    record = ExecutionRecord()
    tools = _tools(record)

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        del messages, openai_tools
        return {"content": "stopped", "tool_calls": []}

    response = await run_ask(
        "Compare median household income between 2015-2019 and 2018-2022",
        complete=complete,
        tools=tools,
        record=record,
    )
    assert response.table_id == "B19013"
    assert any(item.code == "overlapping_vintage" for item in response.warnings)
    assert response.urls
    assert response.rows


async def test_universe_mismatch_finishes_with_a_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        del messages, openai_tools
        return {"content": "stopped", "tool_calls": []}

    response = await run_ask(
        "What share of households are Black families earning over $75k?",
        complete=complete,
        tools=tools,
        record=record,
    )
    assert any(item.code == "universe_mismatch" for item in response.warnings)
    assert response.urls
    assert "us:1" in response.urls[0]


async def test_austin_rent_finishes_when_the_model_stops() -> None:
    record = ExecutionRecord()
    tools = _tools(record)

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        del messages, openai_tools
        return {"content": "stopped", "tool_calls": []}

    response = await run_ask(
        "Compare median gross rent in Austin to the Texas average",
        complete=complete,
        tools=tools,
        record=record,
    )
    assert response.table_id == "B25064"
    assert response.urls
    assert response.rows
    assert any(item.code == "shared_sample" for item in response.warnings)
    assert "place:4805000" in response.urls[0] or "state:48" in "".join(response.urls)


async def test_sentence_place_finishes_with_a_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        del messages, openai_tools
        return {"content": "stopped", "tool_calls": []}

    response = await run_ask(
        "What is median gross rent in Detroit?",
        complete=complete,
        tools=tools,
        record=record,
    )
    assert response.table_id == "B25064"
    assert response.urls
    assert "place:22000" in response.urls[0]
    assert "state:26" in response.urls[0]


async def test_block_group_state_listing_finishes_with_a_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    entries = [
        *ENTRIES,
        GeoLevel("block group", "150", ("state", "county", "tract"), ("county", "tract"), "tract"),
    ]
    tools["resolve_geography"] = _geo_tool(table=entries)

    response = await run_ask(
        "Median household income for every block group in Wyoming",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    # The model made no geography call, so finish chose the level from the question's words:
    # that is shown as unverified, not passed off as a level the model stated.
    assert [item.code for item in response.warnings] == [
        "geography_unsupported",
        "geography_level_unverified",
    ]
    assert response.urls
    assert "group:*" in response.urls[0]


async def test_tract_within_denver_does_not_finish_a_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        del messages, openai_tools
        return {"content": "stopped", "tool_calls": []}

    response = await run_ask(
        "Compare poverty by census tract within the city of Denver",
        complete=complete,
        tools=tools,
        record=record,
    )
    assert any(item.code == "geography_not_nested" for item in response.warnings)
    assert response.urls == []


def _stopped() -> Any:
    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        if not openai_tools:
            return {"content": '{"years": []}'}
        return {"content": "stopped", "tool_calls": []}

    return complete


async def test_block_group_listing_replaces_a_state_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    entries = [
        *ENTRIES,
        GeoLevel("block group", "150", ("state", "county", "tract"), ("county", "tract"), "tract"),
    ]
    tools["resolve_geography"] = _geo_tool(table=entries)
    await dispatch(
        tools["resolve_geography"], {"id": "1", "args": {"level": None, "query": "Wyoming"}}, record
    )
    await dispatch(
        tools["search_tables"],
        {"id": "2", "args": {"question": "median household income in Wyoming"}},
        record,
    )
    await dispatch(tools["build_url"], {"id": "3", "args": {"table_id": "B19013"}}, record)
    assert record.url is not None
    assert "state:56" in str(record.url)
    response = await run_ask(
        "Median household income for every block group in Wyoming",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert [item.code for item in response.warnings] == ["geography_unsupported"]
    assert response.urls
    assert "group:*" in response.urls[0]


async def test_tract_within_place_keeps_the_built_city_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    denver = GeoSpec(
        level="place",
        name="Denver city, Colorado",
        for_spec="place:20000",
        in_spec="state:08",
        dataset="acs5",
        vintage=2024,
    )
    record.geography = denver
    record.geographies = [denver]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    record.pool = [{"table_id": "B17001", "universe": "Population", "members": []}]
    record.table_id = "B17001"
    record.url = CensusURL(
        "https://api.census.gov/data/2024/acs/acs5?get=NAME,GEO_ID,B17001_001E,B17001_001M"
        "&for=place:20000&in=state:08"
    )
    response = await run_ask(
        "Compare poverty by census tract within the city of Denver",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert any(item.code == "geography_not_nested" for item in response.warnings)
    assert response.urls
    assert "place:20000" in response.urls[0]
    assert "B17001_001E" in response.urls[0]
    assert "B17001_001M" in response.urls[0]
    assert "key=" not in response.urls[0]


async def test_every_tract_listing_replaces_a_county_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    wayne = GeoSpec(
        level="county",
        name="Wayne County, Michigan",
        for_spec="county:163",
        in_spec="state:26",
        dataset="acs5",
        vintage=2024,
    )
    record.geography = wayne
    record.geographies = [wayne]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    record.pool = [{"table_id": "B27001", "universe": "Population", "members": []}]
    record.table_id = "B27001"
    record.url = CensusURL(
        "https://api.census.gov/data/2024/acs/acs5?get=NAME,GEO_ID,B27001_001E,B27001_001M"
        "&for=county:163&in=state:26"
    )
    response = await run_ask(
        "Total population without health insurance across every tract in Wayne County",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert response.table_id == "B27001"
    assert response.urls
    assert "tract:*" in response.urls[0]


async def test_tract_in_county_listing_replaces_a_county_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    wayne = GeoSpec(
        level="county",
        name="Wayne County, Michigan",
        for_spec="county:163",
        in_spec="state:26",
        dataset="acs5",
        vintage=2024,
    )
    record.geography = wayne
    record.geographies = [wayne]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    record.pool = [{"table_id": "B28002", "universe": "Households", "members": []}]
    record.table_id = "B28002"
    record.url = CensusURL(
        "https://api.census.gov/data/2018/acs/acs1?get=NAME,GEO_ID,B28002_001E,B28002_001M"
        "&for=county:163&in=state:26"
    )
    response = await run_ask(
        "Broadband subscription trend by census tract in Wayne County, 2018 to 2022",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert response.table_id == "B28002"
    assert response.urls
    assert "tract:*" in response.urls[0]
    assert "county:163" in response.urls[0]


async def test_tract_in_named_state_keeps_that_county() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    wayne = GeoSpec(
        level="county",
        name="Wayne County, Michigan",
        for_spec="county:163",
        in_spec="state:26",
        dataset="acs5",
        vintage=2024,
    )
    record.geography = wayne
    record.geographies = [wayne]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    record.pool = [{"table_id": "B28002", "universe": "Households", "members": []}]
    record.table_id = "B28002"
    record.url = CensusURL(
        "https://api.census.gov/data/2024/acs/acs5?get=NAME,GEO_ID,B28002_001E,B28002_001M"
        "&for=county:163&in=state:26"
    )
    response = await run_ask(
        "Broadband subscription trend by census tract in Wayne County, "
        "North Carolina, 2018 to 2022",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert response.urls
    assert "tract:*" in response.urls[0]
    assert "state:37" in response.urls[0]
    assert "county:191" in response.urls[0]


async def test_acs1_year_span_builds_after_acs5_resolve() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    await dispatch(
        tools["resolve_geography"],
        {"id": "1", "args": {"level": None, "query": "Fresno County"}},
        record,
    )
    await dispatch(
        tools["search_tables"],
        {"id": "2", "args": {"question": "poverty in Fresno County"}},
        record,
    )
    record.consecutive_failures["build_url"] = 2
    response = await run_ask(
        "1-year ACS poverty for Fresno County, 2018 through 2022",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert response.table_id == "B17001"
    assert response.urls
    assert "/acs/acs1" in response.urls[0]
    assert "county:019" in response.urls[0]


async def test_acs1_year_span_replaces_an_acs5_url() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    fresno = GeoSpec(
        level="county",
        name="Fresno County, California",
        for_spec="county:019",
        in_spec="state:06",
        dataset="acs5",
        vintage=2024,
    )
    record.geography = fresno
    record.geographies = [fresno]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    record.pool = [{"table_id": "B17001", "universe": "Population", "members": []}]
    record.table_id = "B17001"
    record.url = CensusURL(
        "https://api.census.gov/data/2024/acs/acs5?get=NAME,GEO_ID,B17001_001E,B17001_001M"
        "&for=county:019&in=state:06"
    )
    response = await run_ask(
        "1-year ACS poverty for Fresno County, 2018 through 2022",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert response.table_id == "B17001"
    assert response.urls
    assert "/acs/acs1" in response.urls[0]
    assert "county:019" in response.urls[0]


async def test_texas_only_rent_compare_adds_austin() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    await dispatch(
        tools["resolve_geography"], {"id": "1", "args": {"level": None, "query": "Texas"}}, record
    )
    await dispatch(
        tools["search_tables"],
        {"id": "2", "args": {"question": "median gross rent in Texas"}},
        record,
    )
    await dispatch(tools["build_url"], {"id": "3", "args": {"table_id": "B25064"}}, record)
    assert record.url is not None
    assert "state:48" in str(record.url)
    response = await run_ask(
        "Compare median gross rent in Austin to the Texas average",
        complete=_stopped(),
        tools=tools,
        record=record,
    )
    assert response.table_id == "B25064"
    assert any(item.code == "shared_sample" for item in response.warnings)
    joined = "".join(response.urls)
    assert "place:4805000" in joined and "state:48" in joined


async def test_two_consecutive_failures_of_the_same_tool_abort() -> None:
    record = ExecutionRecord()
    tool = FetchDataTool(last_url=lambda: None, census_key=lambda: "")
    with pytest.raises(RuntimeError, match="fetch_data failed twice"):
        await dispatch(tool, {"id": "a", "args": {}}, record)
        await dispatch(tool, {"id": "b", "args": {}}, record)


async def test_failed_fetch_still_returns_the_built_url() -> None:
    record = ExecutionRecord()
    record.pool = [{"table_id": "B01003", "universe": "Total population", "members": []}]
    record.geography = _harris()
    record.geographies = [_harris()]
    facts = {"acs5": {2024: {"B01003": {"universe": "Total population", "variables": ["001E"]}}}}
    tools = {
        "search_tables": SearchTablesTool(search=_search, describe=_describe),
        "resolve_geography": _geo_tool(),
        "build_url": BuildUrlTool(
            allowed_tables=lambda: {"B01003"},
            latest_vintage=lambda dataset: 2024,
            table_facts=lambda dataset, year, table_id: facts["acs5"][year][table_id],
            last_geography=lambda: record.geography,
            allowed_geographies=lambda: {
                (geo.for_spec, geo.in_spec, geo.dataset) for geo in record.geographies
            },
        ),
        "fetch_data": FetchDataTool(
            last_url=lambda: record.url,
            census_key=lambda: "secret",
            http_get=lambda url: (400, "error: unknown/unsupported geography hierarchy"),
        ),
    }
    queue = [
        {
            "content": "",
            "tool_calls": [{"id": "1", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
        {"content": "", "tool_calls": [{"id": "2", "name": "fetch_data", "args": {}}]},
        {"content": "The fetch failed.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        return queue.pop(0)

    response = await run_ask("population", complete=complete, tools=tools, record=record)
    assert response.urls
    assert "key=" not in response.urls[0]
    assert response.rows == []
    assert str(record.url) == response.urls[0]
    assert response.geoid == "0500000US48201"


async def test_search_does_not_select_the_table() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    await dispatch(
        tools["search_tables"],
        {"id": "1", "args": {"question": "population of Harris County, Texas"}},
        record,
    )
    assert record.pool[0]["table_id"] == "B01003"
    assert record.table_id == ""
    assert record.url is None


async def test_failed_rebuild_clears_the_previous_url_and_rows() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    record.pool = [{"table_id": "B01003", "universe": "Total population", "members": []}]
    record.geography = _harris()
    record.geographies = [_harris()]
    record.url = CensusURL(
        "https://api.census.gov/data/2024/acs/acs5?get=NAME&for=county:201&in=state:48"
    )
    record.table_id = "B01003"
    record.universe = "Total population"
    record.rows = [{"GEO_ID": "0500000US48201", "B01003_001E": "1"}]
    await dispatch(tools["build_url"], {"id": "x", "args": {"table_id": "B99999"}}, record)
    assert record.url is None
    assert record.rows == []
    assert record.table_id == ""
    assert record.universe == ""


async def test_successful_rebuild_drops_previous_rows() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    record.pool = [{"table_id": "B01003", "universe": "Total population", "members": []}]
    record.geography = _harris()
    record.geographies = [_harris()]
    record.rows = [{"GEO_ID": "0500000US48201", "B01003_001E": "1"}]
    await dispatch(tools["build_url"], {"id": "x", "args": {"table_id": "B01003"}}, record)
    assert record.rows == []
    assert record.url is not None
    assert record.table_id == "B01003"


async def test_ambiguous_geography_builds_the_selected_url() -> None:
    record = ExecutionRecord(question="Population of Cook County", frame_years=[])
    tools = _tools(record)
    await dispatch(tools["search_tables"], {"id": "1", "args": {"question": "population"}}, record)
    await dispatch(
        tools["resolve_geography"],
        {"id": "2", "args": {"level": "county", "query": "Cook County"}},
        record,
    )
    assert len(record.geographies) == 3
    assert record.geography is not None
    assert record.geography.in_spec == "state:17"
    await dispatch(tools["build_url"], {"id": "3", "args": {"table_id": "B01003"}}, record)
    await dispatch(tools["fetch_data"], {"id": "4", "args": {}}, record)
    response = assemble("Cook County, Illinois", record)
    assert record.url is not None
    assert "county:031" in str(record.url)
    assert "state:17" in str(record.url)
    assert response.table_id == "B01003"
    assert response.rows
    assert response.universe == "Total population"
    assert [item.code for item in response.warnings] == ["ambiguous_place"]
    assert "Cook County, Georgia" in response.warnings[0].detail
    assert "Cook County, Minnesota" in response.warnings[0].detail
    candidates = response.warnings[0].candidates
    assert [row.in_spec for row in candidates] == ["state:17", "state:13", "state:27"]
    assert candidates[0].geoid == "0500000US17031"
    assert candidates[0].level == "county"
    assert candidates[0].dataset == "acs5"
    assert candidates[0].for_spec == "county:031"
    assert "key=" not in str(
        CensusURL(
            f"https://api.census.gov/data/{candidates[0].vintage}/acs/"
            f"{candidates[0].dataset}?get=NAME,GEO_ID,B01003_001E,B01003_001M"
            f"&for={candidates[0].for_spec}&in={candidates[0].in_spec}&key=secret"
        )
    )


async def test_versus_geography_does_not_warn_ambiguous_place() -> None:
    record = ExecutionRecord(question="Median gross rent in Austin versus the Texas average")
    tools = _tools(record)
    await dispatch(
        tools["resolve_geography"],
        {
            "id": "2",
            "args": {
                "level": None,
                "query": "Median gross rent in Austin versus the Texas average",
            },
        },
        record,
    )
    assert record.geo_status is not None
    assert record.geo_status["compare"] is True
    assert [row.level for row in record.geographies] == ["place", "state"]
    response = assemble("Austin vs Texas", record)
    assert [item.code for item in response.warnings] == ["shared_sample"]


async def test_versus_with_several_places_warns_and_keeps_both_legs() -> None:
    record = ExecutionRecord(question="Springfield versus the Texas average")
    tools = _tools(record)
    await dispatch(
        tools["resolve_geography"],
        {"id": "2", "args": {"level": None, "query": "Springfield versus the Texas average"}},
        record,
    )
    assert record.geo_status is not None
    assert record.geo_status["compare"] is True
    assert record.geographies[0].for_spec == "place:70000"
    assert record.geographies[1].for_spec == "state:48"
    assert len(record.geographies) > 2
    response = assemble("Springfield vs Texas", record)
    assert [item.code for item in response.warnings] == ["ambiguous_place"]
    fetch = tools["fetch_data"]
    assert fetch.last_geographies is not None
    assert [row.for_spec for row in fetch.last_geographies()] == ["place:70000", "state:48"]


async def test_and_phrased_comparison_resolves_both_geographies() -> None:
    question = "Compare the population of Austin city, Texas and Dallas city, Texas since 2017."
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    places = {"level": "place", "places": ["Austin city, Texas", "Dallas city, Texas"]}
    await dispatch(tools["resolve_geography"], {"id": "2", "args": places}, record)
    assert record.geo_status is not None
    assert record.geo_status["compare"] is True
    assert record.geo_status["compare_count"] == 2
    assert [row.for_spec for row in record.geographies[:2]] == ["place:4805000", "place:19000"]
    response = assemble("Both places resolved.", record)
    assert [item.code for item in response.warnings] == ["ambiguous_place"]
    assert "Lake Dallas city, Texas" in response.warnings[0].detail
    assert [row.for_spec for row in response.plan.geographies] == ["place:4805000", "place:19000"]
    fetch = tools["fetch_data"]
    assert fetch.last_geographies is not None
    assert [row.for_spec for row in fetch.last_geographies()] == ["place:4805000", "place:19000"]


async def test_and_phrased_comparison_across_states() -> None:
    question = "Compare the population of Detroit city, Michigan and Phoenix city, Arizona."
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    places = {"level": "place", "places": ["Detroit city, Michigan", "Phoenix city, Arizona"]}
    await dispatch(tools["resolve_geography"], {"id": "2", "args": places}, record)
    assert record.geo_status is not None
    assert record.geo_status["compare"] is True
    assert record.geo_status["compare_count"] == 2
    assert len(record.geographies) == 2
    response = assemble("Both places resolved.", record)
    assert response.warnings == []
    fetch = tools["fetch_data"]
    assert fetch.last_geographies is not None
    assert [row.in_spec for row in fetch.last_geographies()] == ["state:26", "state:04"]


async def test_three_way_and_list_comparison() -> None:
    question = (
        "Compare the population of Austin city, Texas, Houston city, Texas, "
        "and San Antonio city, Texas since 2019."
    )
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    places = {
        "level": "place",
        "places": ["Austin city, Texas", "Houston city, Texas", "San Antonio city, Texas"],
    }
    await dispatch(tools["resolve_geography"], {"id": "2", "args": places}, record)
    assert record.geo_status is not None
    assert record.geo_status["compare"] is True
    assert record.geo_status["compare_count"] == 3
    assert len(record.geographies) == 3
    response = assemble("Both places resolved.", record)
    assert response.warnings == []
    assert [row.for_spec for row in response.plan.geographies] == [
        "place:4805000",
        "place:35000",
        "place:65000",
    ]
    fetch = tools["fetch_data"]
    assert fetch.last_geographies is not None
    assert [row.for_spec for row in fetch.last_geographies()] == [
        "place:4805000",
        "place:35000",
        "place:65000",
    ]


async def test_bare_unqualified_city_names_resolve_all_places() -> None:
    """AC8 (CC-100): the question names no state anywhere. Old code (PR #86)
    had no `places` field at all -- resolve_geography would only ever see
    this as a single `query` string, and its regex list-splitter needs a
    state/DC anchor to find clause boundaries, so it would resolve one place
    and silently drop the rest."""
    question = "Compare the population of Chicago, Los Angeles and New York City since 2017."
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    places = {"level": "place", "places": ["Chicago, IL", "Los Angeles, CA", "New York City, NY"]}
    await dispatch(tools["resolve_geography"], {"id": "2", "args": places}, record)
    assert record.geo_status is not None
    assert record.geo_status["compare"] is True
    assert record.geo_status["compare_count"] == 3
    assert [row.for_spec for row in record.geographies] == [
        "place:1714000",
        "place:0644000",
        "place:3651000",
    ]
    response = assemble("Both places resolved.", record)
    assert response.warnings == []
    fetch = tools["fetch_data"]
    assert fetch.last_geographies is not None
    assert [row.for_spec for row in fetch.last_geographies()] == [
        "place:1714000",
        "place:0644000",
        "place:3651000",
    ]


async def test_sequential_single_place_calls_are_repaired_by_finish_tools() -> None:
    """The exact reported bug: the model resolves each named place with its own
    call (never phrasing "versus"), which used to leave only the last one."""
    question = "Compare the population of Austin city, Texas and Dallas city, Texas since 2017."
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    queue: list[dict[str, Any]] = [
        {
            "content": "",
            "tool_calls": [{"id": "0", "name": "search_tables", "args": {"question": question}}],
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "name": "resolve_geography",
                    "args": {"level": None, "query": "Austin city, Texas"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "2",
                    "name": "resolve_geography",
                    "args": {"level": None, "query": "Dallas city, Texas"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [{"id": "3", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
        {"content": "", "tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]},
        {"content": "Austin and Dallas compared.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        if not openai_tools:
            return {"content": "", "tool_calls": []}
        return queue.pop(0)

    response = await run_ask(question, complete=complete, tools=tools, record=record)
    assert [row.for_spec for row in response.plan.geographies] == ["place:4805000", "place:19000"]
    warnings_by_code = {item.code: item for item in response.warnings}
    assert "ambiguous_place" in warnings_by_code
    assert "Lake Dallas city, Texas" in warnings_by_code["ambiguous_place"].detail
    assert response.answer.startswith("Austin and Dallas compared.")


async def test_refining_an_ambiguous_single_place_is_not_mistaken_for_a_comparison() -> None:
    """Gate 2 finding: two sequential resolve_geography calls naming the SAME
    place ("Springfield" -> "Springfield, Illinois", disambiguating rather
    than adding a leg) must not be replayed as a fabricated two-way
    comparison the question never asked for."""
    question = "What is the population of Springfield, Illinois?"
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    queue: list[dict[str, Any]] = [
        {
            "content": "",
            "tool_calls": [{"id": "0", "name": "search_tables", "args": {"question": question}}],
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "name": "resolve_geography",
                    "args": {"level": None, "query": "Springfield"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "2",
                    "name": "resolve_geography",
                    "args": {"level": None, "query": "Springfield, Illinois"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [{"id": "3", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
        {"content": "", "tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]},
        {"content": "Springfield, Illinois has this population.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        if not openai_tools:
            return {"content": "", "tool_calls": []}
        return queue.pop(0)

    response = await run_ask(question, complete=complete, tools=tools, record=record)
    assert [row.for_spec for row in response.plan.geographies] == ["place:72000"]


async def test_bare_name_and_its_own_city_stay_two_distinct_legs() -> None:
    """Gate 2 re-run finding: track_geo_query's refinement check must not
    collide "New York" (the bare state) with "New York City, NY" (a
    different place) the way a plain substring check would -- a real
    state-vs-its-namesake-city comparison must keep both legs."""
    record = ExecutionRecord(question="Compare New York and New York City, NY.")
    tools = _tools(record)
    await dispatch(
        tools["resolve_geography"],
        {"id": "1", "args": {"level": None, "query": "New York"}},
        record,
    )
    await dispatch(
        tools["resolve_geography"],
        {"id": "2", "args": {"level": None, "query": "New York City, NY"}},
        record,
    )
    assert record.geo_queries == ["New York", "New York City, NY"]


async def test_answer_is_not_left_as_a_raw_tool_failure_after_recovery() -> None:
    """dispatch() raises "build_url failed twice" before search_tables ever ran;
    finish_tools then recovers the table and real rows. The stale failure string
    must not be the final `answer` once real data exists."""
    question = "population of Harris County, Texas"
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    queue: list[dict[str, Any]] = [
        {
            "content": "",
            "tool_calls": [
                {
                    "id": "1",
                    "name": "resolve_geography",
                    "args": {"level": None, "query": "Harris County, Texas"},
                }
            ],
        },
        {
            "content": "",
            "tool_calls": [{"id": "2", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
        {
            "content": "",
            "tool_calls": [{"id": "3", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        if not openai_tools:
            return {"content": "", "tool_calls": []}
        return queue.pop(0)

    response = await run_ask(question, complete=complete, tools=tools, record=record)
    assert response.rows
    assert response.answer != "build_url failed twice"
    assert not response.answer.endswith("failed twice")


async def test_answer_stays_a_visible_failure_when_recovery_also_fails() -> None:
    """Same forced failure, but the question can't be searched or resolved either
    - finish_tools cannot recover real data, so `answer` must not be papered over."""
    question = "zzqqxx flimflam noplace"
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    queue: list[dict[str, Any]] = [
        {
            "content": "",
            "tool_calls": [{"id": "1", "name": "build_url", "args": {"table_id": "BOGUS"}}],
        },
        {
            "content": "",
            "tool_calls": [{"id": "2", "name": "build_url", "args": {"table_id": "BOGUS"}}],
        },
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        if not openai_tools:
            return {"content": "", "tool_calls": []}
        return queue.pop(0)

    response = await run_ask(question, complete=complete, tools=tools, record=record)
    assert response.rows == []
    assert response.answer == "build_url failed twice"


async def test_unauthorized_geography_cannot_reach_fetch() -> None:
    record = ExecutionRecord()
    record.pool = [{"table_id": "B01003", "universe": "Total population", "members": []}]
    tools = _tools(record)
    tools["resolve_geography"] = _geo_tool(table=[GeoLevel("state", "040", (), (), "")])
    await dispatch(
        tools["resolve_geography"],
        {"id": "1", "args": {"level": None, "query": "all counties in Oregon"}},
        record,
    )
    assert record.geographies == []
    content = await dispatch(
        tools["build_url"], {"id": "2", "args": {"table_id": "B01003"}}, record
    )
    assert record.url is None
    assert "resolve_geography" in content
    await dispatch(tools["fetch_data"], {"id": "3", "args": {}}, record)
    assert record.rows == []
    assert record.fetch is not None
    assert record.fetch.ok is False


def test_assemble_emits_every_declared_field() -> None:
    response = assemble("", ExecutionRecord())
    assert list(response.model_dump()) == list(CONTRACT_FIELDS)
    assert response.warnings == []
    assert response.alternatives == []


def test_each_estimate_is_returned_with_its_matching_margin() -> None:
    record = ExecutionRecord()
    record.geography = _harris()
    record.rows = [
        {
            "NAME": "Harris County, Texas",
            "GEO_ID": "0500000US48201",
            "B01003_001E": "4838303",
            "B01003_001M": "123",
            "state": "48",
            "county": "201",
        }
    ]
    response = assemble("x", record)
    assert response.moe == [
        {
            "NAME": "Harris County, Texas",
            "GEO_ID": "0500000US48201",
            "B01003_001M": "123",
        }
    ]
    assert "url" not in response.rows[0]


def test_missing_margin_stays_visible_as_none() -> None:
    record = ExecutionRecord()
    record.rows = [{"GEO_ID": "0500000US48201", "B01003_001E": "1"}]
    response = assemble("x", record)
    assert response.moe[0]["B01003_001M"] is None


def test_every_row_carries_an_affgeoid() -> None:
    record = ExecutionRecord()
    record.geography = _harris()
    record.rows = [{"NAME": "Harris County, Texas", "B01003_001E": "1", "B01003_001M": "2"}]
    response = assemble("x", record)
    assert response.rows[0]["GEO_ID"] == "0500000US48201"
    assert response.geoid == "0500000US48201"


def test_many_rows_do_not_name_one_geoid() -> None:
    record = ExecutionRecord()
    record.geography = _harris()
    record.rows = [
        {"GEO_ID": "0500000US41001", "B01003_001E": "1", "B01003_001M": "2"},
        {"GEO_ID": "0500000US41003", "B01003_001E": "3", "B01003_001M": "4"},
    ]
    response = assemble("x", record)
    assert response.geoid == ""
    assert [row["GEO_ID"] for row in response.rows] == ["0500000US41001", "0500000US41003"]


def test_year_series_of_one_area_keeps_the_geoid() -> None:
    record = ExecutionRecord()
    record.geography = _harris()
    record.rows = [
        {"GEO_ID": "0500000US48201", "year": "2019", "B01003_001E": "1", "B01003_001M": "2"},
        {"GEO_ID": "0500000US48201", "year": "2022", "B01003_001E": "3", "B01003_001M": "4"},
    ]
    response = assemble("x", record)
    assert response.geoid == "0500000US48201"


def test_empty_matrix_universe_falls_back_to_the_search_hit() -> None:
    record = ExecutionRecord()
    record.table_id = "B19013"
    record.universe = ""
    record.pool = [
        {
            "table_id": "B19013",
            "title": "Median Household Income",
            "universe": "Households",
            "members": [],
        }
    ]
    assert assemble("x", record).universe == "Households"


def test_alternatives_say_how_they_differ() -> None:
    record = ExecutionRecord()
    record.table_id = "B19013"
    record.universe = "Households"
    record.pool = [
        {
            "table_id": "B19013",
            "title": "Median Household Income",
            "universe": "Households",
            "members": ["B19013A"],
        },
        {
            "table_id": "B19113",
            "title": "Median Family Income",
            "universe": "Families",
            "members": [],
        },
        {
            "table_id": "B19001",
            "title": "Household Income",
            "universe": "Households",
            "members": [],
        },
        {
            "table_id": "B15003",
            "title": "Educational Attainment",
            "universe": "Population 25 years and over",
            "members": ["C15003"],
        },
        {
            "table_id": "B25044",
            "title": "Tenure by Vehicles Available",
            "universe": "Occupied housing units",
            "members": ["C25045"],
        },
        {
            "table_id": "B11001",
            "title": "Household Type",
            "universe": "Households",
            "members": [],
        },
    ]
    by_id = {item.table_id: item for item in assemble("x", record).alternatives}
    assert by_id["B19013A"].reason == "race iteration"
    assert by_id["B19013A"].title == "Median Household Income"
    assert by_id["B19013A"].universe == "Households"
    assert by_id["B19113"].reason == "universe"
    assert by_id["B19113"].title == "Median Family Income"
    assert by_id["B19113"].universe == "Families"
    assert by_id["B19001"].reason == "distribution versus median"
    assert by_id["C15003"].reason == "related table"
    assert by_id["C25045"].reason == "related table"
    assert by_id["B11001"].reason == "related table"
    assert "B19013" not in by_id


def test_collapsed_reason_is_relative_to_the_selection() -> None:
    record = ExecutionRecord()
    record.table_id = "B15003"
    record.universe = "Population 25 years and over"
    record.pool = [
        {
            "table_id": "B15003",
            "title": "Educational Attainment",
            "universe": "Population 25 years and over",
            "members": ["C15003"],
        },
        {
            "table_id": "B19013",
            "title": "Median Household Income",
            "universe": "Households",
            "members": ["B19013A"],
        },
    ]
    by_id = {item.table_id: item.reason for item in assemble("x", record).alternatives}
    assert by_id["C15003"] == "collapsed table"
    assert by_id["B19013"] == "universe"
    assert by_id["B19013A"] == "related table"


def test_a_collapsed_member_is_not_a_race_iteration_of_the_pick() -> None:
    record = ExecutionRecord()
    record.table_id = "B15003A"
    record.universe = "Population 25 years and over"
    record.pool = [
        {
            "table_id": "B15003",
            "title": "Educational Attainment",
            "universe": "Population 25 years and over",
            "members": ["C15003", "B15003A"],
        }
    ]
    by_id = {item.table_id: item.reason for item in assemble("x", record).alternatives}
    assert by_id["C15003"] == "collapsed table"
    assert by_id["B15003"] == "race iteration"


def test_selected_member_uses_the_parent_title() -> None:
    record = ExecutionRecord()
    record.table_id = "B19013A"
    record.universe = "Households"
    record.pool = [
        {
            "table_id": "B19013",
            "title": "Median Household Income",
            "universe": "Households",
            "members": ["B19013A"],
        },
        {
            "table_id": "B19001",
            "title": "Household Income",
            "universe": "Households",
            "members": [],
        },
    ]
    by_id = {item.table_id: item.reason for item in assemble("x", record).alternatives}
    assert by_id["B19001"] == "distribution versus median"
    assert by_id["B19013"] == "race iteration"


def test_no_selection_does_not_label_pool_members_as_collapsed() -> None:
    record = ExecutionRecord()
    record.pool = [
        {
            "table_id": "B15003",
            "title": "Educational Attainment",
            "universe": "Population 25 years and over",
            "members": ["C15003", "B15003A"],
        }
    ]
    by_id = {item.table_id: item.reason for item in assemble("x", record).alternatives}
    assert by_id["C15003"] == "related table"
    assert by_id["B15003A"] == "related table"
    assert by_id["B15003"] == "related table"


def test_selecting_a_collapsed_member_labels_the_parent() -> None:
    record = ExecutionRecord()
    record.table_id = "C15003"
    record.universe = "Population 25 years and over"
    record.pool = [
        {
            "table_id": "B15003",
            "title": "Educational Attainment",
            "universe": "Population 25 years and over",
            "members": ["C15003"],
        }
    ]
    by_id = {item.table_id: item.reason for item in assemble("x", record).alternatives}
    assert by_id["B15003"] == "collapsed table"
    assert "C15003" not in by_id


async def test_universe_comes_from_the_requested_vintage() -> None:
    record = ExecutionRecord()
    record.pool = [
        {
            "table_id": "B01003",
            "title": "Total Population",
            "universe": "Total population",
            "members": [],
        }
    ]
    record.geography = _harris()
    record.geographies = [_harris()]
    facts = {
        "acs5": {
            2024: {"B01003": {"universe": "Total population", "variables": ["001E"]}},
            2019: {"B01003": {"universe": "Total population (2019)", "variables": ["001E"]}},
        }
    }
    tools = _tools(record)
    tools["build_url"] = BuildUrlTool(
        allowed_tables=lambda: {"B01003"},
        latest_vintage=lambda dataset: 2024,
        table_facts=lambda dataset, year, table_id: (
            facts.get(dataset, {}).get(year, {}).get(table_id)
        ),
        last_geography=lambda: record.geography,
        allowed_geographies=lambda: {("county:201", "state:48", "acs5")},
    )
    queue = [
        {
            "content": "",
            "tool_calls": [
                {"id": "1", "name": "build_url", "args": {"table_id": "B01003", "vintage": 2019}}
            ],
        },
        {"content": "done", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        if not openai_tools:
            return {"content": "", "tool_calls": []}
        return queue.pop(0)

    response = await run_ask("population", complete=complete, tools=tools, record=record)
    assert response.universe == "Total population (2019)"
    assert "/2019/acs/acs5" in response.urls[0]


async def test_fetch_with_no_rows_still_returns_the_url() -> None:
    record = ExecutionRecord()
    record.pool = [{"table_id": "B01003", "universe": "Total population", "members": []}]
    record.geography = _harris()
    record.geographies = [_harris()]
    tools = _tools(record)
    tools["fetch_data"] = FetchDataTool(
        last_url=lambda: record.url,
        census_key=lambda: "secret",
        http_get=lambda url: (200, [["NAME", "GEO_ID", "B01003_001E", "B01003_001M"]]),
    )
    queue = [
        {
            "content": "",
            "tool_calls": [{"id": "1", "name": "build_url", "args": {"table_id": "B01003"}}],
        },
        {"content": "", "tool_calls": [{"id": "2", "name": "fetch_data", "args": {}}]},
        {"content": "No rows.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        return queue.pop(0)

    response = await run_ask("population", complete=complete, tools=tools, record=record)
    assert response.urls
    assert "key=" not in response.urls[0]
    assert "/2024/acs/acs5" in response.urls[0]
    assert response.rows == []
    assert response.moe == []
    assert response.geoid == "0500000US48201"


async def test_aborted_loop_still_returns_every_contract_field() -> None:
    record = ExecutionRecord()
    tools = _tools(record)
    queue = [
        {
            "content": "trying",
            "tool_calls": [
                {"id": "1", "name": "fetch_data", "args": {}},
                {"id": "2", "name": "fetch_data", "args": {}},
            ],
        }
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages, openai_tools
        return queue.pop(0)

    response = await run_ask("population", complete=complete, tools=tools, record=record)
    assert list(response.model_dump()) == list(CONTRACT_FIELDS)
    assert response.urls == []
    assert "secret" not in response.answer
    assert "key=" not in response.answer


_SPLIT_REPLY = {
    "content": '{"parents": ["Ohio", "Michigan"], "unit": "county", "listing": true}',
    "tool_calls": [],
}


async def test_split_call_runs_beside_the_loop_and_finish_reuses_it(monkeypatch: Any) -> None:
    seen: list[Any] = []
    order: list[str] = []

    async def spy(dispatch: Any, tools: Any, record: Any, split: Any = None) -> None:
        seen.append(await split if split else None)

    async def complete(messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]) -> dict:
        if openai_tools:
            order.append("loop-start")
            await asyncio.sleep(0.01)
            order.append("loop-end")
            return {"content": "done", "tool_calls": []}
        order.append("split")
        return _SPLIT_REPLY

    monkeypatch.setattr("src.ask.finish_tools", spy)
    record = ExecutionRecord()
    await run_ask("anything", complete=complete, tools=_tools(record), record=record)
    assert order.index("split") < order.index("loop-end")
    assert order.count("split") == 1
    assert [(item["parents"], item["unit"]) for item in seen] == [(["Ohio", "Michigan"], "county")]


async def test_failing_split_call_never_fails_the_request(monkeypatch: Any) -> None:
    seen: list[Any] = []

    async def spy(dispatch: Any, tools: Any, record: Any, split: Any = None) -> None:
        seen.append(await split if split else None)

    async def complete(messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]) -> dict:
        if not openai_tools:
            raise OSError("rate limited")
        return {"content": "done", "tool_calls": []}

    monkeypatch.setattr("src.ask.finish_tools", spy)
    record = ExecutionRecord()
    response = await run_ask("anything", complete=complete, tools=_tools(record), record=record)
    assert response.answer == "done" and seen == [None]


async def test_split_task_is_cancelled_when_the_loop_raises() -> None:
    started = asyncio.Event()
    cancelled: list[bool] = []

    async def complete(messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]) -> dict:
        if not openai_tools:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise
        await started.wait()
        raise ValueError("loop broke")

    record = ExecutionRecord()
    with pytest.raises(ValueError):
        await run_ask("anything", complete=complete, tools=_tools(record), record=record)
    await asyncio.sleep(0)
    assert cancelled == [True]


async def test_a_plan_that_names_the_places_never_asks_the_model_to_split() -> None:
    calls: list[bool] = []

    async def complete(messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]) -> dict:
        calls.append(bool(openai_tools))
        return {"content": "done", "tool_calls": []}

    record = ExecutionRecord()
    plan = ResultPlan(table_id="B01003", geographies=[DANE])
    await run_ask("anything", complete=complete, tools=_tools(record), record=record, override=plan)
    assert calls and all(calls)


def _stub_pool(*table_ids: str) -> list[dict[str, Any]]:
    return [
        {"table_id": table_id, "title": "", "universe": "Households", "members": []}
        for table_id in table_ids
    ]


def _with_search(
    tools: dict[str, Any], hits_by_question: dict[str, list[str]], calls: list[str]
) -> None:
    def search(question: str, k: int = 10) -> list[str]:
        calls.append(question)
        return hits_by_question.get(question, [])[:k]

    tools["search_tables"] = SearchTablesTool(
        search=search,
        describe=_describe,
        select=lambda _question, hits: hits[-1]["table_id"],
    )


@pytest.mark.parametrize(
    ("question", "pool", "expected"),
    [
        ("median family income in Harris County", ["B19013", "B19113"], "B19013"),
        ("poverty in Harris County", ["B28002", "B17001"], "B28002"),
        ("median gross rent in Harris County", ["B01003", "B25064"], "B01003"),
    ],
)
async def test_finish_with_a_pool_builds_its_first_table_without_searching(
    question: str, pool: list[str], expected: str
) -> None:
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    calls: list[str] = []
    _with_search(tools, {}, calls)
    record.pool = _stub_pool(*pool)
    record.geography = _harris()
    record.geographies = [_harris()]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    await finish_tools(dispatch, tools, record)
    assert calls == []
    assert record.table_id == expected
    assert f"{expected}_001E" in str(record.url)


async def test_finish_builds_the_plan_table_when_retrieval_returns_nothing() -> None:
    question = "median family income in Harris County"
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    calls: list[str] = []
    _with_search(tools, {}, calls)
    record.override = ResultPlan(table_id="B19001")
    record.geography = _harris()
    record.geographies = [_harris()]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    await finish_tools(dispatch, tools, record)
    assert calls == [question]
    assert record.pool == []
    assert record.table_id == "B19001"


@pytest.mark.parametrize(
    ("question", "retrieved", "expected"),
    [
        ("median gross rent in Harris County", ["B19013", "B01003"], "B01003"),
        ("poverty in Harris County", ["B27001", "B28002"], "B28002"),
        ("number of cell phones in Harris County", ["B19001", "B19113"], "B19113"),
    ],
)
async def test_finish_with_an_empty_pool_searches_once_and_builds_the_selector_pick(
    question: str, retrieved: list[str], expected: str
) -> None:
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    calls: list[str] = []
    _with_search(tools, {question: retrieved}, calls)
    await finish_tools(dispatch, tools, record)
    assert calls == [question]
    assert [hit["table_id"] for hit in record.pool][0] == expected
    assert sorted(hit["table_id"] for hit in record.pool) == sorted(retrieved)
    assert record.table_id == expected


async def test_a_pick_outside_the_pool_leaves_the_pool_as_the_alternatives() -> None:
    question = "median gross rent in Harris County"
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    calls: list[str] = []
    _with_search(tools, {question: ["B19013", "B19113"]}, calls)
    tools["search_tables"].select = lambda _question, _hits: "B25064"
    response = await run_ask(question, complete=_stopped(), tools=tools, record=record)
    assert response.table_id == "B19013"
    listed = {item.table_id for item in response.alternatives}
    assert "B19113" in listed
    assert "B25064" not in {response.table_id, *listed}
    assert "B25064" not in " ".join(response.urls)


@pytest.mark.parametrize("override", [None, ResultPlan(dataset="acs5")])
async def test_the_selector_reads_the_users_question_not_the_models_copy(
    override: ResultPlan | None,
) -> None:
    read: list[str] = []

    def select(question: str, hits: list[dict[str, Any]]) -> str:
        read.append(question)
        return hits[0]["table_id"]

    tool = SearchTablesTool(
        search=lambda question, k=10: ["B01003", "B19013"][:k], describe=_describe, select=select
    )
    record = ExecutionRecord()
    record.override = override
    record.question = "population by county, with margins of error"
    call = {"id": "1", "args": {"question": "population", "topic": "population"}}
    await dispatch(tool, call, record)
    assert read == ["population by county, with margins of error"]


async def test_a_loop_with_no_recorded_question_keeps_the_models_argument() -> None:
    read: list[str] = []

    def select(question: str, hits: list[dict[str, Any]]) -> str:
        read.append(question)
        return hits[0]["table_id"]

    tool = SearchTablesTool(
        search=lambda question, k=10: ["B01003", "B19013"][:k], describe=_describe, select=select
    )
    await dispatch(tool, {"id": "1", "args": {"question": "population"}}, ExecutionRecord())
    assert read == ["population"]


async def test_a_plan_pins_the_dataset_the_selector_pool_is_filtered_for() -> None:
    seen: list[str] = []
    tool = SearchTablesTool(
        search=lambda question, k=10: ["B01003", "B19013"][:k],
        describe=_describe,
        select=lambda question, hits: hits[0]["table_id"],
        published=lambda dataset, table_id: seen.append(dataset) is None,
    )
    record = ExecutionRecord()
    record.override = ResultPlan(dataset="acs1")
    await dispatch(tool, {"id": "1", "args": {"question": "population", "dataset": "acs5"}}, record)
    assert set(seen) == {"acs1"}


async def test_finish_searches_the_dataset_the_question_asks_for() -> None:
    question = "1-year ACS median family income in Harris County"
    record = ExecutionRecord(question=question)
    tools = _tools(record)
    seen: list[str] = []
    tools["search_tables"] = SearchTablesTool(
        search=lambda question, k=10: ["B19013", "B19113"][:k],
        describe=_describe,
        select=lambda question, hits: hits[0]["table_id"],
        published=lambda dataset, table_id: seen.append(dataset) is None,
    )
    record.geography = _harris()
    record.geographies = [_harris()]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    await finish_tools(dispatch, tools, record)
    assert seen and set(seen) == {"acs1"}


def _limit_tools(record: ExecutionRecord, sent: list[str]) -> dict[str, Any]:
    suffixes = [f"{i:03d}E" for i in range(1, 50)]
    facts = {
        "B01001": {"universe": "Total population", "variables": suffixes},
        "B19013": {"universe": "Households", "variables": ["001E"]},
    }
    record.pool = [{"table_id": "B01001", "universe": "Total population", "members": []}]
    record.geography = _harris()
    record.geographies = [_harris()]

    def http_get(url: str) -> tuple[int, Any]:
        sent.append(url)
        header = parse_qs(urlsplit(url).query)["get"][0].split(",")
        values = ["Harris County, Texas", "0500000US48201", *["1"] * (len(header) - 2)]
        return 200, [[*header, "state", "county"], [*values, "48", "201"]]

    return {
        "build_url": BuildUrlTool(
            allowed_tables=lambda: set(facts),
            latest_vintage=lambda dataset: 2024,
            table_facts=lambda dataset, year, table_id: facts.get(table_id),
            last_geography=lambda: record.geography,
            allowed_geographies=lambda: {
                (geo.for_spec, geo.in_spec, geo.dataset) for geo in record.geographies
            },
        ),
        "fetch_data": FetchDataTool(
            last_url=lambda: record.url,
            census_key=lambda: "secret",
            http_get=http_get,
            prior_fetch=lambda: record.previous_fetch,
            question_years=lambda: record.build_years,
        ),
    }


def _build_call(call_id: str, count: int, **args: Any) -> dict[str, Any]:
    variables = [f"B01001_{i:03d}E" for i in range(1, count + 1)]
    return {
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "name": "build_url",
                "args": {"table_id": "B01001", "variables": variables, **args},
            }
        ],
    }


def _refused(response: Any, record: ExecutionRecord) -> list[str]:
    """Each refused URL, key-redacted in `refused_urls`; the one variable_limit_exceeded holds
    every refusal's counts and no URL, so its size does not grow with the URLs."""
    limit = [w.detail for w in response.warnings if w.code == "variable_limit_exceeded"]
    urls = list(dict.fromkeys(url for refusal in record.refusals for url in refusal.display_urls))
    assert limit == [" | ".join(dict.fromkeys(r.detail for r in record.refusals))]
    assert response.refused_urls == urls and urls and all("key=" not in url for url in urls)
    assert not set(urls) & set(response.urls)  # urls[] holds only what was sent or built
    return urls


async def test_over_limit_build_is_shown_with_a_warning_and_never_fetched() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    queue = [
        _build_call("1", 25),
        {"content": "", "tool_calls": [{"id": "2", "name": "fetch_data", "args": {}}]},
        {"content": "Here is the age breakdown.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages
        return queue.pop(0) if openai_tools else {"content": ""}  # the split call has no tools

    response = await run_ask("age by sex", complete=complete, tools=tools, record=record)
    assert queue == []
    assert sent == []
    assert record.url is None
    assert response.rows == []
    assert response.urls == []
    assert _widths(_refused(response, record)) == [52]


async def test_finish_does_not_build_a_default_url_after_an_over_limit_failure() -> None:
    record = ExecutionRecord(question="age by sex")
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    variables = [f"B01001_{i:03d}E" for i in range(1, 31)]
    await dispatch(
        tools["build_url"],
        {"id": "1", "args": {"table_id": "B01001", "variables": variables}},
        record,
    )
    await finish_tools(dispatch, tools, record, None)
    assert sent == []
    assert record.url is None
    assert [t["tool"] for t in record.timings] == ["build_url"]


async def test_model_reads_the_limit_and_retries_with_fewer_estimates() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    seen: list[str] = []
    queue = [
        _build_call("1", 30),
        _build_call("2", 24),
        {"content": "", "tool_calls": [{"id": "3", "name": "fetch_data", "args": {}}]},
        {"content": "Here are 24 age groups.", "tool_calls": []},
    ]

    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        if not openai_tools:
            return {"content": ""}  # the split call beside the loop
        seen.extend(str(m["output"]) for m in messages if m.get("type") == "function_call_output")
        return queue.pop(0)

    response = await run_ask("age by sex", complete=complete, tools=tools, record=record)
    assert queue == []
    first = "".join(c if c.isdigit() else " " for c in seen[0]).split()
    assert {"30", "62", "50", "24"} <= set(first)
    assert [len(parse_qs(urlsplit(url).query)["get"][0].split(",")) for url in sent] == [50]
    assert response.rows
    # the fitting retry is the only URL fetched; the refused one is shown in the warning
    assert _widths(response.urls) == [50]
    assert _widths(_refused(response, record)) == [62]
    numbers = "".join(c if c.isdigit() else " " for c in record.refusals[0].detail).split()
    assert {"30", "62", "50"} <= set(numbers)  # refused: 30 estimates, 62 get variables
    assert numbers.count("24") == 1  # the maximum; no delivered count is claimed


async def test_a_geography_repair_after_a_fitting_retry_rebuilds_and_keeps_rows() -> None:
    record = ExecutionRecord(question="1-year ACS age by sex in Harris County")
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    tools["resolve_geography"] = _geo_tool()
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    for call_id, count in (("1", 30), ("2", 20)):
        variables = [f"B01001_{i:03d}E" for i in range(1, count + 1)]
        args = {"table_id": "B01001", "variables": variables}
        await dispatch(tools["build_url"], {"id": call_id, "args": args}, record)
    await dispatch(tools["fetch_data"], {"id": "3", "args": {}}, record)
    await finish_tools(dispatch, tools, record, None)  # the acs1 repair re-resolves geography
    response = assemble("", record)
    tail = [t["tool"] for t in record.timings][-3:]
    assert tail == ["resolve_geography", "build_url", "fetch_data"]
    assert [urlsplit(url).path for url in sent] == ["/data/2024/acs/acs5", "/data/2024/acs/acs1"]
    assert response.rows
    assert (response.table_id, response.universe) == ("B01001", "Total population")
    assert 62 not in _widths(response.urls)
    assert _widths(_refused(response, record)) == [62]


def _widths(urls: list[str]) -> list[int]:
    return [len(parse_qs(urlsplit(url).query)["get"][0].split(",")) for url in urls]


def _scripted(queue: list[dict[str, Any]]) -> Any:
    async def complete(
        messages: list[dict[str, Any]], openai_tools: list[dict[str, Any]]
    ) -> dict[str, Any]:
        _ = messages
        return queue.pop(0) if openai_tools else {"content": ""}  # the split call has no tools

    return complete


_FETCH = {"content": "", "tool_calls": [{"id": "f", "name": "fetch_data", "args": {}}]}


async def test_over_limit_answer_names_its_table_and_a_plan_without_variables() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    queue = [_build_call("1", 30), {"content": "Here is the age breakdown.", "tool_calls": []}]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    assert response.rows == []
    assert (response.table_id, response.universe) == ("B01001", "Total population")
    plan = response.plan
    assert (plan.table_id, plan.variables, plan.years, plan.requested_years, plan.dataset) == (
        "B01001",
        [],
        [],
        [],
        "acs5",
    )
    assert [geo.for_spec for geo in plan.geographies] == ["county:201"]
    assert "B01001" not in [alternative.table_id for alternative in response.alternatives]


async def test_a_plan_strip_resubmission_of_an_over_limit_answer_lets_the_model_pick() -> None:
    record = ExecutionRecord()
    queue = [_build_call("1", 30), {"content": "Too many.", "tool_calls": []}]
    first = await run_ask(
        "age by sex", complete=_scripted(queue), tools=_limit_tools(record, []), record=record
    )
    edited = ResultPlan.model_validate(
        {**first.plan.model_dump(), "years": [2023], "requested_years": [2023]}
    )
    again, sent = ExecutionRecord(), []
    queue = [_build_call("2", 24), dict(_FETCH), {"content": "Here it is.", "tool_calls": []}]
    response = await run_ask(
        "age by sex",
        complete=_scripted(queue),
        tools=_limit_tools(again, sent),
        record=again,
        override=edited,
    )
    assert _widths(sent) == [50]
    assert response.rows and response.plan.years == [2023]
    assert "variable_limit_exceeded" not in [warning.code for warning in response.warnings]


async def test_a_refusal_after_a_fetch_leaves_that_fetch_as_the_answer() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    queue = [
        _build_call("1", 5),
        {"content": "", "tool_calls": [{"id": "2", "name": "fetch_data", "args": {}}]},
        _build_call("3", 30),
        {"content": "Here are five age groups.", "tool_calls": []},
    ]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    assert queue == []
    assert _widths(sent) == [12]  # no default is fetched in place of the fetch
    assert _widths(response.urls) == [12]
    estimates = [key for key in response.rows[0] if key.startswith("B01001_") and key[-1] == "E"]
    assert estimates == [f"B01001_{i:03d}E" for i in range(1, 6)]
    assert (response.table_id, response.plan.variables[-1]) == ("B01001", "B01001_005E")
    assert _widths(_refused(response, record)) == [62]


async def test_a_refusal_after_fetching_another_table_keeps_that_table() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)  # the pool's first table is B01001
    other = {"table_id": "B19013", "variables": ["B19013_001E"]}
    queue = [
        {"content": "", "tool_calls": [{"id": "1", "name": "build_url", "args": other}]},
        dict(_FETCH),
        _build_call("3", 30),
        {"content": "Median household income is below.", "tool_calls": []},
    ]
    response = await run_ask("income", complete=_scripted(queue), tools=tools, record=record)
    assert queue == []
    assert [parse_qs(urlsplit(url).query)["get"][0] for url in sent] == [
        "NAME,GEO_ID,B19013_001E,B19013_001M"
    ]
    assert (response.table_id, response.universe) == ("B19013", "Households")
    assert "B19013_001E" in response.rows[0]
    assert _widths(_refused(response, record)) == [62]


async def test_over_limit_comparison_shows_its_url_at_every_place() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    dallas = _harris(name="Dallas County, Texas", geoid="0500000US48113", for_spec="county:113")
    record.geographies = [_harris(), dallas]
    record.geo_status = {"legal": True, "nested": True, "compare": True, "compare_count": 2}
    queue = [_build_call("1", 30), {"content": "Too many.", "tool_calls": []}]
    response = await run_ask(
        "age by sex, two counties", complete=_scripted(queue), tools=tools, record=record
    )
    assert sent == [] and response.urls == []
    refused = _refused(response, record)
    assert _widths(refused) == [62, 62]
    shown = [parse_qs(urlsplit(url).query)["for"][0] for url in refused]
    assert shown == ["county:201", "county:113"]


async def test_over_limit_url_outside_a_comparison_is_shown_as_built() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    dallas = _harris(name="Dallas County, Texas", geoid="0500000US48113", for_spec="county:113")
    record.geographies = [_harris(), dallas]
    record.geo_status = {"legal": True, "nested": True, "compare": False}
    call = _build_call("1", 30)
    call["tool_calls"][0]["args"].update(for_spec="county:113", in_spec="state:48")
    queue = [call, {"content": "Too many.", "tool_calls": []}]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    shown = [parse_qs(urlsplit(url).query)["for"][0] for url in _refused(response, record)]
    assert shown == ["county:113"]
    response = assemble("", record)  # assembling again neither stores nor re-fans the refusal
    assert record.retained_urls == [] and response.urls == []
    shown = [parse_qs(urlsplit(url).query)["for"][0] for url in _refused(response, record)]
    assert shown == ["county:113"]


async def test_a_repaired_listing_keeps_the_refused_url_as_built_and_builds_no_default() -> None:
    record = ExecutionRecord(question="age by sex for counties in two states")
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    tools["resolve_geography"] = object()
    wild = [
        GeoSpec(level="county", name=name, for_spec="county:*", in_spec=f"state:{state}")
        for name, state in (("m", "26"), ("a", "01"), ("b", "02"))
    ]
    record.geographies, record.geography = [wild[0]], wild[0]
    variables = [f"B01001_{i:03d}E" for i in range(1, 31)]
    call = {"id": "1", "args": {"table_id": "B01001", "variables": variables}}
    await dispatch(tools["build_url"], call, record)

    async def repair(tool: Any, call: dict[str, Any], rec: Any) -> str:
        if call["id"] != "resolve_geography":
            return await dispatch(tool, call, rec)
        rec.geographies, rec.geography = wild[1:], wild[1]
        rec.geo_status = {"legal": True, "nested": True, "compare": True, "compare_count": 2}
        return ""

    async def split() -> dict[str, Any]:
        return {"parents": ["A", "B"], "unit": "county", "frame": {}}

    await finish_tools(repair, tools, record, split())
    response = assemble("", record)
    assert sent == []
    assert [t["tool"] for t in record.timings] == ["build_url"]
    refused = _refused(response, record)
    assert [parse_qs(urlsplit(url).query)["in"][0] for url in refused] == ["state:26"]
    assert [geo.in_spec for geo in response.plan.geographies] == ["state:01", "state:02"]


async def test_an_answer_from_another_table_keeps_its_table_beside_the_refusal() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    other = {"table_id": "B19013", "variables": ["B19013_001E"]}
    queue = [
        _build_call("1", 30),
        {"content": "", "tool_calls": [{"id": "2", "name": "build_url", "args": other}]},
        dict(_FETCH),
        {"content": "Here it is.", "tool_calls": []},
    ]
    response = await run_ask("income", complete=_scripted(queue), tools=tools, record=record)
    assert (response.table_id, response.universe) == ("B19013", "Households")
    assert (response.plan.table_id, response.plan.variables) == ("B19013", ["B19013_001E"])
    assert _widths(sent) == [4]
    assert _widths(response.urls) == [4]
    assert _widths(_refused(response, record)) == [62]


async def test_limit_warning_survives_a_later_build_failure_of_another_kind() -> None:
    record = ExecutionRecord(question="age by sex")
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    variables = [f"B01001_{i:03d}E" for i in range(1, 31)]
    over = {"id": "1", "args": {"table_id": "B01001", "variables": variables}}
    await dispatch(tools["build_url"], over, record)
    unknown = {"id": "2", "args": {"table_id": "B01001", "variables": ["B01001_999E"]}}
    with pytest.raises(RuntimeError):  # the second strike ends the loop; finish_tools runs next
        await dispatch(tools["build_url"], unknown, record)
    assert record.timings[-1]["ok"] is False
    await finish_tools(dispatch, tools, record, None)
    response = assemble("", record)
    assert sent == []
    assert [t["tool"] for t in record.timings] == ["build_url", "build_url"]
    assert response.urls == [] and _widths(_refused(response, record)) == [62]
    assert (response.table_id, response.plan.table_id) == ("B01001", "B01001")


async def test_an_over_limit_refusal_is_an_ordinary_build_url_strike() -> None:
    record = ExecutionRecord(question="age by sex")
    tools = _limit_tools(record, [])
    unknown = {"id": "1", "args": {"table_id": "B01001", "variables": ["B01001_999E"]}}
    await dispatch(tools["build_url"], unknown, record)
    variables = [f"B01001_{i:03d}E" for i in range(1, 31)]
    over = {"id": "2", "args": {"table_id": "B01001", "variables": variables}}
    with pytest.raises(RuntimeError):  # the second consecutive failure, whatever its kind
        await dispatch(tools["build_url"], over, record)
    assert [t["ok"] for t in record.timings] == [False, False]
    assert [(r.estimates, r.get_count, r.limit, r.maximum) for r in record.refusals] == [
        (30, 62, 50, 24)
    ]


async def test_a_refusal_after_a_success_is_a_first_strike_and_the_model_rebuilds() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    queue = [
        _build_call("1", 30),
        _build_call("2", 24),
        dict(_FETCH),
        _build_call("4", 26),  # another refusal, not consecutively
        _build_call("5", 24),
        dict(_FETCH),
        {"content": "Here it is.", "tool_calls": []},
    ]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    assert queue == []
    assert _widths(sent) == [50, 50]
    assert response.rows
    # one warning per answer, stating both refusals' own numbers; both URLs in refused_urls
    assert [(r.estimates, r.get_count) for r in record.refusals] == [(30, 62), (26, 54)]
    assert _widths(_refused(response, record)) == [62, 54]


async def test_a_pinned_over_limit_plan_ends_the_run_with_one_limit_warning() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    variables = [f"B01001_{i:03d}E" for i in range(1, 31)]
    plan = ResultPlan(table_id="B01001", variables=variables)
    queue = [_build_call(str(n), 24) for n in range(20)]  # the model keeps retrying with 24
    response = await run_ask(
        "age by sex", complete=_scripted(queue), tools=tools, record=record, override=plan
    )
    assert [t["tool"] for t in record.timings] == ["build_url", "build_url"]
    assert sent == [] and response.urls == []
    assert len(record.refusals) == 2 and _widths(_refused(response, record)) == [62]
    assert (response.table_id, response.plan.variables) == ("B01001", [])


def _build_span(call_id: str, start: int, end: int) -> dict[str, Any]:
    variables = [f"B01001_{i:03d}E" for i in range(start, end + 1)]
    return {
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "name": "build_url",
                "args": {"table_id": "B01001", "variables": variables},
            }
        ],
    }


def _years_in(urls: list[str]) -> list[str]:
    return [urlsplit(url).path.split("/")[2] for url in urls]


@pytest.mark.parametrize(
    ("source", "years"),
    [(source, years) for source in ("build", "frame") for years in ([2019], [2019, 2024], [2024])]
    + [("plan", [2019, 2024])]
    + [(source, years) for source in ("build", "frame") for years in ([2018], [2017, 2018])]
    + [("plan", [2018]), ("vintage", [2018])],
)
async def test_historical_selection_survives_build_and_recovery(
    source: str, years: list[int]
) -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)

    def facts(dataset: str, year: int, table: str) -> dict[str, Any] | None:
        if dataset != "acs5" or table != "B01001" or year == 2017:
            return None
        variables = ["001E", "002E"] if year == 2019 else ["001E"]
        return {"variables": variables, "universe": "Total population"}

    tools["build_url"].table_facts = tools["fetch_data"].table_facts = facts
    build = _build_span("b", 2, 2)
    if source == "build":
        build["tool_calls"][0]["args"]["years"] = years
    elif source == "vintage":
        build["tool_calls"][0]["args"]["vintage"] = years[0]
    plan = ResultPlan(table_id="B01001", requested_years=years) if source == "plan" else None
    queue = [build, {"content": "Done"}]

    async def complete(messages: Any, schemas: Any) -> dict[str, Any]:
        return (
            queue.pop(0)
            if schemas
            else {"content": json.dumps({"years": years if source == "frame" else []})}
        )

    result = await run_ask(
        "Historical measure", complete=complete, tools=tools, record=record, override=plan
    )
    if 2019 not in years:
        assert not sent and not result.rows and not result.urls
        assert "B01001_002E" in result.answer
        assert all(str(year) in result.answer for year in years)
        assert ("2024" in result.answer) == (2024 in years)
        assert result.requested_years == result.plan.requested_years == years
        assert result.attempted_years == result.plan.years == []
        assert result.omitted_years == years
        assert result.omission_reasons == ["variable_not_in_vintage"] * len(years)
        return
    assert result.plan.requested_years == years
    assert result.plan.variables == ["B01001_002E"]
    assert result.attempted_years == [2019]
    assert result.omitted_years == [year for year in years if year != 2019]
    assert _years_in(sent) == ["2019"]
    assert parse_qs(urlsplit(sent[0]).query)["get"] == ["NAME,GEO_ID,B01001_002E,B01001_002M"]
    assert result.rows[0]["B01001_002E"] == result.moe[0]["B01001_002M"] == "1"


@pytest.mark.parametrize("selection", [{}, {"variables": []}, {"variables": ["001E"]}])
async def test_unavailable_fixed_vintage_keeps_the_requested_total(selection: dict) -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    tools["build_url"].table_facts = lambda dataset, year, table: (
        {"variables": ["001E"], "universe": "Households"} if year == 2024 else None
    )
    args = {"table_id": "B01001", "vintage": 2018, **selection}
    queue = [{"tool_calls": [{"id": "b", "name": "build_url", "args": args}]}, {"content": "Done"}]
    result = await run_ask(
        "Historical total", complete=_scripted(queue), tools=tools, record=record
    )
    assert not sent and not result.urls and not result.rows
    assert result.plan.requested_years == result.requested_years == result.omitted_years == [2018]
    assert result.plan.years == result.attempted_years == []
    assert result.omission_reasons == ["variable_not_in_vintage"]


@pytest.mark.parametrize("scenario", ["overlap", "failed", "multiple", "acs1"])
async def test_universe_describes_only_returned_releases(scenario: str) -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    years = [2018, 2019] if scenario in {"overlap", "acs1"} else [2018, 2024]
    count = 21 if scenario == "multiple" else 1  # The narrative displays its first 20 figures.

    def facts(dataset: str, year: int, table: str) -> dict[str, Any]:
        if dataset == "acs1":
            universe = "Workers"
        elif year == 2018:
            universe = "Households"
        else:
            universe = "Families" if scenario in {"overlap", "acs1"} else "Hshld"
        return {"variables": [f"{i:03d}E" for i in range(1, count + 1)], "universe": universe}

    tools["build_url"].table_facts = tools["fetch_data"].table_facts = facts
    if scenario in {"overlap", "acs1"}:
        tools["fetch_data"].published = lambda dataset: (
            set(years) if dataset == "acs5" or scenario == "acs1" else set()
        )
    get = tools["fetch_data"].http_get
    if scenario == "failed":
        tools["fetch_data"].http_get = lambda url: (
            (500, "unavailable") if "/2024/" in url else get(url)
        )
    queue = [_build_call("b", count, years=years), {"content": "Done"}]
    result = await run_ask(
        "Historical total", complete=_scripted(queue), tools=tools, record=record
    )
    returned = [int(row["year"]) for row in result.rows]
    assert result.requested_years == years
    if scenario == "multiple":
        assert returned == years
        assert "2018: Households" in result.universe and "2024: Hshld" in result.universe
        assert (
            "2018: Universe: Households" in result.answer
            and "2024: Universe: Hshld" in result.answer
        )
    elif scenario == "acs1":
        assert returned == years and all(row["dataset"] == "acs1" for row in result.rows)
        assert result.universe == "Workers" and "Universe: Workers" in result.answer
    else:
        assert returned == [2018]
        assert (result.omitted_years if scenario == "overlap" else result.failed_years) == [
            years[1]
        ]
        assert result.universe == "Households" and "Universe: Households" in result.answer


async def test_failed_fixed_template_distinguishes_omitted_year_reasons() -> None:
    record = ExecutionRecord(published_vintages=lambda dataset: {2019})
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    tools["build_url"].table_facts = lambda dataset, year, table: None
    years = [2019, 2020, 2026]
    build = _build_call("b", 1, years=years, vintage=2020, dataset="acs1")
    queue = [build, {"content": "Done"}]
    result = await run_ask("Historic total", complete=_scripted(queue), tools=tools, record=record)
    assert not sent and not result.rows and not result.attempted_years
    assert result.plan.requested_years == result.requested_years == result.omitted_years == years
    assert result.omission_reasons == ["no_url", "vintage_gap_2020", "unpublished_vintage"]


async def test_rejected_parent_repair_preserves_the_fetched_selection_and_next_chunk() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    tools["resolve_geography"] = _geo_tool(listing=lambda *args, **kwargs: [])
    queue = [_build_call("r", 30), _build_call("b", 24), _FETCH, {"content": "Done"}]
    split = {
        "listing": True,
        "parents": ["Fictional County, WI", "Invented County, WI"],
        "unit": "tract",
    }

    async def complete(messages: Any, schemas: Any) -> dict[str, Any]:
        return queue.pop(0) if schemas else {"content": json.dumps(split)}

    result = await run_ask("Age by sex", complete=complete, tools=tools, record=record)
    assert [step["tool"] for step in record.timings][-2:] == ["fetch_data", "resolve_geography"]
    assert len(sent) == 1 and result.rows[0]["B01001_001E"] == "1"
    assert all(w.code != "selection_replaced" for w in result.warnings)
    await dispatch(tools["build_url"], _build_span("next", 25, 30)["tool_calls"][0], record)
    await dispatch(tools["fetch_data"], {}, record)
    resumed = assemble("", record)
    assert set(resumed.plan.variables) == {f"B01001_{i:03d}E" for i in range(1, 31)}


async def test_a_narrower_rebuild_drops_the_replaced_estimate() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    queue = [
        _build_call("1", 1),
        dict(_FETCH),
        _build_span("3", 2, 2),
        dict(_FETCH, **{"tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]}),
        {"content": "Here.", "tool_calls": []},
    ]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    estimates = [key for key in response.rows[0] if key.startswith("B01001_") and key.endswith("E")]
    assert estimates == ["B01001_002E"]


async def test_a_failed_next_chunk_keeps_the_rows_already_fetched() -> None:
    record = ExecutionRecord()
    seen = {"n": 0}

    def http_get(url: str) -> tuple[int, Any]:
        seen["n"] += 1
        if seen["n"] > 1:
            return 500, "unavailable"
        header = parse_qs(urlsplit(url).query)["get"][0].split(",")
        values = ["Harris County, Texas", "0500000US48201", *["1"] * (len(header) - 2)]
        return 200, [[*header, "state", "county"], [*values, "48", "201"]]

    tools = _limit_tools(record, [])
    tools["fetch_data"] = FetchDataTool(
        last_url=lambda: record.url,
        census_key=lambda: "secret",
        http_get=http_get,
        prior_fetch=lambda: record.previous_fetch,
    )
    queue = [
        _build_call("1", 24),
        dict(_FETCH),
        _build_span("3", 25, 30),
        dict(
            _FETCH, **{"tool_calls": [{"id": "4", "name": "fetch_data", "args": {"append": True}}]}
        ),
        {"content": "", "tool_calls": [{"id": "5", "name": "fetch_data", "args": {}}]},
    ]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    estimates = [key for key in response.rows[0] if key.startswith("B01001_") and key.endswith("E")]
    assert estimates == [f"B01001_{i:03d}E" for i in range(1, 25)]
    assert any(not leg.ok for leg in response.legs)
    assert response.answer.splitlines()[0] == "fetch_data failed twice"


async def test_a_failed_rebuild_keeps_the_fetched_table() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    other = {"table_id": "B19013", "variables": ["B19013_001E"]}
    bogus = {
        "content": "",
        "tool_calls": [{"id": "b", "name": "build_url", "args": {"table_id": "BOGUS"}}],
    }
    queue = [
        _build_call("1", 30),
        {"content": "", "tool_calls": [{"id": "2", "name": "build_url", "args": other}]},
        dict(_FETCH),
        dict(bogus),
        {"content": "Income.", "tool_calls": []},
    ]
    response = await run_ask("income", complete=_scripted(queue), tools=tools, record=record)
    assert (response.table_id, response.universe) == ("B19013", "Households")
    assert "B19013_001E" in response.rows[0]


@pytest.mark.parametrize("fetch_args", [{}, {"append": None}])
async def test_two_fetched_chunks_are_not_silently_collapsed(fetch_args: dict[str, Any]) -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    queue = [
        _build_call("1", 30),
        _build_call("2", 24),
        dict(_FETCH),
        _build_span("4", 25, 30),
        {"tool_calls": [{"id": "5", "name": "fetch_data", "args": fetch_args}]},
        {"content": "Here are all the age groups you asked for.", "tool_calls": []},
    ]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    assert queue == []
    assert _widths(sent) == [50, 14]
    estimates = [key for key in response.rows[0] if key.startswith("B01001_") and key.endswith("E")]
    assert estimates == [f"B01001_{i:03d}E" for i in range(1, 31)]
    assert set(response.plan.variables) == set(estimates)
    assert _widths(response.urls) == [50, 14]
    again = ExecutionRecord()
    edited = response.plan.model_copy(update={"requested_years": [2019], "years": [2019]})
    replay = await run_ask(
        "age by sex",
        complete=_scripted([_build_span("1", 25, 30), _build_span("2", 25, 30)]),
        tools=_limit_tools(again, []),
        record=again,
        override=edited,
    )
    assert not replay.urls and _widths(replay.refused_urls) == [62]
    narrowed = edited.model_copy(update={"variables": estimates[24:]})
    again = ExecutionRecord()
    replay = await run_ask(
        "age by sex",
        complete=_scripted([_build_call("b", 1), dict(_FETCH), {"content": "Here."}]),
        tools=_limit_tools(again, []),
        record=again,
        override=narrowed,
    )
    assert _years_in(replay.urls) == ["2019"] and _widths(replay.urls) == [14]
    assert replay.plan.variables == estimates[24:] and not replay.refused_urls


async def test_resubmitting_a_refusal_plan_does_not_pin_one_vintage() -> None:
    prose = {"content": "Too many.", "tool_calls": []}
    for question, start, end, expect in (
        ("age by sex in Harris County from 2019 to 2023", 2019, 2023, ["2019"]),
        ("age by sex in Harris County from 2015 to 2024", 2015, 2024, ["2015", "2020"]),
    ):
        record = ExecutionRecord()
        first = await run_ask(
            question,
            complete=_scripted(
                [_build_call("1", 30, years=list(range(start, end + 1))), dict(prose)]
            ),
            tools=_limit_tools(record, []),
            record=record,
        )
        assert first.plan.years == [] and first.attempted_years == [] and first.urls == []
        sent: list[str] = []
        again = ExecutionRecord()
        queue = [_build_call("2", 1), dict(_FETCH), {"content": "Here.", "tool_calls": []}]
        await run_ask(
            question,
            complete=_scripted(queue),
            tools=_limit_tools(again, sent),
            record=again,
            override=first.plan,
        )
        assert _years_in(sent) == expect

    record = ExecutionRecord()
    call = _build_call("1", 30)
    call["tool_calls"][0]["args"]["vintage"] = 2019
    queue = [call, dict(_FETCH), dict(prose)]
    response = await run_ask(
        "age by sex", complete=_scripted(queue), tools=_limit_tools(record, []), record=record
    )
    assert response.plan.years == []
    assert response.plan.requested_years == [2019]


async def test_a_refusal_does_not_freeze_places_across_a_later_repair() -> None:
    record = ExecutionRecord(question="1-year ACS age by sex in Harris County")
    tools = _limit_tools(record, [])
    variables = [f"B01001_{i:03d}E" for i in range(1, 31)]
    await dispatch(
        tools["build_url"],
        {"id": "1", "args": {"table_id": "B01001", "variables": variables}},
        record,
    )
    wayne = _harris(
        name="Wayne County, Michigan",
        geoid="0500000US26163",
        for_spec="county:163",
        in_spec="state:26",
        dataset="acs1",
    )
    record.geographies, record.geography = [wayne], wayne
    response = assemble("", record)
    assert response.geoid == "0500000US26163"
    assert [geo.geoid for geo in response.plan.geographies] == ["0500000US26163"]
    assert response.plan.dataset == "acs1"
    assert _widths(response.urls) == []


async def test_geography_level_mismatch_sees_a_refused_url() -> None:
    record = ExecutionRecord()
    record.asked_levels = ["tract"]
    tools = _limit_tools(record, [])
    queue = [_build_call("1", 30), {"content": "Shown below.", "tool_calls": []}]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    assert response.urls == [] and response.refused_urls
    codes = [warning.code for warning in response.warnings]
    assert "geography_level_mismatch" in codes
    assert "county" in response.refused_urls[0]


async def test_the_limit_numbers_are_not_stripped_as_invented() -> None:
    prose = "Census allows 50, so request at most 24 of the 30 estimates (62 get variables)."
    record = ExecutionRecord()
    queue = [_build_call("1", 30), {"content": prose, "tool_calls": []}]
    response = await run_ask(
        "age by sex", complete=_scripted(queue), tools=_limit_tools(record, []), record=record
    )
    assert prose in response.answer
    assert "answer_figures_unverified" not in [warning.code for warning in response.warnings]


async def test_two_over_limit_builds_do_not_answer_build_url_failed_twice() -> None:
    record = ExecutionRecord()
    queue = [_build_call("1", 30), _build_call("2", 30)]
    response = await run_ask(
        "age by sex", complete=_scripted(queue), tools=_limit_tools(record, []), record=record
    )
    assert response.rows == []
    assert response.answer != "build_url failed twice"
    assert "at most 24" in response.answer


async def test_refusals_after_a_fetch_do_not_say_recovered() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    queue = [_build_call("1", 5), dict(_FETCH), _build_call("3", 30), _build_call("4", 26)]
    response = await run_ask("age by sex", complete=_scripted(queue), tools=tools, record=record)
    assert _widths(sent) == [12]
    estimates = [key for key in response.rows[0] if key.startswith("B01001_") and key.endswith("E")]
    assert estimates == [f"B01001_{i:03d}E" for i in range(1, 6)]
    assert "Recovered" not in response.answer and "after a retry" not in response.answer


async def test_a_cleared_url_does_not_revive_an_older_refusal() -> None:
    record = ExecutionRecord()
    sent: list[str] = []
    tools = _limit_tools(record, sent)
    other = {"table_id": "B19013", "variables": ["B19013_001E"]}
    queue = [
        _build_call("1", 30),
        {"content": "", "tool_calls": [{"id": "2", "name": "build_url", "args": other}]},
        dict(_FETCH),
        {"content": "Income.", "tool_calls": []},
    ]
    await run_ask("income", complete=_scripted(queue), tools=tools, record=record)
    clear_series(record)
    response = assemble("Income.", record)
    assert (response.table_id, response.universe) == ("B19013", "Households")
    assert response.urls and "B19013_001E" in response.urls[0]
    assert response.plan.table_id == "B19013"


async def test_refused_urls_match_the_years_fetch_data_would_send() -> None:
    question = "age by sex in Harris County, Texas from 2015 to 2024"
    record = ExecutionRecord()
    response = await run_ask(
        question,
        complete=_scripted(
            [
                _build_call("1", 30, years=list(range(2015, 2025))),
                {"content": "Too many.", "tool_calls": []},
            ]
        ),
        tools=_limit_tools(record, []),
        record=record,
    )
    assert _years_in(response.refused_urls) == ["2015", "2020"]
    assert "2024" not in _years_in(response.refused_urls)


def _income_tools(record: ExecutionRecord, *, fail_after: int | None = None) -> dict[str, Any]:
    harris = _harris()
    wayne = _harris(
        name="Wayne County, Michigan",
        geoid="0500000US26163",
        for_spec="county:163",
        in_spec="state:26",
    )
    record.pool = [{"table_id": "B19013", "universe": "Households", "members": []}]
    record.geography = harris
    record.geographies = [harris, wayne]
    record.geo_status = {"legal": True, "detail": "", "nested": True, "compare": False}
    facts = {"B19013": {"universe": "Households", "variables": ["001E"]}}
    sent = {"n": 0}

    def http_get(url: str) -> tuple[int, Any]:
        sent["n"] += 1
        if fail_after is not None and sent["n"] > fail_after:
            return 500, "unavailable"
        query = parse_qs(urlsplit(url).query)
        header = query["get"][0].split(",")
        wayne_row = query.get("for", [""])[0] == "county:163"
        name = "Wayne County, Michigan" if wayne_row else "Harris County, Texas"
        geoid = "0500000US26163" if wayne_row else "0500000US48201"
        state, county = ("26", "163") if wayne_row else ("48", "201")
        values = [name, geoid, *["1"] * (len(header) - 2)]
        return 200, [[*header, "state", "county"], [*values, state, county]]

    places = {(geo.for_spec, geo.in_spec, geo.dataset) for geo in record.geographies}
    return {
        "build_url": BuildUrlTool(
            allowed_tables=lambda: set(facts),
            latest_vintage=lambda dataset: 2024,
            table_facts=lambda dataset, year, table_id: facts.get(table_id),
            last_geography=lambda: record.geography,
            allowed_geographies=lambda: places,
        ),
        "fetch_data": FetchDataTool(
            last_url=lambda: record.url,
            census_key=lambda: "secret",
            http_get=http_get,
            prior_fetch=lambda: record.previous_fetch,
            question_years=lambda: record.build_years,
        ),
    }


def _income_build(call_id: str, for_spec: str, in_spec: str, vintage: int = 2024) -> dict[str, Any]:
    return {
        "content": "",
        "tool_calls": [
            {
                "id": call_id,
                "name": "build_url",
                "args": {
                    "table_id": "B19013",
                    "variables": ["B19013_001E"],
                    "vintage": vintage,
                    "for_spec": for_spec,
                    "in_spec": in_spec,
                },
            }
        ],
    }


async def test_a_same_table_rebuild_for_another_place_drops_the_old_rows() -> None:
    record = ExecutionRecord()
    queue = [
        _income_build("1", for_spec="county:201", in_spec="state:48"),
        dict(_FETCH),
        _income_build("3", for_spec="county:163", in_spec="state:26"),
        dict(_FETCH, **{"tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]}),
        {"content": "Income.", "tool_calls": []},
    ]
    response = await run_ask(
        "median household income",
        complete=_scripted(queue),
        tools=_income_tools(record),
        record=record,
    )
    assert [row.get("GEO_ID") for row in response.rows] == ["0500000US26163"]
    assert response.geoid == "0500000US26163"


async def test_a_failed_refetch_does_not_return_the_previous_rows() -> None:
    record = ExecutionRecord()
    build = _income_build("1", for_spec="county:201", in_spec="state:48")
    queue = [
        build,
        dict(_FETCH),
        _income_build("3", for_spec="county:201", in_spec="state:48"),
        dict(_FETCH, **{"tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]}),
        dict(_FETCH, **{"tool_calls": [{"id": "5", "name": "fetch_data", "args": {}}]}),
    ]
    response = await run_ask(
        "median household income",
        complete=_scripted(queue),
        tools=_income_tools(record, fail_after=1),
        record=record,
    )
    assert response.rows == []
    assert response.answer == "fetch_data failed twice"
    assert "Recovered" not in response.answer


async def test_a_same_table_rebuild_for_another_vintage_drops_the_old_rows() -> None:
    record = ExecutionRecord()
    queue = [
        _income_build("1", vintage=2024, for_spec="county:201", in_spec="state:48"),
        dict(_FETCH),
        _income_build("3", vintage=2022, for_spec="county:201", in_spec="state:48"),
        dict(_FETCH, **{"tool_calls": [{"id": "4", "name": "fetch_data", "args": {}}]}),
        {"content": "Income.", "tool_calls": []},
    ]
    response = await run_ask(
        "median household income",
        complete=_scripted(queue),
        tools=_income_tools(record),
        record=record,
    )
    assert [row.get("year") for row in response.rows] == ["2022"]
    assert response.attempted_years == [2022]
    assert response.plan.years == [2022]


def _published_span(dataset: str) -> set[int]:
    if dataset == "acs1":
        return set(range(2005, 2025)) - {2020}
    return set(range(2009, 2025))


async def test_refused_urls_follow_the_plan_override_and_the_published_latest() -> None:
    record = ExecutionRecord()
    record.published_vintages = _published_span
    question = "age by sex in Harris County from 2015 to 2024"
    pinned = await run_ask(
        question,
        complete=_scripted([_build_call("1", 30), {"content": "Too many.", "tool_calls": []}]),
        tools=_limit_tools(record, []),
        record=record,
        override=ResultPlan(requested_years=[2019], years=[2019]),
    )
    assert _years_in(pinned.refused_urls) == ["2019"]

    later = ExecutionRecord()
    later.published_vintages = _published_span
    tools = _limit_tools(later, [])
    acs1 = _harris(dataset="acs1", vintage=2022)
    later.geography, later.geographies = acs1, [acs1]
    call = _build_call("1", 30, years=list(range(2021, 2025)))
    call["tool_calls"][0]["args"]["dataset"] = "acs1"
    call["tool_calls"][0]["args"]["vintage"] = 2022
    response = await run_ask(
        "1-year estimates since 2021",
        complete=_scripted([call, {"content": "Too many.", "tool_calls": []}]),
        tools=tools,
        record=later,
    )
    assert _years_in(response.refused_urls) == ["2021", "2022", "2023", "2024"]
    assert response.plan.requested_years == [2021, 2022, 2023, 2024]
    assert all("/acs/acs1" in url for url in response.refused_urls)


async def test_a_refusal_probes_acs1_without_the_estimate_list() -> None:
    record = ExecutionRecord()
    record.published_vintages = _published_span
    probed: list[str] = []
    loop_thread = threading.get_ident()

    def census_get(url: Any) -> tuple[int, list[list[str]]]:
        assert threading.get_ident() != loop_thread
        probed.append(str(url))
        return 200, [["NAME", "GEO_ID"], ["Harris County, Texas", "0500000US48201"]]

    def facts(dataset: str, year: int, table_id: str) -> dict[str, Any] | None:
        if year == 2016:
            return None
        return {"variables": [f"{i:03d}E" for i in range(1, 50)]}

    record.census_get = census_get
    record.table_facts = facts
    sent: list[str] = []
    response = await run_ask(
        "age by sex in Harris County from 2015 to 2024",
        complete=_scripted(
            [
                _build_call("1", 30, years=list(range(2015, 2025))),
                {"content": "Too many.", "tool_calls": []},
            ]
        ),
        tools=_limit_tools(record, sent),
        record=record,
    )
    assert sent == []
    warnings = {w.code: w.detail for w in response.warnings}
    assert "2016" in warnings["variable_not_in_vintage"] and "2020" in warnings["vintage_gap_2020"]
    assert response.attempted_years == response.legs == []
    assert parse_qs(urlsplit(probed[0]).query)["get"] == ["NAME,GEO_ID"]
    assert "/acs/acs1" in probed[0]
    assert _years_in(response.refused_urls) == [
        "2015",
        "2017",
        "2018",
        "2019",
        "2021",
        "2022",
        "2023",
        "2024",
    ]
    assert all("/acs/acs1" in url for url in response.refused_urls)
    assert response.plan.dataset == "acs1"


async def test_an_old_limit_refusal_does_not_replace_a_later_build_failure() -> None:
    record = ExecutionRecord()
    bogus = {
        "content": "",
        "tool_calls": [{"id": "b", "name": "build_url", "args": {"table_id": "BOGUS"}}],
    }
    queue = [
        _build_call("1", 30),
        _build_call("2", 5),
        dict(_FETCH),
        _build_call("4", 30),
        dict(bogus),
    ]
    response = await run_ask(
        "age by sex",
        complete=_scripted(queue),
        tools=_limit_tools(record, []),
        record=record,
    )
    assert "at most 24" not in response.answer
    assert response.answer != record.refusals[-1].detail


def _county_rows(url: str) -> tuple[int, Any]:
    query = parse_qs(urlsplit(url).query)
    header = query["get"][0].split(",")
    places = {
        "county:201": ("Harris County, Texas", "0500000US48201", "48", "201"),
        "county:113": ("Galveston County, Texas", "0500000US48113", "48", "113"),
        "county:029": ("Brazoria County, Texas", "0500000US48029", "48", "029"),
    }
    name, geoid, state, county = places[query.get("for", [""])[0]]
    values = [name, geoid, *["1"] * (len(header) - 2)]
    return 200, [[*header, "state", "county"], [*values, state, county]]


async def test_a_recompared_place_does_not_keep_the_dropped_place() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    galveston = _harris(
        name="Galveston County, Texas", geoid="0500000US48113", for_spec="county:113"
    )
    brazoria = _harris(name="Brazoria County, Texas", geoid="0500000US48029", for_spec="county:029")
    record.geographies = [_harris(), galveston]
    record.geo_status = {"legal": True, "nested": True, "compare": True, "compare_count": 2}
    tools["fetch_data"] = FetchDataTool(
        last_url=lambda: record.url,
        last_geographies=lambda: compared(record),
        census_key=lambda: "secret",
        http_get=_county_rows,
        prior_fetch=lambda: record.previous_fetch,
    )
    build = {"table_id": "B19013", "variables": ["B19013_001E"]}
    await dispatch(tools["build_url"], {"id": "1", "args": build}, record)
    await dispatch(tools["fetch_data"], {"id": "2", "args": {}}, record)
    record.geographies = [_harris(), brazoria]
    await dispatch(tools["build_url"], {"id": "3", "args": build}, record)
    await dispatch(tools["fetch_data"], {"id": "4", "args": {}}, record)
    response = assemble("", record)
    assert [row.get("GEO_ID") for row in response.rows] == [
        "0500000US48201",
        "0500000US48029",
    ]
    assert [geo.geoid for geo in response.plan.geographies] == [
        "0500000US48201",
        "0500000US48029",
    ]


async def test_a_shorter_refetch_drops_the_years_it_did_not_ask_for() -> None:
    record = ExecutionRecord()
    tools = _income_tools(record)
    build = _income_build("1", for_spec="county:201", in_spec="state:48")
    await dispatch(tools["build_url"], {"id": "1", "args": build["tool_calls"][0]["args"]}, record)
    await dispatch(tools["fetch_data"], {"id": "2", "args": {"years": [2021, 2022]}}, record)
    await dispatch(tools["fetch_data"], {"id": "3", "args": {"years": [2022]}}, record)
    response = assemble("", record)
    assert [row.get("year") for row in response.rows] == ["2022"]
    assert response.attempted_years == [2022]
    assert response.plan.years == [2022]


async def test_a_failed_rebuild_does_not_keep_the_table_it_cleared() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    income = {"table_id": "B19013", "variables": ["B19013_001E"]}
    await dispatch(tools["build_url"], {"id": "1", "args": income}, record)
    bad = {"table_id": "B01001", "variables": ["B01001_999E"]}
    await dispatch(tools["build_url"], {"id": "2", "args": bad}, record)
    response = assemble("", record)
    assert (response.table_id, response.universe, response.plan.table_id) == ("", "", "")


async def test_a_refusal_after_a_failed_rebuild_keeps_that_refusal_together() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    income = {"table_id": "B19013", "variables": ["B19013_001E"]}
    await dispatch(tools["build_url"], {"id": "1", "args": income}, record)
    bad = {"table_id": "B01001", "variables": ["B01001_999E"]}
    await dispatch(tools["build_url"], {"id": "2", "args": bad}, record)
    over = _build_call("3", 30)["tool_calls"][0]
    with pytest.raises(RuntimeError):
        await dispatch(tools["build_url"], over, record)
    response = assemble("", record)
    assert (response.table_id, response.universe) == ("B01001", "Total population")
    assert response.plan.table_id == "B01001"


async def test_a_pinned_refusal_plan_keeps_the_override_years() -> None:
    record = ExecutionRecord()
    record.published_vintages = _published_span
    question = "age by sex in Harris County from 2015 to 2024"
    response = await run_ask(
        question,
        complete=_scripted([_build_call("1", 30), {"content": "Too many.", "tool_calls": []}]),
        tools=_limit_tools(record, []),
        record=record,
        override=ResultPlan(requested_years=[2019], years=[2019]),
    )
    assert response.plan.years == []
    assert response.plan.requested_years == [2019]
    assert _years_in(response.refused_urls) == ["2019"]
    sent: list[str] = []
    again = ExecutionRecord()
    again.published_vintages = _published_span
    queue = [_build_call("2", 1), dict(_FETCH), {"content": "Here.", "tool_calls": []}]
    await run_ask(
        question,
        complete=_scripted(queue),
        tools=_limit_tools(again, sent),
        record=again,
        override=response.plan,
    )
    assert _years_in(sent) == ["2019"]


@pytest.mark.parametrize("second_start", [18, 21])
async def test_an_appended_chunk_can_overlap_and_be_refreshed(second_start: int) -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])

    async def build(start: int, end: int) -> None:
        await dispatch(tools["build_url"], _build_span("b", start, end)["tool_calls"][0], record)

    async def fetch(**args: Any) -> AskResponse:
        await dispatch(tools["fetch_data"], {"id": "f", "args": args}, record)
        return assemble("", record)

    await build(1, 20)
    await fetch()
    await build(second_start, 30)
    await fetch(append=True)
    reverse = _build_span("b", second_start, 30)["tool_calls"][0]
    reverse["args"]["variables"].reverse()
    await dispatch(tools["build_url"], reverse, record)
    refreshed = await fetch()
    expected = {f"B01001_{i:03d}{suffix}" for i in range(1, 31) for suffix in "EM"}
    assert expected == {key for key in refreshed.rows[0] if key.startswith("B01001_")}
    assert set(refreshed.plan.variables) == {name for name in expected if name.endswith("E")}

    await build(32, 32)
    corrected = await fetch()
    assert corrected.plan.variables == ["B01001_032E"]
    warning = next(w for w in corrected.warnings if w.code == "selection_replaced")
    assert all(name in warning.detail for name in expected if name.endswith("E"))
    assert not expected.intersection(corrected.rows[0])


async def test_appended_chunk_keeps_failed_requested_legs_and_drops_removed_legs() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    second = _harris(geoid="0500000US48113", for_spec="county:113")
    third = _harris(geoid="0500000US48029", for_spec="county:029")
    record.geographies = [_harris(), second, third]
    record.geo_status = {"compare": True, "compare_count": 3, "legal": True}

    def census_get(url: str) -> tuple[int, Any]:
        if "county:113" in url and "B01001_025E" in url:
            return 500, ""
        return _county_rows(url)

    fetch = tools["fetch_data"].model_copy(
        update={
            "last_geographies": lambda: compared(record),
            "http_get": census_get,
        }
    )
    await dispatch(tools["build_url"], _build_span("1", 1, 20)["tool_calls"][0], record)
    await dispatch(fetch, {"id": "2", "args": {"years": [2017, 2023]}}, record)
    record.geographies.pop()
    await dispatch(tools["build_url"], _build_span("3", 21, 30)["tool_calls"][0], record)
    await dispatch(fetch, {"id": "4", "args": {"years": [2023], "append": True}}, record)
    response = assemble("", record)
    gaps = [w.detail for w in response.warnings if w.code == "selection_incomplete"]
    assert len(gaps) == 1 and "county:113" in gaps[0] and "B01001_025E" in gaps[0]
    rows = response.rows
    assert [(r["GEO_ID"], r["year"]) for r in rows] == [
        ("0500000US48201", "2023"),
        ("0500000US48113", "2023"),
    ]
    assert "B01001_001M" in rows[1] and "B01001_025E" not in rows[1]
    assert "B01001_025M" in rows[0]


@pytest.mark.parametrize("status", [200, 500])
async def test_a_new_dataset_supersedes_the_previous_data_even_on_failure(status: int) -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    await dispatch(tools["build_url"], _build_span("1", 1, 20)["tool_calls"][0], record)
    await dispatch(tools["fetch_data"], {"id": "2", "args": {}}, record)
    place = _harris(dataset="acs1")
    record.geography, record.geographies = place, [place]
    call = _build_span("3", 21, 30)["tool_calls"][0]
    call["args"]["dataset"] = "acs1"
    await dispatch(tools["build_url"], call, record)
    fetch = tools["fetch_data"].model_copy(
        update={
            "http_get": _county_rows if status == 200 else lambda _: (500, ""),
        }
    )
    await dispatch(fetch, {"id": "4", "args": {"append": True}}, record)
    response = assemble("", record)
    assert response.plan.dataset == "acs1"
    assert len(response.rows) == int(status == 200)
    assert all(row["dataset"] == "acs1" and "B01001_001E" not in row for row in response.rows)


async def test_refusal_uses_the_built_vintage_despite_incidental_years() -> None:
    record = ExecutionRecord(question="In 2019, how many people moved from 2015 to 2017?")
    tools = _limit_tools(record, [])
    await dispatch(tools["build_url"], _build_call("1", 30, vintage=2019)["tool_calls"][0], record)
    response = assemble("", record)
    assert response.plan.requested_years == [2019]
    assert _years_in(response.refused_urls) == ["2019"]


async def test_refusal_keeps_the_as_built_url_when_no_year_can_be_sent() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    record.table_facts = lambda dataset, year, table: None
    build = _build_call("1", 30, vintage=2024, years=[2015, 2016])["tool_calls"][0]
    await dispatch(tools["build_url"], build, record)
    response = assemble("", record)
    assert response.plan.requested_years == [2015, 2016] and not response.plan.years
    assert response.urls == [] and _years_in(response.refused_urls) == ["2024"]
    assert _widths(response.refused_urls) == [62]
    assert not record.refusals[-1].urls
    assert any("as built for 2024" in w.detail for w in response.warnings)


async def test_a_refused_comparison_probes_each_place_before_choosing_acs1() -> None:
    record = ExecutionRecord(published_vintages=_published_span)
    tools = _limit_tools(record, [])
    record.geographies.append(_harris(geoid="0500000US48113", for_spec="county:113"))
    record.geo_status = {"compare": True, "compare_count": 2, "legal": True}

    def census_get(url: CensusURL) -> tuple[int, Any]:
        return (404, "") if "county:113" in str(url) else _county_rows(str(url))

    record.census_get = census_get
    call = _build_call("1", 30, years=list(range(2015, 2025)))["tool_calls"][0]
    await dispatch(tools["build_url"], call, record)
    response = assemble("", record)
    assert response.plan.dataset == "acs5"
    assert _years_in(response.refused_urls) == ["2015", "2015", "2020", "2020"]
    assert all("/acs/acs5" in url for url in response.refused_urls)


async def test_small_correction_after_a_large_refusal_replaces_the_previous_selection() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    queue = [
        _build_call("1", 30),
        _build_call("2", 1),
        _FETCH,
        _build_span("3", 2, 2),
        _FETCH,
        {"content": "Done"},
    ]
    result = await run_ask("Age by sex", tools=tools, record=record, complete=_scripted(queue))
    assert result.plan.variables == ["B01001_002E"]
    assert "B01001_001E" not in result.rows[0]
    assert "B01001_001E" in next(
        w.detail for w in result.warnings if w.code == "selection_replaced"
    )


async def test_rebuilding_at_a_different_vintage_starts_a_fresh_selection() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    build, fetch = tools["build_url"], tools["fetch_data"]
    await dispatch(build, _build_call("1", 1)["tool_calls"][0], record)
    await dispatch(fetch, {"args": {"years": [2022, 2024]}}, record)
    second = _build_span("3", 2, 2)["tool_calls"][0]
    await dispatch(build, second, record)
    await dispatch(fetch, {"args": {"append": True, "years": [2022, 2024]}}, record)
    second["args"]["vintage"] = 2022
    await dispatch(build, second, record)
    await dispatch(fetch, {}, record)
    result = assemble("", record)
    assert result.plan.variables == ["B01001_002E"] and result.plan.years == [2022]
    assert "B01001_001E" not in result.rows[0]
    assert "B01001_001E" in next(
        w.detail for w in result.warnings if w.code == "selection_replaced"
    )


@pytest.mark.parametrize("failed_first_leg", [False, True])
async def test_added_year_or_failed_first_chunk_names_the_missing_estimates(
    failed_first_leg: bool,
) -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    build, fetch = tools["build_url"], tools["fetch_data"]
    normal_get = fetch.http_get
    fetch.http_get = lambda url: (
        (500, "") if "/2019/" in url and "_001E" in url else normal_get(url)
    )
    await dispatch(build, _build_span("1", 1, 20)["tool_calls"][0], record)
    await dispatch(fetch, {"args": {"years": [2019, 2024] if failed_first_leg else [2024]}}, record)
    await dispatch(build, _build_span("2", 21, 30)["tool_calls"][0], record)
    await dispatch(fetch, {"args": {"years": [2019, 2024], "append": True}}, record)
    response = assemble("", record)
    gaps = [w.detail for w in response.warnings if w.code == "selection_incomplete"]
    assert len(gaps) == 1 and "2019" in gaps[0] and "county:201" in gaps[0]
    assert all(f"B01001_{i:03d}E" in gaps[0] for i in range(1, 21))
    assert "B01001_021E" not in gaps[0]
    assert sum("B01001_001E" in row for row in response.rows) == 1


async def test_completed_refusal_does_not_append_to_a_later_correction() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    build, fetch = tools["build_url"], tools["fetch_data"]
    for count, start in [(30, 1), (24, 1), (30, 25), (24, 1), (30, 25)]:
        await dispatch(build, _build_span("b", start, count)["tool_calls"][0], record)
        if record.url:
            await dispatch(fetch, {}, record)
    assert set(assemble("", record).plan.variables) == {f"B01001_{i:03d}E" for i in range(25, 31)}


async def test_failed_refetch_is_not_a_selection_change() -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    build, fetch = tools["build_url"], tools["fetch_data"]
    await dispatch(build, _build_call("1", 1)["tool_calls"][0], record)
    await dispatch(fetch, {}, record)
    fetch.http_get = lambda _: (500, "")
    await dispatch(fetch, {}, record)
    result = assemble("", record)
    assert not result.rows and result.plan.variables == ["B01001_001E"]
    assert all(w.code != "selection_replaced" for w in result.warnings)


@pytest.mark.parametrize(
    ("fetch_args", "expected"),
    [
        ({}, [2015, 2020]),
        ({"years": None}, [2015, 2020]),
        ({"years": []}, [2024]),
        ({"years": [2019]}, [2019]),
        (None, [2015, 2020]),
    ],
    ids=["omitted", "null", "empty", "correction", "recovery"],
)
async def test_fetch_correction_and_recovery_use_structured_years(
    fetch_args: dict[str, Any] | None, expected: list[int], monkeypatch: pytest.MonkeyPatch
) -> None:
    record = ExecutionRecord(
        pool=[{"table_id": "B01001"}], geography=_harris(), geographies=[_harris()]
    )
    facts = {"B01001": {"variables": ["001E", "001M"], "universe": "Population"}}
    matrix = {d: {str(y): facts for y in _published_span(d)} for d in ("acs5", "acs1")}
    monkeypatch.setenv("CENSUS_API_KEY", "test")
    monkeypatch.setattr("src.retrieval.availability.load", lambda: {"datasets": matrix})
    monkeypatch.setattr("src.retrieval.index.load", lambda: SimpleNamespace(tables=[]))
    monkeypatch.setattr("src.fetch._census_get", _county_rows)
    tools = default_tools(record)
    queue = [_build_call("b", 1, vintage=2024, years=[2015, 2020])]
    if fetch_args is None:
        queue.append({"model_failed": True, "content": "Stopped"})
    else:
        queue.append({"tool_calls": [{"id": "f", "name": "fetch_data", "args": fetch_args}]})
        queue.append({"content": "Done"})
    result = await run_ask("Age by sex", tools=tools, record=record, complete=_scripted(queue))
    assert result.plan.requested_years == result.plan.years == expected
    assert [int(year) for year in _years_in(result.urls)] == expected


async def test_comparison_probe_returns_on_first_ineligible_place() -> None:
    record = ExecutionRecord(published_vintages=_published_span)
    tools = _limit_tools(record, [])
    record.geographies = [_harris(for_spec=f"county:{i:03d}") for i in range(1, 13)]
    record.geography = record.geographies[0]
    record.geo_status = {"compare": True, "compare_count": len(record.geographies)}
    started, release = threading.Event(), threading.Event()
    probed = []

    def probe(url: CensusURL) -> tuple[int, Any]:
        clause = parse_qs(urlsplit(str(url)).query)["for"][0]
        probed.append(clause)
        if clause == "county:002" and started.wait(2):
            return 404, ""
        started.set()
        release.wait(3)
        return _county_rows(str(url))

    record.census_get = probe
    try:
        call = _build_call("b", 30, years=[2023, 2024])["tool_calls"][0]
        await asyncio.wait_for(dispatch(tools["build_url"], call, record), 1.5)
        assert "county:002" in probed and 2 <= len(probed) <= 5
        assert all("/acs/acs5" in u for u in assemble("", record).refused_urls)
    finally:
        release.set()


@pytest.mark.parametrize("stop_after_build", [False, True], ids=["model-fetch", "finish-fetch"])
@pytest.mark.parametrize(
    ("question", "reported", "requested", "attempted"),
    [
        ("Population in 2022", [2022], [2022], [2022]),
        (
            "Population from 2017 to 2023",
            list(range(2017, 2024)),
            list(range(2017, 2024)),
            [2017, 2022],
        ),
        ("Population since 2022", [2022, 2023, 2024], [2022, 2023, 2024], [2022]),
        ("Population at the two endpoints", [2016, 2024], [2016, 2024], [2016, 2024]),
        ("Population who moved in 2018", [], [2024], [2024]),
        ("Population in 2018", ["2018"], [2024], [2024]),
        ("Population in 2018", None, [2024], [2024]),
    ],
    ids=["single", "range", "since", "sparse", "incidental", "invalid", "unavailable"],
)
async def test_model_and_finish_execute_the_same_reported_years(
    question: str, reported: Any, requested: list[int], attempted: list[int], stop_after_build: bool
) -> None:
    record = ExecutionRecord()
    tools = _limit_tools(record, [])
    queue = [_build_call("b", 1)]
    if not stop_after_build:
        queue.append(_FETCH)
    queue.append({"content": "Done"})
    model_turns = 0

    async def complete(messages: Any, tool_schemas: Any) -> dict[str, Any]:
        nonlocal model_turns
        if not tool_schemas:
            if reported is None:
                raise OSError("unavailable")
            return {"content": json.dumps({"years": reported})}
        model_turns += 1
        return queue.pop(0)

    response = await run_ask(question, record=record, tools=tools, complete=complete)
    assert model_turns == (2 if stop_after_build else 3)
    unverified = [w.detail for w in response.warnings if w.code == "vintage_unverified"]
    assert bool(unverified) == (reported is None or reported == ["2018"])
    assert all("2024" in detail for detail in unverified)
    assert response.plan.requested_years == requested and response.plan.years == attempted
    assert [int(y) for y in _years_in(response.urls)] == attempted
