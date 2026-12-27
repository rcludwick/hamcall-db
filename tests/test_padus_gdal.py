"""The PAD-US reader against a small synthetic File Geodatabase, with real GDAL.

The geodatabase mimics the national one: a version-suffixed ``PADUS4_1Combined_*`` layer
plus a decoy ``Fee`` layer, geometry in EPSG:5070 (US Albers, metres) and the ``Unit_Nm``,
``Loc_Nm``, ``State_Nm`` and ``FeatClass`` columns.

These SKIP when pyogrio is unavailable, so CI (which installs no GDAL) is unaffected; run
them with ``uv run --group padus pytest tests/test_padus_gdal.py``.
"""

from __future__ import annotations

import dataclasses
import struct
from pathlib import Path

import pytest

pyogrio = pytest.importorskip("pyogrio")

import numpy as np  # noqa: E402
import pyogrio.raw  # noqa: E402, F811
import shapely  # noqa: E402
from pyproj import Transformer  # noqa: E402
from shapely.geometry import MultiPolygon, Polygon, box  # noqa: E402

from hamcall_db.sources import padus  # noqa: E402
from hamcall_db.sources.padus_match import PadusUnit  # noqa: E402
from hamcall_db.us_locations import Outline  # noqa: E402

_LAYER = "PADUS4_1Combined_Proclamation_Marine_Fee_Designation_Easement"
_TO_5070 = Transformer.from_crs("EPSG:4326", "EPSG:5070", always_xy=True)
_TO_4326 = Transformer.from_crs("EPSG:5070", "EPSG:4326", always_xy=True)

# A Boise-area box, all inside DN23 and DN24.
_BOISE = box(-115.9, 43.5, -115.1, 44.5)


def _albers(shape):
    """WGS84 -> EPSG:5070, with edges split up first so they stay where they were."""
    return shapely.transform(
        shapely.segmentize(shape, 0.05),
        lambda xy: np.column_stack(_TO_5070.transform(xy[:, 0], xy[:, 1])),
    )


_FIELDS = ("Unit_Nm", "Loc_Nm", "State_Nm", "FeatClass")


def _write_layer(
    gdb: Path, layer: str, rows: list[tuple], *, append: bool, fields: tuple[str, ...] = _FIELDS
) -> None:
    """Write ``(wkb, *fields)`` rows as one layer."""
    geometry, *columns = (np.array(column, dtype=object) for column in zip(*rows, strict=True))
    pyogrio.raw.write(
        str(gdb),
        geometry=geometry,
        field_data=columns,
        fields=list(fields),
        layer=layer,
        driver="OpenFileGDB",
        geometry_type="MultiPolygon",
        crs="EPSG:5070",
        append=append,
    )


def _gdb(tmp_path: Path, rows: list[tuple]) -> Path:
    """A geodatabase whose Combined layer holds ``(shape, unit_nm, loc_nm, state)`` rows.

    A fifth value gives the row's ``FeatClass``; without one it is ``Fee``. ``shape`` is a
    shapely shape in WGS84, raw EPSG:5070 WKB, or None.
    """
    gdb = tmp_path / "PADUS4_1.gdb"
    decoy = shapely.to_wkb(MultiPolygon([_albers(_BOISE)]))
    _write_layer(gdb, "Fee", [(decoy, "Decoy Fee Unit", "decoy", "ID", "Fee")], append=False)

    def _wkb(shape):
        if shape is None or isinstance(shape, bytes):
            return shape
        if isinstance(shape, Polygon):
            shape = MultiPolygon([shape])
        return shapely.to_wkb(_albers(shape))

    features = [
        (_wkb(shape), *values, "Fee")[: 1 + len(_FIELDS)] for shape, *values in rows
    ]
    _write_layer(gdb, _LAYER, features, append=True)
    return gdb


def _ref_point(x_metres_east_of_box: float) -> tuple[float, float]:
    """(lat, lon) this many metres east of a square drawn in EPSG:5070."""
    lon, lat = _TO_4326.transform(_SQUARE_EAST + x_metres_east_of_box, _SQUARE_NORTH - 5000)
    return lat, lon


_SQUARE_EAST, _SQUARE_NORTH = _TO_5070.transform(-115.5, 44.0)
_SQUARE = shapely.to_wkb(
    MultiPolygon([box(_SQUARE_EAST - 10000, _SQUARE_NORTH - 10000, _SQUARE_EAST, _SQUARE_NORTH)])
)


def test_read_units_gives_names_state_and_grids(tmp_path: Path) -> None:
    gdb = _gdb(tmp_path, [(_BOISE, "Boise National Forest", "Boise NF", "ID")])

    units, near = padus.read_units(gdb, [], workers=1)

    # Only the Combined layer is read; the Fee decoy is ignored.
    assert units == [
        PadusUnit("Boise National Forest", "Boise NF", "ID", frozenset({"DN23", "DN24"}))
    ]
    assert near == {}


def test_read_units_keeps_holes(tmp_path: Path) -> None:
    # The hole swallows the whole of cell DN23 (-116..-114, 43..44).
    holed = Polygon(
        box(-119.5, 42.5, -110.5, 45.5).exterior.coords,
        [box(-116.5, 42.8, -113.5, 44.2).exterior.coords],
    )
    gdb = _gdb(tmp_path, [(holed, "Holed Forest", None, "ID")])

    (unit,), _ = padus.read_units(gdb, [], workers=1)

    assert "DN23" not in unit.grids
    assert {"DN13", "DN22", "DN24", "DN33"} <= unit.grids
    assert unit.loc_nm is None


def test_read_units_linearizes_true_curves(tmp_path: Path) -> None:
    # Some PAD-US shapes are true curves, which shapely cannot parse as stored.
    x, y = _TO_5070.transform(-115.0, 43.5)
    arc = [(x, y), (x + 1000, y + 1000), (x + 2000, y), (x + 1000, y - 1000), (x, y)]
    ring = struct.pack("<BII", 1, 8, len(arc)) + b"".join(struct.pack("<dd", *p) for p in arc)
    curve = struct.pack("<BII", 1, 12, 1) + struct.pack("<BII", 1, 10, 1) + ring
    gdb = _gdb(tmp_path, [(curve, "Round Lake State Park", None, "ID")])

    (unit,), _ = padus.read_units(gdb, [], workers=1)

    assert unit.grids == frozenset({"DN23"})


def test_read_units_finds_parks_within_2_km_only(tmp_path: Path) -> None:
    around = box(-115.9, 43.5, -115.3, 44.5)  # holds the whole square
    far = box(-110.0, 43.2, -109.0, 43.8)
    rows = [(far, "Far", None, "ID"), (_SQUARE, "Square", None, "ID")]
    gdb = _gdb(tmp_path, [*rows, (around, "Around", None, "ID")])
    points = [
        ("US-IN", *_ref_point(1500)),
        ("US-OUT", *_ref_point(3000)),
        ("US-INSIDE", *_ref_point(-100)),
        ("US-NOWHERE", float("nan"), float("nan")),
    ]

    _, near = padus.read_units(gdb, points, workers=1)

    assert 1 in near["US-IN"]
    assert near["US-INSIDE"] == [1, 2]
    assert 1 not in near.get("US-OUT", [])
    assert all(0 not in units for units in near.values())
    assert "US-NOWHERE" not in near


def test_read_units_is_the_same_for_any_chunk_size(tmp_path: Path) -> None:
    rows = [(box(-116 + i, 43.2, -115.5 + i, 43.8), f"Unit {i}", None, "ID") for i in range(7)]
    gdb = _gdb(tmp_path, rows)
    points = [(f"US-{i}", 43.5, -115.75 + i) for i in range(7)]

    one_by_one = padus.read_units(gdb, points, workers=3, chunk=1)
    all_at_once = padus.read_units(gdb, points, workers=3, chunk=500)

    assert one_by_one == all_at_once
    assert [unit.unit_nm for unit in one_by_one[0]] == [f"Unit {i}" for i in range(7)]
    assert one_by_one[1] == {f"US-{i}": [i] for i in range(7)}


def test_read_units_counts_shapes_it_cannot_use(tmp_path: Path, capsys) -> None:
    gdb = _gdb(tmp_path, [(None, "Nowhere", None, None), (_BOISE, "Somewhere", None, "ID")])

    units, _ = padus.read_units(gdb, [], workers=1)

    assert units[0] == PadusUnit("Nowhere", None, "", frozenset())
    assert units[1].grids
    assert "1 of 2" in capsys.readouterr().err


def test_read_units_leaves_out_proclamation_outlines(tmp_path: Path) -> None:
    # A proclamation outline is the area an agency may acquire land in, not land it holds.
    classes = ["Proclamation", "Fee", "Designation", "Easement", "Marine", None]
    rows = [(_SQUARE, "Tallgrass Refuge", None, "MN", feat_class) for feat_class in classes]
    rows[-1] = (_BOISE, "Unclassed", None, "ID", None)
    gdb = _gdb(tmp_path, rows)

    units, near = padus.read_units(gdb, [("US-IN", *_ref_point(-100))], workers=1, chunk=2)

    assert [unit.unit_nm for unit in units] == ["Tallgrass Refuge"] * 4 + ["Unclassed"]
    # The indexes count only the units returned, across chunks.
    assert near["US-IN"][:4] == [0, 1, 2, 3]
    assert max(near["US-IN"]) < len(units)


def test_read_units_marks_easements(tmp_path: Path) -> None:
    classes = ["Fee", "Easement", "Designation", "Marine", None]
    gdb = _gdb(tmp_path, [(_BOISE, "Refuge", None, "ID", feat_class) for feat_class in classes])

    units, _ = padus.read_units(gdb, [], workers=1)

    assert [unit.easement for unit in units] == [False, True, False, False, False]


@pytest.mark.parametrize("missing", _FIELDS)
def test_read_units_needs_every_column(tmp_path: Path, missing: str) -> None:
    fields = tuple(name for name in _FIELDS if name != missing)
    row = (shapely.to_wkb(MultiPolygon([_albers(_BOISE)])), *("x" for _ in fields))
    gdb = tmp_path / "PADUS4_1.gdb"
    _write_layer(gdb, _LAYER, [row], append=False, fields=fields)

    with pytest.raises(KeyError, match=missing):
        padus.read_units(gdb, [], workers=1)


_COUNTIES = [
    Outline("16001", "West", "ID", "Ada", 291, 3, 6, box(-116.5, 43.0, -115.5, 45.0)),
    Outline("16003", "East", "ID", "Adams", 291, 3, 6, box(-115.5, 43.0, -114.5, 45.0)),
]


def test_read_units_adds_counties_and_leaves_the_rest_alone(tmp_path: Path) -> None:
    rows = [
        (_BOISE, "Both", None, "ID"),
        (box(-116.2, 43.2, -115.9, 43.4), "West", None, "ID"),
        (box(-66.3, 18.2, -66.2, 18.3), "Puerto Rico", None, "PR"),
        (None, "Nowhere", None, "ID"),
    ]
    gdb = _gdb(tmp_path, rows)
    points = [("US-1", 43.6, -115.6)]

    plain, plain_near = padus.read_units(gdb, points, workers=1)
    units, near = padus.read_units(gdb, points, counties=_COUNTIES, workers=2, chunk=1)

    assert [[(c.fips, sorted(c.grids), c.deep) for c in unit.counties] for unit in units] == [
        [("16001", ["DN23", "DN24"], True), ("16003", ["DN23", "DN24"], True)],
        [("16001", ["DN13", "DN23"], True)],
        [],
        [],
    ]
    assert all(unit.counties == () for unit in plain)
    assert [dataclasses.replace(unit, counties=()) for unit in units] == plain
    assert near == plain_near


def test_read_units_counts_shapes_with_no_counties(tmp_path: Path, capsys) -> None:
    # A ring with no area at all touches a grid, but can't be laid over the counties.
    ring = [(-1.3e6, 2.4e6), (-1.2e6, 2.4e6), (-1.1e6, 2.4e6)]
    flat = shapely.to_wkb(MultiPolygon([Polygon(ring)]))
    gdb = _gdb(tmp_path, [(flat, "Flat", None, "ID"), (_BOISE, "Good", None, "ID")])

    padus.read_units(gdb, [], workers=1)
    assert "count" not in capsys.readouterr().err

    units, _ = padus.read_units(gdb, [], counties=_COUNTIES, workers=1)

    assert units[0].counties == ()
    assert units[0].grids
    lines = [line for line in capsys.readouterr().err.splitlines() if "counties" in line]
    assert len(lines) == 1
    assert "1 of 2" in lines[0]


class _SameProcess:
    """Stands in for the pool of processes, so that a test can change what the workers do."""

    def __init__(self, *, initializer, initargs, **_kwargs) -> None:
        initializer(*initargs)

    def __enter__(self) -> _SameProcess:
        return self

    def __exit__(self, *_exc) -> None:
        pass

    map = staticmethod(map)


def test_read_units_says_why_shapes_have_no_counties(
    tmp_path: Path, capsys, monkeypatch: pytest.MonkeyPatch
) -> None:
    reasons = iter(["side location conflict", "another reason"])

    def broken(self, shape, grids):
        raise shapely.GEOSException(next(reasons))

    monkeypatch.setattr(padus, "ProcessPoolExecutor", _SameProcess)
    monkeypatch.setattr(padus, "_worker", None)
    monkeypatch.setenv("OGR_ORGANIZE_POLYGONS", "")
    monkeypatch.setattr(padus._CountyFinder, "find", broken)
    gdb = _gdb(tmp_path, [(_BOISE, "One", None, "ID"), (_BOISE, "Two", None, "ID")])

    units, _ = padus.read_units(gdb, [], counties=_COUNTIES, chunk=1)

    assert [unit.counties for unit in units] == [(), ()]
    error = capsys.readouterr().err
    assert "2 of 2" in error
    assert "first error: side location conflict" in error
    assert "another reason" not in error
