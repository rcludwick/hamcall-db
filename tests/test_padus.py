"""Tests for the PAD-US download, unpacking and layer selection.

None of these need GDAL (pyogrio) or the network: the downloader takes a fake ``opener``
and ``sleep``. Reading a geodatabase is tested in ``test_padus_gdal.py``.
"""

from __future__ import annotations

import io
import urllib.error
import zipfile
from pathlib import Path

import numpy as np
import pytest
import shapely
from pyproj import Transformer
from shapely.geometry import MultiPolygon, Polygon, box

from hamcall_db.sources import padus
from hamcall_db.sources.padus_match import UnitCounty
from hamcall_db.us_locations import Outline

# --- download ------------------------------------------------------------------


def _zip_bytes(*names: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name in names or ("PADUS.gdb/gdb",):
            archive.writestr(name, b"data")
    return buffer.getvalue()


class _Response:
    def __init__(self, body: bytes, length: int | None = None) -> None:
        self._body = io.BytesIO(body)
        self.headers = {"Content-Length": str(len(body) if length is None else length)}
        self.read_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self._body.read(size)

    def __enter__(self) -> _Response:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class _Opener:
    """Hands out the given responses in turn; an exception is raised instead."""

    def __init__(self, *outcomes: object) -> None:
        self.outcomes = list(outcomes)
        self.urls: list[str] = []

    def __call__(self, request, timeout=None):
        self.urls.append(request.full_url)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(padus.PADUS_DOWNLOAD_URL, code, "nope", {}, None)


def test_download_url_is_the_pinned_edition() -> None:
    assert padus.PADUS_EDITION == "4.1"
    assert padus.PADUS_DOWNLOAD_URL == (
        "https://www.sciencebase.gov/catalog/file/get/652d4fc5d34e44db0e2ee45e"
        "?name=PADUS4_1Geodatabase.zip"
    )
    assert padus.PADUS_ITEM_URL == (
        "https://www.sciencebase.gov/catalog/item/652d4fc5d34e44db0e2ee45e"
    )


def test_download_streams_and_renames(tmp_path: Path) -> None:
    body = _zip_bytes()
    response = _Response(body)
    opener = _Opener(response)

    path = padus.download(tmp_path / "raw", opener=opener, sleep=pytest.fail)

    assert path == tmp_path / "raw" / "PADUS4_1Geodatabase.zip"
    assert path.read_bytes() == body
    assert list(path.parent.iterdir()) == [path]  # no .part left
    assert opener.urls == [padus.PADUS_DOWNLOAD_URL]
    assert set(response.read_sizes) == {1024 * 1024}


def test_download_retries_a_524_then_succeeds(tmp_path: Path) -> None:
    body = _zip_bytes()
    waits: list[float] = []
    opener = _Opener(
        _http_error(524),
        _http_error(429),
        urllib.error.URLError("reset"),
        TimeoutError(),
        _Response(body),
    )

    path = padus.download(tmp_path, opener=opener, sleep=waits.append)

    assert path.read_bytes() == body
    assert waits == [30, 60, 120, 240]


def test_download_gives_up_after_five_tries(tmp_path: Path) -> None:
    waits: list[float] = []
    opener = _Opener(*[_http_error(503) for _ in range(5)])

    with pytest.raises(RuntimeError, match="5 tries"):
        padus.download(tmp_path, opener=opener, sleep=waits.append)

    assert waits == [30, 60, 120, 240]
    assert list(tmp_path.iterdir()) == []


def test_download_refuses_an_html_page_sent_as_200(tmp_path: Path) -> None:
    opener = _Opener(*[_Response(b"<html>busy</html>") for _ in range(5)])

    with pytest.raises(RuntimeError, match="not a zip"):
        padus.download(tmp_path, opener=opener, sleep=lambda _: None)

    assert list(tmp_path.iterdir()) == []


def test_download_refuses_a_short_file(tmp_path: Path) -> None:
    body = _zip_bytes()
    opener = _Opener(*[_Response(body, length=len(body) + 1) for _ in range(5)])

    with pytest.raises(RuntimeError, match="short"):
        padus.download(tmp_path, opener=opener, sleep=lambda _: None)

    assert list(tmp_path.iterdir()) == []


def test_download_does_not_retry_a_404(tmp_path: Path) -> None:
    opener = _Opener(_http_error(404))

    with pytest.raises(urllib.error.HTTPError):
        padus.download(tmp_path, opener=opener, sleep=pytest.fail)

    assert len(opener.urls) == 1


class _Clock:
    """A clock that only ``sleep`` and slow tries move."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.waits: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


def test_download_with_a_retry_time_outlasts_a_404(tmp_path: Path) -> None:
    # The outage of 2026-12-26: two 524s, then 404 for a file that came back within the hour.
    body = _zip_bytes()
    clock = _Clock()
    outcomes = [_http_error(524), _http_error(524), *[_http_error(404)] * 5, _Response(body)]

    path = padus.download(
        tmp_path, retry_for=4 * 3600, opener=_Opener(*outcomes), sleep=clock.sleep, clock=clock
    )

    assert path.read_bytes() == body
    assert clock.waits == [30, 60, 120, 240, 900, 900, 900]


def test_download_makes_its_last_try_when_the_retry_time_ends(tmp_path: Path) -> None:
    clock = _Clock()
    start = clock.now
    tries: list[float] = []

    def opener(request, timeout=None):
        tries.append(clock.now - start)
        clock.now += 100  # a 524 takes this long to arrive
        raise _http_error(524)

    with pytest.raises(RuntimeError, match="PAD-US download failed after .* tries"):
        padus.download(tmp_path, retry_for=4 * 3600, opener=opener, sleep=clock.sleep, clock=clock)

    assert tries[-1] == 4 * 3600
    assert max(clock.waits) == 900
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("code", [401, 403, 410])
def test_download_with_a_retry_time_still_stops_at_other_refusals(
    tmp_path: Path, code: int
) -> None:
    opener = _Opener(_http_error(code))

    with pytest.raises(urllib.error.HTTPError):
        padus.download(tmp_path, retry_for=4 * 3600, opener=opener, sleep=pytest.fail)

    assert len(opener.urls) == 1


def test_download_reuses_a_good_file(tmp_path: Path) -> None:
    dest = tmp_path / "PADUS4_1Geodatabase.zip"
    dest.write_bytes(_zip_bytes())

    assert padus.download(tmp_path, opener=_Opener(), sleep=pytest.fail) == dest


def test_download_replaces_a_bad_file(tmp_path: Path) -> None:
    body = _zip_bytes()
    (tmp_path / "PADUS4_1Geodatabase.zip").write_bytes(b"<html>")

    path = padus.download(tmp_path, opener=_Opener(_Response(body)), sleep=pytest.fail)

    assert path.read_bytes() == body


# --- unpack --------------------------------------------------------------------


def test_unpack_returns_the_gdb_and_skips_siblings(tmp_path: Path) -> None:
    zip_path = tmp_path / "padus.zip"
    zip_path.write_bytes(
        _zip_bytes(
            "PADUS_Metadata.xml",
            "PADUS4_1.gdb/gdb",
            "PADUS4_1.gdb/a00000001.gdbtable",
            "Layer_files/PADUS.lyrx",
        )
    )
    dest = tmp_path / "out"

    gdb = padus.unpack(zip_path, dest)

    assert gdb == dest / "PADUS4_1.gdb"
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")) == [
        "PADUS4_1.gdb",
        "PADUS4_1.gdb/a00000001.gdbtable",
        "PADUS4_1.gdb/gdb",
    ]


@pytest.mark.parametrize("bad", ["PADUS.gdb/../../escaped", "/tmp/escaped", "../escaped"])
def test_unpack_refuses_paths_that_escape(tmp_path: Path, bad: str) -> None:
    zip_path = tmp_path / "padus.zip"
    zip_path.write_bytes(_zip_bytes("PADUS.gdb/gdb", bad))

    with pytest.raises(RuntimeError, match="unsafe path"):
        padus.unpack(zip_path, tmp_path / "out")

    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("names", [("data.gpkg",), ("A.gdb/gdb", "B.gdb/gdb")])
def test_unpack_wants_exactly_one_gdb(tmp_path: Path, names: tuple[str, ...]) -> None:
    zip_path = tmp_path / "padus.zip"
    zip_path.write_bytes(_zip_bytes(*names))

    with pytest.raises(RuntimeError, match=r"\.gdb"):
        padus.unpack(zip_path, tmp_path / "out")


# --- layer and shape handling --------------------------------------------------


def test_select_combined_layer_picks_integrated_feature_class() -> None:
    name = "PADUS4_1Combined_Proclamation_Marine_Fee_Designation_Easement"
    names = ["Fee", "Designation", "Easement", "Proclamation", "Marine", name]
    assert padus._select_combined_layer(names) == name


def test_select_combined_layer_raises_clearly_when_absent() -> None:
    with pytest.raises(RuntimeError, match="Combined"):
        padus._select_combined_layer(["Fee", "Designation"])


@pytest.mark.parametrize(
    "shape",
    [
        None,
        Polygon(),
        Polygon([(-116, 43), (float("inf"), 43), (-115, 44)]),
        Polygon([(-116, 43), (float("nan"), 43), (-115, 44)]),
        # A ring that crossed 180° and came out stretched the long way round the globe.
        Polygon([(179.5, 52), (-179.5, 52), (-179.5, 52.5), (179.5, 52.5)]),
    ],
)
def test_an_unusable_shape_has_no_grids(shape) -> None:
    assert padus._grids(shape) is None


def test_separate_parts_on_both_sides_of_180_are_usable() -> None:
    shape = MultiPolygon([box(179.2, 52.2, 179.8, 52.8), box(-179.8, 52.2, -179.2, 52.8)])
    assert shapely.is_valid(shape)
    assert padus._grids(shape) == frozenset({"RO92", "AO02"})


# --- counties -------------------------------------------------------------------------

_CRS = "EPSG:5070"  # US Albers in metres, like the real layer
_TO_ALBERS = Transformer.from_crs("EPSG:4326", _CRS, always_xy=True)
_TO_WGS84 = Transformer.from_crs(_CRS, "EPSG:4326", always_xy=True)
_METRE_EAST = 1 / 80_700  # of longitude, at 43.5 degrees north
_METRE_NORTH = 1 / 111_100

# Two made-up counties that share the line at 115 degrees west, in the middle of DN23. They
# have no county to the south, so their south edge is like a coast.
_LINE, _COAST = -115.0, 43.2
_WEST = box(-115.6, _COAST, _LINE, 43.8)
_EAST = box(_LINE, _COAST, -114.4, 43.8)


def _outline(fips: str, shape, itu_zone: int = 6) -> Outline:
    return Outline(fips, f"County {fips}", "ID", "Ada", 291, 3, itu_zone, shape)


_PAIR = [_outline("16001", _WEST), _outline("16003", _EAST)]


def _albers(shape):
    return shapely.transform(
        shapely.segmentize(shape, 0.05),
        lambda xy: np.column_stack(_TO_ALBERS.transform(xy[:, 0], xy[:, 1])),
    )


def _strip(west_metres: float, east_metres: float, south: float = 43.4, north: float = 43.6):
    """A shape reaching these many metres west and east of the county line."""
    return box(_LINE - west_metres * _METRE_EAST, south, _LINE + east_metres * _METRE_EAST, north)


def _find(shape, outlines=_PAIR) -> tuple[UnitCounty, ...] | None:
    finder = padus._CountyFinder(*padus._county_shapes(outlines, _CRS), _TO_WGS84)
    return finder.find(_albers(shape), padus._grids(shape))


def _deep(found) -> dict[str, bool]:
    return {county.fips: county.deep for county in found}


def test_a_unit_well_inside_a_county_has_only_that_county() -> None:
    shape = box(-115.4, 43.4, -115.3, 43.5)
    (county,) = _find(shape)
    assert (county.fips, county.grids, county.deep) == ("16001", frozenset({"DN23"}), True)
    assert county.area == pytest.approx(_albers(shape).area)


@pytest.mark.parametrize(("reach", "deep"), [(150, False), (260, True)])
def test_a_county_is_deep_only_past_200_metres_from_the_line(reach: float, deep: bool) -> None:
    found = _find(_strip(5000, reach))
    assert _deep(found) == {"16001": True, "16003": deep}
    # The area is the whole overlap, not only the deep part.
    assert found[1].area == pytest.approx(reach * 0.2 / _METRE_NORTH, rel=0.02)


def test_a_small_park_on_the_line_is_deep_in_neither_county() -> None:
    found = _find(_strip(150, 100, 43.4, 43.401))
    assert _deep(found) == {"16001": False, "16003": False}
    assert found[0].area > found[1].area > 0


def test_a_small_park_beside_the_line_is_not_deep_in_its_only_county() -> None:
    (county,) = _find(_strip(150, -50, 43.4, 43.401))
    assert (county.fips, county.grids, county.deep) == ("16001", frozenset({"DN23"}), False)


def test_the_coast_is_not_a_county_line() -> None:
    # A beach 100 m wide along the south edge of both counties, which runs on into the sea.
    beach = box(-115.1, _COAST - 0.01, -114.9, _COAST + 100 * _METRE_NORTH)
    assert _deep(_find(beach)) == {"16001": True, "16003": True}


def test_a_county_cut_by_an_itu_line_is_one_county() -> None:
    halves = [_outline("16001", _WEST, 6), _outline("16001", _EAST, 7)]
    shape = _strip(150, 100)
    (county,) = _find(shape, halves)
    assert (county.fips, county.deep) == ("16001", True)
    assert county.area == pytest.approx(_albers(shape).area)


def test_outlines_that_overlap_or_leave_a_gap_of_a_metre_change_nothing() -> None:
    for shift in (-1, 1):
        east = box(_LINE + shift * _METRE_EAST, _COAST, -114.4, 43.8)
        counties = [_outline("16001", _WEST), _outline("16003", east)]
        assert _deep(_find(_strip(5000, 150), counties)) == {"16001": True, "16003": False}
        assert _deep(_find(_strip(5000, 260), counties)) == {"16001": True, "16003": True}


def test_a_long_straight_line_keeps_its_place_when_it_is_projected() -> None:
    # Along a parallel, Albers bends a line: by about 200 m in the middle of this one.
    south = _outline("16001", box(-116, 43.0, -114.75, 43.5))
    north = _outline("16003", box(-116, 43.5, -114.75, 44.0))
    shape = box(-115.4, 43.4, -115.35, 43.5 + 100 * _METRE_NORTH)
    assert _deep(_find(shape, [south, north])) == {"16001": True, "16003": False}


def test_each_county_has_only_the_grids_the_unit_has_there() -> None:
    # The grid line at 116 degrees west lies in the western county.
    counties = [_outline("16001", box(-116.6, 43.2, _LINE, 43.8)), _outline("16003", _EAST)]
    found = _find(box(-116.2, 43.4, -114.9, 43.6), counties)
    assert {county.fips: county.grids for county in found} == {
        "16001": frozenset({"DN13", "DN23"}),
        "16003": frozenset({"DN23"}),
    }


def test_a_deep_county_has_only_the_grids_of_its_deep_part() -> None:
    # A thin arm runs west along the county line, through DN13, and is nowhere deep there.
    south = _outline("16001", box(-116.6, 43.0, -115.4, 43.5))
    north = _outline("16003", box(-116.6, 43.5, -115.4, 44.0))
    arm = box(-116.3, 43.5, -115.8, 43.5 + 100 * _METRE_NORTH)
    body = box(-115.8, 43.5, -115.7, 43.6)
    found = _find(shapely.union(arm, body), [south, north])
    assert [(c.fips, c.grids, c.deep) for c in found if c.deep] == [
        ("16003", frozenset({"DN23"}), True)
    ]


def test_counties_past_180_degrees_join_up() -> None:
    # One county on both sides of 180 degrees, as in the far Aleutians.
    both = [_outline("02016", MultiPolygon([box(179, 51, 180, 52), box(-180, 51, -179, 52)]))]
    shape = MultiPolygon([box(179.9, 51.4, 180, 51.5), box(-180, 51.4, -179.9, 51.5)])
    (county,) = _find(shape, both)
    assert (county.fips, county.grids, county.deep) == ("02016", frozenset({"RO91", "AO01"}), True)


def test_a_unit_outside_every_county_has_none() -> None:
    assert _find(box(-66.3, 18.2, -66.2, 18.3)) == ()


def _find_broken(corners: list[tuple[float, float]]) -> tuple[UnitCounty, ...] | None:
    """The counties of a ring with these corners, in km from a point well inside a county.

    It is drawn in metres, because splitting its edges in degrees would repair it.
    """
    x, y = _TO_ALBERS.transform(-115.3, 43.5)
    shape = Polygon([(x + east * 1000, y + north * 1000) for east, north in corners])
    assert not shape.is_valid
    finder = padus._CountyFinder(*padus._county_shapes(_PAIR, _CRS), _TO_WGS84)
    return finder.find(shape, frozenset({"DN23"}))


_BOW_TIE = [(0, 0), (4, 4), (4, 0), (0, 4)]


def test_an_invalid_shape_is_repaired_first() -> None:
    (county,) = _find_broken(_BOW_TIE)
    assert (county.fips, county.deep) == ("16001", True)
    assert county.area == pytest.approx(8e6)  # both halves of the bow tie


def test_a_shape_that_cannot_be_repaired_has_no_answer() -> None:
    assert _find_broken([(0, 0), (4, 0), (2, 0)]) is None


def test_a_shape_that_breaks_the_repair_says_why(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*args, **kwargs):
        raise shapely.GEOSException("no")

    monkeypatch.setattr(padus.shapely, "make_valid", broken)
    with pytest.raises(shapely.GEOSException, match="no"):
        _find_broken(_BOW_TIE)
