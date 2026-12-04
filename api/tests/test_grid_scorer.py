"""The multi-parent grid scorer: one wildcard URL per expected parent, rows present."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import run_grid  # noqa: E402

pytestmark = pytest.mark.usefixtures("gazetteer")

CELL = {"level": "county", "expected_parents": ["Ohio", "Michigan"]}
ROWS = [{"GEO_ID": "x"}]


def _url(code: str, scope: str = "county:*") -> str:
    return f"https://api.census.gov/data/2024/acs/acs5?get=NAME&for={scope}&in=state:{code}"


def _body(*urls: str, rows: list[dict[str, str]] = ROWS) -> dict[str, Any]:
    return {"urls": list(urls), "rows": rows}


def test_one_wildcard_url_per_expected_parent_passes() -> None:
    assert run_grid.cell_passes(CELL, _body(_url("39"), _url("26")))


def test_wrong_parent_set_fails() -> None:
    assert not run_grid.cell_passes(CELL, _body(_url("39"), _url("18")))


def test_missing_rows_fail() -> None:
    assert not run_grid.cell_passes(CELL, _body(_url("39"), _url("26"), rows=[]))


def test_non_wildcard_url_fails() -> None:
    assert not run_grid.cell_passes(CELL, _body(_url("39"), _url("26", "county:001")))


def test_national_url_without_a_parent_fails() -> None:
    bare = "https://api.census.gov/data/2024/acs/acs5?get=NAME&for=county:*"
    assert not run_grid.cell_passes(CELL, _body(bare, _url("26")))


def test_duplicate_parent_fails() -> None:
    cell = {"level": "tract", "expected_parents": ["Cook County", "DuPage County"]}
    same = "https://api.census.gov/data/2024/acs/acs5?get=NAME&for=tract:*&in=state:17+county:031"
    assert not run_grid.cell_passes(cell, _body(same, same))


def _tract_url(state: str, county: str) -> str:
    return (
        "https://api.census.gov/data/2024/acs/acs5?get=NAME"
        f"&for=tract:*&in=state:{state}+county:{county}"
    )


TRACT = {"level": "tract", "expected_parents": ["Cook County", "DuPage County"]}


def test_tract_cell_with_the_named_counties_passes() -> None:
    body = _body(_tract_url("17", "031"), _tract_url("17", "043"))
    assert run_grid.cell_passes(TRACT, body)


def test_tract_cell_with_same_named_counties_in_another_state_fails() -> None:
    body = _body(_tract_url("27", "053"), _tract_url("17", "043"))  # Hennepin MN beside DuPage IL
    assert not run_grid.cell_passes(TRACT, body)


def test_tract_cell_with_counties_the_cell_does_not_name_fails() -> None:
    body = _body(_tract_url("17", "031"), _tract_url("17", "097"))  # Cook and Lake IL
    assert not run_grid.cell_passes(TRACT, body)


def test_tract_cell_with_the_named_counties_in_two_states_fails() -> None:
    cell = {"level": "tract", "expected_parents": ["Marion County", "Hamilton County"]}
    body = _body(_tract_url("18", "097"), _tract_url("39", "061"))  # Marion IN, Hamilton OH
    assert not run_grid.cell_passes(cell, body)


def test_tract_cell_whose_names_fit_two_states_passes_in_either() -> None:
    cell = {"level": "tract", "expected_parents": ["Marion County", "Hamilton County"]}
    indiana = _body(_tract_url("18", "097"), _tract_url("18", "057"))
    ohio = _body(_tract_url("39", "101"), _tract_url("39", "061"))
    assert run_grid.cell_passes(cell, indiana) and run_grid.cell_passes(cell, ohio)


def test_geoid_is_read_from_an_in_clause_with_plain_string_operations() -> None:
    assert run_grid.geoid_of("state:17+county:031") == "17031"
    assert run_grid.geoid_of("state:17") == "17"


INDIANA = {
    "level": "tract",
    "expected_parents": ["Marion County", "Hamilton County"],
    "parent_state": "Indiana",
}


def test_tract_cell_that_writes_its_state_passes_only_in_that_state() -> None:
    indiana = _body(_tract_url("18", "097"), _tract_url("18", "057"))
    ohio = _body(_tract_url("39", "101"), _tract_url("39", "061"))
    assert run_grid.cell_passes(INDIANA, indiana)
    assert not run_grid.cell_passes(INDIANA, ohio)


def test_tract_cell_with_a_state_the_grid_does_not_know_fails() -> None:
    cell = {**INDIANA, "parent_state": "Hoosierland"}
    assert not run_grid.cell_passes(cell, _body(_tract_url("18", "097"), _tract_url("18", "057")))


def test_tract_cell_with_an_empty_state_fails_rather_than_going_unrestricted() -> None:
    cell = {**INDIANA, "parent_state": ""}
    assert not run_grid.cell_passes(cell, _body(_tract_url("18", "097"), _tract_url("18", "057")))


def test_the_state_is_matched_whatever_its_case() -> None:
    cell = {**INDIANA, "parent_state": "INDIANA"}
    assert run_grid.cell_passes(cell, _body(_tract_url("18", "097"), _tract_url("18", "057")))


def test_a_grid_run_starts_the_app_once_and_every_concurrent_trial_reaches_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    from contextlib import asynccontextmanager

    import src.main
    from fastapi import FastAPI

    starts: list[int] = []

    @asynccontextmanager
    async def lifespan(_app: FastAPI):  # noqa: ANN202 - FastAPI's lifespan shape
        starts.append(1)  # the real lifespan keeps one pool in app.state; a 2nd start clobbers it
        yield

    app = FastAPI(lifespan=lifespan)

    @app.post("/ask")
    async def ask() -> dict[str, Any]:
        return {"urls": [], "rows": []}

    grid = tmp_path / "grid.toml"
    cell = 'id = "c{n}"\nquestion = "q{n}"\nlevel = "county"\nverb = "v"\nconnector = "c"\n'
    cell += 'parent_count = 1\nexpected_parents = ["Ohio"]\n'
    grid.write_text("".join("[[cell]]\n" + cell.format(n=n) for n in range(4)), encoding="utf-8")
    monkeypatch.setattr(src.main, "app", app)
    monkeypatch.setattr(run_grid.e2e_setup, "check", lambda *_: [])
    monkeypatch.setattr(run_grid, "LOG", tmp_path / "trials.jsonl")
    monkeypatch.setattr(run_grid, "OUT", tmp_path / "summary.json")
    argv = ["run_grid.py", "--grid", str(grid), "--repeat", "2", "--workers", "4"]
    monkeypatch.setattr(sys, "argv", argv)

    assert run_grid.main() == 0
    rows = [json.loads(line) for line in (tmp_path / "trials.jsonl").read_text().splitlines()]
    assert len(starts) == 1
    assert len(rows) == 8
    assert {(r["status"], r["crashed"]) for r in rows} == {(200, "")}
