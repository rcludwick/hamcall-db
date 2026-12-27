"""Tests for the PAD-US download, unpacking and layer selection.

None of these need GDAL (pyogrio) or the network: the downloader takes a fake ``opener``
and ``sleep``. Reading a geodatabase is tested in ``test_padus_gdal.py``.
"""

from __future__ import annotations

import io
import urllib.error
import zipfile
from pathlib import Path

import pytest
import shapely
from shapely.geometry import MultiPolygon, Polygon, box

from hamcall_db.sources import padus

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
