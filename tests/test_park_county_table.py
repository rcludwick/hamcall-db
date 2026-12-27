"""Tests for the US park county table: its CSV reader and writer, and the file in the repo."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from shapely.geometry import box

from hamcall_db.build_park_grids import check_counties
from hamcall_db.park_county_table import (
    ParkCountyRecord,
    load_counties,
    park_county_rows,
    save_counties,
)
from hamcall_db.park_grid_table import load_table
from hamcall_db.sources.padus_match import ParkMatch
from hamcall_db.sources.pota import ParkRecord
from hamcall_db.us_locations import Outline, OutlineIndex, load_outlines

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


# --- the published rows ----------------------------------------------------------------

_INDEX = OutlineIndex([
    Outline("16001", "Ada", "ID", "Ada", 291, 3, 6, box(-116.6, 43.1, -116.0, 43.8)),
    Outline("16015", "Boise", "ID", "Boise", 291, 3, 6, box(-116.0, 43.6, -115.0, 44.4)),
    Outline("16039", "Elmore", "ID", "Elmore", 291, 3, 6, box(-116.0, 43.0, -115.0, 43.6)),
    # Gallatin County has a half on each side of an ITU line.
    Outline("30031", "Gallatin", "MT", "Gallatin", 291, 4, 6, box(-111.0, 45.0, -110.0, 46.0)),
    Outline("30031", "Gallatin", "MT", "Gallatin", 291, 4, 7, box(-110.0, 45.0, -109.0, 46.0)),
    Outline(
        "11001", "District of Columbia", "DC", None, 291, 5, 8, box(-77.1, 38.8, -76.9, 39.0)
    ),
])
_GRIDS = {"US-4567": ParkMatch(("DN13", "DN14", "DN23", "DN24"), "medium")}
_COUNTIES = {"US-4567": ("16015", "16001")}

_ADA = ("ID", "16001", "Ada", "Ada")
_BOISE = ("ID", "16015", "Boise", "Boise")
_ELMORE = ("ID", "16039", "Elmore", "Elmore")


def _rows(lat: float | None, lon: float | None, grids=_GRIDS, counties=_COUNTIES, **park):
    parks = [ParkRecord(**{"reference": "US-4567", "lat": lat, "lon": lon, **park})]
    return park_county_rows(parks, grids, counties, _INDEX)


def _row(county: tuple, source: str = "padus", confidence: str = "medium") -> ParkCountyRecord:
    return ParkCountyRecord("US-4567", *county, source, confidence)


def test_a_matched_park_has_its_counties_sorted_by_code() -> None:
    assert _rows(43.7, -116.1) == [_row(_ADA), _row(_BOISE)]


def test_a_matched_park_without_a_point_keeps_its_counties() -> None:
    assert _rows(None, None) == [_row(_ADA), _row(_BOISE)]


def test_the_county_of_the_point_is_added_when_the_match_lacks_it() -> None:
    counties = {"US-4567": ("16015",)}
    assert _rows(43.7, -116.1, counties=counties) == [
        _row(_ADA, "pota-point", "low"),
        _row(_BOISE),
    ]


def test_a_matched_park_with_no_county_has_that_of_its_point() -> None:
    assert _rows(43.2, -115.5, counties={}) == [_row(_ELMORE, "pota-point", "low")]


def test_a_match_wholly_outside_the_parks_states_is_low() -> None:
    # The park is in Montana by POTA's word, and only its point is there.
    grids = {"US-4567": ParkMatch(("DN44", "DN45"), "high")}
    assert _rows(45.5, -110.5, grids=grids, location_desc="US-MT") == [
        _row(_ADA, confidence="low"),
        _row(_BOISE, confidence="low"),
        _row(("MT", "30031", "Gallatin", "Gallatin"), "pota-point", "low"),
    ]


def test_a_match_partly_outside_the_parks_states_keeps_its_confidence() -> None:
    counties = {"US-4567": ("16001", "30031")}
    assert _rows(43.7, -116.1, counties=counties, location_desc="US-ID") == [
        _row(_ADA),
        _row(("MT", "30031", "Gallatin", "Gallatin")),
    ]


@pytest.mark.parametrize(
    "location_desc",
    [
        pytest.param("US-MT,US-ID", id="second-state"),
        pytest.param("US-MT, US-ID", id="second-state-after-a-space"),
        pytest.param(None, id="none"),
        pytest.param("", id="empty"),
        pytest.param("US-PR", id="no-state-we-know"),
    ],
)
def test_a_match_keeps_its_confidence_unless_pota_names_another_state(
    location_desc: str | None,
) -> None:
    assert _rows(43.7, -116.1, location_desc=location_desc) == [_row(_ADA), _row(_BOISE)]


def test_a_match_far_from_the_point_is_dropped() -> None:
    # The same rule as for the park's grids: DN45 neither belongs to nor borders the list.
    (row,) = _rows(45.5, -110.5)
    assert row == ParkCountyRecord(
        "US-4567", "MT", "30031", "Gallatin", "Gallatin", "pota-point", "low"
    )


def test_an_unmatched_park_has_the_county_of_its_point() -> None:
    assert _rows(43.7, -116.1, grids={}, counties={}) == [_row(_ADA, "pota-point", "low")]


def test_counties_without_a_grid_list_are_not_used() -> None:
    # The two tables are made together, so this happens only when the grid table is unusable.
    # Without it there is no confidence, and no way to tell a match that has gone wrong.
    assert _rows(43.2, -115.5, grids={}) == [_row(_ELMORE, "pota-point", "low")]


@pytest.mark.parametrize(
    ("lat", "lon"),
    [
        pytest.param(18.3, -66.2, id="in-puerto-rico"),
        pytest.param(35.0, -140.0, id="at-sea"),
        pytest.param(None, None, id="no-point"),
        pytest.param(float("nan"), -116.1, id="not-a-number"),
    ],
)
def test_no_rows_where_there_is_no_county(lat: float | None, lon: float | None) -> None:
    assert _rows(lat, lon, grids={}, counties={}) == []


def test_parks_of_other_countries_have_no_rows() -> None:
    # A point just over the border can fall inside a US county's simplified shape.
    assert _rows(43.7, -116.1, reference="CA-0001") == []


def test_dc_has_no_tqsl_name() -> None:
    (row,) = _rows(38.9, -77.0, grids={}, counties={})
    assert (row.county, row.tqsl_county) == ("District of Columbia", None)


def test_a_county_on_both_sides_of_an_itu_line_has_one_row() -> None:
    grids = {"US-4567": ParkMatch(("DN45", "DN55"), "high")}
    (row,) = _rows(45.5, -110.5, grids=grids, counties={"US-4567": ("30031",)})
    assert (row.county_fips, row.confidence) == ("30031", "high")


def test_a_county_without_a_shape_is_an_error() -> None:
    with pytest.raises(ValueError, match="99999"):
        _rows(43.7, -116.1, counties={"US-4567": ("99999",)})
