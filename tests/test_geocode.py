"""Tests for the offline grid geocoder (au-76be).

Covers the deterministic Maidenhead core plus the postal/city lookup geocoder that
fills the merge() `geocode` hook. No network: all lookups come from the checked-in
table under hamcall_db/data/.
"""

from __future__ import annotations

import pytest

from hamcall_db.geocode import LookupGeocoder, latlon_to_grid, norm_place
from hamcall_db.models import Record

# --- latlon_to_grid: deterministic Maidenhead core -----------------------------


@pytest.mark.parametrize(
    ("lat", "lon", "expected"),
    [
        (41.7, -72.7, "FN31"),  # Newington, CT (ARRL HQ region)
        (-33.9, 151.2, "QF56"),  # Sydney, AU (southern + eastern hemisphere)
        (0.0, 0.0, "JJ00"),  # origin
        (51.5, -0.1, "IO91"),  # London
        (-34.6, -58.4, "GF05"),  # Buenos Aires (both negative)
    ],
)
def test_latlon_to_grid_known_references(lat: float, lon: float, expected: str) -> None:
    assert latlon_to_grid(lat, lon) == expected


def test_latlon_to_grid_is_always_four_chars() -> None:
    for lat in (-89.0, -33.9, 0.0, 41.7, 89.0):
        for lon in (-179.0, -72.7, 0.0, 151.2, 179.0):
            grid = latlon_to_grid(lat, lon)
            assert len(grid) == 4, (lat, lon, grid)


def test_latlon_to_grid_field_is_uppercase_square_is_digits() -> None:
    grid = latlon_to_grid(41.7, -72.7)
    assert grid[:2].isalpha() and grid[:2].isupper()
    assert grid[2:].isdigit()


def test_latlon_to_grid_clamps_extremes() -> None:
    # Poles / antimeridian must not overflow into a 3rd field letter.
    assert len(latlon_to_grid(90.0, 180.0)) == 4
    assert len(latlon_to_grid(-90.0, -180.0)) == 4


# --- LookupGeocoder: postal -> city -> None priority ---------------------------


def test_geocoder_uses_postcode_first() -> None:
    geo = LookupGeocoder()
    # 06111 (Newington, CT) is in the table -> FN31.
    rec = Record(callsign="W1AW", postal_code="06111", country="United States")
    assert geo(rec) == "FN31"


def test_geocoder_falls_back_to_town() -> None:
    geo = LookupGeocoder()
    rec = Record(
        callsign="VK2ABC",
        city="Sydney",
        state="NSW",
        country="Australia",
        postal_code=None,
    )
    assert geo(rec) == "QF56"


def test_geocoder_returns_none_when_unknown() -> None:
    geo = LookupGeocoder()
    rec = Record(callsign="X0XXX", city="Nowhere", country="Atlantis")
    assert geo(rec) is None


def test_geocoder_returns_four_char_grid() -> None:
    geo = LookupGeocoder()
    rec = Record(callsign="W1AW", postal_code="06111", country="United States")
    grid = geo(rec)
    assert grid is not None and len(grid) == 4


def test_geocoder_postal_lookup_is_country_scoped() -> None:
    # A postal code present only for a different country must not match.
    geo = LookupGeocoder()
    rec = Record(callsign="W1AW", postal_code="06111", country="Australia")
    # No AU postal 06111; should fall through (no city given) -> None.
    assert geo(rec) is None


# --- integration through merge() -----------------------------------------------


def test_merge_with_lookup_geocoder_fills_grid() -> None:
    from hamcall_db.merge import merge

    fcc = [Record(callsign="W1AW", postal_code="06111", country="United States", source="fcc")]
    out = list(merge([fcc], geocode=LookupGeocoder()))
    assert out[0].grid == "FN31"


def test_merge_with_lookup_geocoder_does_not_override_existing_grid() -> None:
    from hamcall_db.merge import merge

    fcc = [
        Record(
            callsign="W1AW",
            postal_code="06111",
            country="United States",
            grid="AA00",
            source="fcc",
        )
    ]
    out = list(merge([fcc], geocode=LookupGeocoder()))
    assert out[0].grid == "AA00"


# --- postal country comes from the source, not the callsign's DXCC entity ------


def test_geocoder_uses_source_country_when_country_unset() -> None:
    # merge() geocodes before cty.dat enrichment, so country is still None here.
    geo = LookupGeocoder()
    assert geo(Record(callsign="W1AW", postal_code="06111", source="fcc")) == "FN31"
    assert geo(Record(callsign="VE3ZZZ", postal_code="K1A", source="ised")) == "FN25"
    assert geo(Record(callsign="VK2ZZZ", city="Sydney", state="NSW", source="acma")) == "QF56"


def test_geocoder_source_country_beats_callsign_entity() -> None:
    # A KH6 call ("Hawaii" in cty.dat) with an FCC address in Connecticut: the grid
    # follows the address. A Puerto Rico ZIP is a USPS ZIP in the US table.
    geo = LookupGeocoder()
    kh6 = Record(callsign="KH6ZZZ", postal_code="06111", country="Hawaii", source="fcc")
    kp4 = Record(callsign="KP4ZZZ", postal_code="00901", country="Puerto Rico", source="fcc")
    assert geo(kh6) == "FN31"
    assert geo(kp4) == "FK68"


def test_geocoder_unknown_source_falls_back_to_record_country() -> None:
    geo = LookupGeocoder()
    rec = Record(callsign="W1AW", postal_code="06111", country="United States", source="x")
    assert geo(rec) == "FN31"
    assert geo(Record(callsign="W1AW", postal_code="06111", source="x")) is None


# --- postal codes are reduced to the table's granularity -----------------------


@pytest.mark.parametrize(
    ("postal", "source", "expected"),
    [
        ("061111234", "fcc", "FN31"),  # FCC ships ZIP+4 run together
        ("06111-1234", "fcc", "FN31"),
        ("K1A 0B1", "ised", "FN25"),  # full Canadian code -> FSA "K1A"
        ("k1a0b1", "ised", "FN25"),
    ],
)
def test_geocoder_reduces_postal_to_table_key(postal: str, source: str, expected: str) -> None:
    geo = LookupGeocoder()
    assert geo(Record(callsign="X", postal_code=postal, source=source)) == expected


# --- place names ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Łódź", "LODZ"),
        ("Białystok", "BIALYSTOK"),
        ("  Saint-Jean  sur Richelieu ", "SAINT JEAN SUR RICHELIEU"),
        ("St. John's", "ST JOHN S"),
        ("São Paulo", "SAO PAULO"),
        ("Москва", ""),
        ("", ""),
        (None, ""),
    ],
)
def test_norm_place(raw: str | None, expected: str) -> None:
    assert norm_place(raw) == expected


# --- the real table, by source -------------------------------------------------


@pytest.mark.parametrize(
    ("source", "city", "state", "postal", "expected"),
    [
        ("nkom", "Oslo", None, "0150", "JO59"),
        ("bnetza", "Berlin", None, "10115", "JO62"),
        ("uke", "Warszawa", None, None, "KO02"),
        ("uke", "Szczecin", None, None, "JO73"),
        ("anatel", "São Paulo", "SP", None, "GG66"),
        ("enacom", "Rosario", "Santa Fe", None, "FF97"),
        ("enacom", "Cordoba", "Córdoba", None, "FF78"),
    ],
)
def test_geocoder_resolves_each_source(
    source: str, city: str, state: str | None, postal: str | None, expected: str
) -> None:
    rec = Record(callsign="X", city=city, state=state, postal_code=postal, source=source)
    assert LookupGeocoder()(rec) == expected


@pytest.mark.parametrize("source", ["fcc", "nkom", "bnetza", "anatel", "enacom", "uke"])
def test_unknown_town_gives_none(source: str) -> None:
    assert LookupGeocoder()(Record(callsign="X", city="Nowhereatall", source=source)) is None


def test_ursec_has_no_table() -> None:
    assert LookupGeocoder()(Record(callsign="X", city="Montevideo", source="ursec")) is None


# --- Buenos Aires --------------------------------------------------------------

BA_CITY = "Ciudad Autónoma de Buenos Aires"


@pytest.mark.parametrize(
    ("city", "state"),
    [
        ("Caba", BA_CITY),
        ("CABA", "Buenos Aires"),
        ("Capital Federal", BA_CITY),
        ("Capital Federal", None),
        ("Ciudad Autonoma de Buenos Aires", BA_CITY),
        ("Ciudad Autonoma Buenos Aires", BA_CITY),
        ("Ciudad de Buenos Aires", None),
        ("Capital", BA_CITY),
        ("Buenos Aires", BA_CITY),
    ],
)
def test_names_for_the_city_of_buenos_aires(city: str, state: str | None) -> None:
    rec = Record(callsign="LU1ZZZ", city=city, state=state, source="enacom")
    assert LookupGeocoder()(rec) == "GF05"


def test_capital_of_another_province_is_not_buenos_aires() -> None:
    rec = Record(callsign="LU1ZZZ", city="Capital", state="Mendoza", source="enacom")
    assert LookupGeocoder()(rec) != "GF05"


def test_town_missing_from_its_state_is_not_taken_from_another() -> None:
    # The only Ciudad Evita in the city list is filed under Santa Fe (FF97).
    geo = LookupGeocoder()
    wrong = Record(callsign="LU1ZZZ", city="Ciudad Evita", state="Buenos Aires", source="enacom")
    right = Record(callsign="LU1ZZZ", city="Ciudad Evita", state="Santa Fe", source="enacom")
    assert geo(wrong) is None
    assert geo(right) == "FF97"


# --- lookup order, on a made-up table ------------------------------------------


def test_lookup_order_is_postcode_then_town(monkeypatch) -> None:
    table = {
        "postal": {"UNITED STATES": {"11111": "AA11"}},
        "town": {"UNITED STATES": {"TX": {"PARIS": "BB22"}, "": {"PARIS": "CC33"}}},
    }
    monkeypatch.setattr("hamcall_db.geocode._grid_table", lambda: table)
    geo = LookupGeocoder()

    def grid(postal: str | None, state: str | None) -> str | None:
        return geo(
            Record(callsign="X", city="Paris", state=state, postal_code=postal, source="fcc")
        )

    assert grid("11111", "TX") == "AA11"
    assert grid("99999", "tx") == "BB22"
    assert grid(None, "ME") is None
    assert grid(None, None) == "CC33"
