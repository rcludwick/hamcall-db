"""Tests for the US park grid table: its CSV reader, writer and the rows built from it."""

from __future__ import annotations

from pathlib import Path

import pytest

from hamcall_db.build_park_grids import check_table
from hamcall_db.park_grid_table import load_table, park_grid_rows, save_table
from hamcall_db.sources.padus_grids import ParkGridRecord
from hamcall_db.sources.padus_match import ParkMatch
from hamcall_db.sources.pota import ParkRecord

_TABLE = {
    "US-4567": ParkMatch(("DN13", "DN14", "DN23"), "high"),
    "US-0001": ParkMatch(("FN54",), "medium"),
}


def _park(grid: str | None = None, lat: float | None = None, lon: float | None = None):
    return ParkRecord(reference="US-4567", grid=grid, lat=lat, lon=lon)


def _row(grid: str, source: str = "padus", confidence: str = "high") -> ParkGridRecord:
    return ParkGridRecord("US-4567", grid, source, confidence)


def test_save_then_load_round_trips(tmp_path: Path) -> None:
    path = tmp_path / "t.csv"
    save_table(_TABLE, path)
    assert load_table(path) == _TABLE


def test_save_is_deterministic(tmp_path: Path) -> None:
    first, second = tmp_path / "a.csv", tmp_path / "b.csv"
    save_table(_TABLE, first)
    save_table(dict(reversed(_TABLE.items())), second)
    expected = b"reference,confidence,grids\nUS-0001,medium,FN54\nUS-4567,high,DN13 DN14 DN23\n"
    assert first.read_bytes() == second.read_bytes() == expected
    assert sorted(tmp_path.iterdir()) == [first, second]  # no temporary file left behind


_HEADER = "reference,confidence,grids\n"


@pytest.mark.parametrize(
    "text",
    [
        pytest.param("reference,grids\nUS-0001,FN54\n", id="wrong-header"),
        pytest.param(_HEADER + "US-0001,high,FN54vh\n", id="bad-grid"),
        pytest.param(_HEADER + "US-0001,low,FN54\n", id="bad-confidence"),
        pytest.param(_HEADER + "US-0001,high,\n", id="no-grids"),
        pytest.param(_HEADER + "US-0001,high,FN54\nUS-0001,high,FN55\n", id="repeated"),
        pytest.param("", id="empty-file"),
        pytest.param(_HEADER + "US-0001,high\n", id="short-row"),
    ],
)
def test_load_rejects_damaged_files(tmp_path: Path, text: str) -> None:
    path = tmp_path / "t.csv"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        load_table(path)


def test_shipped_table_is_publishable() -> None:
    # The refresh command's own checks, with no older table to compare against. They must
    # hold for every monthly refresh, so they name no exact park count.
    assert check_table(load_table(), {}) == []


def test_table_park_gets_every_grid() -> None:
    rows = park_grid_rows([_park("DN13ux", 43.9, -116.1)], _TABLE)
    assert rows == [_row("DN13"), _row("DN14"), _row("DN23")]


def test_point_grid_bordering_the_list_is_added_as_pota_point() -> None:
    rows = park_grid_rows([_park("DN24gb", 44.0, -115.5)], _TABLE)
    assert rows == [_row("DN13"), _row("DN14"), _row("DN23"), _row("DN24", "pota-point", "low")]


def test_moved_park_ignores_the_stored_list() -> None:
    rows = park_grid_rows([_park("FN54vh", 44.31, -68.2034)], _TABLE)
    assert rows == [_row("FN54", "pota-point", "low")]


def test_park_not_in_table_gets_its_point() -> None:
    rows = park_grid_rows([_park("DN13ux", 43.9, -116.1)], {})
    assert rows == [_row("DN13", "pota-point", "low")]


def test_park_without_a_grid_field_uses_latitude_and_longitude() -> None:
    rows = park_grid_rows([_park(None, 44.0, -115.5)], {})
    assert rows == [_row("DN24", "pota-point", "low")]


@pytest.mark.parametrize("lat", [None, float("nan")])
def test_park_without_a_point_uses_the_stored_list(lat: float | None) -> None:
    park = _park(None, lat, -115.5)
    assert park_grid_rows([park], _TABLE) == [_row("DN13"), _row("DN14"), _row("DN23")]
    assert park_grid_rows([park], {}) == []


def test_pota_grid_field_is_ignored_for_an_unmatched_park() -> None:
    # The point is latitude/longitude (DN24); POTA's own grid field says FN54.
    rows = park_grid_rows([_park("FN54vh", 44.0, -115.5)], {})
    assert rows == [_row("DN24", "pota-point", "low")]


@pytest.mark.parametrize(
    ("grid", "lat", "lon", "expected"),
    [
        pytest.param(
            "FN54vh", 43.9, -116.1, [_row("DN13"), _row("DN14"), _row("DN23")], id="stale-grid"
        ),
        pytest.param(
            "DN13ux", 44.31, -68.2034, [_row("FN54", "pota-point", "low")], id="moved-park"
        ),
    ],
)
def test_moved_park_check_follows_latitude_and_longitude(
    grid: str, lat: float, lon: float, expected: list[ParkGridRecord]
) -> None:
    assert park_grid_rows([_park(grid, lat, lon)], _TABLE) == expected


def test_park_with_a_grid_but_no_coordinates_gets_no_point_row() -> None:
    assert park_grid_rows([_park("DN13ux")], {}) == []
