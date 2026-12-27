"""Download and read the Census Bureau's county shapes and the US national border.

``hamcall_db.build_us_locations`` uses this to rebuild the US grid table and county outlines
in the repo. The nightly build doesn't use it: it reads those two files.

Three files are needed:

- the counties of 2024, drawn for maps at a scale of 1:500,000;
- the same product for 2021, for Connecticut only. The state's eight counties were replaced
  by nine planning regions in 2022, and TQSL still uses the counties;
- the national border, a set of lines that each carry a letter for the country across it.

Reading them needs GDAL, through pyogrio (``uv sync --group padus``). pyogrio is imported
lazily, so the downloads run without it. The zips are read as they are and never unpacked.

LICENSE: the files are works of the US government, in the public domain.
"""

from __future__ import annotations

import time
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import shapely

from hamcall_db.sources._download import download_zip
from hamcall_db.sources._gis import require_pyogrio
from hamcall_db.us_locations import BorderLine, County
from hamcall_db.us_places import STATES

__all__ = ["BORDER_URL", "CONNECTICUT_URL", "COUNTIES_URL", "CensusFiles", "download", "read"]

_BASE = "https://www2.census.gov/geo/tiger/"
COUNTIES_URL = f"{_BASE}GENZ2024/shp/cb_2024_us_county_500k.zip"
CONNECTICUT_URL = f"{_BASE}GENZ2021/shp/cb_2021_us_county_500k.zip"
BORDER_URL = f"{_BASE}TIGER2024/INTERNATIONALBOUNDARY/tl_2024_us_internationalboundary.zip"

# The border file's IBTYPE letters, as the metadata in its zip explains them, and the DXCC
# number of the country across the line.
_BORDER_DXCC = {
    "A": 1,  # Alaska and Canada
    "C": 1,  # the lower 48 states and Canada
    "M": 50,  # Mexico
}

# NAD83 longitude and latitude. In the US it is within a metre or two of WGS84, which GPS and
# web maps use. The shapes are coarser than that, so they are used as they come.
_CRS = "EPSG:4269"


@dataclass(frozen=True, slots=True)
class CensusFiles:
    """The three downloaded zips."""

    counties: Path
    connecticut: Path
    border: Path


def download(dest_dir: Path, *, opener=urllib.request.urlopen, sleep=time.sleep) -> CensusFiles:
    """Download the three zips into ``dest_dir``.

    A good zip already there is reused without a request. ``opener`` and ``sleep`` let the
    tests run without the network.
    """

    def fetch(url: str) -> Path:
        dest = dest_dir / url.rsplit("/", 1)[1]
        return download_zip(
            url, dest, source="Census", log_name="census", opener=opener, sleep=sleep
        )

    return CensusFiles(fetch(COUNTIES_URL), fetch(CONNECTICUT_URL), fetch(BORDER_URL))


def read(files: CensusFiles) -> tuple[list[County], list[BorderLine]]:
    """The counties of the 50 states and DC, and the border with Canada and Mexico.

    A file that isn't what this module expects raises ``ValueError``.
    """
    counties = [county for county in _read_counties(files.counties) if county.state != "CT"]
    counties += [county for county in _read_counties(files.connecticut) if county.state == "CT"]
    return counties, _read_border(files.border)


def _read_layer(path: Path, fields: Sequence[str]) -> tuple[np.ndarray, list[np.ndarray]]:
    """The shapes in a zipped shapefile, and the values of each of ``fields``."""
    require_pyogrio("padus")
    import pyogrio.raw

    meta, _, wkb, values = pyogrio.raw.read(path, columns=list(fields))
    if meta["crs"] != _CRS:
        raise ValueError(f"{path}: coordinates are in {meta['crs']}, expected {_CRS}")
    found = dict(zip(meta["fields"], values, strict=True))
    if missing := [field for field in fields if field not in found]:
        raise ValueError(f"{path}: no field {' or '.join(missing)}")
    return shapely.from_wkb(wkb), [found[field] for field in fields]


def _read_counties(path: Path) -> list[County]:
    shapes, columns = _read_layer(path, ("GEOID", "NAME", "STUSPS"))
    counties = []
    for shape, fips, name, state in zip(shapes, *columns, strict=True):
        if state not in STATES:
            continue  # a territory
        if shape is None or shape.is_empty or not shape.is_valid:
            raise ValueError(f"{path}: county {fips} has no usable shape")
        counties.append(County(fips, name, state, shape))
    return counties


def _read_border(path: Path) -> list[BorderLine]:
    shapes, (codes,) = _read_layer(path, ("IBTYPE",))
    if unknown := {code for code in codes if code not in _BORDER_DXCC}:
        raise ValueError(f"{path}: unknown IBTYPE {', '.join(sorted(map(repr, unknown)))}")
    return [
        BorderLine(_BORDER_DXCC[code], shape) for code, shape in zip(codes, shapes, strict=True)
    ]
