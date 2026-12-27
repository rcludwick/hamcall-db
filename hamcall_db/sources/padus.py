"""Download, unpack and read PAD-US, the US government's map of protected land.

The monthly rebuild of the US park grid table (``hamcall_db.park_grid_table``) uses this
module: :func:`download` the national zip, :func:`unpack` its File Geodatabase, then
:func:`read_units` to get each boundary's names and grids and which boundaries are near
each park. The nightly build does not use it: it reads the table in the repo.

Only :func:`read_units` needs GDAL, through pyogrio (``uv sync --group padus``). pyogrio is
imported lazily, so the rest of the module runs without it.

LICENSE: PAD-US (USGS Protected Areas Database of the United States) is PUBLIC DOMAIN — the
only license-clean national boundary set (feasibility hdb-7d0c). OSM (ODbL share-alike) and
WDPA (no redistribution) are excluded here; the OSM/international grids are built separately
and ship in a SEPARATE ODbL file — never mixed into the CC BY-NC artifact. NOTICE credits
PAD-US as a courtesy (mem-371f).
"""

from __future__ import annotations

import http.client
import multiprocessing
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterable, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import numpy as np
import shapely
from pyproj import Transformer
from shapely.geometry.base import BaseGeometry

from hamcall_db.sources._gis import require_pyogrio
from hamcall_db.sources.padus_grids import grid_cells_for_geometry
from hamcall_db.sources.padus_match import PadusUnit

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

DOWNLOAD_TIMEOUT = 600  # the file is large; allow a generous read timeout
_PIECE = 1024 * 1024
# Seconds to wait before each new try. The server sometimes fails for a few minutes
# (HTTP 524 has been seen) and ignores Range, so every try starts from the beginning.
_RETRY_WAITS = (30, 60, 120, 240)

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


class _BadFile(Exception):
    """The server answered, but not with the whole zip."""


def download(dest_dir: Path, *, opener=urllib.request.urlopen, sleep=time.sleep) -> Path:
    """Download the national zip into ``dest_dir`` and return its path.

    A good zip already there is reused without a request. ``opener`` and ``sleep`` let the
    tests run without the network.
    """
    dest = dest_dir / PADUS_FILE_NAME
    if zipfile.is_zipfile(dest):
        return dest
    dest_dir.mkdir(parents=True, exist_ok=True)
    part = dest_dir / f"{PADUS_FILE_NAME}.part"
    request = urllib.request.Request(PADUS_DOWNLOAD_URL, headers={"User-Agent": _USER_AGENT})

    for wait in (*_RETRY_WAITS, None):
        try:
            _fetch(request, part, opener)
            break
        except urllib.error.HTTPError as exc:
            if exc.code < 500 and exc.code != 429:
                raise
            error: Exception = exc
        except (
            urllib.error.URLError,
            TimeoutError,
            ConnectionError,
            ssl.SSLError,
            http.client.HTTPException,
            _BadFile,
        ) as exc:
            error = exc
        if wait is None:
            part.unlink(missing_ok=True)
            tries = len(_RETRY_WAITS) + 1
            raise RuntimeError(
                f"PAD-US download failed after {tries} tries: {error}"
            ) from error
        print(f"padus: download failed ({error}); retrying in {wait} s", file=sys.stderr)
        sleep(wait)

    part.replace(dest)
    return dest


def _fetch(request: urllib.request.Request, part: Path, opener) -> None:
    """One try: stream the response to ``part`` and check that it is the whole zip."""
    with opener(request, timeout=DOWNLOAD_TIMEOUT) as response, part.open("wb") as out:
        expected = response.headers.get("Content-Length")
        while piece := response.read(_PIECE):
            out.write(piece)
    size = part.stat().st_size
    if expected is not None and size != int(expected):
        raise _BadFile(f"short file: {size} of {expected} bytes")
    if not zipfile.is_zipfile(part):
        raise _BadFile(f"the {size} bytes received are not a zip")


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
    workers: int = 3,
    chunk: int = 500,
) -> tuple[list[PadusUnit], dict[str, list[int]]]:
    """Read every boundary in the geodatabase's Combined layer, except proclamation outlines.

    ``points`` are parks as ``(reference, lat, lon)``. Returns the units in file order, and
    for each park with any, the indexes of the units within 2 km of its point.

    The file is read ``chunk`` rows at a time in ``workers`` separate processes, and only
    names, grids and near references come back, so the shapes are never all in memory.
    """
    require_pyogrio("padus")
    import pyogrio

    layer = _select_combined_layer([row[0] for row in pyogrio.list_layers(gdb)])
    info = pyogrio.read_info(gdb, layer=layer, force_feature_count=True)

    units: list[PadusUnit] = []
    near: dict[str, list[int]] = {}
    unusable = 0
    # "spawn" starts each worker clean, without a copy of the parent's GDAL state.
    with ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_start_worker,
        initargs=(str(gdb), layer, info["crs"], list(points), chunk),
    ) as pool:
        # map() gives the chunks back in the order asked, whichever finishes first.
        for chunk_units, chunk_near, chunk_unusable in pool.map(
            _read_chunk, range(0, info["features"], chunk)
        ):
            for offset, references in chunk_near:
                for reference in references:
                    near.setdefault(reference, []).append(len(units) + offset)
            units.extend(chunk_units)
            unusable += chunk_unusable

    if unusable:
        print(
            f"padus: {unusable} of {len(units)} units have an empty or unusable shape "
            "(no grids)",
            file=sys.stderr,
        )
    return units, near


@dataclass(slots=True)
class _Worker:
    """What one worker process sets up once and uses for every chunk."""

    gdb: str
    layer: str
    chunk: int
    references: list[str]
    tree: shapely.STRtree  # the park points, in the layer's own CRS
    to_wgs84: Transformer


_worker: _Worker | None = None


def _start_worker(
    gdb: str, layer: str, crs: str, points: list[tuple[str, float, float]], chunk: int
) -> None:
    global _worker
    # Tell GDAL that the rings are correctly wound, so it need not work out which ring is
    # inside which: that takes very long on the biggest shapes.
    os.environ["OGR_ORGANIZE_POLYGONS"] = "ONLY_CCW"

    lats = np.array([lat for _, lat, _ in points], dtype=float)
    lons = np.array([lon for _, _, lon in points], dtype=float)
    x, y = Transformer.from_crs("EPSG:4326", crs, always_xy=True).transform(lons, lats)
    usable = np.flatnonzero(np.isfinite(x) & np.isfinite(y))

    _worker = _Worker(
        gdb=gdb,
        layer=layer,
        chunk=chunk,
        references=[points[i][0] for i in usable],
        tree=shapely.STRtree(shapely.points(x[usable], y[usable])),
        to_wgs84=Transformer.from_crs(crs, "EPSG:4326", always_xy=True),
    )


def _read_chunk(start: int) -> tuple[list[PadusUnit], list[tuple[int, list[str]]], int]:
    """Read the rows from ``start``: their units, near parks by unit, and unusable count.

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
    unusable = 0
    for shape, unit_nm, loc_nm, state, feat_class in zip(
        shapes, *(columns[name] for name in _COLUMNS), strict=True
    ):
        if feat_class == _OUTLINE_ONLY:
            continue
        grids = _grids(_reproject(shape, worker.to_wgs84))
        if grids is None:
            unusable += 1
        else:
            found = worker.tree.query(shape, predicate="dwithin", distance=_NEAR_METRES)
            if len(found):
                near.append((len(units), [worker.references[i] for i in sorted(found)]))
        units.append(
            PadusUnit(
                unit_nm,
                loc_nm,
                state or "",
                grids or frozenset(),
                easement=feat_class == _EASEMENT,
            )
        )
    return units, near, unusable


def _reproject(shape: BaseGeometry | None, to_wgs84: Transformer) -> BaseGeometry | None:
    if shape is None:
        return None
    return shapely.transform(
        shape, lambda xy: np.column_stack(to_wgs84.transform(xy[:, 0], xy[:, 1]))
    )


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
