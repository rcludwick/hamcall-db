"""PAD-US build-time adapter (hdb-f53c, PHASE 1: US/PAD-US, public domain).

This is the THIN seam to the multi-GB PAD-US national boundary file (a zipped File
Geodatabase that needs a GDAL-backed reader). Everything that touches GDAL or the PAD-US
download lives here. The nightly build does not use it: it reads the US park grid table in
the repo (``hamcall_db.park_grid_table``).

Responsibilities
----------------
  * ``download()``   — fetch + cache the PAD-US national file under
                       ``data/raw/padus/<YYYY-MM-DD>/`` with If-Modified-Since.
  * ``_read_padus_features()`` — the GDAL seam: read features out of the cached file with
                       pyogrio, reproject EPSG:5070 -> WGS84 (EPSG:4326), and yield
                       ``PadusFeature``s. Imports pyogrio LAZILY so the rest of the module
                       (and its tests) run without GDAL installed.

LICENSE: PAD-US (USGS Protected Areas Database of the United States) is PUBLIC DOMAIN — the
only license-clean national boundary set (feasibility hdb-7d0c). OSM (ODbL share-alike) and
WDPA (no redistribution) are excluded; the OSM/international phase is the SEPARATE nugget
hdb-438b and must ship in a SEPARATE ODbL file — never mixed into this CC BY-NC artifact.
NOTICE credits PAD-US as a courtesy (mem-371f).
"""

from __future__ import annotations

import urllib.error
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from datetime import date
from email.utils import formatdate
from pathlib import Path

from hamcall_db.sources._gis import require_pyogrio
from hamcall_db.sources.padus_grids import PadusFeature

__all__ = [
    "PADUS_DOWNLOAD_URL",
    "PADUS_ITEM_URL",
    "PADUS_COMBINED_LAYER_PREFIX",
    "DOWNLOAD_TIMEOUT",
    "PadusSource",
]

# PAD-US national download (hdb-b6a7). PAD-US ships its NATIONAL inventory as a zipped File
# Geodatabase (~1.7 GB, EPSG:5070) — there is NO national GeoPackage (GeoPackage exists only
# as per-state extracts). The URL is a USGS ScienceBase per-file download link and is
# VERSION-SPECIFIC: it changes with every PAD-US release, so re-pin it on each major version
# bump. Human-readable landing page (where the next version's file link lives):
#   PADUS_ITEM_URL below. Override at build time via PadusSource(url=...).
# Pinned: PAD-US 4.0 Full Inventory Database (PADUS4_0Geodatabase.zip), released 2023.
PADUS_ITEM_URL = "https://www.sciencebase.gov/catalog/item/652ef930d34edd15305a9b03"
# Direct-download form: catalog/file/get/<itemId>?name=<file>. The item's `downloadUri`
# (sciencebase.usgs.gov/manager/download/...) only loads the ScienceBase web app, NOT the
# binary (verified hdb-d90d) — use this `file/get?name=` endpoint, which streams the S3 file.
PADUS_DOWNLOAD_URL = (
    "https://www.sciencebase.gov/catalog/file/get/"
    "652ef930d34edd15305a9b03?name=PADUS4_0Geodatabase.zip"
)

# The GDB integrates six feature classes (Fee/Designation/Easement/Proclamation/Marine and
# the Combined layer that unions them all). We read the Combined layer; its exact name is
# version-suffixed (e.g. PADUS4_0Combined_Proclamation_Marine_Fee_Designation_Easement), so
# we select it by this prefix rather than hard-coding the full name.
PADUS_COMBINED_LAYER_PREFIX = "Combined"

DOWNLOAD_TIMEOUT = 600  # the file is large; allow a generous read timeout

_USER_AGENT = "hamcall-db/0 (+https://github.com/rcludwick/hamcall-db)"

# Source coordinate reference system PAD-US ships in (USGS Albers); we reproject to WGS84
# (EPSG:4326) so the geometry core's lon/lat lattice math is valid.
PADUS_SOURCE_CRS = "EPSG:5070"
WGS84_CRS = "EPSG:4326"

# Injectable fetch seam (matches pota.py / ad1c.py): (url, if_modified_since_or_None) ->
# raw bytes, or None for "not modified — keep the cached copy".
Fetcher = Callable[[str, "float | None"], "bytes | None"]


def _urllib_fetch(url: str, if_modified_since: float | None) -> bytes | None:
    """Default fetcher: conditional GET via urllib. None => 304 Not Modified."""
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    if if_modified_since is not None:
        request.add_header("If-Modified-Since", formatdate(if_modified_since, usegmt=True))
    try:
        with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:  # noqa: S310
            return response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 304:  # unchanged — caller reuses cache
            return None
        raise


class PadusSource:
    """Importer for the PAD-US national boundary file.

    Emits no records itself; it caches the source file (``download``) and exposes the GDAL
    read seam (``read_features``). It is not a callsign ``Source``.
    """

    name = "padus"

    def __init__(self, *, url: str | None = None) -> None:
        self.url = url or PADUS_DOWNLOAD_URL
        self.synced_at: str | None = None

    def download(
        self,
        work_dir: Path,
        *,
        on: date | None = None,
        fetcher: Fetcher | None = None,
    ) -> Path:
        """Fetch + cache the PAD-US file under ``work_dir/data/raw/padus/<date>/``.

        Returns the cached FILE path. Honors If-Modified-Since: an unchanged file (HTTP
        304) reuses the cached copy (PAD-US updates ~annually, so weekly builds almost
        always hit the cache). ``fetcher`` is an injectable seam for tests (no network).
        """
        fetcher = fetcher or _urllib_fetch
        day = (on or date.today()).isoformat()
        cache_dir = work_dir / "data" / "raw" / "padus" / day
        cache_dir.mkdir(parents=True, exist_ok=True)
        # Zipped File Geodatabase, not a GeoPackage — GDAL reads the inner .gdb via /vsizip/.
        dest = cache_dir / "padus_national.gdb.zip"

        since = dest.stat().st_mtime if dest.exists() else None
        data = fetcher(self.url, since)
        if data is not None:
            dest.write_bytes(data)
        elif not dest.exists():  # 304 but nothing cached — should never happen
            raise RuntimeError(f"{self.url} returned not-modified but no cached file at {dest}")

        self.synced_at = day
        return dest

    def require_reader(self) -> None:
        """Probe for the GDAL reader (pyogrio) WITHOUT downloading anything.

        Call this BEFORE :meth:`download`: the PAD-US national file is ~1.7 GB, so a build
        without the ``padus`` group must skip the download and degrade to point grids rather
        than fetch it only to fail on the read (hdb-66be). Raises the actionable
        ``RuntimeError`` when pyogrio is absent.
        """
        require_pyogrio("padus")

    def read_features(self, path: Path) -> list[PadusFeature]:
        """Read PAD-US features from the cached file (delegates to the GDAL seam)."""
        return list(_read_padus_features(path))


def _vsizip_path(path: Path, inner: str | None = None) -> str:
    """GDAL virtual-filesystem path for reading a layer out of a ``.zip`` in place.

    PAD-US ships the national inventory as a zipped File Geodatabase; GDAL reads the inner
    ``.gdb`` through the ``/vsizip/`` handler, so we never unzip 1.7 GB to disk. ``inner`` is
    the dataset path INSIDE the zip (e.g. the ``.gdb`` directory) — required because the real
    zip holds the ``.gdb`` alongside other files, so GDAL will not auto-descend (hdb-d90d).
    """
    base = f"/vsizip/{path}"
    return f"{base}/{inner}" if inner else base


def _inner_gdb(path: Path) -> str | None:
    """Return the top-level ``*.gdb`` directory name inside the zip, or ``None`` if none.

    The PAD-US national zip contains the ``.gdb`` next to metadata XML and ``.lyrx`` sidecars,
    so GDAL opening ``/vsizip/<zip>`` (the root) picks a stray dataset instead of the GDB
    (hdb-d90d). We find the ``.gdb`` and target it explicitly. ``None`` means the archive has
    no ``.gdb`` (e.g. a future single-file ``.gpkg``), so the caller opens the zip root.
    """
    import zipfile

    with zipfile.ZipFile(path) as archive:
        tops = {name.split("/")[0] for name in archive.namelist()}
    gdbs = sorted(top for top in tops if top.lower().endswith(".gdb"))
    return gdbs[0] if gdbs else None


def _select_combined_layer(layer_names: Iterable[str]) -> str:
    """Pick the integrated 'Combined' feature class from the GDB's layer list.

    The Combined layer unions Fee/Designation/Easement/Proclamation/Marine, so reading it
    alone gives every protected unit once. Its full name is version-suffixed
    (``PADUS4_0Combined_...``), hence prefix matching rather than a hard-coded name.
    """
    for name in layer_names:
        if PADUS_COMBINED_LAYER_PREFIX.lower() in name.lower():
            return name
    raise RuntimeError(
        "No 'Combined' feature class found in the PAD-US geodatabase "
        f"(layers: {sorted(layer_names)}). The national GDB layout may have changed; "
        "re-pin PADUS_COMBINED_LAYER_PREFIX / PADUS_DOWNLOAD_URL (hdb-b6a7)."
    )


def _read_padus_features(path: Path) -> Iterator[PadusFeature]:
    """GDAL seam: read PAD-US features from the zipped GDB at ``path``, reprojected to WGS84.

    Uses pyogrio (GDAL-backed) — imported LAZILY so this module and all of its tests run
    without GDAL installed. Install the reader with ``uv sync --group padus``. Opens the
    Combined feature class inside the ``.gdb.zip`` via ``/vsizip/`` (no unzip), yields
    ``PadusFeature``s carrying the Unit_Nm / Loc_Nm name columns and a WGS84 shapely
    geometry. This is the ONLY place GDAL is touched; the geometry core never sees a file.
    """
    require_pyogrio("padus")
    import pyogrio

    # Target the inner .gdb explicitly — GDAL won't auto-descend past the zip's sibling files.
    src = _vsizip_path(path, _inner_gdb(path))  # /vsizip/<zip>/PADUS4_0_Geodatabase.gdb
    layers = [row[0] for row in pyogrio.list_layers(src)]
    layer = _select_combined_layer(layers)

    # Read the Combined layer, reprojecting from PAD-US's source CRS (EPSG:5070 Albers) to
    # WGS84 so the geometry core's lon/lat lattice math is valid. Unit_Nm is the
    # standardized protected-area name; Loc_Nm is the source's local name (fallback).
    geo = pyogrio.read_dataframe(src, layer=layer, columns=["Unit_Nm", "Loc_Nm"])
    geo = geo.to_crs(WGS84_CRS)
    for row in geo.itertuples(index=False):
        geometry = getattr(row, "geometry", None)
        if geometry is None or geometry.is_empty:
            continue
        yield PadusFeature(
            unit_nm=getattr(row, "Unit_Nm", None),
            loc_nm=getattr(row, "Loc_Nm", None),
            geometry=geometry,
        )
