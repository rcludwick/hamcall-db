"""The county outlines file, built from small hand-made shapes."""

import dataclasses
import gzip
import json

import pytest
import shapely
from shapely.geometry import MultiPolygon, Point, Polygon, box

from hamcall_db.us_locations import (
    GRID_TABLE_PATH,
    OUTLINES_PATH,
    County,
    Outline,
    OutlineIndex,
    load_outlines,
    outlines,
    save_outlines,
)
from hamcall_db.us_places import itu_zone

PROPERTIES = ["county_fips", "county", "state", "tqsl_county", "dxcc", "cq_zone", "itu_zone"]


def county(shape, fips="16001", name="Ada", state="ID") -> County:
    return County(fips, name, state, shape)


def saved(tmp_path, made: list[Outline], name="outlines.geojson.gz"):
    path = tmp_path / name
    save_outlines(made, path)
    return path


def document(path) -> dict:
    return json.loads(gzip.decompress(path.read_bytes()))


def write_document(path, content) -> None:
    path.write_bytes(gzip.compress(json.dumps(content).encode()))


def one_square(tmp_path):
    """A saved file with one county in it, and its content."""
    path = saved(tmp_path, outlines([county(box(-117, 43, -116, 44))]))
    return path, document(path)


# --- making the outlines -----------------------------------------------------------------


def test_the_paths():
    assert (OUTLINES_PATH.parent.name, OUTLINES_PATH.name) == (
        "data",
        "us_county_outlines.geojson.gz",
    )
    assert (GRID_TABLE_PATH.parent.name, GRID_TABLE_PATH.name) == (
        "data",
        "us_grid_lookup.parquet",
    )


def test_a_county_on_an_itu_line_becomes_two_shapes():
    shape = Polygon([(-111, 45), (-109, 45.3), (-109.2, 46), (-111, 46.2)])
    west, east = outlines([county(shape, "30067", "Park", "MT")])
    assert (west.itu_zone, east.itu_zone) == (6, 7)
    assert (west.fips, west.name, west.state, west.tqsl_county) == ("30067", "Park", "MT", "Park")
    assert (west.dxcc, west.cq_zone) == (east.dxcc, east.cq_zone) == (291, 4)
    assert west.shape.area + east.shape.area == pytest.approx(shape.area)
    assert west.shape.bounds[2] == -110 == east.shape.bounds[0]
    assert west.shape.intersection(east.shape).length > 0.9  # they share the whole edge


@pytest.mark.parametrize(("state", "zone"), [("ID", 6), ("MN", 7)])
def test_a_county_in_a_state_with_one_zone_stays_one(state, zone):
    shape = box(-111, 45, -89, 46)
    (only,) = outlines([county(shape, state=state)])
    assert only.itu_zone == zone
    assert only.shape.equals(shape)


@pytest.mark.parametrize(
    ("shape", "zone"),
    [(box(-112, 45, -110, 46), 6), (box(-110, 45, -108, 46), 7)],
    ids=["ends on the line", "starts on the line"],
)
def test_a_county_that_only_touches_the_line_stays_one(shape, zone):
    (only,) = outlines([county(shape, "30067", "Park", "MT")])
    assert (only.itu_zone, only.shape.geom_type) == (zone, "Polygon")
    assert only.shape.equals(shape)


@pytest.mark.parametrize(
    ("shape", "zone"),
    [(box(-112, 45, -109.999997, 46), 6), (box(-110.000003, 45, -108, 46), 7)],
    ids=["reaches east", "reaches west"],
)
def test_a_sliver_across_the_line_makes_no_second_piece(tmp_path, shape, zone):
    made = outlines([county(shape, "30067", "Park", "MT")])
    assert [o.itu_zone for o in made] == [zone]
    (loaded,) = load_outlines(saved(tmp_path, made))
    assert loaded.itu_zone == zone
    assert shapely.hausdorff_distance(loaded.shape, shape) < 0.00001


def test_a_county_on_the_line_with_nothing_left_is_still_refused(tmp_path):
    speck = box(-110.0000001, 45, -109.9999999, 45.0000001)
    made = outlines([county(speck, "30067", "Park", "MT")])
    with pytest.raises(ValueError, match="30067"):
        save_outlines(made, tmp_path / "outlines.geojson.gz")


def test_a_split_leaves_no_stray_lines_or_points():
    # East of the line there is one block, and beside it a stretch that only runs along it.
    shape = Polygon(
        [(-111, 45), (-109, 45), (-109, 45.5), (-110, 45.5), (-110, 46), (-111, 46)]
    )
    west, east = outlines([county(shape, "30067", "Park", "MT")])
    assert west.shape.geom_type == east.shape.geom_type == "Polygon"
    assert east.shape.equals(box(-110, 45, -109, 45.5))


def test_the_far_aleutians_are_in_the_western_zone():
    shape = MultiPolygon(
        [box(172, 52, 173, 53), box(-177, 51, -176, 52), box(-142, 60, -140, 61)]
    )
    west, east = outlines([county(shape, "02016", "Aleutians West", "AK")])
    assert (west.itu_zone, east.itu_zone) == (1, 2)
    assert len(west.shape.geoms) == 3
    assert east.shape.equals(box(-141, 60, -140, 61))


def test_the_outlines_are_in_order_of_fips_then_zone():
    counties = [
        county(box(-91, 40, -89, 41), "17001", "Adams", "IL"),
        county(box(-117, 43, -116, 44)),
    ]
    assert [(o.fips, o.itu_zone) for o in outlines(counties)] == [
        ("16001", 6),
        ("17001", 7),
        ("17001", 8),
    ]


# --- the file ----------------------------------------------------------------------------


def test_save_then_load_gives_the_same_outlines(tmp_path):
    hole = box(-116.6, 43.4, -116.4, 43.6)
    made = outlines([
        county(box(-117.0000012, 43, -116, 44).difference(hole)),
        county(MultiPolygon([box(-115, 43, -114, 44), box(-113, 43, -112, 44)]), "16027", "Canyon"),
        county(box(-91, 38, -89, 39), "29186", "Ste. Geneviève", "MO"),
        county(box(-77.1, 38.8, -77, 39), "11001", "District of Columbia", "DC"),
    ])
    loaded = load_outlines(saved(tmp_path, made))

    def facts(outline):
        return dataclasses.replace(outline, shape=None)

    assert [facts(o) for o in loaded] == [facts(o) for o in made]
    for before, after in zip(made, loaded, strict=True):
        assert after.shape.is_valid
        assert after.shape.geom_type == before.shape.geom_type
        assert shapely.hausdorff_distance(before.shape, after.shape) < 0.00001
    district, holed, two_parts, west, accented = loaded
    assert district.tqsl_county is None
    assert len(holed.shape.interiors) == 1
    assert len(two_parts.shape.geoms) == 2
    assert accented.name == west.name == "Ste. Geneviève"


def test_the_file_is_geojson_with_exactly_seven_properties(tmp_path):
    path, content = one_square(tmp_path)
    assert content["type"] == "FeatureCollection"
    (feature,) = content["features"]
    assert feature["type"] == "Feature"
    assert list(feature["properties"]) == PROPERTIES
    assert feature["properties"] == {
        "county_fips": "16001",
        "county": "Ada",
        "state": "ID",
        "tqsl_county": "Ada",
        "dxcc": 291,
        "cq_zone": 3,
        "itu_zone": 6,
    }
    # Outer rings run anticlockwise, as GeoJSON asks.
    (ring,) = feature["geometry"]["coordinates"]
    assert shapely.LinearRing(ring).is_ccw


def test_coordinates_have_5_decimals_and_the_text_is_compact_utf_8(tmp_path):
    made = outlines([county(box(-117.123456789, 43, -116, 44), name="Doña")])
    text = gzip.decompress(saved(tmp_path, made).read_bytes()).decode("utf-8")
    assert "-117.12346" in text and "-117.123456" not in text
    assert "Doña" in text
    assert ", " not in text and ": " not in text


def test_saving_twice_gives_the_same_bytes(tmp_path):
    made = outlines([county(box(-111, 45, -109, 46), "30067", "Park", "MT")])
    first = saved(tmp_path, made, "first.geojson.gz").read_bytes()
    second = saved(tmp_path, made[::-1], "second.geojson.gz").read_bytes()
    assert first == second
    # No time stamp and no file name in the gzip header.
    assert first[3] == 0 and first[4:8] == bytes(4)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["first.geojson.gz", "second.geojson.gz"]


def test_a_failed_save_leaves_the_old_file(tmp_path):
    path, _ = one_square(tmp_path)
    before = path.read_bytes()
    speck = outlines([county(box(-117, 43, -116.9999999, 43.0000001))])
    with pytest.raises(ValueError, match="outlines.geojson.gz.*16001"):
        save_outlines(speck, path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == [path.name]


# A spike whose two sides end up on top of each other at 5 decimals.
SPIKE = Polygon(
    [(0, 0), (1, 0), (1, 1), (0.500004, 1), (0.500001, 2), (0.499996, 1), (0, 1)]
)
# A notch that closes at 5 decimals, so the ring touches itself and cuts off a hole.
NOTCH = Polygon(
    [(0, 0), (1, 0), (1, 1), (0.500004, 1), (0.7, 0.5), (0.3, 0.5), (0.499996, 1), (0, 1)]
)


@pytest.mark.parametrize("shape", [SPIKE, NOTCH], ids=["spike", "notch"])
def test_a_shape_that_rounding_would_break_is_still_right(tmp_path, shape):
    assert shape.is_valid
    path = saved(tmp_path, outlines([county(shape)]))
    # The file itself is sound, for readers that do not repair shapes.
    assert shapely.geometry.shape(document(path)["features"][0]["geometry"]).is_valid
    (loaded,) = load_outlines(path)
    assert loaded.shape.is_valid
    assert loaded.shape.geom_type in ("Polygon", "MultiPolygon")
    assert loaded.shape.area == pytest.approx(shape.area, abs=1e-4)
    index = OutlineIndex([loaded])
    assert index.at(0.2, 0.5) == loaded
    assert (index.at(0.6, 0.5) is None) == (shape is NOTCH)


# A square with a hole that all but reaches its edge, filled by a city.
CITY = box(0.2, 0.000002, 0.8, 0.200002)
AROUND = box(0, 0, 1, 1).difference(CITY)
# A square with a hole, and in the hole an island that all but reaches the shore.
ISLAND = box(0.200003, 0.3, 0.600003, 0.7)
LAKE_AND_ISLAND = MultiPolygon([box(0, 0, 1, 1).difference(box(0.2, 0.2, 0.8, 0.8)), ISLAND])


def rounded(shape):
    return shapely.transform(shape, lambda points: points.round(5))


def through_save(tmp_path, shape):
    """The shape as `save_outlines` writes it."""
    path = saved(tmp_path, outlines([county(shape)]))
    assert shapely.geometry.shape(document(path)["features"][0]["geometry"]).is_valid
    (loaded,) = load_outlines(path)
    return loaded


def through_load(tmp_path, shape):
    """A shape that is already rounded, and so invalid, as `load_outlines` reads it."""
    assert not rounded(shape).is_valid
    path, content = one_square(tmp_path)
    content["features"][0]["geometry"] = shapely.geometry.mapping(rounded(shape))
    write_document(path, content)
    (loaded,) = load_outlines(path)
    return loaded


@pytest.mark.parametrize("read", [through_save, through_load])
def test_a_repair_keeps_a_hole(tmp_path, read):
    loaded = read(tmp_path, AROUND)
    assert loaded.shape.is_valid
    assert loaded.shape.area == pytest.approx(0.88, abs=1e-4)
    (city,) = outlines([county(CITY, "16999", "City")])
    index = OutlineIndex([loaded, city])
    assert index.at(0.1, 0.5).fips == "16999"
    assert index.at(0.5, 0.5).fips == "16001"


@pytest.mark.parametrize("read", [through_save, through_load])
def test_a_repair_keeps_an_island(tmp_path, read):
    loaded = read(tmp_path, LAKE_AND_ISLAND)
    assert loaded.shape.is_valid
    assert loaded.shape.area == pytest.approx(0.80, abs=1e-4)
    index = OutlineIndex([loaded])
    assert index.at(0.5, 0.4) == loaded  # on the island
    assert index.at(0.5, 0.7) is None  # in the water
    assert index.at(0.5, 0.1) == loaded  # on the shore


def test_an_invalid_shape_in_a_file_is_repaired(tmp_path):
    path, content = one_square(tmp_path)
    bowtie = [[[0, 0], [1, 1], [1, 0], [0, 1], [0, 0]]]
    content["features"][0]["geometry"] = {"type": "Polygon", "coordinates": bowtie}
    write_document(path, content)
    (loaded,) = load_outlines(path)
    assert loaded.shape.is_valid and len(loaded.shape.geoms) == 2
    assert loaded.shape.area == pytest.approx(0.5)


def _edit(change):
    def damage(path, content):
        change(content)
        write_document(path, content)

    return damage


def _geometry(value):
    return _edit(lambda content: content["features"][0].update(geometry=value))


def _ring(*points):
    return _geometry({"type": "Polygon", "coordinates": [list(points)]})


DAMAGE = {
    "not gzip": (lambda path, _: path.write_bytes(b"{}"), "gzip"),
    "truncated": (lambda path, _: path.write_bytes(path.read_bytes()[:-20]), "gzip"),
    "bad deflate": (
        lambda path, _: path.write_bytes(path.read_bytes()[:10] + b"\xff" * 30),
        "gzip",
    ),
    "bad JSON": (lambda path, _: path.write_bytes(gzip.compress(b'{"type":')), "JSON"),
    "not UTF-8": (lambda path, _: path.write_bytes(gzip.compress(b'"\xff"')), "JSON"),
    "a list": (lambda path, _: write_document(path, []), "FeatureCollection"),
    "wrong type": (_edit(lambda c: c.update(type="Feature")), "FeatureCollection"),
    "no features": (_edit(lambda c: c.pop("features")), "FeatureCollection"),
    "feature not an object": (_edit(lambda c: c.update(features=[1])), "feature 0"),
    "no properties": (_edit(lambda c: c["features"][0].pop("properties")), "properties"),
    "missing property": (
        _edit(lambda c: c["features"][0]["properties"].pop("cq_zone")),
        "cq_zone",
    ),
    "wrong property type": (
        _edit(lambda c: c["features"][0]["properties"].update(itu_zone="6")),
        "itu_zone",
    ),
    "repeated key": (_edit(lambda c: c["features"].extend(c["features"])), "16001.*twice"),
    "no geometry": (_geometry(None), "geometry"),
    "a point": (_geometry({"type": "Point", "coordinates": [0, 0]}), "geometry"),
    "no coordinates": (_geometry({"type": "Polygon"}), "geometry"),
    "empty": (_geometry({"type": "Polygon", "coordinates": []}), "geometry"),
    "two points": (_ring([0, 0], [1, 1]), "geometry"),
    "words": (_ring(["a", "b"], ["c", "d"], ["e", "f"], ["a", "b"]), "geometry"),
    "not finite": (_ring([0, 0], [1, 0], [1, float("nan")], [0, 0]), "geometry"),
    "no area": (_ring([0, 0], [1, 1], [2, 2], [0, 0]), "geometry"),
}


@pytest.mark.parametrize(("damage", "message"), DAMAGE.values(), ids=DAMAGE)
def test_a_damaged_file_is_refused(tmp_path, damage, message):
    path, content = one_square(tmp_path)
    damage(path, content)
    with pytest.raises(ValueError, match=f"outlines.geojson.gz.*{message}"):
        load_outlines(path)


def test_a_missing_file_is_not_called_damaged(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_outlines(tmp_path / "nothing.geojson.gz")


# --- finding the county at a point -------------------------------------------------------


def test_a_city_in_a_hole_of_the_county_around_it():
    city = box(-77.4, 38.8, -77.2, 38.9)
    around = box(-78, 38, -77, 39).difference(city)
    index = OutlineIndex(
        outlines([
            county(around, "51059", "Fairfax", "VA"),
            county(city, "51600", "Fairfax", "VA"),
        ])
    )
    assert index.at(38.85, -77.3).fips == "51600"
    assert index.at(38.5, -77.3).fips == "51059"
    assert index.at(38.8, -77.3).fips == "51059"  # on the edge they share: the lower fips


def test_a_point_in_no_county_gives_none():
    index = OutlineIndex(outlines([county(box(-117, 43, -116, 44))]))
    assert index.at(43.5, -115) is None
    assert index.at(-116.5, 43.5) is None  # latitude comes first
    assert index.at(float("nan"), float("nan")) is None
    assert OutlineIndex([]).at(43.5, -116.5) is None


@pytest.mark.parametrize("order", [1, -1])
def test_a_point_on_a_shared_edge_gets_the_lowest_fips(order):
    made = outlines([
        county(box(-117, 43, -116, 44), "16001"),
        county(box(-116, 43, -115, 44), "16027", "Canyon"),
    ])[::order]
    assert OutlineIndex(made).at(43.5, -116).fips == "16001"
    assert OutlineIndex(made).at(43.5, -115.5).fips == "16027"


def test_a_point_on_an_itu_line_gets_the_eastern_piece(tmp_path):
    slanted = Polygon([(-111, 45), (-109, 45.3), (-109.2, 46), (-111, 46.2)])
    made = load_outlines(
        saved(tmp_path, outlines([county(slanted, "30067", "Park", "MT")]))
    )
    for index in (OutlineIndex(made), OutlineIndex(made[::-1])):
        assert index.at(45.5, -110).itu_zone == itu_zone("MT", -110) == 7
        assert index.at(45.5, -110.00001).itu_zone == 6
    assert all(o.shape.intersects(Point(-110, 45.5)) for o in made)
