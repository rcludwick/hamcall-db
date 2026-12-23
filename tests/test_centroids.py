"""Tests for the shipped grid table, ``hamcall_db/data/grids.json.gz``.

They check its shape, its coverage, and a spread of well-known places. The expected grids
were verified independently, from each city's published coordinates.
"""

from __future__ import annotations

import gzip
import json
import re
from importlib import resources

import pytest

from hamcall_db.geocode import SOURCE_POSTAL_COUNTRY, LookupGeocoder, norm_place
from hamcall_db.models import Record

US_STATES = set(
    "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
    "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR GU VI AS MP".split()
)
CANADIAN_PROVINCES = set("ON QC BC AB MB SK NS NB NL PE NT YT NU".split())
AUSTRALIAN_STATES = set("NSW VIC QLD WA SA TAS ACT NT".split())
BRAZILIAN_STATES = set(
    "AC AL AP AM BA CE DF ES GO MA MT MS MG PA PB PR PE PI RJ RN RS RO RR SC SP SE TO".split()
)


@pytest.fixture(scope="module")
def table() -> dict:
    data = resources.files("hamcall_db.data").joinpath("grids.json.gz").read_bytes()
    return json.loads(gzip.decompress(data))


def test_every_source_country_has_a_table(table: dict) -> None:
    countries = {country.upper() for country in SOURCE_POSTAL_COUNTRY.values()}
    assert set(table["postal"]) == set(table["town"]) == countries


def test_every_grid_is_four_characters(table: dict) -> None:
    grids = {g for codes in table["postal"].values() for g in codes.values()}
    grids |= {g for s in table["town"].values() for towns in s.values() for g in towns.values()}
    assert all(re.fullmatch(r"[A-R]{2}[0-9]{2}", g) for g in grids)


def test_town_keys_are_normalized(table: dict) -> None:
    for states in table["town"].values():
        for state, towns in states.items():
            assert norm_place(state) == state
            assert all(name and norm_place(name) == name for name in towns)


def test_postal_coverage(table: dict) -> None:
    sizes = {country: len(codes) for country, codes in table["postal"].items()}
    assert sizes["UNITED STATES"] > 41_000
    assert sizes["CANADA"] > 1_600
    assert sizes["AUSTRALIA"] > 3_000
    assert sizes["GERMANY"] > 10_000
    assert sizes["NORWAY"] > 5_000


def test_every_state_has_towns(table: dict) -> None:
    from hamcall_db.sources.enacom import PROVINCES

    town = table["town"]
    assert set(town["UNITED STATES"]) >= US_STATES
    assert set(town["CANADA"]) == CANADIAN_PROVINCES | {""}
    assert set(town["AUSTRALIA"]) == AUSTRALIAN_STATES | {""}
    assert set(town["BRAZIL"]) == BRAZILIAN_STATES | {""}
    assert set(town["ARGENTINA"]) == {norm_place(p) for p in PROVINCES.values()} | {""}


# --- end-to-end grid resolution ------------------------------------------------

# (country, postal_code, expected 4-char grid). Grids independently verified.
_POSTAL_CASES = [
    ("United States", "90001", "DM03"),  # Los Angeles, CA (33.97 N)
    ("United States", "60601", "EN61"),  # Chicago, IL
    ("United States", "33101", "EL95"),  # Miami, FL
    ("United States", "98101", "CN87"),  # Seattle, WA
    ("Canada", "M5H", "FN03"),  # Toronto, ON
    ("Canada", "T2R", "DO21"),  # Calgary, AB
    ("Australia", "3000", "QF22"),  # Melbourne, VIC
    ("Australia", "6000", "OF78"),  # Perth, WA
]


@pytest.mark.parametrize(("country", "postal", "expected"), _POSTAL_CASES)
def test_postal_entries_resolve_to_expected_grid(country: str, postal: str, expected: str) -> None:
    geo = LookupGeocoder()
    rec = Record(callsign="TEST", postal_code=postal, country=country)
    assert geo(rec) == expected


# (country, state, city, expected grid). Grids independently verified.
_CITY_CASES = [
    ("United States", "TX", "Houston", "EL29"),
    ("United States", "CO", "Denver", "DM79"),
    ("United States", "GA", "Atlanta", "EM73"),
    ("Canada", "BC", "Vancouver", "CN89"),
    ("Canada", "MB", "Winnipeg", "EN19"),
    ("Australia", "QLD", "Brisbane", "QG62"),
    ("Australia", "SA", "Adelaide", "PF95"),
    ("Australia", "NT", "Darwin", "PH57"),
]


@pytest.mark.parametrize(("country", "state", "city", "expected"), _CITY_CASES)
def test_city_entries_resolve_to_expected_grid(
    country: str, state: str, city: str, expected: str
) -> None:
    geo = LookupGeocoder()
    rec = Record(callsign="TEST", city=city, state=state, country=country)
    assert geo(rec) == expected
