"""Tests for matching POTA parks to PAD-US boundaries by name, state and nearness.

Every case is a handful of hand-built parks and units, so there is no geometry and no I/O.
The grids are chosen to exercise the rules, not to be the parks' true coverage.
"""

from __future__ import annotations

import pytest

from hamcall_db.geocode import latlon_to_grid
from hamcall_db.sources.padus_match import (
    PadusUnit,
    ParkMatch,
    UnitCounty,
    adjacent,
    match_parks,
)
from hamcall_db.sources.pota import ParkRecord

# A point in DN13, used by every park that does not care where it is.
_LAT, _LON = 43.7, -116.3


def _park(
    name: str | None,
    location_desc: str | None = "US-ID",
    lat: float | None = _LAT,
    lon: float | None = _LON,
    reference: str = "US-4474",
) -> ParkRecord:
    return ParkRecord(reference, name=name, location_desc=location_desc, lat=lat, lon=lon)


def _unit(
    unit_nm: str | None,
    *grids: str,
    state: str = "ID",
    loc_nm: str | None = None,
    easement: bool = False,
    counties: tuple[UnitCounty, ...] = (),
) -> PadusUnit:
    return PadusUnit(
        unit_nm, loc_nm, state, frozenset(grids), easement=easement, counties=counties
    )


def _match(park: ParkRecord, units: list[PadusUnit], *near: int) -> ParkMatch | None:
    return match_parks([park], units, {park.reference: set(near)}).get(park.reference)


def test_full_name_match_is_high() -> None:
    park = _park("Boise National Forest")
    units = [_unit("Boise NF", "DN24", "DN13", "DN23", "DN14")]
    assert match_parks([park], units, {}) == {
        "US-4474": ParkMatch(("DN13", "DN14", "DN23", "DN24"), "high")
    }


@pytest.mark.parametrize(
    ("park_name", "unit_name"),
    [
        ("Mount St. Helens National Monument", "Mt St Helens National Monument"),
        ("Ft. O'Brien State Historic Site", "Fort OBrien State Historic Site"),
        ("Snake WSR", "Snake Wild & Scenic River"),
        ("Farragut SP", "Farragut State Park"),
        ("Deer Flat NWR", "Deer Flat National Wildlife Refuge"),
    ],
)
def test_abbreviations_and_punctuation_are_the_same_name(park_name: str, unit_name: str) -> None:
    assert _match(_park(park_name), [_unit(unit_name, "DN13")], 0) == ParkMatch(("DN13",), "high")


def test_same_name_in_another_state_is_ignored() -> None:
    park = _park("Boise National Forest")
    units = [_unit("Boise National Forest", "DN13", state="OR")]
    assert _match(park, units, 0) is None


def test_park_in_several_states_takes_pieces_from_each_and_no_other() -> None:
    park = _park("Caribou National Forest", "US-ID, US-MT,US-WY")
    units = [
        _unit("Caribou National Forest", "DN13", state="ID"),
        _unit("Caribou National Forest", "DN45", state="MT"),
        _unit("Caribou National Forest", "DN53", state="WY"),
        _unit("Caribou National Forest", "DM79", state="CO"),
    ]
    assert _match(park, units) == ParkMatch(("DN13", "DN45", "DN53"), "high")


def test_plain_name_takes_only_nearby_pieces() -> None:
    park = _park("Riverside Park", "US-TX", lat=30.5, lon=-97.5)
    units = [
        _unit("Riverside Park", "EM10", state="TX"),
        _unit("Riverside Park", "EM12", state="TX"),
    ]
    assert _match(park, units, 0) == ParkMatch(("EM10",), "high")
    # Bordering the point's grid is not enough for a plain name.
    assert _match(park, units) is None


def test_far_full_name_match_is_dropped() -> None:
    park = _park("Boise National Forest")
    assert _match(park, [_unit("Boise National Forest", "DN53")]) is None


def test_full_name_match_without_near_piece_kept_if_grid_borders_point() -> None:
    park = _park("Boise National Forest")
    units = [_unit("Boise National Forest", "DN24"), _unit("Boise National Forest", "DN53")]
    assert _match(park, units) == ParkMatch(("DN24", "DN53"), "high")


def test_easement_counts_only_near_the_point() -> None:
    # PAD-US names an easement after the refuge that runs it, however far away it lies.
    park = _park("Deer Flat National Wildlife Refuge")
    units = [
        _unit("Deer Flat National Wildlife Refuge", "DN13"),
        _unit("Deer Flat National Wildlife Refuge", "DN14", easement=True),
        _unit("Deer Flat National Wildlife Refuge", "DN37", easement=True),
        _unit("Easement", "DN38", loc_nm="Deer Flat NWR", easement=True),
    ]
    assert _match(park, units, 0, 1) == ParkMatch(("DN13", "DN14"), "high")


def test_far_easement_does_not_place_a_match_beside_the_point() -> None:
    park = _park("Boise National Forest")
    units = [
        _unit("Boise National Forest", "DN14", easement=True),
        _unit("Boise National Forest", "DN53"),
    ]
    assert _match(park, units) is None
    assert _match(park, units, 0) == ParkMatch(("DN14", "DN53"), "high")


def test_far_easement_does_not_hide_a_weaker_near_match() -> None:
    park = _park("Leidy Lake State Game Land")
    units = [
        _unit("Leidy Lake State Game Land", "DN14", easement=True),
        _unit("Leidy Lake State Game Area", "DN13"),
    ]
    assert _match(park, units, 1) == ParkMatch(("DN13",), "medium")


def test_second_place_with_the_same_name_is_left_out() -> None:
    park = _park("West Lake State Wildlife Area")
    units = [
        _unit("West Lake State Wildlife Area", "DN13", "DN14"),
        _unit("West Lake State Wildlife Area", "DN37"),
    ]
    assert _match(park, units, 0) == ParkMatch(("DN13", "DN14"), "high")


def test_stray_part_of_a_nearby_piece_is_left_out() -> None:
    park = _park("Leidy Lake State Game Land")
    units = [_unit("Leidy Lake State Game Area", "DN13", "DN15")]
    assert _match(park, units, 0) == ParkMatch(("DN13",), "medium")


def test_grids_joined_through_the_point_do_not_gain_the_point_grid() -> None:
    park = _park("West Lake State Wildlife Area")
    units = [_unit("West Lake State Wildlife Area", "DN03", "DN23", "DN43")]
    assert _match(park, units) == ParkMatch(("DN03", "DN23"), "high")


def test_no_match_when_no_grid_joins_the_point() -> None:
    park = _park("West Lake State Wildlife Area")
    assert _match(park, [_unit("West Lake State Wildlife Area", "DN37")], 0) is None


@pytest.mark.parametrize("name", ["Boise National Forest", "Deer Flat NWR"])
def test_national_park_keeps_scattered_grids(name: str) -> None:
    units = [_unit(name, "DN13"), _unit(name, "DN37")]
    assert _match(_park(name), units, 0) == ParkMatch(("DN13", "DN37"), "high")


def test_distinctive_part_match_is_medium() -> None:
    park = _park("Leidy Lake State Game Land")
    units = [_unit("Leidy Lake State Game Area", "DN13")]
    assert _match(park, units, 0) == ParkMatch(("DN13",), "medium")
    assert _match(park, units) is None


def test_high_match_leaves_distinctive_part_matches_out() -> None:
    park = _park("Leidy Lake State Game Land")
    units = [
        _unit("Leidy Lake State Game Land", "DN13"),
        _unit("Leidy Lake State Game Area", "DN14"),
    ]
    assert _match(park, units, 0, 1) == ParkMatch(("DN13",), "high")


def test_kind_clash_is_not_a_match() -> None:
    park = _park("Dans Mountain State Park")
    units = [_unit("Dans Mountain WMA", "DN13")]
    assert match_parks([park], units, {park.reference: {0}}) == {}


def test_kind_is_judged_on_the_name_that_matched() -> None:
    park = _park("Dans Mountain State Park")
    units = [_unit("Green Ridge State Park", "DN13", loc_nm="Dans Mountain WMA")]
    assert _match(park, units, 0) is None


def test_boundary_without_a_kind_matches() -> None:
    park = _park("Bridgeport State Wildlife Area")
    assert _match(park, [_unit("Bridgeport", "DN13")], 0) == ParkMatch(("DN13",), "medium")


def test_generic_name_never_matches() -> None:
    park = _park("Delta BLM Wild and Scenic River")
    assert _match(park, [_unit("BLM Wild and Scenic River", "DN13")], 0) is None
    # With nothing distinctive in the park's name, even the same name is no match.
    generic = _park("BLM Wild and Scenic River")
    assert _match(generic, [_unit("BLM Wild and Scenic River", "DN13")], 0) is None


@pytest.mark.parametrize("name", ["Oregon National Historic Trail", "Snake Wild and Scenic River"])
def test_trail_with_gaps_is_dropped(name: str) -> None:
    park = _park(name)
    assert _match(park, [_unit(name, "DN13", "DN33")], 0) is None
    # The point's grid can be the piece that joins the others up.
    assert _match(park, [_unit(name, "DN03", "DN23")], 0) == ParkMatch(("DN03", "DN23"), "high")
    # And it can be the piece that stands alone.
    assert _match(park, [_unit(name, "DN33", "DN43")], 0) is None


def test_refuge_of_scattered_islands_is_kept() -> None:
    name = "Alaska Maritime National Wildlife Refuge"
    park = _park(name, "US-AK", lat=59.6, lon=-151.5)
    units = [_unit(name, "BO49", state="AK"), _unit(name, "AO91", "RO72", state="AK")]
    assert _match(park, units, 0) == ParkMatch(("AO91", "BO49", "RO72"), "high")


def test_loc_nm_also_matches() -> None:
    park = _park("Eagle Island State Park")
    units = [_unit("State Lands", "DN13", loc_nm="Eagle Island State Park")]
    assert _match(park, units) == ParkMatch(("DN13",), "high")


@pytest.mark.parametrize(
    "park",
    [
        _park(None),
        _park(""),
        _park("Boise National Forest", None),
        _park("Boise National Forest", ""),
        _park("Boise National Forest", lat=None),
        _park("Boise National Forest", lon=None),
        _park("Boise National Forest", lat=float("nan")),
    ],
)
def test_missing_name_point_or_state_is_skipped(park: ParkRecord) -> None:
    assert match_parks([park], [_unit("Boise National Forest", "DN13")], {"US-4474": {0}}) == {}


def test_match_without_any_grid_is_left_out() -> None:
    assert _match(_park("Boise National Forest"), [_unit("Boise National Forest")], 0) is None


def test_adjacent_across_a_field_boundary() -> None:
    assert adjacent("DN90", "EN00")
    assert adjacent("DM09", "DN00")
    assert adjacent("DN13", "DN13")
    assert adjacent("DN13", "DN24")
    assert not adjacent("DN13", "DN33")
    assert not adjacent("DN13", "DN15")


def test_adjacent_across_the_antimeridian() -> None:
    assert adjacent(latlon_to_grid(52.5, 179.0), latlon_to_grid(52.5, -179.0))


def _county(fips: str, *grids: str, area: float = 1.0, deep: bool = True) -> UnitCounty:
    return UnitCounty(fips, frozenset(grids), area, deep)


def test_a_county_counts_when_any_piece_is_deep_in_it() -> None:
    park = _park("Farragut State Park")
    units = [
        _unit("Farragut State Park", "DN13", counties=(
            _county("16055", "DN13"), _county("16017", "DN13", area=9e9, deep=False),
        )),
        _unit("Farragut State Park", "DN13", "DN14", counties=(
            _county("16055", "DN13", deep=False), _county("16021", "DN14"),
        )),
    ]
    match = _match(park, units, 0, 1)
    assert match == ParkMatch(("DN13", "DN14"), "high", ("16021", "16055"))


def test_a_park_deep_in_no_county_gets_the_one_with_most_of_it() -> None:
    # 16017 has the largest single piece, but 16055 has more in all.
    park = _park("Farragut State Park")
    shallow = [(("16055", 30), ("16017", 50)), (("16055", 40), ("16017", 10))]
    units = [
        _unit("Farragut State Park", "DN13", counties=tuple(
            _county(fips, "DN13", area=area, deep=False) for fips, area in piece
        ))
        for piece in shallow
    ]
    assert _match(park, units, 0, 1).counties == ("16055",)


def test_an_equal_split_goes_to_the_lower_county_code() -> None:
    counties = tuple(_county(fips, "DN13", deep=False) for fips in ("16055", "16017"))
    units = [_unit("Farragut State Park", "DN13", counties=counties)]
    assert _match(_park("Farragut State Park"), units, 0).counties == ("16017",)


@pytest.mark.parametrize("far_is_deep", [True, False])
def test_a_county_in_a_grid_the_park_did_not_keep_is_left_out(far_is_deep: bool) -> None:
    # DN17 isn't joined to the park's own grid, so it is another place with the same name.
    park = _park("Rocky Point State Park")
    units = [
        _unit("Rocky Point State Park", "DN13", counties=(_county("16001", "DN13", deep=False),)),
        _unit("Rocky Point State Park", "DN17", counties=(
            _county("16079", "DN17", area=9e9, deep=far_is_deep),
        )),
    ]
    assert _match(park, units, 0) == ParkMatch(("DN13",), "high", ("16001",))


def test_a_park_whose_pieces_have_no_county_gets_none() -> None:
    match = _match(_park("Farragut State Park"), [_unit("Farragut State Park", "DN13")], 0)
    assert match == ParkMatch(("DN13",), "high", ())
