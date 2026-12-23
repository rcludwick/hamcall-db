"""Offline grid geocoder: derive a 4-char Maidenhead locator from a Record's location.

Two pieces:

1. `latlon_to_grid(lat, lon)` — the deterministic Maidenhead core. Returns the field+
   square only (4 chars, e.g. "FN31"). We NEVER emit the 6-char subsquare: the published
   grid is intentionally coarse for privacy (mem-e3fd).

2. `LookupGeocoder` — a `merge.Geocoder` (Record -> str | None). It looks a record up in
   one checked-in table of postcodes and town names, each mapped to its 4-char grid. The
   postcode comes first, then the town in the record's state, or in any state when the
   record has none. No match gives None. Street addresses are never used.

Which country's table to search
-------------------------------
The table is keyed by the country whose POSTAL SYSTEM an address belongs to, not
by DXCC entity: San Juan's 00901 and Honolulu's 96801 are USPS ZIPs filed under
"United States". A record's ``country`` field is the wrong key for that, for two reasons:

* It is the DXCC entity of the CALLSIGN, filled by cty.dat enrichment AFTER merge() (so
  it is still None when the geocoder runs) and never filled at all on a single-source
  build without ``--cty``.
* Even once filled, the callsign's entity is not where the licensee lives: a KH6 call
  ("Hawaii") with an FCC address in Connecticut, or a W1 call ("United States") living in
  Puerto Rico.

So the geocoder keys on the regulator instead: every address in a source's file is a
mailing address in that regulator's postal system (`SOURCE_POSTAL_COUNTRY`). Only for a
record from an unknown source does it fall back to ``record.country``.

The table is ``hamcall_db/data/grids.json.gz``, built by hand from GeoNames with
`hamcall_db.build_grid_table`, which documents its shape and how it settles names shared
by several towns. Nothing here touches the network.
"""

from __future__ import annotations

import gzip
import json
import re
import unicodedata
from functools import lru_cache
from importlib import resources

from hamcall_db.models import Record

_FIELD = "ABCDEFGHIJKLMNOPQR"  # 18 fields per axis

# The postal system each regulator's addresses use, spelled as the grid table spells it
# (compared in upper case).
# FCC covers US territories too (PR, GU, VI, AS, MP); their ZIPs are USPS ZIPs and live
# under "United States" with state codes PR/GU/VI/..., so they need no mapping. ``ursec``
# is left out on purpose: Uruguay's list has no town or postcode to look up.
SOURCE_POSTAL_COUNTRY: dict[str, str] = {
    "fcc": "United States",
    "ised": "Canada",
    "acma": "Australia",
    "nkom": "Norway",
    "bnetza": "Germany",
    "anatel": "Brazil",
    "enacom": "Argentina",
    "uke": "Poland",
}

# Argentina's capital is a city and a province-level district at once, and ENACOM's
# records name it several ways. All of them mean this town in this state.
_BA_TOWN = "BUENOS AIRES"
_BA_STATE = "CIUDAD AUTONOMA DE BUENOS AIRES"
_BA_NAMES = frozenset(
    {
        "CABA",
        "CAPITAL FEDERAL",
        "CIUDAD AUTONOMA BUENOS AIRES",
        "CIUDAD AUTONOMA DE BUENOS AIRES",
        "CIUDAD DE BUENOS AIRES",
    }
)


def latlon_to_grid(lat: float, lon: float) -> str:
    """Return the 4-char Maidenhead locator (field + square) for ``lat``/``lon``.

    Correct in both hemispheres. The result is the coarse field+square only; the 6-char
    subsquare is deliberately never produced. Inputs at the poles / antimeridian are
    clamped so the field index can never overflow past 'R'.
    """
    # Shift into the all-positive Maidenhead coordinate space.
    adj_lon = lon + 180.0
    adj_lat = lat + 90.0

    # Clamp to just inside the upper bounds so 180/90 don't roll into a 19th field.
    adj_lon = min(max(adj_lon, 0.0), 359.999999)
    adj_lat = min(max(adj_lat, 0.0), 179.999999)

    lon_field = int(adj_lon // 20)
    lat_field = int(adj_lat // 10)
    lon_square = int((adj_lon % 20) // 2)
    lat_square = int((adj_lat % 10) // 1)

    return f"{_FIELD[lon_field]}{_FIELD[lat_field]}{lon_square}{lat_square}"


def _norm(value: str | None) -> str:
    return (value or "").strip().upper()


def norm_place(s: str | None) -> str:
    """Reduce a place name to plain A-Z, 0-9 and single spaces, for matching.

    Accents are dropped ("São Paulo" -> "SAO PAULO"). The Polish ``ł`` has no accent-free
    decomposition in Unicode, so it is replaced by hand. Other letters without one, such
    as ``ø``, ``ß`` and ``æ``, are dropped ("Tromsø" -> "TROMS"). The grid table is built
    with this same function, so both sides still match. A name in a non-Latin script
    comes out empty.
    """
    latin = (s or "").replace("ł", "l").replace("Ł", "L")
    plain = unicodedata.normalize("NFKD", latin).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^A-Z0-9]+", " ", plain.upper()).strip()


@lru_cache(maxsize=1)
def _grid_table() -> dict[str, dict]:
    """The shipped table, loaded once. `hamcall_db.build_grid_table` documents its shape."""
    data = resources.files("hamcall_db.data").joinpath("grids.json.gz").read_bytes()
    return json.loads(gzip.decompress(data))


def _postal_country(record: Record) -> str:
    """The (normalized) country whose postal system this record's address uses.

    The source's regulator decides it; ``record.country`` is only a fallback for records
    from a source not in `SOURCE_POSTAL_COUNTRY`. See the module docstring.
    """
    implied = SOURCE_POSTAL_COUNTRY.get(record.source or "")
    return _norm(implied if implied is not None else record.country)


def _postal_key(country: str, postal: str) -> str:
    """Reduce a postal code to the granularity the table is keyed at.

    The US table holds 5-digit ZIPs, but FCC ships ZIP+4 run together ("061111234"); the
    Canadian table holds the 3-char Forward Sortation Area ("K1A"), but a full code can
    arrive ("K1A 0B1"). Other countries are matched as given.
    """
    compact = _norm(postal).replace(" ", "").replace("-", "")
    if country == "UNITED STATES":
        return compact[:5]
    if country == "CANADA":
        return compact[:3]
    return compact


def _town_and_state(country: str, record: Record) -> tuple[str, str]:
    """The record's town and state as the table spells them."""
    town, state = norm_place(record.city), norm_place(record.state)
    if country == "ARGENTINA" and (town in _BA_NAMES or (town == "CAPITAL" and state == _BA_STATE)):
        return _BA_TOWN, _BA_STATE
    return town, state


class LookupGeocoder:
    """A `merge.Geocoder`: resolve a Record's location to a 4-char Maidenhead grid.

    Priority: postcode, then town, then None. The town is looked up in the record's state.
    Only a record with no state uses the any-state names: a town missing from its own
    state would otherwise take the grid of a namesake elsewhere. The table is searched
    under the country implied by the record's source (see `_postal_country`).
    """

    def __call__(self, record: Record) -> str | None:
        country = _postal_country(record)
        table = _grid_table()

        if record.postal_code:
            codes = table["postal"].get(country, {})
            grid = codes.get(_postal_key(country, record.postal_code))
            if grid is not None:
                return grid

        town, state = _town_and_state(country, record)
        # With no state, `state` is "", the table's key for "any state".
        return table["town"].get(country, {}).get(state, {}).get(town)
