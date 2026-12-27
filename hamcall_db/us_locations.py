"""Which US counties lie in each 6-character Maidenhead cell, worked out from county shapes.

A cell here is a 6-character grid square such as ``DN13vo``: 5 minutes of longitude by 2.5
minutes of latitude, about 7 km by 4.6 km near Boise. :func:`grid_rows` lists every county in
every cell, with the facts a Logbook of The World station needs, and says which of them covers
the most. A cell on the border also gets a row for Canada or Mexico.

The county shapes are slightly simplified, so a county that really clips the corner of a cell
can miss it here. That is why a county within 300 m of a cell is listed too, with an area share
of 0. So is a neighbouring country whose border comes that near. Its share is what lies across
the border: 0 for a cell on the US side, and all that the US leaves for a cell on the far side.

An app that knows an exact point needs the county shapes themselves. :func:`outlines` gives one
shape per county, or two where an ITU zone line crosses it, each with the same facts.
:func:`save_outlines` and :func:`load_outlines` keep them in a gzipped GeoJSON file, and
:class:`OutlineIndex` finds the one that holds a point.

Everything here works on shapes passed in, as longitude and latitude in degrees. Areas are
compared in square degrees: a cell is so small that this changes a share very little.
"""

from __future__ import annotations

import gzip
import json
import os
import tempfile
import zlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import polars as pl
import shapely
from shapely.geometry import MultiPolygon, mapping, shape
from shapely.geometry.base import BaseGeometry
from shapely.geometry.polygon import orient

from hamcall_db.us_places import cq_zone, dxcc, itu_line, itu_zone, tqsl_county

__all__ = [
    "GRID_SCHEMA",
    "GRID_TABLE_PATH",
    "OUTLINES_PATH",
    "BorderLine",
    "County",
    "Outline",
    "OutlineIndex",
    "cell_name",
    "grid_rows",
    "load_grid_table",
    "load_outlines",
    "outlines",
    "save_outlines",
]

_DATA = Path(__file__).parent / "data"
OUTLINES_PATH = _DATA / "us_county_outlines.geojson.gz"
GRID_TABLE_PATH = _DATA / "us_grid_lookup.parquet"

_DECIMALS = 5  # of a degree in the outlines file, about a metre

# The file's property names, the Outline field each one fills, and the types it may have.
_PROPERTIES: dict[str, tuple[str, tuple[type, ...]]] = {
    "county_fips": ("fips", (str,)),
    "county": ("name", (str,)),
    "state": ("state", (str,)),
    "tqsl_county": ("tqsl_county", (str, type(None))),
    "dxcc": ("dxcc", (int,)),
    "cq_zone": ("cq_zone", (int,)),
    "itu_zone": ("itu_zone", (int,)),
}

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

_LINE_MARGIN = 0.004  # degrees the border line is followed past an area it cuts

_NEIGHBOURS = {1: "Canada", 50: "Mexico"}  # by DXCC entity number

# The border line cuts a cell, or the area around it, into pieces. A piece with less US land than
# one of these limits, as a share of the piece, is across the border. The far side should have
# none at all, but the simplified county shapes stray a little over the exact line, so up to 5% is
# let pass. That can be too much where the US side is nearly all water: its bit of land is under
# 5% too, and then every piece looks foreign. There the stricter 1% can still tell the sides
# apart.
_FAR_SIDE_MAX_US = (0.05, 0.01)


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


def _surroundings(columns: np.ndarray, rows: np.ndarray) -> np.ndarray:
    """The cells with the eight cells around each: three by three."""
    return shapely.box(
        (columns - 1) / 12 - 180,
        (rows - 1) / 24 - 90,
        (columns + 2) / 12 - 180,
        (rows + 2) / 24 - 90,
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


def _far_pieces(
    area: BaseGeometry, line: BaseGeometry, land: shapely.STRtree
) -> list[BaseGeometry] | None:
    """The pieces of an area across the border line. None when the line doesn't settle it."""
    # The line reaches a little past the area, so that it surely crosses its edge. That can close
    # off pieces outside the area, which are left out here.
    nearby = shapely.intersection(line, area.buffer(_LINE_MARGIN, join_style="mitre"))
    network = shapely.union_all([area.boundary, nearby])
    pieces = [
        piece
        for piece in shapely.get_parts(shapely.polygonize([network]))
        if area.covers(piece.representative_point())
    ]
    us_parts = np.zeros(len(pieces))  # how much of each piece is US land
    for index, piece in enumerate(pieces):
        parts = land.geometries[land.query(piece, predicate="intersects")]
        us_parts[index] = shapely.area(shapely.intersection(parts, piece)).sum() / piece.area
    for limit in _FAR_SIDE_MAX_US:
        far = us_parts < limit
        if not far.all():
            break
    # With hardly any US land in any piece, the shapes can't say which side is the far one. That
    # happens where a line ends in a nearly landless cell, and on the Great Lakes.
    if not far.any() or far.all():
        return None
    return [piece for piece, is_far in zip(pieces, far, strict=True) if is_far]


def _far_share(
    cell: BaseGeometry, around: BaseGeometry, line: BaseGeometry, land: shapely.STRtree
) -> float | None:
    """How much of a cell lies across the border line. None when the line doesn't settle it.

    ``around`` is the cell with its surroundings. The line comes near the cell, or enters it.
    """
    if shapely.relate_pattern(line, cell, "T********"):
        far = _far_pieces(cell, line, land)
        # The shapes hold land only. So in a cell that also has a piece with US land, another
        # piece that is really US water still counts towards the neighbour's share.
        return None if far is None else _share(shapely.area(far).sum())
    # The line passes by, or runs along the cell's edge, as it does for long stretches at 49
    # degrees north and 141 degrees west. The whole cell is then on one side, and the line cuts
    # its surroundings instead.
    far = _far_pieces(around, line, land)
    if far is None:
        return None
    return 1.0 if shapely.contains(far, cell.centroid).any() else 0.0


def _neighbour_rows(
    us_shares: Mapping[int, float], counties: Sequence[County], border: Sequence[BorderLine]
) -> list[dict]:
    """A row for each cell and the country whose border comes within 300 m of it.

    ``us_shares`` gives, for every cell with a US row, the sum of its US area shares.
    """
    us_cells = np.array(sorted(us_shares), dtype=np.int64)
    land = shapely.STRtree(shapely.get_parts([county.shape for county in counties]))
    columns, rows = us_cells // _ROWS, us_cells % _ROWS
    boxes, wide_boxes = _boxes(columns, rows), _wide_boxes(columns, rows)
    surroundings = _surroundings(columns, rows)

    found: list[dict] = []
    for number in sorted({line.dxcc for line in border}):
        line = shapely.union_all([line.shape for line in border if line.dxcc == number])
        shapely.prepare(line)
        for index in np.flatnonzero(shapely.intersects(line, wide_boxes)):
            cell = int(us_cells[index])
            share = _far_share(boxes[index], surroundings[index], line, land)
            if share is not None:
                # The neighbour gets no more than the US leaves. US land that strays over the line
                # would otherwise count on both sides.
                share = min(share, max(round(1 - us_shares[cell], 4), 0.0))
            found.append({
                "cell": cell,
                "country": _NEIGHBOURS[number],
                "dxcc": number,
                "area_share": share,
            })
    return found


def grid_rows(counties: Sequence[County], border: Sequence[BorderLine]) -> pl.DataFrame:
    """The grid table: one row per cell and county, and one per cell and neighbouring country.

    A cell's US rows come first, the largest share at the top, and then its neighbours. The
    order of the input makes no difference.
    """
    rows = _county_rows(counties)
    us_shares: dict[int, float] = {}
    for row in rows:
        us_shares[row["cell"]] = us_shares.get(row["cell"], 0.0) + row["area_share"]
    if border and rows:
        rows += _neighbour_rows(us_shares, counties, border)

    names = {cell: cell_name(*divmod(cell, _ROWS)) for cell in us_shares}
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


def load_grid_table(path: Path = GRID_TABLE_PATH) -> pl.DataFrame:
    """Read a grid table. One with other columns, or without rows, raises ``ValueError``.

    A file that isn't whole Parquet raises the error polars gives for it.
    """
    table = pl.read_parquet(path)
    if dict(table.schema) != GRID_SCHEMA or table.columns != list(GRID_SCHEMA):
        raise ValueError(f"{path}: the columns are not those of the grid table")
    if table.is_empty():
        raise ValueError(f"{path}: the grid table has no rows")
    return table


@dataclass(frozen=True, slots=True)
class Outline:
    """The shape of a county, or of its part on one side of an ITU line, and what holds there.

    ``fips`` and ``itu_zone`` together name an outline. ``shape`` is a Polygon or MultiPolygon.
    """

    fips: str
    name: str
    state: str
    tqsl_county: str | None
    dxcc: int
    cq_zone: int
    itu_zone: int
    shape: BaseGeometry


def _polygons(found: BaseGeometry) -> BaseGeometry | None:
    """The polygons in a shape as a Polygon or MultiPolygon, without stray lines and points.

    None when there is no polygon with any area.
    """
    # Twice, because a collection can hold a MultiPolygon.
    parts = shapely.get_parts(shapely.get_parts(found))
    kept = [part for part in parts if part.geom_type == "Polygon" and part.area > 0]
    if not kept:
        return None
    return kept[0] if len(kept) == 1 else MultiPolygon(kept)


def _split(county: County) -> list[tuple[int, BaseGeometry]]:
    """The county's shape as (ITU zone, shape) pairs: one, or two where a zone line crosses it."""
    line = itu_line(county.state)
    if line is None:
        return [(itu_zone(county.state, 0), county.shape)]
    line_lon, west, east = line
    western = shapely.box(-180, -90, line_lon, 90)
    eastern = shapely.box(line_lon, -90, 180, 90)
    if county.state == "AK":
        # The far Aleutians are past 180 degrees, so they count as west (see `itu_zone`).
        western = shapely.union(western, shapely.box(0, -90, 180, 90))
        eastern = shapely.box(line_lon, -90, 0, 90)
    sides = [
        (zone, _polygons(shapely.intersection(county.shape, half)))
        for zone, half in ((west, western), (east, eastern))
    ]
    sides = [(zone, side) for zone, side in sides if side is not None]
    if len(sides) == 2:
        # A sliver across the line that is too thin for the file makes no piece of its own. When
        # both sides are that thin, both stay, and saving them reports the county.
        sides = [(zone, side) for zone, side in sides if _rounded(side) is not None] or sides
    # A county on one side only keeps its shape just as it was.
    return [(sides[0][0], county.shape)] if len(sides) == 1 else sides


def outlines(counties: Sequence[County]) -> list[Outline]:
    """The outlines of the counties, in order of FIPS code and then ITU zone."""
    made = [
        Outline(
            county.fips,
            county.name,
            county.state,
            tqsl_county(county.fips, county.name),
            dxcc(county.state),
            cq_zone(county.state),
            zone,
            side,
        )
        for county in counties
        for zone, side in _split(county)
    ]
    return sorted(made, key=lambda outline: (outline.fips, outline.itu_zone))


def _repair(found: BaseGeometry) -> BaseGeometry:
    """An invalid shape made valid, with its holes still holes and its islands still there."""
    # The default method rebuilds areas from the lines alone, and can fill a hole or lose an
    # island. This one knows which rings are holes.
    return shapely.make_valid(found, method="structure", keep_collapsed=False)


def _round_coordinates(found: BaseGeometry) -> BaseGeometry:
    return shapely.transform(found, lambda points: np.round(points, _DECIMALS))


def _rounded(found: BaseGeometry) -> BaseGeometry | None:
    """A shape as the file holds it: polygons only, with coordinates of 5 decimals."""
    rounded = _round_coordinates(found)
    if not rounded.is_valid:
        # Rounding can close a narrow gap, and leave a ring that touches or crosses itself.
        # Repair that, keeping every piece that still has an area.
        repaired = shapely.set_precision(_repair(rounded), 10**-_DECIMALS)
        rounded = _round_coordinates(repaired)
    return _polygons(rounded)


def _feature(outline: Outline, path: Path) -> dict:
    rounded = _rounded(outline.shape)
    if rounded is None:
        raise ValueError(f"{path}: county {outline.fips} has no area left to write")
    # GeoJSON asks for outer rings that run anticlockwise, and holes clockwise.
    parts = [orient(part) for part in shapely.get_parts(rounded)]
    return {
        "type": "Feature",
        "properties": {key: getattr(outline, field) for key, (field, _) in _PROPERTIES.items()},
        "geometry": mapping(parts[0] if len(parts) == 1 else MultiPolygon(parts)),
    }


def save_outlines(outlines: Sequence[Outline], path: Path) -> None:
    """Write the outlines as gzipped GeoJSON. The same outlines always give the same bytes.

    The file appears under its name only once it is complete.
    """
    ordered = sorted(outlines, key=lambda outline: (outline.fips, outline.itu_zone))
    document = {
        "type": "FeatureCollection",
        "features": [_feature(outline, path) for outline in ordered],
    }
    text = json.dumps(document, ensure_ascii=False, allow_nan=False, separators=(",", ":"))

    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as out:
        temporary = Path(out.name)
        try:
            # No file name and no time in the gzip header, so the bytes depend on the text only.
            with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as file:
                file.write(text.encode("utf-8"))
            out.close()
            temporary.chmod(0o644)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _load_shape(geometry: object) -> BaseGeometry | None:
    """A GeoJSON geometry as a valid Polygon or MultiPolygon, or None when it can't be one."""
    if not isinstance(geometry, dict) or geometry.get("type") not in ("Polygon", "MultiPolygon"):
        return None
    try:
        found = shape(geometry)
    except Exception:  # shapely raises many kinds of error for bad coordinates
        return None
    if not np.isfinite(shapely.get_coordinates(found)).all():
        return None
    return _polygons(found if found.is_valid else _repair(found))


def _load_outline(feature: object, number: int, path: Path) -> Outline:
    properties = feature.get("properties") if isinstance(feature, dict) else None
    if not isinstance(properties, dict):
        raise ValueError(f"{path}: feature {number} has no properties")
    fields = {}
    for key, (field, types) in _PROPERTIES.items():
        if key not in properties:
            raise ValueError(f"{path}: feature {number} lacks the property {key}")
        if not isinstance(properties[key], types):
            raise ValueError(f"{path}: feature {number} has a wrong value for {key}")
        fields[field] = properties[key]
    found = _load_shape(feature.get("geometry"))
    if found is None:
        raise ValueError(f"{path}: feature {number} has no usable geometry")
    return Outline(**fields, shape=found)


def load_outlines(path: Path = OUTLINES_PATH) -> list[Outline]:
    """Read an outlines file. A damaged one raises ``ValueError``."""
    packed = path.read_bytes()
    try:
        data = gzip.decompress(packed)
    except (OSError, EOFError, zlib.error) as error:
        raise ValueError(f"{path}: damaged gzip data: {error}") from error
    try:
        document = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError) as error:
        raise ValueError(f"{path}: not UTF-8 JSON: {error}") from error
    features = document.get("features") if isinstance(document, dict) else None
    if not isinstance(features, list) or document.get("type") != "FeatureCollection":
        raise ValueError(f"{path}: not a GeoJSON FeatureCollection")

    loaded: dict[tuple[str, int], Outline] = {}
    for number, feature in enumerate(features):
        outline = _load_outline(feature, number, path)
        key = (outline.fips, outline.itu_zone)
        if key in loaded:
            raise ValueError(f"{path}: county {key[0]} is there twice for ITU zone {key[1]}")
        loaded[key] = outline
    return list(loaded.values())


class OutlineIndex:
    """Finds the outline that holds a point. Build it once, then ask it many times."""

    def __init__(self, outlines: Sequence[Outline]) -> None:
        # Of a county's two halves the eastern one has the higher zone, and comes first.
        self._outlines = sorted(outlines, key=lambda outline: (outline.fips, -outline.itu_zone))
        self._tree = shapely.STRtree([outline.shape for outline in self._outlines])
        self._by_fips = {outline.fips: outline for outline in self._outlines}

    def county(self, fips: str) -> Outline | None:
        """An outline of the county with this code, or None when there is none.

        Of a county in two halves it is either half: only their zone and shape differ.
        """
        return self._by_fips.get(fips)

    def at(self, lat: float, lon: float) -> Outline | None:
        """The outline at a point, or None where there is no county.

        A point on an edge is in every outline along that edge. The one with the lowest FIPS
        code is given, and of a county's two halves the eastern one, as `itu_zone` has it.
        """
        found = self._tree.query(shapely.Point(lon, lat), predicate="intersects")
        return self._outlines[found.min()] if found.size else None
