"""Tests for the Census download and reader.

The downloads take a fake ``opener`` and ``sleep``, so nothing here uses the network. Reading a
shapefile needs pyogrio, and those tests skip without it (``uv run --group padus pytest``).
"""

from __future__ import annotations

import io
import urllib.error
import zipfile
from pathlib import Path

import numpy as np
import pytest
import shapely
from shapely.geometry import LineString, MultiPolygon, Polygon, box

from hamcall_db.sources import census

_BASE = "https://www2.census.gov/geo/tiger/"
URLS = [
    f"{_BASE}GENZ2024/shp/cb_2024_us_county_500k.zip",
    f"{_BASE}GENZ2021/shp/cb_2021_us_county_500k.zip",
    f"{_BASE}TIGER2024/INTERNATIONALBOUNDARY/tl_2024_us_internationalboundary.zip",
]
NAMES = [url.rsplit("/", 1)[1] for url in URLS]


# --- download ------------------------------------------------------------------


def _zip_bytes(content: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("shapes.shp", content)
    return buffer.getvalue()


class _Response:
    def __init__(self, body: bytes, length: int | None = None) -> None:
        self._body = io.BytesIO(body)
        self.headers = {"Content-Length": str(len(body) if length is None else length)}

    def read(self, size: int = -1) -> bytes:
        return self._body.read(size)

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _Opener:
    """Hands out the given responses in turn; an exception is raised instead."""

    def __init__(self, *outcomes: object) -> None:
        self.outcomes = list(outcomes)
        self.requests: list = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def test_download_fetches_the_three_files(tmp_path: Path) -> None:
    opener = _Opener(*(_Response(_zip_bytes(name)) for name in NAMES))

    files = census.download(tmp_path / "raw", opener=opener, sleep=pytest.fail)

    assert [request.full_url for request in opener.requests] == URLS
    assert [files.counties, files.connecticut, files.border] == [
        tmp_path / "raw" / name for name in NAMES
    ]
    for name in NAMES:
        assert (tmp_path / "raw" / name).read_bytes() == _zip_bytes(name)
    assert len(list((tmp_path / "raw").iterdir())) == 3  # no .part left


def test_download_says_nothing_about_who_asks(tmp_path: Path) -> None:
    opener = _Opener(*(_Response(_zip_bytes(name)) for name in NAMES))

    census.download(tmp_path, opener=opener, sleep=pytest.fail)

    assert [request.header_items() for request in opener.requests] == [[], [], []]


def test_download_reuses_good_files_and_replaces_a_bad_one(tmp_path: Path) -> None:
    for name in (NAMES[0], NAMES[2]):
        (tmp_path / name).write_bytes(_zip_bytes("old"))
    (tmp_path / NAMES[1]).write_bytes(b"<html>")
    opener = _Opener(_Response(_zip_bytes("new")))

    files = census.download(tmp_path, opener=opener, sleep=pytest.fail)

    assert [request.full_url for request in opener.requests] == [URLS[1]]
    assert files.counties.read_bytes() == _zip_bytes("old")
    assert files.connecticut.read_bytes() == _zip_bytes("new")


def test_download_tries_again_after_a_503(tmp_path: Path) -> None:
    waits: list[float] = []
    busy = urllib.error.HTTPError(URLS[0], 503, "busy", {}, None)
    opener = _Opener(busy, *(_Response(_zip_bytes(name)) for name in NAMES))

    files = census.download(tmp_path, opener=opener, sleep=waits.append)

    assert waits == [30]
    assert files.counties.read_bytes() == _zip_bytes(NAMES[0])


def test_download_refuses_a_short_file(tmp_path: Path) -> None:
    body = _zip_bytes("counties")
    opener = _Opener(*(_Response(body, length=len(body) + 1) for _ in range(5)))

    with pytest.raises(RuntimeError, match="Census download failed after 5 tries: short file"):
        census.download(tmp_path, opener=opener, sleep=lambda _: None)

    assert list(tmp_path.iterdir()) == []


# --- read ----------------------------------------------------------------------

_LINE = LineString([(-123, 49), (-122, 49)])
_NEW_COUNTIES = [
    ("16001", "Ada", "ID", box(-117, 43, -116, 44)),
    ("35013", "Doña Ana", "NM", MultiPolygon([box(-107, 32, -106, 33), box(-105, 32, -104, 33)])),
    ("09110", "Capitol", "CT", box(-73, 41, -72, 42)),
    ("72001", "Adjuntas", "PR", box(-67, 18, -66, 19)),
]
_OLD_COUNTIES = [
    ("16001", "Ada", "ID", box(-117, 43, -116, 43.5)),
    ("09003", "Hartford", "CT", box(-73, 41, -72.5, 42)),
]


def _zipped(folder: Path, name: str, fields: dict[str, list], shapes: list, crs: str) -> Path:
    """A zipped shapefile, which is how the Census Bureau sends them."""
    raw = pytest.importorskip("pyogrio.raw")
    folder.mkdir(exist_ok=True)
    raw.write(
        str(folder / f"{name}.shp"),
        geometry=np.array([shapely.to_wkb(shape) for shape in shapes], dtype=object),
        field_data=[np.array(values, dtype=object) for values in fields.values()],
        fields=list(fields),
        driver="ESRI Shapefile",
        geometry_type="LineString" if "IBTYPE" in fields else "Polygon",
        crs=crs,
        encoding="UTF-8",
    )
    with zipfile.ZipFile(folder / f"{name}.zip", "w") as archive:
        for part in folder.glob(f"{name}.*"):
            if part.suffix != ".zip":
                archive.write(part, part.name)
    return folder / f"{name}.zip"


def _files(
    folder: Path, *, new=_NEW_COUNTIES, border=(("C", _LINE),), crs="EPSG:4269", id_field="GEOID"
) -> census.CensusFiles:
    def counties(name: str, rows: list[tuple]) -> Path:
        fips, names, states, shapes = (list(column) for column in zip(*rows, strict=True))
        fields = {id_field: fips, "NAME": names, "STUSPS": states}
        return _zipped(folder, name, fields, shapes, crs)

    codes, lines = (list(column) for column in zip(*border, strict=True))
    return census.CensusFiles(
        counties("new", new),
        counties("old", _OLD_COUNTIES),
        _zipped(folder, "border", {"IBTYPE": codes}, lines, crs),
    )


def test_read_takes_connecticut_from_the_older_file(tmp_path: Path) -> None:
    counties, _ = census.read(_files(tmp_path))

    assert [(county.fips, county.name, county.state) for county in counties] == [
        ("16001", "Ada", "ID"),
        ("35013", "Doña Ana", "NM"),
        ("09003", "Hartford", "CT"),
    ]
    assert counties[0].shape.equals(box(-117, 43, -116, 44))
    assert counties[1].shape.equals(_NEW_COUNTIES[1][3])
    assert counties[2].shape.equals(box(-73, 41, -72.5, 42))


def test_read_gives_each_stretch_of_the_border_its_country(tmp_path: Path) -> None:
    lines = [LineString([(-120 + step, 49), (-119.5 + step, 49)]) for step in range(3)]

    _, border = census.read(_files(tmp_path, border=list(zip("CAM", lines, strict=True))))

    assert [line.dxcc for line in border] == [1, 1, 50]
    assert all(line.shape.equals(wanted) for line, wanted in zip(border, lines, strict=True))


@pytest.mark.parametrize("code", ["X", "", None])
def test_read_refuses_an_unknown_border_code(tmp_path: Path, code: str | None) -> None:
    with pytest.raises(ValueError, match=r"border\.zip.*IBTYPE"):
        census.read(_files(tmp_path, border=[("C", _LINE), (code, _LINE)]))


def test_read_refuses_a_file_without_a_field_it_needs(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match=r"new\.zip.*GEOID"):
        census.read(_files(tmp_path, id_field="GEOID20"))


def test_read_refuses_coordinates_that_are_not_nad83_degrees(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="EPSG:3857"):
        census.read(_files(tmp_path, crs="EPSG:3857"))


@pytest.mark.parametrize(
    "shape", [None, Polygon([(0, 0), (1, 1), (1, 0), (0, 1)])], ids=["missing", "crosses itself"]
)
def test_read_refuses_a_county_without_a_usable_shape(tmp_path: Path, shape) -> None:
    with pytest.raises(ValueError, match=r"new\.zip.*16003"):
        census.read(_files(tmp_path, new=[*_NEW_COUNTIES, ("16003", "Adams", "ID", shape)]))
