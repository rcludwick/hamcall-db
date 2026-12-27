"""Tests for the US park county table: its CSV reader and writer, and the file in the repo."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from hamcall_db.build_park_grids import check_counties
from hamcall_db.park_county_table import load_counties, save_counties
from hamcall_db.park_grid_table import load_table
from hamcall_db.sources.padus_match import ParkMatch
from hamcall_db.us_locations import load_outlines

_TABLE = {
    "US-4567": ParkMatch(("DN13", "DN14"), "high", ("16001", "16015")),
    "US-0001": ParkMatch(("FN54",), "medium", ("23009",)),
    "US-9999": ParkMatch(("FK68",), "high"),  # in Puerto Rico, so without a county
}


def test_save_then_load_gives_the_parks_that_have_a_county(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    save_counties(_TABLE, path)
    assert load_counties(path) == {"US-0001": ("23009",), "US-4567": ("16001", "16015")}


def test_save_is_deterministic(tmp_path: Path) -> None:
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    save_counties(_TABLE, first)
    save_counties(dict(reversed(_TABLE.items())), second)
    expected = b"reference,counties\nUS-0001,23009\nUS-4567,16001 16015\n"
    assert first.read_bytes() == second.read_bytes() == expected
    assert sorted(tmp_path.iterdir()) == [first, second]  # no temporary file left behind


_HEADER = "reference,counties\n"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("", id="empty-file"),
        pytest.param("reference,confidence,grids\nUS-0001,high,FN54\n", id="the-grid-table"),
        pytest.param(_HEADER + "US-0001\n", id="short-row"),
        pytest.param(_HEADER + "US-0001,23009,x\n", id="long-row"),
        pytest.param(_HEADER + "US-0001,\n", id="no-counties"),
        pytest.param(_HEADER + "US-0001,2300\n", id="cut-short"),
        pytest.param(_HEADER + "US-0001,FN54\n", id="not-a-code"),
        pytest.param(_HEADER + "US-0001,23009 23009\n", id="county-twice"),
        pytest.param(_HEADER + "US-0001,23009\nUS-0001,23005\n", id="park-twice"),
        pytest.param(_HEADER + 'US-0001,"23009\n', id="open-quote"),
    ],
)
def test_load_rejects_damaged_files(tmp_path: Path, text: str) -> None:
    path = tmp_path / "t.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match="t.csv"):
        load_counties(path)


def test_shipped_table_is_publishable() -> None:
    # As for the grid table, these must hold for every monthly refresh.
    grids, counties = load_table(), load_counties()
    assert set(counties) <= set(grids)
    both = {
        reference: dataclasses.replace(match, counties=counties.get(reference, ()))
        for reference, match in grids.items()
    }
    assert check_counties(both, {}) == []


def test_shipped_table_names_only_counties_we_have() -> None:
    known = {outline.fips for outline in load_outlines()}
    assert {fips for found in load_counties().values() for fips in found} <= known
