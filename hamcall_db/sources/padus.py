"""Download, unpack and read PAD-US, the US government's map of protected land.

The monthly rebuild of the US park grid table (``hamcall_db.park_grid_table``) uses this
module: :func:`download` the national zip, :func:`unpack` its File Geodatabase, then
:func:`read_units` to get each boundary's names and grids and which boundaries are near
each park. Given the county outlines, it also says which counties each boundary lies in.
The nightly build does not use it: it reads the table in the repo.

Only :func:`read_units` needs GDAL, through pyogrio (``uv sync --group padus``). pyogrio is
imported lazily, so the rest of the module runs without it.

LICENSE: PAD-US (USGS Protected Areas Database of the United States) is PUBLIC DOMAIN — the
only license-clean national boundary set (feasibility hdb-7d0c). OSM (ODbL share-alike) and
WDPA (no redistribution) are excluded here; the OSM/international grids are built separately
and ship in a SEPARATE ODbL file — never mixed into the CC BY-NC artifact. NOTICE credits
PAD-US as a courtesy (mem-371f).
"""

from __future__ import annotations

import multiprocessing
import os
import sys
import time
import urllib.request
import zipfile
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry.base import BaseGeometry

from hamcall_db.sources._download import download_zip
from hamcall_db.sources._gis import require_pyogrio
from hamcall_db.sources.padus_grids import grid_cells_for_geometry
from hamcall_db.sources.padus_match import PadusUnit, UnitCounty
from hamcall_db.us_locations import Outline

__all__ = [
    "PADUS_EDITION",
    "PADUS_DOWNLOAD_URL",
    "PADUS_ITEM_URL",
    "download",
    "unpack",
    "read_units",
]

# The national inventory is a zipped File Geodatabase. The URL is a USGS ScienceBase
# per-file link and changes with every PAD-US edition, so re-pin all of these together.
# The item page is where the next edition's link is found. (The item's ``downloadUri``
# loads the ScienceBase web app, not the file, hence this ``file/get?name=`` form.)
PADUS_EDITION = "4.1"
PADUS_ITEM_URL = "https://www.sciencebase.gov/catalog/item/652d4fc5d34e44db0e2ee45e"
PADUS_FILE_NAME = "PADUS4_1Geodatabase.zip"
PADUS_DOWNLOAD_URL = (
    "https://www.sciencebase.gov/catalog/file/get/"
    f"652d4fc5d34e44db0e2ee45e?name={PADUS_FILE_NAME}"
)

_USER_AGENT = "hamcall-db/0 (+https://github.com/rcludwick/hamcall-db)"

# The Combined feature class unions Fee/Designation/Easement/Proclamation/Marine. Its full
# name carries the edition, so it is picked by this word.
_COMBINED = "Combined"
_COLUMNS = ("Unit_Nm", "Loc_Nm", "State_Nm", "FeatClass")
# A proclamation row outlines the area an agency may acquire land in, much of it private, so
# matching it would give a park grids where it has no land. Its rows are not returned.
_OUTLINE_ONLY = "Proclamation"
_EASEMENT = "Easement"
_NEAR_METRES = 2000.0  # the layer is in US Albers, whose units are metres
# How far from every other county a boundary must reach to be deep in one. Albers keeps areas
# right but not distances: this is 200 m to within 2% in the lower 48 states, and between about
# 165 and 240 m in Alaska, depending on the direction.
_DEEP_METRES = 200.0
_EDGE_DEGREES = 0.05  # at most about 5 km: Albers bends an edge this short by under a metre


def download(
    dest_dir: Path,
    *,
    retry_for: float = 0,
    opener=urllib.request.urlopen,
    sleep=time.sleep,
    clock=time.monotonic,
) -> Path:
    """Download the national zip into ``dest_dir`` and return its path.

    A good zip already there is reused without a request. ``retry_for`` is how many seconds to
    keep trying through an outage (see ``download_zip``). ``opener``, ``sleep`` and ``clock``
    let the tests run without the network.
    """
    return download_zip(
        PADUS_DOWNLOAD_URL,
        dest_dir / PADUS_FILE_NAME,
        source="PAD-US",
        log_name="padus",
        headers={"User-Agent": _USER_AGENT},
        retry_for=retry_for,
        opener=opener,
        sleep=sleep,
        clock=clock,
    )


def unpack(zip_path: Path, dest_dir: Path) -> Path:
    """Extract the zip's one ``*.gdb`` folder into ``dest_dir`` and return its path.

    The zip also holds metadata and layer files, which are left in it.
    """
    with zipfile.ZipFile(zip_path) as archive:
        names = archive.namelist()
        for name in names:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts:
                raise RuntimeError(f"{zip_path} holds an unsafe path: {name!r}")
        tops = {name.split("/")[0] for name in names if "/" in name}
        gdbs = sorted(top for top in tops if top.lower().endswith(".gdb"))
        if len(gdbs) != 1:
            raise RuntimeError(f"{zip_path} should hold one .gdb folder, found {gdbs}")
        archive.extractall(dest_dir, [name for name in names if name.startswith(f"{gdbs[0]}/")])
    return dest_dir / gdbs[0]


def _select_combined_layer(layer_names: Iterable[str]) -> str:
    """Pick the integrated 'Combined' feature class from the geodatabase's layers."""
    for name in layer_names:
        if _COMBINED.lower() in name.lower():
            return name
    raise RuntimeError(
        "No 'Combined' feature class found in the PAD-US geodatabase "
        f"(layers: {sorted(layer_names)}). The national layout may have changed."
    )


def read_units(
    gdb: Path,
    points: Sequence[tuple[str, float, float]],
    *,
    counties: Sequence[Outline] = (),
    workers: int = 3,
    chunk: int = 500,
) -> tuple[list[PadusUnit], dict[str, list[int]]]:
    """Read every boundary in the geodatabase's Combined layer, except proclamation outlines.

    ``points`` are parks as ``(reference, lat, lon)``. Returns the units in file order, and
    for each park with any, the indexes of the units within 2 km of its point. With
    ``counties``, each unit also gets the counties it lies in.

    The file is read ``chunk`` rows at a time in ``workers`` separate processes, and only
    names, grids and near references come back, so the shapes are never all in memory.
    """
    require_pyogrio("padus")
    import pyogrio

    layer = _select_combined_layer([row[0] for row in pyogrio.list_layers(gdb)])
    info = pyogrio.read_info(gdb, layer=layer, force_feature_count=True)

    units: list[PadusUnit] = []
    near: dict[str, list[int]] = {}
    unusable = without_counties = 0
    first_error: str | None = None
    county_shapes = _county_shapes(counties, info["crs"]) if counties else None
    # "spawn" starts each worker clean, without a copy of the parent's GDAL state.
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_start_worker,
        initargs=(str(gdb), layer, info["crs"], list(points), chunk, county_shapes),
    ) as pool:
        # map() gives the chunks back in the order asked, whichever finishes first.
        for chunk_units, chunk_near, chunk_unusable, chunk_without, chunk_error in pool.map(
            _read_chunk, range(0, info["features"], chunk)
        ):
            for offset, references in chunk_near:
                for reference in references:
                    near.setdefault(reference, []).append(len(units) + offset)
            units.extend(chunk_units)
            unusable += chunk_unusable
            without_counties += chunk_without
            first_error = first_error or chunk_error

    if unusable:
        print(
            f"padus: {unusable} of {len(units)} units have an empty or unusable shape "
            "(no grids)",
            file=sys.stderr,
        )
    if without_counties:
        reason = f"; first error: {first_error}" if first_error else ""
        print(
            f"padus: the shapes of {without_counties} of {len(units)} units could not be laid "
            f"over the counties (no counties){reason}",
            file=sys.stderr,
        )
    return units, near


_CountyShapes = tuple[list[str], np.ndarray, np.ndarray]


def _county_shapes(outlines: Sequence[Outline], crs: str) -> _CountyShapes:
    """The counties' FIPS codes, shapes and cores, with the shapes in ``crs``.

    A county's core is the part of it more than 200 m from every other county. The coast and
    the national border have no county on the other side, so the core reaches right up to them.
    """
    parts: dict[str, list[BaseGeometry]] = {}
    for outline in outlines:
        parts.setdefault(outline.fips, []).append(outline.shape)
    # An ITU zone line cuts some counties into two outlines. Left apart, each half would be
    # another county to the other half.
    joined = [shapely.union_all(found) if len(found) > 1 else found[0] for found in parts.values()]
    # A long straight edge in degrees is a curve in Albers, so it gets extra points first.
    shapes = shapely.transform(
        shapely.segmentize(np.array(joined, dtype=object), _EDGE_DEGREES),
        _transformer(Transformer.from_crs("EPSG:4326", crs, always_xy=True)),
    )

    margins = shapely.buffer(shapes, _DEEP_METRES)
    county, other = shapely.STRtree(shapes).query(
        shapes, predicate="dwithin", distance=_DEEP_METRES
    )
    cores = shapes.copy()
    for i in range(len(shapes)):
        others = other[(county == i) & (other != i)]
        if len(others):
            cores[i] = shapely.difference(shapes[i], shapely.union_all(margins[others]))
    return list(parts), shapes, cores


class _CountyFinder:
    """Finds the counties a shape lies in. Built once in each worker."""

    def __init__(
        self, fips: list[str], shapes: np.ndarray, cores: np.ndarray, to_wgs84: Transformer
    ) -> None:
        self._fips, self._shapes, self._cores = fips, shapes, cores
        self._to_wgs84 = to_wgs84
        self._tree = shapely.STRtree(shapes)
        shapely.prepare(shapes)
        shapely.prepare(cores)

    def find(self, shape: BaseGeometry, grids: frozenset[str]) -> tuple[UnitCounty, ...] | None:
        """The counties of a shape in the layer's CRS that touches ``grids``, sorted by code.

        None when nothing with an area is left of the shape once it is repaired. Raises
        ``shapely.GEOSException`` when the shape defeats the geometry library.
        """
        if not shape.is_valid:
            # This method knows which rings are holes, and joins parts that overlap.
            shape = shapely.make_valid(shape, method="structure", keep_collapsed=False)
            if shape.is_empty:
                return None

        close = self._tree.query(shape)
        # Most boundaries lie wholly inside one county, and then nothing needs cutting.
        inside = close[shapely.covers(self._cores[close], shape)]
        if len(inside):
            return (UnitCounty(self._fips[inside[0]], grids, shape.area, True),)
        inside = close[shapely.covers(self._shapes[close], shape)]
        if len(inside):
            overlaps = [(inside[0], shape)]
        else:
            touched = close[shapely.intersects(self._shapes[close], shape)]
            overlaps = [(i, _overlap(shape, self._shapes[i])) for i in touched]

        found = []
        for i, overlap in overlaps:
            if overlap.is_empty:  # they only touch
                continue
            deep_part = _overlap(shape, self._cores[i])
            deep = not deep_part.is_empty
            cells = self._cells(deep_part if deep else overlap, grids)
            found.append(UnitCounty(self._fips[i], cells, overlap.area, deep))
        return tuple(sorted(found, key=lambda county: county.fips))

    def _cells(self, part: BaseGeometry, grids: frozenset[str]) -> frozenset[str]:
        """Which of the whole shape's ``grids`` this part of it touches."""
        if len(grids) == 1:
            return grids
        cells = _grids(_reproject(part, self._to_wgs84))
        if cells is None:
            # Parts that meet at 180 degrees are joined in Albers, and stretch round the globe
            # in degrees. The whole shape's grids are the best answer there is.
            return grids
        # Where a county line cuts an edge there is a new corner, which can fall a hair into a
        # grid that the whole shape doesn't touch. Such a grid is not added.
        return grids & cells


def _overlap(a: BaseGeometry, b: BaseGeometry) -> BaseGeometry:
    """What two shapes share, without the lines and points where they only touch."""
    # Twice, because a collection can hold a MultiPolygon.
    parts = shapely.get_parts(shapely.get_parts(shapely.intersection(a, b)))
    return shapely.multipolygons(parts[shapely.area(parts) > 0])


@dataclass(slots=True)
class _Worker:
    """What one worker process sets up once and uses for every chunk."""

    gdb: str
    layer: str
    chunk: int
    references: list[str]
    tree: shapely.STRtree  # the park points, in the layer's own CRS
    to_wgs84: Transformer
    counties: _CountyFinder | None


_worker: _Worker | None = None


def _start_worker(
    gdb: str,
    layer: str,
    crs: str,
    points: list[tuple[str, float, float]],
    chunk: int,
    county_shapes: _CountyShapes | None,
) -> None:
    global _worker
    # Tell GDAL that the rings are correctly wound, so it need not work out which ring is
    # inside which: that takes very long on the biggest shapes.
    os.environ["OGR_ORGANIZE_POLYGONS"] = "ONLY_CCW"

    lats = np.array([lat for _, lat, _ in points], dtype=float)
    lons = np.array([lon for _, _, lon in points], dtype=float)
    x, y = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(lons, lats)
    usable = np.flatnonzero(np.isfinite(x) & np.isfinite(y))

    to_wgs84 = Transformer.from_crs(crs, "EPSG:4326", always_xy=True)
    _worker = _Worker(
        gdb=gdb,
        layer=layer,
        chunk=chunk,
        references=[points[i][0] for i in usable],
        tree=shapely.STRtree(shapely.points(x[usable], y[usable])),
        to_wgs84=to_wgs84,
        counties=_CountyFinder(*county_shapes, to_wgs84) if county_shapes else None,
    )


def _read_chunk(
    start: int,
) -> tuple[list[PadusUnit], list[tuple[int, list[str]]], int, int, str | None]:
    """Read the rows from ``start``: their units, and near parks by unit.

    The two counts are of the shapes that can't be used at all, and of the others that can't
    be laid over the counties. Last comes the first error that kept a shape off the counties.

    This uses ``pyogrio.raw.read`` because some shapes are true curves, which it turns into
    straight segments; ``read_dataframe`` and the Arrow reader fail on the file.
    """
    import pyogrio.raw

    worker = _worker
    meta, _, wkb, field_data = pyogrio.raw.read(
        worker.gdb,
        layer=worker.layer,
        columns=list(_COLUMNS),
        skip_features=start,
        max_features=worker.chunk,
    )
    columns = dict(zip(meta["fields"], field_data, strict=True))
    shapes = shapely.from_wkb(wkb)

    units: list[PadusUnit] = []
    near: list[tuple[int, list[str]]] = []
    unusable = without_counties = 0
    first_error: str | None = None
    for shape, unit_nm, loc_nm, state, feat_class in zip(
        shapes, *(columns[name] for name in _COLUMNS), strict=True
    ):
        if feat_class == _OUTLINE_ONLY:
            continue
        grids = _grids(_reproject(shape, worker.to_wgs84))
        counties: tuple[UnitCounty, ...] | None = ()
        if grids is None:
            unusable += 1
        else:
            found = worker.tree.query(shape, predicate="dwithin", distance=_NEAR_METRES)
            if len(found):
                near.append((len(units), [worker.references[i] for i in sorted(found)]))
            if worker.counties:
                try:
                    counties = worker.counties.find(shape, grids)
                except shapely.GEOSException as exc:
                    counties = None
                    first_error = first_error or str(exc)
                without_counties += counties is None
        units.append(
            PadusUnit(
                unit_nm,
                loc_nm,
                state or "",
                grids or frozenset(),
                easement=feat_class == _EASEMENT,
                counties=counties or (),
            )
        )
    return units, near, unusable, without_counties, first_error


def _transformer(to: Transformer) -> Callable[[np.ndarray], np.ndarray]:
    """``to`` in the form ``shapely.transform`` wants: a function of an array of points."""
    return lambda xy: np.column_stack(to.transform(xy[:, 0], xy[:, 1]))


def _reproject(shape: BaseGeometry | None, to_wgs84: Transformer) -> BaseGeometry | None:
    return None if shape is None else shapely.transform(shape, _transformer(to_wgs84))


def _grids(shape: BaseGeometry | None) -> frozenset[str] | None:
    """The grids a WGS84 shape touches, or None when the shape cannot be trusted.

    Besides empty and non-finite shapes, this refuses a part more than 180° wide: that is a
    ring which crossed 180° (in the Aleutians, say) and would claim grids round the globe.
    """
    if shape is None or shape.is_empty or not np.isfinite(shapely.get_coordinates(shape)).all():
        return None
    bounds = shapely.bounds(shapely.get_parts(shape))
    if (bounds[:, 2] - bounds[:, 0] > 180).any():
        return None
    return frozenset(grid_cells_for_geometry(shape))
