"""Park grid-set geometry shared by the boundary paths: which 4-char grids a shape touches.

It holds the Maidenhead lattice intersection (``grid_cells_for_geometry``) and the
``pota_park_grids`` row type. It is pure shapely: no GDAL and no network, so it is
unit-tested with small hand-built shapes. The OpenStreetMap path (``osm_grids``) uses both.
The US park grids come from a table in the repo (``hamcall_db.park_grid_table``), which the
nightly build turns into the same rows. ``PadusFeature`` is what the PAD-US reader
(``hamcall_db.sources.padus``) yields.

Holes / inholdings (spec DECISION, user 2026-06-17)
---------------------------------------------------
Park boundaries have interior rings — canonical example: Boise National Forest has a hole
around the Bogus Basin ski-area inholding. We use shapely's TRUE intersection, which honors
interior rings and multipolygons natively. There is NO bbox / convex-hull / hole-fill
shortcut anywhere in this module: a candidate grid cell is in the set iff the (possibly
holed, possibly multi-part) park geometry genuinely intersects that cell.

Output rows
-----------
``ParkGridRecord(reference, grid, source, confidence)`` — the child table
``pota_park_grids`` keyed back to the parks dataset (hdb-9640) by ``reference``.

  * ``grid``       4-char Maidenhead field+square (never 6-char; mem-e3fd).
  * ``source``     ``"padus"`` (from a matched PAD-US boundary), ``"pota-point"`` (POTA's own
                   point grid), or ``"osm"`` (ODbL files only).
  * ``confidence`` ``"high"`` (full name match), ``"medium"`` (weaker match), ``"low"``
                   (point grid).
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.prepared import prep

from hamcall_db.geocode import latlon_to_grid

__all__ = [
    "GRID_LON_DEG",
    "GRID_LAT_DEG",
    "PARK_GRID_SCHEMA_COLUMNS",
    "PadusFeature",
    "ParkGridRecord",
    "grid_cells_for_geometry",
]

# A 4-char Maidenhead grid is a 2deg-lon x 1deg-lat rectangle on a lattice with origin
# (-180, -90). These are the cell dimensions; the lattice is snapped to them below.
GRID_LON_DEG = 2.0
GRID_LAT_DEG = 1.0
_LON_ORIGIN = -180.0
_LAT_ORIGIN = -90.0


@dataclass(slots=True)
class PadusFeature:
    """One PAD-US boundary feature, as the reader yields it.

    ``geometry`` is a shapely (Multi)Polygon already reprojected to WGS84 (EPSG:4326).
    ``unit_nm`` / ``loc_nm`` are PAD-US's Unit_Nm / Loc_Nm name columns.
    """

    unit_nm: str | None
    loc_nm: str | None
    geometry: BaseGeometry


@dataclass(slots=True)
class ParkGridRecord:
    """One published ``pota_park_grids`` row: (reference, grid, source, confidence)."""

    reference: str  # POTA park reference, FK to the parks dataset (e.g. "US-4567")
    grid: str  # 4-char Maidenhead field+square (mem-e3fd)
    source: str  # "padus" | "pota-point" | "osm"
    confidence: str  # "high" | "medium" | "low"


PARK_GRID_SCHEMA_COLUMNS: tuple[str, ...] = tuple(f.name for f in fields(ParkGridRecord))
"""Ordered column names of the pota_park_grids child table. The writers rely on this."""


def _snap_down(value: float, origin: float, step: float) -> float:
    """Largest lattice line <= ``value`` on the (origin, step) lattice."""
    n = (value - origin) // step
    return origin + n * step


def grid_cells_for_geometry(geom: BaseGeometry) -> set[str]:
    """Return the SET of 4-char Maidenhead grids the geometry truly intersects.

    Generates candidate 2x1 deg cells over the geometry's bbox, snaps them to the
    Maidenhead lattice (origin -180,-90), and keeps a cell iff a PREPARED copy of the
    (possibly holed / multi-part) geometry genuinely intersects that cell. No bbox /
    convex-hull / hole-fill shortcut: an inholding hole that a cell falls entirely inside
    excludes that cell, exactly as shapely's true intersection dictates. Grids are 4-char
    only (mem-e3fd).
    """
    if geom.is_empty:
        return set()

    min_lon, min_lat, max_lon, max_lat = geom.bounds
    prepared = prep(geom)
    grids: set[str] = set()

    lon = _snap_down(min_lon, _LON_ORIGIN, GRID_LON_DEG)
    while lon < max_lon:
        lat = _snap_down(min_lat, _LAT_ORIGIN, GRID_LAT_DEG)
        while lat < max_lat:
            cell = box(lon, lat, lon + GRID_LON_DEG, lat + GRID_LAT_DEG)
            # TRUE intersection (handles interior rings / multipolygons natively): a cell
            # sitting wholly inside an inholding hole will NOT intersect and is dropped.
            if prepared.intersects(cell):
                # Label the cell by its center so the Maidenhead math lands squarely in it
                # rather than on a boundary line (where rounding could pick a neighbor).
                center_lon = lon + GRID_LON_DEG / 2.0
                center_lat = lat + GRID_LAT_DEG / 2.0
                grids.add(latlon_to_grid(center_lat, center_lon))
            lat += GRID_LAT_DEG
        lon += GRID_LON_DEG

    return grids
