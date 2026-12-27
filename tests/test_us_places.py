import csv
from pathlib import Path

import pytest

from hamcall_db.us_places import (
    COUNTY_NAMES_PATH,
    RETIRED_TQSL_COUNTIES,
    STATES,
    TqslState,
    cq_zone,
    dxcc,
    itu_line,
    itu_zone,
    load_tqsl,
    read_tqsl_config,
    tqsl_county,
)


def exceptions() -> list[dict[str, str]]:
    with Path(COUNTY_NAMES_PATH).open(encoding="utf-8", newline="") as file:
        return list(csv.DictReader(file))


def state_of(fips: str) -> str:
    codes = {
        "01": "AL", "02": "AK", "05": "AR", "12": "FL", "13": "GA", "17": "IL", "18": "IN",
        "19": "IA", "22": "LA", "24": "MD", "26": "MI", "27": "MN", "28": "MS", "29": "MO",
        "35": "NM", "36": "NY", "38": "ND", "47": "TN", "48": "TX", "51": "VA", "55": "WI",
    }
    return codes[fips[:2]]


def test_states_are_the_fifty_and_dc():
    assert len(STATES) == 51
    assert {"DC", "AK", "HI", "WY"} <= STATES
    assert "PR" not in STATES


@pytest.mark.parametrize("state,entity", [("AK", 6), ("HI", 110), ("WA", 291), ("DC", 291)])
def test_dxcc(state, entity):
    assert dxcc(state) == entity


@pytest.mark.parametrize("state,zone", [("WA", 3), ("MT", 4), ("NY", 5), ("AK", 1), ("HI", 31)])
def test_cq_zone(state, zone):
    assert cq_zone(state) == zone


@pytest.mark.parametrize("state,lon,zone", [
    ("ID", -116, 6), ("MT", -110.1, 6), ("MT", -109.9, 7), ("WY", -110.5, 6), ("WY", -105, 7),
    ("AZ", -112, 6), ("UT", -109.5, 7), ("MI", -90.2, 7), ("MI", -84, 8), ("MN", -89.6, 7),
    ("LA", -90.0, 8), ("AK", -150, 1), ("AK", -134, 2), ("AK", 173, 1), ("HI", -157, 61),
])
def test_itu_zone(state, lon, zone):
    assert itu_zone(state, lon) == zone


def test_itu_line():
    assert itu_line("AK") == (-141.0, 1, 2)
    assert itu_line("MT") == (-110.0, 6, 7)
    assert itu_line("LA") == (-90.0, 7, 8)
    assert itu_line("MN") is None


@pytest.mark.parametrize("function", [dxcc, cq_zone, itu_line, lambda s: itu_zone(s, -100)])
def test_unknown_state(function):
    with pytest.raises(KeyError):
        function("PR")


def test_every_zone_is_one_tqsl_allows():
    for state, tqsl in load_tqsl().items():
        line = itu_line(state)
        lons = [line[0] - 1, line[0] + 1] if line else [-100.0]
        ours = {(itu_zone(state, lon), cq_zone(state)) for lon in lons}
        assert ours == tqsl.zones, state


@pytest.mark.parametrize("fips,name,tqsl", [
    ("16001", "Ada", "Ada"), ("18141", "St. Joseph", "St Joseph"),
    ("26149", "St. Joseph", "Saint Joseph"), ("51600", "Fairfax", "Fairfax City"),
    ("51059", "Fairfax", "Fairfax"), ("24510", "Baltimore", "Baltimore City"),
    ("29510", "St. Louis", "Saint Louis City"), ("35013", "Doña Ana", "Dona Ana"),
    ("02063", "Chugach", "Valdez Cordova"), ("02158", "Kusilvak", "Wade Hampton"),
    ("11001", "District of Columbia", None),
])
def test_tqsl_county(fips, name, tqsl):
    assert tqsl_county(fips, name) == tqsl


def test_every_exception_is_a_tqsl_name():
    tqsl = load_tqsl()
    rows = exceptions()
    for row in rows:
        assert row["tqsl_county"] in tqsl[state_of(row["county_fips"])].counties, row
    assert [row["county_fips"] for row in rows] == sorted({row["county_fips"] for row in rows})


def test_retired_counties_are_tqsl_names():
    tqsl = load_tqsl()
    assert ("SD", "Shannon") in RETIRED_TQSL_COUNTIES
    for state, name in RETIRED_TQSL_COUNTIES:
        assert name in tqsl[state].counties, (state, name)
    used = {(state_of(row["county_fips"]), row["tqsl_county"]) for row in exceptions()}
    assert not used & RETIRED_TQSL_COUNTIES


def test_read_tqsl_config(tmp_path):
    path = tmp_path / "config.xml"
    path.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<tqslconfig majorversion="11" minorversion="34">
  <locfields>
    <field Id="US_COUNTY" dependsOn="US_STATE">
      <enums dependency="AK"><enum value="Nome">Nome Census Area</enum></enums>
      <enums dependency="MT">
        <enum value="Park">Park County</enum>
        <enum value="Hill">Hill County</enum>
      </enums>
    </field>
    <field Id="US_STATE" dependsOn="DXCC">
      <enums dependency="291">
        <enum value="MT" zonemap="06:04,07:04">Montana</enum>
        <enum value="DC" zonemap="08:05">District of Columbia</enum>
      </enums>
      <enums dependency="6"><enum value="AK" zonemap="01:01,02:01">Alaska</enum></enums>
    </field>
    <field Id="CA_PROVINCE">
      <enums dependency="1"><enum value="BC" zonemap="02:03">British Columbia</enum></enums>
    </field>
  </locfields>
</tqslconfig>
""",
        encoding="utf-8",
    )
    assert read_tqsl_config(path) == {
        "MT": TqslState(291, frozenset({(6, 4), (7, 4)}), frozenset({"Park", "Hill"})),
        "DC": TqslState(291, frozenset({(8, 5)}), frozenset()),
        "AK": TqslState(6, frozenset({(1, 1), (2, 1)}), frozenset({"Nome"})),
    }
