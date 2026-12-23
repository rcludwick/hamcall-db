"""Tests for the developer command that builds the grid table from GeoNames files.

``tests/fixtures/geonames/`` holds real rows from GeoNames' postcode files and its
cities500 list (CC BY 4.0). Each test zips them the way GeoNames does, in its own temp
folder, so nothing touches the network.
"""

from __future__ import annotations

import gzip
import json
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hamcall_db import build_grid_table as bgt

FIXTURES = Path(__file__).parent / "fixtures" / "geonames"


def _zip_fixtures(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for text in FIXTURES.glob("*.txt"):
        with zipfile.ZipFile(folder / f"{text.stem}.zip", "w") as archive:
            archive.write(text, text.name)
            archive.writestr("readme.txt", "not data")
    return folder


@pytest.fixture
def table(tmp_path: Path) -> dict:
    return bgt.build_table(_zip_fixtures(tmp_path / "geonames"))


# --- the town rule ---------------------------------------------------------------


def test_towns_that_share_a_grid_resolve_whatever_their_size() -> None:
    assert bgt.town_grid([(100, "JO90"), (90, "JO90")]) == "JO90"
    assert bgt.town_grid([(0, "JO90")]) == "JO90"


def test_a_town_ten_times_the_next_one_wins() -> None:
    assert bgt.town_grid([(1000, "KN09"), (10000, "JO90")]) == "JO90"


def test_a_town_under_ten_times_the_next_one_is_omitted() -> None:
    assert bgt.town_grid([(1001, "KN09"), (10000, "JO90")]) is None


def test_the_next_town_counts_even_in_the_winners_grid() -> None:
    assert bgt.town_grid([(10000, "JO90"), (5000, "JO90"), (100, "KN09")]) is None


def test_towns_with_no_known_population_never_win() -> None:
    assert bgt.town_grid([(0, "KN09"), (0, "JO90")]) is None


# --- postcodes -------------------------------------------------------------------


def test_postcode_takes_the_most_common_grid(table: dict) -> None:
    # 2836 is Gemville (QF18), White Cliffs (QF19) and Wilcannia (QF18).
    assert table["postal"]["AUSTRALIA"]["2836"] == "QF18"


def test_postcode_tie_takes_the_alphabetically_first_grid(table: dict) -> None:
    # 2405 is Garah (QG40) and Boomi (QG41), one place each.
    assert table["postal"]["AUSTRALIA"]["2405"] == "QG40"


def test_postcodes_are_stored_under_the_key_the_geocoder_looks_up(table: dict) -> None:
    assert table["postal"]["POLAND"]["50040"] == "JO81"
    assert table["postal"]["CANADA"]["K1A"] == "FN25"


def test_us_territories_go_under_the_united_states(table: dict) -> None:
    us = table["postal"]["UNITED STATES"]
    assert (us["00901"], us["96910"], us["00802"]) == ("FK68", "QK23", "FK78")
    assert {"96799", "96950"} <= us.keys()
    assert table["town"]["UNITED STATES"]["PR"]["SAN JUAN"] == "FK68"
    assert table["town"]["UNITED STATES"]["GU"]["HAGATNA"] == "QK23"
    assert set(table["postal"]) == {
        "UNITED STATES",
        "CANADA",
        "AUSTRALIA",
        "NORWAY",
        "GERMANY",
        "BRAZIL",
        "ARGENTINA",
        "POLAND",
    }


# --- towns -----------------------------------------------------------------------


def test_towns_resolve_by_alternate_name(table: dict) -> None:
    poland = table["town"]["POLAND"][""]
    assert poland["WARSZAWA"] == poland["WARSAW"] == "KO02"
    assert poland["SZCZECIN"] == "JO73"


def test_machine_transliterated_names_are_left_out(table: dict) -> None:
    # GeoNames writes these alternates of Szczecin all in lower case.
    assert "SHSHYCHN" not in table["town"]["POLAND"][""]
    assert "STETTIN" in table["town"]["POLAND"][""]


def test_a_town_that_dwarfs_its_namesakes_wins(table: dict) -> None:
    # Krosno has 47,784 people and its namesake near Poznan 1,724.
    assert table["town"]["POLAND"][""]["KROSNO"] == "KN09"


def test_the_same_name_resolves_separately_in_each_state(table: dict) -> None:
    us = table["town"]["UNITED STATES"]
    assert us["AZ"]["PHOENIX"] == us[""]["PHOENIX"] == "DM33"
    assert us["NY"]["PHOENIX"] == "FN13"
    assert us["OR"]["PHOENIX"] == "CN82"


@pytest.mark.parametrize(
    ("country", "state", "town", "grid"),
    [
        ("CANADA", "ON", "OTTAWA", "FN25"),
        ("AUSTRALIA", "NSW", "SYDNEY", "QF56"),
        ("BRAZIL", "SP", "SAO PAULO", "GG66"),
        ("BRAZIL", "AC", "ACRELANDIA", "FI60"),
        ("ARGENTINA", "CIUDAD AUTONOMA DE BUENOS AIRES", "BUENOS AIRES", "GF05"),
    ],
)
def test_states_are_keyed_the_way_records_spell_them(
    table: dict, country: str, state: str, town: str, grid: str
) -> None:
    assert table["town"][country][state][town] == grid


def test_postal_places_fill_in_towns_the_city_list_lacks(table: dict) -> None:
    us = table["town"]["UNITED STATES"]
    assert us["AK"]["ADAK"] == "AO11"
    argentina = table["town"]["ARGENTINA"]
    assert argentina["ENTRE RIOS"]["VILLA URQUIZA"] == "FF98"
    assert argentina["TUCUMAN"]["VILLA URQUIZA"] == "FG73"
    # They count within their state only.
    assert "ADAK" not in us[""]
    assert "VILLA URQUIZA" not in argentina[""]


def test_postal_places_with_several_grids_are_omitted(table: dict) -> None:
    # Fort Huachuca's two ZIPs fall in DM41 and DM51, and the city list lacks it.
    assert "FORT HUACHUCA" not in table["town"]["UNITED STATES"]["AZ"]


def test_military_post_offices_are_not_towns(table: dict) -> None:
    us = table["town"]["UNITED STATES"]
    assert table["postal"]["UNITED STATES"]["09001"] == "JM78"
    assert all("APO AA" not in towns for towns in us.values())


# --- the command -----------------------------------------------------------------


def _refuse_network(*args: object, **kwargs: object) -> None:
    raise AssertionError("the network was used")


def test_command_writes_the_same_bytes_every_time(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("urllib.request.urlopen", _refuse_network)
    inputs = _zip_fixtures(tmp_path / "geonames")
    outs = [tmp_path / "one.json.gz", tmp_path / "two.json.gz"]
    for out in outs:
        result = CliRunner().invoke(bgt.app, ["--input-dir", str(inputs), "--out", str(out)])
        assert result.exit_code == 0, result.output
    first, second = (out.read_bytes() for out in outs)
    assert first == second
    assert first[4:8] == b"\0\0\0\0"  # gzip mtime
    assert json.loads(gzip.decompress(first)) == bgt.build_table(inputs)


def test_download_fetches_only_the_missing_files(tmp_path: Path) -> None:
    inputs = _zip_fixtures(tmp_path / "geonames")
    (inputs / "US.zip").rename(tmp_path / "US.zip")
    asked: list[str] = []

    class _Response:
        headers: dict[str, str] = {}

        def __enter__(self):
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self) -> bytes:
            return (tmp_path / "US.zip").read_bytes()

    def opener(request, timeout):
        asked.append(request.full_url)
        return _Response()

    bgt.download_inputs(inputs, opener=opener)
    assert asked == ["https://download.geonames.org/export/zip/US.zip"]
    assert (inputs / "US.zip").exists()
