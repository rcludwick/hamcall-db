"""The US grid table, built from small hand-made shapes, mostly around DN13."""

import math

import numpy as np
import polars as pl
import pytest
import shapely
from shapely.geometry import LineString, MultiLineString, MultiPolygon, Polygon, box

from hamcall_db.us_locations import (
    GRID_SCHEMA,
    BorderLine,
    County,
    _wide_boxes,
    cell_name,
    grid_rows,
)

COLUMNS = [
    "grid6", "country", "dxcc", "state", "county_fips", "county", "tqsl_county",
    "cq_zone", "itu_zone", "area_share", "is_main",
]  # fmt: skip

WIDTH, HEIGHT = 1 / 12, 1 / 24  # one cell, in degrees
WEST, SOUTH = -118.0, 43.0  # the south-west corner of DN13aa
WEST_COLUMN, SOUTH_ROW = 62 * 12, 133 * 24  # and its place in the count of cells
METRE_NORTH = 1 / 111_320
METRE_EAST = METRE_NORTH / math.cos(math.radians(43))


def cells(column: float, row: float, columns: float = 1, rows: float = 1) -> Polygon:
    """A box given in cells, counted from the south-west corner of DN13aa.

    It is computed the way the module computes its cells, so that whole numbers give exactly
    the same edges.
    """
    return box(
        (WEST_COLUMN + column) / 12 - 180,
        (SOUTH_ROW + row) / 24 - 90,
        (WEST_COLUMN + column + columns) / 12 - 180,
        (SOUTH_ROW + row + rows) / 24 - 90,
    )


def line(*points: tuple[float, float]) -> LineString:
    """A line through points given in cells, counted and computed like `cells`."""
    return LineString(
        [((WEST_COLUMN + x) / 12 - 180, (SOUTH_ROW + y) / 24 - 90) for x, y in points]
    )


def county(shape, fips="16001", name="Ada", state="ID") -> County:
    return County(fips, name, state, shape)


def rows_of(table: pl.DataFrame, grid6: str) -> list[dict]:
    return table.filter(pl.col("grid6") == grid6).to_dicts()


def shares(table: pl.DataFrame, grid6: str) -> list[tuple]:
    return [
        (row["county_fips"], pytest.approx(row["area_share"], abs=1e-6), row["is_main"])
        for row in rows_of(table, grid6)
    ]


def only_neighbour(table: pl.DataFrame, grid6: str) -> dict:
    (row,) = [row for row in rows_of(table, grid6) if row["county_fips"] is None]
    return row


# --- cell names --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lat", "lon", "name"),
    [
        (43.6150, -116.2023, "DN13vo"),  # Boise
        (49.002, -122.754, "CN89oa"),  # Peace Arch
        (-89.99, -179.99, "AA00aa"),
        (89.99, 179.99, "RR99xx"),
    ],
)
def test_cell_name(lat, lon, name):
    assert cell_name(int((lon + 180) * 12), int((lat + 90) * 24)) == name


# --- counties ----------------------------------------------------------------------------


def test_the_columns_and_types():
    table = grid_rows([county(cells(0, 0))], [])
    assert table.columns == COLUMNS == list(GRID_SCHEMA)
    assert dict(table.schema) == GRID_SCHEMA


def test_no_counties_gives_an_empty_table():
    table = grid_rows([], [BorderLine(1, line((0, 0), (1, 1)))])
    assert table.is_empty()
    assert dict(table.schema) == GRID_SCHEMA


def test_a_county_fills_cells_whole():
    # Just inside its outer edges, so no cell around it is within 300 m.
    inset = 0.1
    table = grid_rows([county(cells(inset, inset, 4 - 2 * inset, 3 - 2 * inset))], [])
    assert table["grid6"].n_unique() == table.height == 12
    assert rows_of(table, "DN13bb") == [
        {
            "grid6": "DN13bb",
            "country": "United States",
            "dxcc": 291,
            "state": "ID",
            "county_fips": "16001",
            "county": "Ada",
            "tqsl_county": "Ada",
            "cq_zone": 3,
            "itu_zone": 6,
            "area_share": 1.0,
            "is_main": True,
        }
    ]
    assert shares(table, "DN13ab") == [("16001", 0.9, True)]


def test_a_county_that_only_touches_the_cells_beside_it_has_no_share_in_them():
    table = grid_rows([county(cells(1, 1))], [])
    assert shares(table, "DN13bb") == [("16001", 1.0, True)]
    assert table.height == 9
    assert table["area_share"].sum() == 1.0


def test_two_counties_share_a_cell():
    table = grid_rows(
        [county(cells(0, 0, 0.3)), county(cells(0.3, 0, 0.7), "16027", "Canyon")], []
    )
    assert shares(table, "DN13aa") == [("16027", 0.7, True), ("16001", 0.3, False)]


def test_equal_shares_make_the_lower_fips_the_main_one():
    table = grid_rows(
        [county(cells(0.5, 0, 0.5), "16027", "Canyon"), county(cells(0, 0, 0.5))], []
    )
    assert shares(table, "DN13aa") == [("16001", 0.5, True), ("16027", 0.5, False)]


@pytest.mark.parametrize("side", ["north", "south", "east", "west", "corner"])
@pytest.mark.parametrize(("metres", "listed"), [(100, True), (290, True), (310, False)])
def test_a_county_just_outside_a_cell(side, metres, listed):
    north, east = metres * METRE_NORTH / HEIGHT, metres * METRE_EAST / WIDTH
    column, row = {
        "north": (1, 2 + north),
        "south": (1, -north),
        "east": (2 + east, 1),
        "west": (-east, 1),
        "corner": (2 + east, 2 + north),
    }[side]
    near = county(cells(column, row), "16027", "Canyon")
    table = grid_rows([county(cells(1, 1)), near], [])
    expected = [("16001", 1.0, True)] + ([("16027", 0.0, False)] if listed else [])
    assert shares(table, "DN13bb") == expected


def test_a_county_500_metres_outside_is_not_listed():
    gap = 500 * METRE_NORTH / HEIGHT
    table = grid_rows(
        [county(cells(1, 1)), county(cells(1, 2 + gap), "16027", "Canyon")], []
    )
    assert shares(table, "DN13bb") == [("16001", 1.0, True)]


def test_a_tiny_share_is_not_rounded_to_zero():
    sliver = county(cells(0, 0, 0.00001), "16027", "Canyon")
    table = grid_rows([county(cells(0.00001, 0, 0.99999)), sliver], [])
    assert shares(table, "DN13aa") == [("16001", 1.0, True), ("16027", 0.0001, False)]


def test_a_cell_with_only_near_misses_has_no_main_row():
    gap = 100 * METRE_NORTH / HEIGHT
    table = grid_rows([county(cells(0, 1 + gap))], [])
    assert shares(table, "DN13aa") == [("16001", 0.0, False)]


def test_a_city_in_a_hole_of_the_county_around_it():
    city = cells(2, 2, 3, 3)
    around = cells(0, 0, 7, 7).difference(city)
    table = grid_rows(
        [county(around, "51059", "Fairfax", "VA"), county(city, "51600", "Fairfax", "VA")], []
    )
    assert shares(table, "DN13dd") == [("51600", 1.0, True)]
    # A cell just inside the hole still has the county within 300 m.
    assert shares(table, "DN13cd") == [("51600", 1.0, True), ("51059", 0.0, False)]
    assert rows_of(table, "DN13dd")[0]["tqsl_county"] == "Fairfax City"
    assert rows_of(table, "DN13aa")[0]["tqsl_county"] == "Fairfax"


def test_the_parts_of_a_county_add_up():
    parts = MultiPolygon([cells(0, 0, 0.2), cells(0.5, 0, 0.3), cells(5.5, 5.5, 0.2, 0.2)])
    table = grid_rows([county(parts)], [])
    assert shares(table, "DN13aa") == [("16001", 0.5, True)]
    assert shares(table, "DN13ff") == [("16001", 0.04, True)]
    assert shares(table, "DN13cc") == []


def test_each_side_of_an_itu_line_has_one_row_with_its_own_zone():
    west, east = "DN46xa", "DN56aa"  # -110 is the edge between them
    table = grid_rows([county(box(-111, 45.5, -109, 46.5), "30067", "Park", "MT")], [])
    for grid6, zone in ((west, 6), (east, 7)):
        (row,) = rows_of(table, grid6)
        assert (row["itu_zone"], row["cq_zone"], row["area_share"]) == (zone, 4, 1.0)


def test_alaska_on_both_sides_of_180_degrees():
    islands = MultiPolygon([box(179.5, 51.5, 180, 52), box(-180, 51.5, -179.5, 52)])
    table = grid_rows([county(islands, "02016", "Aleutians West", "AK")], [])
    assert table.filter(pl.col("area_share") == 1).height == 2 * 6 * 12
    assert set(table["grid6"].str.head(2)) == {"AO", "RO"}
    assert set(table["itu_zone"]) == {1}
    assert set(table["dxcc"]) == {6}
    assert set(table["country"]) == {"United States"}
    last, first = cell_name(4319, 3400), cell_name(0, 3400)
    assert shares(table, last) == shares(table, first) == [("02016", 1.0, True)]


def test_dc_has_no_tqsl_county():
    table = grid_rows([county(cells(0, 0), "11001", "District of Columbia", "DC")], [])
    (row,) = rows_of(table, "DN13aa")
    assert row["tqsl_county"] is None
    assert row["county"] == "District of Columbia"


def test_a_territory_is_refused():
    with pytest.raises(KeyError):
        grid_rows([county(cells(0, 0), "72001", "Adjuntas", "PR")], [])


# --- the border --------------------------------------------------------------------------


def test_a_border_line_through_a_cell():
    table = grid_rows(
        [county(cells(0, 0, 3, 0.7))],
        [BorderLine(1, line((-1, 0.7), (4, 0.7)))],
    )
    row = only_neighbour(table, "DN13ba")
    assert row.pop("area_share") == pytest.approx(0.3, abs=1e-6)
    assert row == {
        "grid6": "DN13ba",
        "country": "Canada",
        "dxcc": 1,
        "state": None,
        "county_fips": None,
        "county": None,
        "tqsl_county": None,
        "cq_zone": None,
        "itu_zone": None,
        "is_main": False,
    }
    assert rows_of(table, "DN13ba")[0]["is_main"] is True


def test_the_far_side_counts_every_piece_beyond_the_line():
    # The line enters and leaves the cell twice, and cuts off two corners.
    corners = [Polygon([(0, 0), (0.4, 0), (0, 0.4)]), Polygon([(1, 1), (0.6, 1), (1, 0.6)])]
    corners = [
        Polygon([(WEST + x * WIDTH, SOUTH + y * HEIGHT) for x, y in corner.exterior.coords])
        for corner in corners
    ]
    land = cells(0, 0).difference(MultiPolygon(corners))
    border = [
        BorderLine(50, line((0.5, -0.1), (-0.1, 0.5))),
        BorderLine(50, line((0.5, 1.1), (1.1, 0.5))),
    ]
    row = only_neighbour(grid_rows([county(land)], border), "DN13aa")
    assert (row["country"], row["dxcc"]) == ("Mexico", 50)
    assert row["area_share"] == pytest.approx(0.16, abs=1e-6)


def test_a_line_that_loops_outside_the_cell_adds_nothing():
    # Leaves over the north edge and comes back, all within the widened box.
    path = line((-0.1, 0.8), (0.4, 0.8), (0.4, 1.02), (0.6, 1.02), (0.6, 0.8), (1.1, 0.8))
    table = grid_rows([county(cells(0, 0, 1, 0.8))], [BorderLine(1, path)])
    row = only_neighbour(table, "DN13aa")
    assert row["area_share"] == pytest.approx(0.2 * 0.8, abs=1e-6)


def test_a_border_line_that_also_touches_the_edge_of_the_widened_box():
    # It crosses the cell, leaves, and comes back to touch the widened box at one vertex. So
    # the part of it near the cell is a line and a point together.
    (wide,) = _wide_boxes(np.array([WEST_COLUMN]), np.array([SOUTH_ROW]))
    crossing = line((-1, 0.7), (2, 0.7), (2, 1.5))
    touch = (WEST + WIDTH / 2, wide.bounds[3])
    path = LineString([*crossing.coords, touch, (WEST - WIDTH, SOUTH + 1.5 * HEIGHT)])
    assert shapely.intersection(path, wide).geom_type == "GeometryCollection"

    table = grid_rows([county(cells(0, 0, 1, 0.7))], [BorderLine(1, path)])
    assert only_neighbour(table, "DN13aa")["area_share"] == pytest.approx(0.3, abs=1e-6)


def test_a_border_line_just_outside_a_cell():
    near, far = (1 + metres * METRE_NORTH / HEIGHT for metres in (100, 500))
    counties = [county(cells(0, 0))]
    table = grid_rows(counties, [BorderLine(1, line((-1, near), (2, near)))])
    assert only_neighbour(table, "DN13aa")["area_share"] == 0.0
    table = grid_rows(counties, [BorderLine(1, line((-1, far), (2, far)))])
    assert shares(table, "DN13aa") == [("16001", 1.0, True)]


def test_a_border_line_along_the_edge_does_not_enter_the_cell():
    table = grid_rows([county(cells(0, 0))], [BorderLine(1, line((-1, 1), (2, 1)))])
    assert only_neighbour(table, "DN13aa")["area_share"] == 0.0


FOREIGN_CELL = "DN13bb"  # the cell at column 1, row 1
JUST_OUTSIDE = 100 * METRE_NORTH / HEIGHT


@pytest.mark.parametrize("gap", [0, JUST_OUTSIDE], ids=["along the edge", "just outside"])
@pytest.mark.parametrize("side", ["south", "north"])
@pytest.mark.parametrize("dxcc", [1, 50])
def test_a_cell_across_a_border_that_does_not_enter_it_is_all_the_neighbours(gap, side, dxcc):
    # The US land ends at the line, south or north of the cell, and is a near miss for it.
    if side == "south":
        land, y = cells(-1, -1, 5, 2 - gap), 1 - gap
    else:
        land, y = cells(-1, 2 + gap, 5, 2 - gap), 2 + gap
    table = grid_rows([county(land)], [BorderLine(dxcc, line((-2, y), (5, y)))])
    assert shares(table, FOREIGN_CELL)[0] == ("16001", 0.0, False)
    assert only_neighbour(table, FOREIGN_CELL)["area_share"] == 1.0


@pytest.mark.parametrize("gap", [0, JUST_OUTSIDE], ids=["along the edge", "just outside"])
@pytest.mark.parametrize("side", ["south", "north"])
def test_a_us_cell_beside_the_border_leaves_the_neighbour_nothing(gap, side):
    if side == "south":
        land, y = cells(-1, 1 - gap, 5, 3), 1 - gap
    else:
        land, y = cells(-1, -1, 5, 3 + gap), 2 + gap
    table = grid_rows([county(land)], [BorderLine(1, line((-2, y), (5, y)))])
    assert shares(table, FOREIGN_CELL) == [("16001", 1.0, True), (None, 0.0, False)]


def test_a_cell_across_an_upright_border():
    # As along 141 degrees west, with Alaska on the left.
    table = grid_rows([county(cells(-1, -1, 2, 5))], [BorderLine(1, line((1, -2), (1, 5)))])
    assert only_neighbour(table, "DN13bb")["area_share"] == 1.0
    assert only_neighbour(table, "DN13ab")["area_share"] == 0.0


def test_a_us_sliver_in_a_cell_across_the_border_is_taken_off_the_neighbours_share():
    # The county shape strays over the line, and so over the edge of the cell.
    table = grid_rows(
        [county(cells(-1, -1, 5, 2.0085))],
        [BorderLine(1, line((-2, 1 - JUST_OUTSIDE), (5, 1 - JUST_OUTSIDE)))],
    )
    assert shares(table, FOREIGN_CELL) == [("16001", 0.0085, True), (None, 0.9915, False)]


def test_a_border_beside_a_cell_with_hardly_any_us_land_around_gives_no_share():
    # A speck of land, and water on both sides: nothing says which side the cell is on.
    speck = cells(1.5, 1 - JUST_OUTSIDE, 0.01, 0.01)
    table = grid_rows([county(speck)], [BorderLine(1, line((-2, 1), (5, 1)))])
    assert only_neighbour(table, FOREIGN_CELL)["area_share"] is None


def test_a_border_that_ends_beside_a_cell_gives_no_share():
    # The line stops next to the cell, and so divides nothing.
    table = grid_rows([county(cells(-1, -1, 5, 5))], [BorderLine(1, line((-2, 1), (1.5, 1)))])
    assert only_neighbour(table, FOREIGN_CELL)["area_share"] is None


def test_a_border_line_that_ends_in_the_cell_gives_no_share():
    table = grid_rows([county(cells(0, 0))], [BorderLine(1, line((0.5, 2), (0.5, 0.5)))])
    assert only_neighbour(table, "DN13aa")["area_share"] is None


NEAR_MISS = cells(0, 1 + 100 * METRE_NORTH / HEIGHT)  # 100 m north of DN13aa


@pytest.mark.parametrize("land", [cells(0, 0, 0.05, 0.1), NEAR_MISS], ids=["0.5%", "near miss"])
def test_a_line_that_ends_in_a_cell_with_hardly_any_us_land_gives_no_share(land):
    table = grid_rows([county(land)], [BorderLine(1, line((0.5, 2), (0.5, 0.5)))])
    row = only_neighbour(table, "DN13aa")
    assert (row["country"], row["area_share"]) == ("Canada", None)


def test_a_line_across_a_cell_with_no_us_land_gives_no_share():
    # Water on both sides, as on the Great Lakes: nothing says which side is the far one.
    table = grid_rows([county(NEAR_MISS)], [BorderLine(1, line((-1, 0.5), (2, 0.5)))])
    row = only_neighbour(table, "DN13aa")
    assert (row["country"], row["area_share"]) == ("Canada", None)
    assert shares(table, "DN13aa")[0] == ("16001", 0.0, False)


def test_a_small_us_piece_that_holds_us_land_still_settles_the_far_side():
    # Like Peace Arch: the US piece is 2% of the cell, and a quarter of it is land.
    table = grid_rows(
        [county(cells(0, 0, 0.25, 0.02))], [BorderLine(1, line((-1, 0.02), (2, 0.02)))]
    )
    assert shares(table, "DN13aa")[0] == ("16001", 0.005, True)
    assert only_neighbour(table, "DN13aa")["area_share"] == pytest.approx(0.98, abs=1e-6)


def test_a_far_piece_may_hold_a_little_us_land():
    # The county shape strays over the line, and covers 2.7% of the piece beyond it.
    land = cells(0.1, 0, 0.9, 0.709)
    table = grid_rows([county(land)], [BorderLine(1, line((-1, 0.7), (2, 0.7)))])
    assert only_neighbour(table, "DN13aa")["area_share"] == pytest.approx(0.3, abs=1e-6)


def test_a_far_piece_with_a_little_us_land_counts_beside_one_with_none():
    # As at a river bend: the piece south of 0.1 is clean, and the larger one north of 0.7 has
    # the same 2.7% of US land as above.
    border = [BorderLine(50, line((-1, y), (2, y))) for y in (0.1, 0.7)]
    table = grid_rows([county(cells(0.1, 0.1, 0.9, 0.609))], border)
    assert only_neighbour(table, "DN13aa")["area_share"] == pytest.approx(0.4, abs=1e-6)


def test_a_us_piece_with_little_land_is_not_taken_for_the_far_side():
    # The US piece is half the cell, and only 3% of it is land. The other half has none.
    table = grid_rows(
        [county(cells(0, 0, 0.15, 0.1))], [BorderLine(1, line((-1, 0.5), (2, 0.5)))]
    )
    assert shares(table, "DN13aa")[0] == ("16001", 0.015, True)
    assert only_neighbour(table, "DN13aa")["area_share"] == pytest.approx(0.5, abs=1e-6)


def test_the_far_side_gets_no_more_than_the_us_leaves():
    # The county reaches 0.002 of the cell over the line, which would count on both sides.
    table = grid_rows(
        [county(cells(0, 0, 1, 0.4)), county(cells(0, 0.4, 1, 0.302), "16027", "Canyon")],
        [BorderLine(1, line((-1, 0.7), (2, 0.7)))],
    )
    assert only_neighbour(table, "DN13aa")["area_share"] == pytest.approx(0.298, abs=1e-6)
    assert table.filter(grid6="DN13aa")["area_share"].sum() == pytest.approx(1, abs=1e-6)


def test_a_border_far_from_any_county_adds_no_cell():
    table = grid_rows([county(cells(0, 0))], [BorderLine(1, line((10, 10), (20, 10)))])
    assert table["country"].unique().to_list() == ["United States"]


# --- order -------------------------------------------------------------------------------


def test_the_rows_are_in_order_whatever_the_order_of_the_input():
    counties = [
        county(cells(0, 0, 2, 0.2), "16001", "Ada"),
        county(cells(0, 0.2, 2, 0.6), "16073", "Owyhee"),
        county(cells(2, 0, 2), "16027", "Canyon"),
    ]
    border = [
        BorderLine(50, line((-1, 0.8), (3, 0.8))),
        BorderLine(1, MultiLineString([line((-1, 0.9), (1.5, 0.9)), line((1.5, 0.9), (3, 0.9))])),
    ]
    table = grid_rows(counties, border)
    assert table["grid6"].is_sorted()
    assert [row["county_fips"] or row["dxcc"] for row in rows_of(table, "DN13aa")] == [
        "16073",
        "16001",
        1,
        50,
    ]
    assert table.equals(grid_rows(counties[::-1], border[::-1]))
