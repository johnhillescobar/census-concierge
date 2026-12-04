"""Ask-loop tools: schemas plus search_tables and build_url."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from langchain_core.tools import BaseTool
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr

from src.census_url import CENSUS_API, CensusURL
from src.contract import GeoSpec
from src.retrieval.availability import REASON_VARIABLE
from src.retrieval.rerank import POOL_DEPTH
from src.vintages import REASON_NO_URL, drop_unpublished

# --- markers. Direct BaseModel subclasses named these are excluded from the
# domain-model budget; every tool I/O class subclasses one of them instead. ---


class ToolInput(BaseModel):
    """Args schema for one tool. Field descriptions are what the model sees."""


class ToolResult(BaseModel):
    """Typed artifact. The model sees only the content string, not this object."""


class SearchTablesInput(ToolInput):
    question: str = Field(description="The user's question, verbatim.")
    topic: str | None = Field(
        default="",
        description=(
            "The measure the question asks about in a few words: the subject and any breakdown, "
            "with no place names, years or dataset names (a question about median home value in "
            "a named state in 2022 has topic 'median home value'). The index is searched with "
            "this; the question is still read when the table is picked."
        ),
    )
    dataset: Literal["acs5", "acs1"] = Field(
        default="acs5", description="acs5, or acs1 only if the question asks for 1-year data."
    )
    k: int = Field(default=POOL_DEPTH, ge=1, le=POOL_DEPTH, description="Candidate pool size.")


class SearchTablesResult(ToolResult):
    hits: list[dict[str, Any]]


class ResolveGeographyInput(ToolInput):
    query: str = Field(
        default="", description="Place, county, or a wildcard like 'all counties in Oregon'."
    )
    places: list[str] | None = Field(
        default=None,
        description=(
            "For a 2+ way comparison: every compared place, each already canonicalized as "
            "'Place, ST' (infer the state yourself even if the question named none, e.g. "
            "'Chicago' -> 'Chicago, IL'). One call resolves all of them; omit query."
        ),
    )
    parents: list[str] | None = Field(
        default=None,
        description=(
            "For a wildcard listing naming 2+ parents: each parent by name. "
            "Keep query the full phrase."
        ),
    )
    level: str | None = Field(
        description=(
            "Required. The Census geography level the question asks about, such as county, "
            "tract, place or state, or null when the question names no level. A name that is "
            "not published for the dataset is refused with the published list; resend with one "
            "of those."
        ),
    )
    levels: list[str | None] | None = Field(
        default=None,
        description="With places: one level per place, in order, when the places differ.",
    )
    dataset: Literal["acs5", "acs1"] = Field(default="acs5", description="acs5 or acs1.")
    vintage: int | None = Field(
        default=None, description="End year. Empty means latest for the dataset."
    )


EndYear = Annotated[int, Field(ge=1000, le=9999)]


class BuildUrlInput(ToolInput):
    table_id: str = Field(description="ACS table ID from search_tables or a family member.")
    variables: list[str] = Field(
        default_factory=list,
        description="Estimate variable IDs (E). Empty means the table total (001E).",
    )
    years: list[EndYear] = Field(
        default_factory=list,
        description="All ACS vintage end years the user requests for a series.",
    )
    dataset: Literal["acs5", "acs1"] = Field(default="acs5", description="acs5 or acs1.")
    vintage: int | None = Field(default=None, description="Template end year, if explicitly fixed.")
    for_spec: str | None = Field(default=None, description="Census for=, e.g. county:201")
    in_spec: str | None = Field(default=None, description="Census in=, e.g. state:48")


class BuildUrlResult(ToolResult):
    ok: bool
    url: str
    table_id: str
    variables: list[str]
    dataset: str
    vintage: int
    detail: str
    universe: str = ""
    years: list[int] = Field(default_factory=list)
    estimates: int = 0
    get_count: int = 0  # NAME, GEO_ID and every E/M sent; over GET_LIMIT it is a Refusal
    _retry_args: dict[str, Any] = PrivateAttr(default_factory=dict)
    _unavailable: set[int] = PrivateAttr(default_factory=set)

    def record_request(self, record: Any, args: dict[str, Any]) -> str:
        self.years = self.years or args.get("years") or []
        selected = self.years or args.get("variables") or self._unavailable
        failed = not self.ok and not self.get_count and selected
        record.failed_selection = self if failed else None
        if failed:
            self._retry_args = {
                k: v
                for k, v in args.items()
                if k in {"table_id", "variables", "dataset", "vintage", "years"}
            }
        if not self.years and "years" not in args and record.frame_years is None:
            return "; specify end years on your next call (years=[] for latest)"
        return ""

    def omission_reasons(self, published: Callable[[str], set[int]] | None) -> list[str]:
        known = {self.dataset: published(self.dataset)} if published else None
        _, absent, reasons = drop_unpublished(self.dataset, self.years, known)
        codes = dict.fromkeys(self._unavailable, REASON_VARIABLE)
        codes.update(zip(absent, reasons, strict=True))
        return [codes.get(year, REASON_NO_URL) for year in self.years]


UNPUBLISHED_SLACK = 20  # extra candidates fetched so tables the vintage lacks can be dropped
MAX_TOPIC = 200  # a measure phrase; longer text is the model pasting the question
SHOWN = 10  # the selector reads POOL_DEPTH; the answer lists its pick plus the best-ranked rest
GET_LIMIT = 50  # Census rejects a `get` of more entries; NAME and GEO_ID count, for/in do not
MAX_ESTIMATES = (GET_LIMIT - 2) // 2  # 24: each estimate travels with its margin


@dataclass(frozen=True)
class Refusal:
    """A build_url over the get limit: shown at its URLs, never fetched (variable_limit_exceeded)"""

    estimates: int
    get_count: int
    url: CensusURL | None = None  # as built; `urls` are what fetch_data would have sent
    urls: tuple[str, ...] = ()
    places: tuple[GeoSpec, ...] = ()
    table_id: str = ""
    universe: str = ""
    dataset: str = ""
    requested_years: tuple[int, ...] = ()
    omissions: tuple[tuple[int, str], ...] = ()
    variables: frozenset[str] = frozenset()
    limit: int = GET_LIMIT
    maximum: int = MAX_ESTIMATES

    @classmethod
    def of(cls, built: BuildUrlResult, record: Any) -> Refusal | None:
        """Plan each unsent leg. Keep the as-built URL separately if every year is omitted."""
        if built.get_count <= GET_LIMIT:
            return None
        url = CensusURL(built.url)
        from src.contract import override_years
        from src.fetch import acs1_eligible, compared
        from src.vintages import fetch_plan, is_series

        places = compared(record)
        requested = override_years(record.override) or built.years
        getter = record.published_vintages
        published = {d: getter(d) for d in ("acs5", "acs1")} if getter else None
        overlap = record.allow_overlapping_acs5
        probe = record.census_get
        asked = list(requested or [built.vintage])
        eligible = None
        if probe and not overlap and url.dataset != "acs1" and is_series(asked, published):
            eligible = acs1_eligible(url, published, probe, places)
        plan = fetch_plan(url, url.dataset, asked, published, eligible, overlap, record.table_facts)
        bases = [url.with_dataset(plan.dataset).with_year(year) for year in plan.attempted]
        shown = [
            str(base.with_geography(spec.for_spec, spec.in_spec))
            for base in bases
            for spec in places
        ] or [str(base) for base in bases]
        named = tuple(places or record.geographies), built.table_id, built.universe
        return cls(
            built.estimates,
            built.get_count,
            url,
            tuple(shown),
            *named,
            dataset=plan.dataset if shown else url.dataset,
            requested_years=tuple(requested),
            omissions=tuple(zip(plan.omitted, plan.reasons, strict=True)),
            variables=frozenset(v for v in built.variables if v.endswith("E")),
        )

    @property
    def display_urls(self) -> tuple[str, ...]:
        return self.urls or (str(self.url),)

    def continues(self, record: Any) -> bool:
        if record.url is None or not record.previous_fetch:
            return False
        table, suffixes = record.url.estimate_table()
        asked = {f"{table}_{suffix}" for suffix in suffixes}
        held = record.previous_fetch._selection
        return bool(held and asked - held and (asked | held) == self.variables)

    @property
    def detail(self) -> str:
        return (
            f"{self.estimates} estimates need {self.get_count} get variables (NAME, GEO_ID and "
            f"each margin); Census allows {self.limit}: request at most {self.maximum} estimates"
        )


DescribeTable = Callable[[str], dict[str, Any] | None]
SearchFn = Callable[[str, int], list[str]]
SelectFn = Callable[[str, list[dict[str, Any]]], str]
AllowedTables = Callable[[], set[str]]
AllowedGeographies = Callable[[], set[tuple[str, str, str]]]
LatestVintage = Callable[[str], int]
Published = Callable[[str, str], bool]
TableFacts = Callable[[str, int, str], dict[str, Any] | None]
LastGeography = Callable[[], GeoSpec | None]


def _promote(hits: list[dict[str, Any]], picked: str) -> list[dict[str, Any]]:
    """Move the selector's table to front. An unknown ID leaves ranking as-is."""
    if not any(hit["table_id"] == picked for hit in hits):
        return hits
    return [hit for hit in hits if hit["table_id"] == picked] + [
        hit for hit in hits if hit["table_id"] != picked
    ]


def _pick_table(question: str, hits: list[dict[str, Any]], select: SelectFn | None) -> str:
    if select is not None:
        return select(question, hits)
    from src.retrieval.rerank import Candidate, choose

    return choose(
        question,
        [
            Candidate(str(hit["table_id"]), str(hit["title"]), str(hit.get("universe") or ""))
            for hit in hits
        ],
    )


def pair_margins(variable_ids: list[str]) -> list[str]:
    """Every E is followed by its M. Idempotent if M is already present."""
    paired = []
    for name in variable_ids:
        paired.append(name)
        if name.endswith("E"):
            paired.append(f"{name[:-1]}M")
    return list(dict.fromkeys(paired))


class SearchTablesTool(BaseTool):
    name: str = "search_tables"
    description: str = "Find candidate ACS tables for a question."
    args_schema: type[BaseModel] = SearchTablesInput
    response_format: Literal["content_and_artifact"] = "content_and_artifact"
    model_config = ConfigDict(arbitrary_types_allowed=True)

    search: SearchFn
    describe: DescribeTable
    select: SelectFn | None = None
    published: Published | None = None
    _picks: dict[tuple[str, str, str, int], str] = PrivateAttr(default_factory=dict)

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("search_tables is async-only")

    async def _arun(
        self, question: str, topic: str | None = "", dataset: str = "acs5", k: int = POOL_DEPTH
    ) -> tuple[str, SearchTablesResult]:
        topic = (topic or "")[:MAX_TOPIC].strip()
        wanted = k + UNPUBLISHED_SLACK if self.published else k
        table_ids = await asyncio.to_thread(self.search, topic or question, wanted)
        hits: list[dict[str, Any]] = []
        for table_id in table_ids:
            meta = self.describe(table_id) or {}
            hits.append(
                {
                    "table_id": table_id,
                    "title": meta.get("title", ""),
                    "universe": meta.get("universe", ""),
                    "members": list(meta.get("members") or []),
                }
            )
        if self.published:
            hits = [
                hit
                for hit in hits
                if any(self.published(dataset, t) for t in (hit["table_id"], *hit["members"]))
            ][:k]
        if len(hits) > 1:
            picked = self._picks.get((question, topic, dataset, k))
            if picked is None:
                picked = await asyncio.to_thread(_pick_table, question, hits, self.select)
                self._picks[(question, topic, dataset, k)] = picked
            hits = _promote(hits, picked)[:SHOWN]
        artifact = SearchTablesResult(hits=hits)
        if not hits:
            return "0 candidates", artifact
        lead = hits[0]
        summary = (
            f"selected {lead['table_id']} {lead['title']} "
            f"({lead['universe'] or 'universe unpublished'})"
        )
        members = [str(member) for member in lead.get("members") or []]
        if members:
            summary += f"; members {', '.join(members)}"
        if len(hits) > 1:
            summary += f"; {len(hits) - 1} related tables"
        return summary, artifact


class BuildUrlTool(BaseTool):
    name: str = "build_url"
    description: str = "Build the complete Census API URL for a table, geography, and vintage."
    args_schema: type[BaseModel] = BuildUrlInput
    response_format: Literal["content_and_artifact"] = "content_and_artifact"
    model_config = ConfigDict(arbitrary_types_allowed=True)

    allowed_tables: AllowedTables
    allowed_geographies: AllowedGeographies
    latest_vintage: LatestVintage
    table_facts: TableFacts
    last_geography: LastGeography

    def _run(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("build_url is async-only")

    async def _arun(
        self,
        table_id: str,
        years: list[int] | None = None,
        variables: list[str] | None = None,
        dataset: str = "acs5",
        vintage: int | None = None,
        for_spec: str | None = None,
        in_spec: str | None = None,
    ) -> tuple[str, BuildUrlResult]:
        requested = list(dict.fromkeys(years or ([vintage] if vintage is not None else [])))
        candidates = [vintage] if vintage is not None else sorted(requested, reverse=True)
        if vintage is None and (latest := self.latest_vintage(dataset)) not in candidates:
            candidates.append(latest)  # Keep an as-built template for a wholly omitted range.

        def fail(
            year: int, detail: str, selected: list[str] | None, universe: str = ""
        ) -> tuple[str, BuildUrlResult]:
            return detail, BuildUrlResult(
                ok=False,
                url="",
                table_id=table_id,
                variables=selected or [],
                dataset=dataset,
                vintage=year,
                detail=detail,
                universe=universe,
                years=requested,
            )

        allowed = self.allowed_tables()
        if not allowed or table_id not in allowed:
            detail = (
                "call search_tables before build_url"
                if not allowed
                else f"{table_id} is not in the search pool or its family members"
            )
            return fail(candidates[0], detail, variables)
        suffixes = [v.removeprefix(f"{table_id}_") for v in variables or ["001E"]]
        estimates = {v: v[:-1] + "E" if v.endswith("M") else v for v in suffixes}
        failures = {}
        for year in candidates:
            facts = self.table_facts(dataset, year, table_id)
            if facts is None:
                failures[year] = f"{table_id} is not in {dataset} {year}"
                continue
            published = set(facts.get("variables") or [])
            missing = [f"{table_id}_{v}" for v, e in estimates.items() if e not in published]
            if not missing:
                break
            failures[year] = f"variables not in {dataset} {year}: {missing}"
        else:
            reported = candidates if vintage is not None or not requested else requested
            detail, result = fail(reported[0], "; ".join(failures[y] for y in reported), variables)
            result._unavailable = set(failures)
            return detail, result
        paired = pair_margins([f"{table_id}_{e}" for e in estimates.values()])
        geography = self.last_geography()
        for_clause = (for_spec or "").strip() or (geography.for_spec if geography else "")
        in_clause = (in_spec or "").strip() or (geography.in_spec if geography else "")
        allowed_geo = self.allowed_geographies()
        if not for_clause or (for_clause, in_clause, dataset) not in allowed_geo:
            return fail(
                year,
                "resolve_geography before build_url, or pass a for_spec from its matches",
                paired,
                str(facts.get("universe") or ""),
            )
        get_cols = ["NAME", "GEO_ID", *paired]
        query = f"get={','.join(get_cols)}&for={for_clause}"
        if in_clause:
            query += f"&in={in_clause}"
        url = CensusURL(f"{CENSUS_API}/{year}/acs/{dataset}?{query}")
        count = sum(1 for column in paired if column.endswith("E"))
        over = len(get_cols) > GET_LIMIT  # failed, but the URL is kept to show; never fetched
        detail = Refusal(count, len(get_cols)).detail if over else ""
        result = BuildUrlResult(
            ok=not detail,
            url=str(url),
            table_id=table_id,
            variables=paired,
            dataset=dataset,
            vintage=year,
            detail=detail,
            universe=str(facts.get("universe") or ""),
            estimates=count,
            get_count=len(get_cols),
            years=requested,
        )
        return detail or str(url), result
