"""Build ``hamcall_db/data/grids.json.gz``, the postcode and town table behind `geocode`.

This is a developer command, run by hand about once a year. The nightly build never runs
it: it only reads the table checked into the repo, so it stays offline and repeatable.

    uv run python -m hamcall_db.build_grid_table

The input is GeoNames (https://www.geonames.org/, CC BY 4.0): one postcode file per
country and ``cities500``, its list of places with 500 or more people. The files are kept
under ``data/raw/geonames/<date>/`` and a file already there is not downloaded again.

The output is one JSON object, gzipped::

    {"postal": {country: {code: grid}},
     "town":   {country: {state: {name: grid}}}}

Every key is stored the way `hamcall_db.geocode` looks it up: country names in upper case,
codes through `_postal_key`, states and town names through `norm_place`. State ``""``
means "any state", for records that give none. Norway, Germany and Poland have only that
one, because their regulators' records carry no state.

**Postcodes.** One postcode can cover several places. It takes the grid most of them fall
in; a tie takes the alphabetically first.

**Towns.** Several towns can share a name. `town_grid` picks one only when the choice is
safe, and otherwise the name is left out, because no grid is better than a guessed one.
A name includes GeoNames' alternate names (Warsaw is also Warszawa). Within a state, the
places in the postcode file fill in names the city list lacks. They have no population to
compare, so such a name is kept only if all its places share one grid.
"""

from __future__ import annotations

import gzip
import io
import json
import urllib.request
import zipfile
from collections import Counter, defaultdict
from collections.abc import Iterator, Sequence
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db.geocode import _postal_key, latlon_to_grid, norm_place
from hamcall_db.sources._daily_cache import Opener, fetch_cached, raw_dir

BASE_URL = "https://download.geonames.org/export"
DEFAULT_OUT = Path(__file__).parent / "data" / "grids.json.gz"
TIMEOUT = 120.0

# GeoNames country code -> the table's country key. The US territories have their own
# GeoNames files, but their postcodes are USPS ZIPs, so they go under the United States.
COUNTRIES: dict[str, str] = {
    "US": "UNITED STATES",
    "PR": "UNITED STATES",
    "GU": "UNITED STATES",
    "VI": "UNITED STATES",
    "AS": "UNITED STATES",
    "MP": "UNITED STATES",
    "CA": "CANADA",
    "AU": "AUSTRALIA",
    "NO": "NORWAY",
    "DE": "GERMANY",
    "BR": "BRAZIL",
    "AR": "ARGENTINA",
    "PL": "POLAND",
}
US_TERRITORIES = frozenset({"PR", "GU", "VI", "AS", "MP"})

# The city list numbers states its own way outside the US. These map its numbers to the
# state as records spell it. Brazil's postcode file uses the same numbers.
STATE_CODES: dict[str, dict[str, str]] = {
    "CA": {
        "01": "AB",
        "02": "BC",
        "03": "MB",
        "04": "NB",
        "05": "NL",
        "07": "NS",
        "08": "ON",
        "09": "PE",
        "10": "QC",
        "11": "SK",
        "12": "YT",
        "13": "NT",
        "14": "NU",
    },
    "AU": {
        "01": "ACT",
        "02": "NSW",
        "03": "NT",
        "04": "QLD",
        "05": "SA",
        "06": "TAS",
        "07": "VIC",
        "08": "WA",
    },
    "BR": {
        "01": "AC",
        "02": "AL",
        "03": "AP",
        "04": "AM",
        "05": "BA",
        "06": "CE",
        "07": "DF",
        "08": "ES",
        "11": "MS",
        "13": "MA",
        "14": "MT",
        "15": "MG",
        "16": "PA",
        "17": "PB",
        "18": "PR",
        "20": "PI",
        "21": "RJ",
        "22": "RN",
        "23": "RS",
        "24": "RO",
        "25": "RR",
        "26": "SC",
        "27": "SP",
        "28": "SE",
        "29": "GO",
        "30": "PE",
        "31": "TO",
    },
    "AR": {
        "01": "BUENOS AIRES",
        "02": "CATAMARCA",
        "03": "CHACO",
        "04": "CHUBUT",
        "05": "CORDOBA",
        "06": "CORRIENTES",
        "07": "CIUDAD AUTONOMA DE BUENOS AIRES",
        "08": "ENTRE RIOS",
        "09": "FORMOSA",
        "10": "JUJUY",
        "11": "LA PAMPA",
        "12": "LA RIOJA",
        "13": "MENDOZA",
        "14": "MISIONES",
        "15": "NEUQUEN",
        "16": "RIO NEGRO",
        "17": "SALTA",
        "18": "SAN JUAN",
        "19": "SAN LUIS",
        "20": "SANTA CRUZ",
        "21": "SANTA FE",
        "22": "SANTIAGO DEL ESTERO",
        "23": "TIERRA DEL FUEGO",
        "24": "TUCUMAN",
    },
}

ANY_STATE = ""

type Table = dict[str, dict]


def download_inputs(input_dir: Path, *, opener: Opener = urllib.request.urlopen) -> None:
    """Fetch each GeoNames file that is not in `input_dir` yet."""
    paths = [f"zip/{code}.zip" for code in COUNTRIES] + ["dump/cities500.zip"]
    for path in paths:
        dest = input_dir / path.rpartition("/")[2]
        fetch_cached(f"{BASE_URL}/{path}", dest, prior=None, opener=opener, timeout=TIMEOUT)


def _rows(input_dir: Path, name: str) -> Iterator[list[str]]:
    """The tab-separated rows of ``<name>.txt`` inside ``<name>.zip``."""
    with (
        zipfile.ZipFile(input_dir / f"{name}.zip") as archive,
        archive.open(f"{name}.txt") as raw,
    ):
        for line in io.TextIOWrapper(raw, encoding="utf-8", newline="\n"):
            if line.strip():
                yield line.rstrip("\n").split("\t")


def _postal_state(code: str, admin_name: str, admin_code: str) -> str | None:
    """The state key for a postcode-file row, or None when it has no usable state."""
    if code in US_TERRITORIES:
        return code
    if code in ("US", "CA", "AU"):
        return admin_code or None  # blank for military post offices (APO, FPO)
    if code == "BR":
        return STATE_CODES["BR"].get(admin_code)
    if code == "AR":
        return norm_place(admin_name) or None
    return None


def _city_state(code: str, admin_code: str) -> str | None:
    """The state key for a city-list row, or None when it has no usable state."""
    if code in US_TERRITORIES:
        return code
    if code == "US":
        return admin_code or None
    return STATE_CODES.get(code, {}).get(admin_code)


def _city_names(name: str, ascii_name: str, alternates: str) -> set[str]:
    """Every normalized name of a city-list row.

    Alternates that start in lower case are skipped. GeoNames makes those by machine from
    scripts without capitals ("shshychn" for Szczecin); nobody writes a town that way,
    and they were a third of the table.
    """
    kept = [a for a in alternates.split(",") if not a[:1].islower()]
    return {norm_place(n) for n in (name, ascii_name, *kept)} - {""}


def common_grid(grids: Counter[str]) -> str:
    """The most common grid; a tie takes the alphabetically first."""
    return min(grids, key=lambda grid: (-grids[grid], grid))


def town_grid(candidates: Sequence[tuple[int, str]]) -> str | None:
    """The grid for a name shared by ``(population, grid)`` towns, or None if unsafe.

    It is safe when they all share a grid, or when the largest has at least ten times the
    people of the next largest.
    """
    if len({grid for _, grid in candidates}) == 1:
        return candidates[0][1]
    (largest, grid), (next_largest, _) = sorted(candidates, reverse=True)[:2]
    return grid if largest > 0 and largest >= 10 * next_largest else None


def build_table(input_dir: Path) -> Table:
    """Build the whole table from the GeoNames zips in `input_dir`."""
    # country -> code -> how many of its places fall in each grid
    codes: dict[str, dict[str, Counter[str]]] = defaultdict(lambda: defaultdict(Counter))
    # (country, state) -> name -> the grids of the postcode file's places
    places: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    # (country, state) -> name -> (population, grid) of the city list's towns
    cities: dict[tuple[str, str], dict[str, list[tuple[int, str]]]] = defaultdict(
        lambda: defaultdict(list)
    )

    for code, country in COUNTRIES.items():
        for row in _rows(input_dir, code):
            grid = latlon_to_grid(float(row[9]), float(row[10]))
            codes[country][_postal_key(country, row[1])][grid] += 1
            state = _postal_state(code, row[3], row[4])
            name = norm_place(row[2])
            if state and name:
                places[country, state][name].add(grid)

    for row in _rows(input_dir, "cities500"):
        country = COUNTRIES.get(row[8])
        if country is None:
            continue
        town = (int(row[14]), latlon_to_grid(float(row[4]), float(row[5])))
        state = _city_state(row[8], row[10])
        for name in _city_names(row[1], row[2], row[3]):
            cities[country, ANY_STATE][name].append(town)
            if state:
                cities[country, state][name].append(town)

    towns: dict[str, dict[str, dict[str, str]]] = defaultdict(lambda: defaultdict(dict))
    for (country, state), names in cities.items():
        for name, candidates in names.items():
            if grid := town_grid(candidates):
                towns[country][state][name] = grid
    for (country, state), names in places.items():
        listed = cities.get((country, state), {})
        for name, grids in names.items():
            if name not in listed and len(grids) == 1:
                towns[country][state][name] = next(iter(grids))

    return {
        "postal": {c: {k: common_grid(g) for k, g in by.items()} for c, by in codes.items()},
        "town": {c: {s: dict(names) for s, names in by.items()} for c, by in towns.items()},
    }


def encode_table(table: Table) -> bytes:
    """Gzip `table` as JSON so that the same table always gives the same bytes."""
    text = json.dumps(table, sort_keys=True, separators=(",", ":"))
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", compresslevel=9, fileobj=out, mtime=0) as file:
        file.write(text.encode("ascii"))
    return out.getvalue()


app = typer.Typer(add_completion=False, help=__doc__)


@app.command()
def build(
    input_dir: Annotated[
        Path | None,
        typer.Option(help="Folder of GeoNames zips. Default: data/raw/geonames/<today>."),
    ] = None,
    out: Annotated[Path, typer.Option(help="Table to write.")] = DEFAULT_OUT,
) -> None:
    folder = input_dir or raw_dir(Path(), "geonames", date.today())
    download_inputs(folder)
    table = build_table(folder)
    data = encode_table(table)
    out.write_bytes(data)
    codes = sum(len(by) for by in table["postal"].values())
    names = sum(len(n) for by in table["town"].values() for n in by.values())
    typer.echo(f"{out}: {codes:,} postcodes, {names:,} town names, {len(data):,} bytes")


if __name__ == "__main__":
    app()
