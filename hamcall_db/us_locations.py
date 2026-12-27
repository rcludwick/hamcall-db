"""Which US counties lie in each 6-character Maidenhead cell, worked out from county shapes.

A cell here is a 6-character grid square such as ``DN13vo``: 5 minutes of longitude by 2.5
minutes of latitude, about 7 km by 4.6 km near Boise. :func:`grid_rows` lists every county in
every cell, with the facts a Logbook of The World station needs, and says which of them covers
the most. A cell on the border also gets a row for Canada or Mexico.

The county shapes are slightly simplified, so a county that really clips the corner of a cell
can miss it here. That is why a county or a border within 300 m of a cell is listed too, with
an area share of 0.

Everything here works on shapes passed in, as longitude and latitude in degrees. Areas are
compared in square degrees: a cell is so small that this changes a share very little.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import polars as pl
import shapely
from shapely.geometry.base import BaseGeometry

from hamcall_db.us_places import cq_zone, dxcc, itu_zone, tqsl_county

__all__ = ["GRID_SCHEMA", "BorderLine", "County", "cell_name", "grid_rows"]

GRID_SCHEMA: dict[str, pl.DataType] = {
    "grid6": pl.String(),
    "country": pl.String(),
    "dxcc": pl.Int16(),
    "state": pl.String(),
    "county_fips": pl.String(),
    "county": pl.String(),
    "tqsl_county": pl.String(),
    "cq_zone": pl.Int8(),
    "itu_zone": pl.Int8(),
    "area_share": pl.Float32(),
    "is_main": pl.Boolean(),
}

# Cells are counted from 180 degrees west and 90 degrees south.
_COLUMNS, _ROWS = 360 * 12, 180 * 24
_CELL_AREA = 1 / (12 * 24)  # square degrees

_NEAR_METRES = 300
_METRES_PER_DEGREE = 111_320  # of latitude, and of longitude at the equator

_NEIGHBOURS = {1: "Canada", 50: "Mexico"}  # by DXCC entity number
_FAR_SIDE_MAX_US = 0.01  # a piece of a cell with less US land than this is across the border


@dataclass(frozen=True, slots=True)
class County:
    """A county and its shape. ``state`` is the two-letter code, ``name`` the Census name."""

    fips: str
    name: str
    state: str
    shape: BaseGeometry


@dataclass(frozen=True, slots=True)
class BorderLine:
    """A stretch of the national border, with the DXCC number of the country across it."""

    dxcc: int
    shape: BaseGeometry


def cell_name(column: int, row: int) -> str:
    """The 6-character name of a cell, written like ``DN13vo``.

    ``column`` counts 5-minute steps from 180 degrees west, ``row`` 2.5-minute steps from 90
    degrees south.
    """
    # A field is 10 squares each way, and a square is 24 cells each way.
    fields = "".join(chr(ord("A") + step // 240) for step in (column, row))
    squares = "".join(str(step % 240 // 24) for step in (column, row))
    cells = "".join(chr(ord("a") + step % 24) for step in (column, row))
    return fields + squares + cells


def _boxes(columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """The cells as shapes. Neighbouring cells get exactly the same edge."""
    return shapely.box(
        columns / 12 - 180, rows / 24 - 90, (columns + 1) / 12 - 180, (rows + 1) / 24 - 90
    )


def _wide_boxes(columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """The cells widened by 300 m on every side."""
    south, north = rows / 24 - 90, (rows + 1) / 24 - 90
    # A degree of longitude is shortest at the edge nearest a pole. Using that edge makes the
    # margin at least 300 m along the whole side.
    nearest_pole = np.radians(np.maximum(np.abs(south), np.abs(north)))
    up = _NEAR_METRES / _METRES_PER_DEGREE
    across = up / np.cos(nearest_pole)
    return shapely.box(
        columns / 12 - 180 - across, south - up, (columns + 1) / 12 - 180 + across, north + up
    )


def _cells_around(part: BaseGeometry) -> tuple[np.ndarray, np.ndarray]:
    """The columns and rows of the cells in a shape's bounding box, and one more all round."""
    west, south, east, north = part.bounds
    columns = np.arange(
        max(int((west + 180) * 12) - 1, 0), min(int((east + 180) * 12) + 2, _COLUMNS)
    )
    rows = np.arange(max(int((south + 90) * 24) - 1, 0), min(int((north + 90) * 24) + 2, _ROWS))
    columns, rows = np.meshgrid(columns, rows)
    return columns.ravel(), rows.ravel()


def _part_areas(part: BaseGeometry) -> tuple[np.ndarray, np.ndarray]:
    """The cells within 300 m of one polygon, and the area of it in each."""
    columns, rows = _cells_around(part)
    shapely.prepare(part)
    near = shapely.intersects(part, _wide_boxes(columns, rows))
    columns, rows = columns[near], rows[near]
    boxes = _boxes(columns, rows)
    # Most cells of a large county lie wholly inside it, and need no cutting.
    areas = np.full(len(boxes), _CELL_AREA)
    cut = ~shapely.covers(part, boxes)
    areas[cut] = shapely.area(shapely.intersection(part, boxes[cut]))
    return columns * _ROWS + rows, areas


def _share(area: float) -> float:
    """An area as a share of a cell, to 4 places. A piece that exists never becomes 0."""
    return max(round(area / _CELL_AREA, 4), 0.0001) if area > 0 else 0.0


def _county_rows(counties: Sequence[County]) -> list[dict]:
    """A row for each cell and county, in no particular order, with ``is_main`` still unset."""
    rows: list[dict] = []
    for county in counties:
        areas: dict[int, float] = {}
        # Part by part, because the box around all of Alaska's islands is mostly sea.
        for part in shapely.get_parts(county.shape):
            for cell, area in zip(*(found.tolist() for found in _part_areas(part)), strict=True):
                areas[cell] = areas.get(cell, 0.0) + area
        facts = {
            "country": "United States",
            "dxcc": dxcc(county.state),
            "state": county.state,
            "county_fips": county.fips,
            "county": county.name,
            "tqsl_county": tqsl_county(county.fips, county.name),
            "cq_zone": cq_zone(county.state),
        }
        for cell, area in areas.items():
            # Every ITU line follows a whole degree, which is also a cell edge, so the zone at
            # the middle of a cell is the zone of all of it.
            middle = (cell // _ROWS + 0.5) / 12 - 180
            rows.append({
                "cell": cell,
                **facts,
                "itu_zone": itu_zone(county.state, middle),
                "area_share": _share(area),
            })
    return rows


def _far_share(cell: BaseGeometry, line: BaseGeometry, land: shapely.STRtree) -> float | None:
    """How much of a cell lies across the border line. None when the line doesn't settle it."""
    if not shapely.relate_pattern(line, cell, "T********"):
        return 0.0  # it passes by, or runs along the edge
    # The line reaches a little past the cell, so that it surely crosses the cell's edge. That
    # can close off pieces outside the cell, which are left out here.
    network = shapely.union_all([cell.boundary, line])
    pieces = [
        piece
        for piece in shapely.get_parts(shapely.polygonize([network]))
        if cell.covers(piece.representative_point())
    ]
    far = []
    for piece in pieces:
        parts = land.geometries[land.query(piece, predicate="intersects")]
        us_area = shapely.area(shapely.intersection(parts, piece)).sum()
        if us_area < _FAR_SIDE_MAX_US * piece.area:
            far.append(piece.area)
    # With hardly any US land in any piece, the shapes can't say which side is the far one. That
    # happens where a line ends in a nearly landless cell, and on the Great Lakes.
    if not far or len(far) == len(pieces):
        return None
    # The shapes hold land only. So in a cell that also has a piece with US land, another piece
    # that is really US water still counts towards the neighbour's share.
    return _share(sum(far))


def _neighbour_rows(
    us_cells: np.ndarray, counties: Sequence[County], border: Sequence[BorderLine]
) -> list[dict]:
    """A row for each cell and the country whose border comes within 300 m of it."""
    land = shapely.STRtree(shapely.get_parts([county.shape for county in counties]))
    columns, rows = us_cells // _ROWS, us_cells % _ROWS
    boxes, wide_boxes = _boxes(columns, rows), _wide_boxes(columns, rows)

    found: list[dict] = []
    for number in sorted({line.dxcc for line in border}):
        line = shapely.union_all([line.shape for line in border if line.dxcc == number])
        shapely.prepare(line)
        for index in np.flatnonzero(shapely.intersects(line, wide_boxes)):
            nearby = shapely.intersection(line, wide_boxes[index])
            found.append({
                "cell": int(us_cells[index]),
                "country": _NEIGHBOURS[number],
                "dxcc": number,
                "area_share": _far_share(boxes[index], nearby, land),
            })
    return found


def grid_rows(counties: Sequence[County], border: Sequence[BorderLine]) -> pl.DataFrame:
    """The grid table: one row per cell and county, and one per cell and neighbouring country.

    A cell's US rows come first, the largest share at the top, and then its neighbours. The
    order of the input makes no difference.
    """
    rows = _county_rows(counties)
    us_cells = np.array(sorted({row["cell"] for row in rows}), dtype=np.int64)
    if border and rows:
        rows += _neighbour_rows(us_cells, counties, border)

    names = {cell: cell_name(*divmod(cell, _ROWS)) for cell in us_cells.tolist()}
    for row in rows:
        row["grid6"] = names[row["cell"]]
    rows.sort(
        key=lambda row: (
            row["grid6"],
            "county_fips" not in row,
            -row["area_share"] if "county_fips" in row else 0.0,
            row.get("county_fips", ""),
            row["dxcc"],
        )
    )
    previous = None
    for row in rows:
        # The first row of a cell is its largest US piece, unless all it has is near misses.
        # Shares equal to 4 places count as a tie, which goes to the lower fips.
        row["is_main"] = row["grid6"] != previous and row["area_share"] > 0
        previous = row["grid6"]
    return pl.DataFrame(rows, schema=GRID_SCHEMA)
