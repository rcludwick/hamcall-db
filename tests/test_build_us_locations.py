"""Tests for hamcall-db-us-locations, which rebuilds the US grid table and county outlines.

A small made-up country of boxes stands in for the Census files, so these tests need no network
and no pyogrio. The boxes lie where the known points and cells of ``check_locations`` are.
"""

from __future__ import annotations

import dataclasses
import os
import sys
from pathlib import Path

import polars as pl
import pytest
from shapely.geometry import LineString, Polygon, box
from typer.testing import CliRunner

from hamcall_db import build_us_locations
from hamcall_db.build_us_locations import app, check_locations
from hamcall_db.us_locations import (
    BorderLine,
    County,
    Outline,
    grid_rows,
    load_outlines,
    outlines,
)
from hamcall_db.us_places import RETIRED_TQSL_COUNTIES, load_tqsl, tqsl_county

# Before any test lowers them.
REAL_LIMITS = (build_us_locations.COUNTY_COUNT, build_us_locations.MIN_CELLS)

TABLE = "us_grid_lookup.parquet"
OUTLINES = "us_county_outlines.geojson.gz"

_FAIRFAX_CITY = box(-77.4, 38.8, -77.2, 38.9)


def _pair(name: str, state: str, city: tuple, county: tuple) -> list[County]:
    """A city and a county of the same name: (fips, latitude, longitude) of a point in each."""
    return [
        County(fips, name, state, box(lon - 0.02, lat - 0.02, lon + 0.02, lat + 0.02))
        for fips, lat, lon in (city, county)
    ]


COUNTIES = [
    County("16001", "Ada", "ID", box(-116.6, 43.3, -116.0, 43.8)),
    County("51600", "Fairfax", "VA", _FAIRFAX_CITY),
    County(
        "51059",
        "Fairfax",
        "VA",
        Polygon(box(-77.6, 38.6, -77.05, 39).exterior.coords, [_FAIRFAX_CITY.exterior.coords]),
    ),
    County("09003", "Hartford", "CT", box(-73, 41.6, -72.5, 42)),
    County("11001", "District of Columbia", "DC", box(-77.05, 38.8, -76.9, 39)),
    County("53073", "Whatcom", "WA", box(-123, 48.9, -122.6, 49.002)),
    County("53047", "Okanogan", "WA", box(-120, 48.95, -119.8, 48.9995)),
    County("16021", "Boundary", "ID", box(-117.05, 48.95, -116.8, 48.9995)),
    County("30031", "Gallatin", "MT", box(-110.3, 45.9, -109.7, 46.2)),
    County("55073", "Marathon", "WI", box(-90.3, 43.9, -89.7, 44.2)),
    County("02282", "Yakutat", "AK", box(-141.3, 60, -140.7, 60.3)),
    *_pair("Baltimore", "MD", ("24510", 39.2904, -76.6122), ("24005", 39.4015, -76.6019)),
    *_pair("St. Louis", "MO", ("29510", 38.6270, -90.1994), ("29189", 38.6426, -90.3237)),
    *_pair("Richmond", "VA", ("51760", 37.5407, -77.4360), ("51159", 37.9587, -76.7580)),
    *_pair("Roanoke", "VA", ("51770", 37.2710, -79.9414), ("51161", 37.3420, -79.9500)),
    *_pair("Franklin", "VA", ("51620", 36.6777, -76.9225), ("51067", 36.9976, -79.8920)),
]
BORDER = [
    BorderLine(1, LineString([(-123.2, 49.002), (-122.4, 49.002)])),
    BorderLine(1, LineString([(-120.2, 48.9995), (-116.6, 48.9995)])),
]


@pytest.fixture(autouse=True)
def _small_country(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ask for as many counties and cells as the small country has, and no more."""
    names = {(county.state, tqsl_county(county.fips, county.name)) for county in COUNTIES}
    names |= RETIRED_TQSL_COUNTIES
    tqsl = {
        state: dataclasses.replace(
            entry, counties=frozenset(name for name in entry.counties if (state, name) in names)
        )
        for state, entry in load_tqsl().items()
    }
    monkeypatch.setattr(build_us_locations, "load_tqsl", lambda: tqsl)
    monkeypatch.setattr(build_us_locations, "COUNTY_COUNT", len(COUNTIES))
    monkeypatch.setattr(build_us_locations, "MIN_CELLS", 200)


@pytest.fixture
def table() -> pl.DataFrame:
    return grid_rows(COUNTIES, BORDER)


@pytest.fixture
def shapes() -> list[Outline]:
    return outlines(COUNTIES)


def _change(table: pl.DataFrame, where: pl.Expr, **values: object) -> pl.DataFrame:
    """The table with some columns of some rows changed."""
    return table.with_columns(
        pl.when(where)
        .then(pl.lit(value, dtype=table.schema[column]))
        .otherwise(pl.col(column))
        .alias(column)
        for column, value in values.items()
    )


def _changed(shapes: list[Outline], fips: str, **values: object) -> list[Outline]:
    return [
        dataclasses.replace(outline, **values) if outline.fips == fips else outline
        for outline in shapes
    ]


# --- the checks ----------------------------------------------------------------


def test_the_real_limits() -> None:
    assert REAL_LIMITS == (3_143, 325_000)


def test_a_good_pair_has_no_problems(table: pl.DataFrame, shapes: list[Outline]) -> None:
    assert check_locations(table, shapes) == []


def test_a_county_name_tqsl_lacks(table: pl.DataFrame, shapes: list[Outline]) -> None:
    in_ada = pl.col("county_fips") == "16001"

    (in_table, *_) = check_locations(_change(table, in_ada, tqsl_county="Adda"), shapes)
    (in_outlines, *_) = check_locations(table, _changed(shapes, "16001", tqsl_county="Adda"))

    assert in_table == "grid table: TQSL has no county ID Adda"
    assert in_outlines == "outlines: TQSL has no county ID Adda"


def test_a_county_with_no_name(table: pl.DataFrame, shapes: list[Outline]) -> None:
    in_ada = pl.col("county_fips") == "16001"

    problems = check_locations(_change(table, in_ada, tqsl_county=None), shapes)

    assert problems[0] == "grid table: TQSL has no county ID None"


def test_a_county_of_tqsl_that_is_missing(table: pl.DataFrame, shapes: list[Outline]) -> None:
    in_fairfax = (pl.col("county_fips") == "51059").fill_null(False)

    from_table = check_locations(table.filter(~in_fairfax), shapes)
    from_outlines = check_locations(table, [o for o in shapes if o.fips != "51059"])

    assert "grid table: TQSL's county VA Fairfax is missing" in from_table
    assert f"grid table: {len(COUNTIES) - 1} counties, expected {len(COUNTIES)}" in from_table
    assert "outlines: TQSL's county VA Fairfax is missing" in from_outlines
    assert f"outlines: {len(COUNTIES) - 1} counties, expected {len(COUNTIES)}" in from_outlines


def test_a_zone_pair_tqsl_does_not_allow(table: pl.DataFrame, shapes: list[Outline]) -> None:
    in_hartford = pl.col("county_fips") == "09003"

    in_table = check_locations(_change(table, in_hartford, itu_zone=7), shapes)
    in_outlines = check_locations(table, _changed(shapes, "09003", cq_zone=4))

    assert "grid table: TQSL has no ITU zone 7 with CQ zone 5 in CT" in in_table
    assert "outlines: TQSL has no ITU zone 8 with CQ zone 4 in CT" in in_outlines


def test_too_few_cells(
    table: pl.DataFrame, shapes: list[Outline], monkeypatch: pytest.MonkeyPatch
) -> None:
    cells = table["grid6"].n_unique()
    monkeypatch.setattr(build_us_locations, "MIN_CELLS", cells)
    assert check_locations(table, shapes) == []

    monkeypatch.setattr(build_us_locations, "MIN_CELLS", cells + 1)

    assert check_locations(table, shapes) == [
        f"grid table: {cells} cells, expected at least {cells + 1}"
    ]


@pytest.mark.parametrize(
    ("fips", "place", "wanted"),
    [("16001", "Boise", "Ada"), ("51600", "Fairfax City", "Fairfax City"),
     ("09003", "Hartford", "Hartford")],
)
def test_a_known_point_in_the_wrong_place(
    table: pl.DataFrame, shapes: list[Outline], fips: str, place: str, wanted: str
) -> None:
    elsewhere = box(-100, 35, -99.9, 35.1)

    problems = check_locations(table, _changed(shapes, fips, shape=elsewhere))

    assert f"outlines: {place} should be in {wanted}, found nothing" in problems


@pytest.mark.parametrize(
    ("city", "county", "city_name", "county_name"),
    [
        ("24510", "24005", "Baltimore City", "Baltimore"),
        ("29510", "29189", "Saint Louis City", "Saint Louis"),
        ("51760", "51159", "Richmond City", "Richmond"),
        ("51770", "51161", "Roanoke City", "Roanoke"),
        ("51620", "51067", "Franklin City", "Franklin"),
    ],
)
def test_a_city_and_a_county_with_their_names_swapped(
    table: pl.DataFrame,
    shapes: list[Outline],
    city: str,
    county: str,
    city_name: str,
    county_name: str,
) -> None:
    # TQSL has both names, so comparing the lists of names can't show this.
    swapped = _changed(
        _changed(shapes, city, tqsl_county=county_name), county, tqsl_county=city_name
    )

    assert check_locations(table, swapped) == [
        f"outlines: {city_name} should be in {city_name}, found {county_name}",
        f"outlines: {county_name} County should be in {county_name}, found {city_name}",
    ]


@pytest.mark.parametrize(
    ("where", "start"),
    [
        (pl.col("county_fips") == "53073", "grid table: CN89oa should have Whatcom"),
        (pl.col("country") == "Canada", "grid table: CN89oa should be nearly all Canada"),
        (pl.col("county_fips") == "16001", "grid table: DN13vo should be all Ada"),
    ],
)
def test_a_known_cell_without_its_row(
    table: pl.DataFrame, shapes: list[Outline], where: pl.Expr, start: str
) -> None:
    kept = table.filter(~where.fill_null(False))

    assert any(problem.startswith(start) for problem in check_locations(kept, shapes))


def test_a_known_cell_that_is_only_partly_ada(table: pl.DataFrame, shapes: list[Outline]) -> None:
    partly = _change(table, pl.col("grid6") == "DN13vo", area_share=0.9)

    assert check_locations(partly, shapes) == ["grid table: DN13vo should be all Ada"]


@pytest.mark.parametrize("cell", ["CN89oa", "DN09ba", "DN19ma"])
@pytest.mark.parametrize("share", [0, 0.9, None])
def test_a_canadian_cell_that_canada_hardly_covers(
    table: pl.DataFrame, shapes: list[Outline], cell: str, share: float | None
) -> None:
    in_canada = (pl.col("grid6") == cell) & (pl.col("country") == "Canada")

    problems = check_locations(_change(table, in_canada, area_share=share), shapes)

    assert problems == [f"grid table: {cell} should be nearly all Canada"]


@pytest.mark.parametrize(
    ("cell", "state", "right", "wrong"),
    [("DN46xa", "MT", 6, 7), ("DN56aa", "MT", 7, 6), ("EN44xa", "WI", 7, 8),
     ("EN54aa", "WI", 8, 7), ("BP90lc", "AK", 1, 2), ("BP90mc", "AK", 2, 1)],
)
def test_a_wrong_zone_beside_an_itu_line(
    table: pl.DataFrame, shapes: list[Outline], cell: str, state: str, right: int, wrong: int
) -> None:
    swapped = _change(table, pl.col("grid6") == cell, itu_zone=wrong)

    problems = check_locations(swapped, shapes)

    assert problems[0] == (
        f"grid table: {cell} should be in {state}, ITU zone {right}, found {state} {wrong}"
    )


def test_files_that_disagree_inside_a_cell(table: pl.DataFrame, shapes: list[Outline]) -> None:
    elsewhere = (pl.col("county_fips") == "16001") & (pl.col("grid6") != "DN13vo")

    problems = check_locations(_change(table, elsewhere, county_fips="51600"), shapes)

    assert len(problems) == 1
    assert problems[0].startswith("the files disagree at ")
    assert "of 3,000 sample points" in problems[0]
    assert "16001" in problems[0]


# --- the command ---------------------------------------------------------------


@pytest.fixture
def census(monkeypatch: pytest.MonkeyPatch) -> dict[str, list]:
    """What the fake Census files hold. A test may change it."""
    content = {"counties": list(COUNTIES), "border": list(BORDER), "folders": []}

    def download(dest_dir: Path) -> str:
        content["folders"].append(dest_dir)
        return "files"

    def read(files: str) -> tuple[list[County], list[BorderLine]]:
        assert files == "files"
        return content["counties"], content["border"]

    monkeypatch.setattr(build_us_locations, "require_pyogrio", lambda group: None)
    monkeypatch.setattr(build_us_locations.census, "download", download)
    monkeypatch.setattr(build_us_locations.census, "read", read)
    return content


def _run(tmp_path: Path):
    args = ["--work-dir", str(tmp_path / "work"), "--out-dir", str(tmp_path / "out")]
    return CliRunner().invoke(app, args)


def _old_files(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    (out / TABLE).write_bytes(b"old table")
    (out / OUTLINES).write_bytes(b"old outlines")
    return out


def _contents(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


OLD = {TABLE: b"old table", OUTLINES: b"old outlines"}


def test_the_command_writes_both_files(
    tmp_path: Path, census: dict[str, list], table: pl.DataFrame, shapes: list[Outline]
) -> None:
    out = _old_files(tmp_path)

    result = _run(tmp_path)

    assert result.exit_code == 0, result.output
    assert set(_contents(out)) == {TABLE, OUTLINES}  # and nothing temporary
    assert pl.read_parquet(out / TABLE).equals(table)
    assert len(load_outlines(out / OUTLINES)) == len(shapes)
    assert {path.stat().st_mode & 0o777 for path in out.iterdir()} == {0o644}
    assert census["folders"] == [tmp_path / "work" / "data" / "raw" / "census"]
    assert f"{table['grid6'].n_unique():,} cells" in result.output


def test_the_command_makes_the_folder_and_the_same_bytes_each_time(
    tmp_path: Path, census: dict[str, list]
) -> None:
    assert _run(tmp_path).exit_code == 0
    first = _contents(tmp_path / "out")
    census["counties"].reverse()

    assert _run(tmp_path).exit_code == 0

    assert _contents(tmp_path / "out") == first


def test_a_problem_keeps_both_old_files(tmp_path: Path, census: dict[str, list]) -> None:
    out = _old_files(tmp_path)
    del census["counties"][0]

    result = _run(tmp_path)

    assert result.exit_code == 1
    assert "PROBLEM: grid table: TQSL's county ID Ada is missing" in result.output
    assert _contents(out) == OLD


def test_a_failed_read_keeps_both_old_files(
    tmp_path: Path, census: dict[str, list], monkeypatch: pytest.MonkeyPatch
) -> None:
    out = _old_files(tmp_path)

    def broken(files: str) -> None:
        raise ValueError("unknown IBTYPE 'X'")

    monkeypatch.setattr(build_us_locations.census, "read", broken)

    result = _run(tmp_path)

    assert result.exit_code != 0
    assert "IBTYPE" in str(result.exception)
    assert _contents(out) == OLD


@pytest.mark.parametrize("had_old_files", [True, False])
def test_when_the_second_file_cannot_be_replaced_the_first_goes_back(
    tmp_path: Path, census: dict[str, list], monkeypatch: pytest.MonkeyPatch, had_old_files: bool
) -> None:
    out = tmp_path / "out"
    if had_old_files:
        _old_files(tmp_path)
    real_replace, targets = os.replace, []

    def replace(source, target) -> None:
        if Path(target).parent == out:
            targets.append(Path(target).name)
            if len(targets) == 2:
                raise PermissionError("no")
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)

    result = _run(tmp_path)

    assert isinstance(result.exception, PermissionError)
    assert len(set(targets[:2])) == 2  # the second file was the one refused
    assert _contents(out) == (OLD if had_old_files else {})


def test_the_command_stops_before_any_download_without_pyogrio(
    tmp_path: Path, census: dict[str, list], monkeypatch: pytest.MonkeyPatch
) -> None:
    from hamcall_db.sources._gis import require_pyogrio

    monkeypatch.setattr(build_us_locations, "require_pyogrio", require_pyogrio)
    monkeypatch.setitem(sys.modules, "pyogrio", None)  # makes "import pyogrio" fail

    result = _run(tmp_path)

    assert "uv sync --group padus" in str(result.exception)
    assert census["folders"] == []
    assert not (tmp_path / "out").exists()
