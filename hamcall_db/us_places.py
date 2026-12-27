"""Facts about US states: DXCC entity, CQ and ITU zones, and county names as TQSL spells them.

TQSL is the program that signs logs for ARRL's Logbook of The World (LoTW). It accepts a
county only in its own spelling, which is often not the Census Bureau's: "Saint Joseph",
"Fairfax City", "Dona Ana". Two small files in the repo hold what this module needs:

- ``data/tqsl_us_locations.json`` is a copy of the US part of TQSL's ``config.xml``, made with
  :func:`read_tqsl_config` from version 11.34. Per state it holds the DXCC entity, the zone
  pairs TQSL allows, and the county names it accepts.
- ``data/tqsl_county_names.csv`` lists the counties whose TQSL name is not their Census name,
  and every county that shares its Census name with another in its state. The names are those
  of the 2024 Census county file. The pairs were checked one by one, because TQSL's spelling
  follows no rule. Connecticut has no rows: TQSL still has its eight counties, under their
  Census names, but the 2024 file has the planning regions that replaced them. The counties
  are in the Census file of 2021.

States are two-letter postal codes. The 50 states and DC are known; asking about anything
else raises ``KeyError``.
"""

from __future__ import annotations

import csv
import functools
import json
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

__all__ = [
    "COUNTY_NAMES_PATH",
    "RETIRED_TQSL_COUNTIES",
    "STATES",
    "TQSL_PATH",
    "TqslState",
    "cq_zone",
    "dxcc",
    "itu_line",
    "itu_zone",
    "load_tqsl",
    "read_tqsl_config",
    "tqsl_county",
]

_DATA = Path(__file__).parent / "data"
TQSL_PATH = _DATA / "tqsl_us_locations.json"
COUNTY_NAMES_PATH = _DATA / "tqsl_county_names.csv"

_US_DXCC = ("291", "110", "6")  # the contiguous states, Hawaii, Alaska
_DC_FIPS = "11001"  # TQSL has no county for DC

# The states an ITU zone line crosses: the line's longitude, the zone west of it, and the zone
# east of it. Every other state lies in one zone, which TQSL's data gives.
_ITU_LINES: dict[str, tuple[float, int, int]] = {
    "AK": (-141.0, 1, 2),
    **dict.fromkeys(("AZ", "MT", "UT", "WY"), (-110.0, 6, 7)),
    **dict.fromkeys(("AR", "IL", "LA", "MI", "MO", "MS", "TN", "WI"), (-90.0, 7, 8)),
}

# Names TQSL still accepts for places that are no longer counties or census areas.
RETIRED_TQSL_COUNTIES: frozenset[tuple[str, str]] = frozenset({
    ("AK", "Prince Wales Ketchikan"),
    ("AK", "Skagway Hoonah Angoon"),
    ("SD", "Shannon"),
    ("VA", "Bedford City"),
    ("VA", "Clifton Forge City"),
})


@dataclass(frozen=True, slots=True)
class TqslState:
    """What TQSL accepts for one state."""

    dxcc: int
    zones: frozenset[tuple[int, int]]  # (ITU, CQ) pairs
    counties: frozenset[str]


def read_tqsl_config(path: Path) -> dict[str, TqslState]:
    """Read the US states and their counties from TQSL's ``config.xml``.

    The file comes with the TQSL program itself. Only ``data/tqsl_us_locations.json`` is made
    from it, by hand, so this is not meant for files from anywhere else.
    """
    fields = {field.get("Id"): field for field in ET.parse(path).getroot().iter("field")}
    counties = {
        enums.get("dependency"): frozenset(enum.get("value") for enum in enums.iter("enum"))
        for enums in fields["US_COUNTY"].iter("enums")
    }

    states: dict[str, TqslState] = {}
    for enums in fields["US_STATE"].iter("enums"):
        entity = enums.get("dependency")
        if entity not in _US_DXCC:
            continue
        for enum in enums.iter("enum"):
            state = enum.get("value")
            # "06:03,07:03" is two ITU:CQ pairs.
            zones = frozenset(
                (int(itu), int(cq))
                for itu, cq in (pair.split(":") for pair in enum.get("zonemap").split(","))
            )
            states[state] = TqslState(int(entity), zones, counties.get(state, frozenset()))
    return states


@functools.cache
def load_tqsl() -> dict[str, TqslState]:
    """The stored copy of TQSL's US data, keyed by state."""
    stored = json.loads(TQSL_PATH.read_text(encoding="utf-8"))
    return {
        state: TqslState(
            entry["dxcc"],
            frozenset((itu, cq) for itu, cq in entry["zones"]),
            frozenset(entry["counties"]),
        )
        for state, entry in stored["states"].items()
    }


STATES: frozenset[str] = frozenset(load_tqsl())


def dxcc(state: str) -> int:
    """The state's DXCC entity number."""
    return load_tqsl()[state].dxcc


def cq_zone(state: str) -> int:
    """The state's CQ zone. Every state lies in one."""
    return min(load_tqsl()[state].zones)[1]


def itu_line(state: str) -> tuple[float, int, int] | None:
    """The ITU zone line across a state, as (longitude, zone west, zone east), or None."""
    if state not in STATES:
        raise KeyError(state)
    return _ITU_LINES.get(state)


def itu_zone(state: str, lon: float) -> int:
    """The ITU zone at a longitude within a state. A point on a zone line is in the east zone."""
    line = itu_line(state)
    if line is None:
        return min(load_tqsl()[state].zones)[0]
    line_lon, west, east = line
    # The far Aleutians are past 180 degrees, so their longitudes are positive yet far west.
    if state == "AK" and lon >= 0:
        return west
    return west if lon < line_lon else east


@functools.cache
def _county_exceptions() -> dict[str, str]:
    """TQSL's county name by FIPS code, for the counties listed in the CSV."""
    with COUNTY_NAMES_PATH.open(encoding="utf-8", newline="") as file:
        return {row["county_fips"]: row["tqsl_county"] for row in csv.DictReader(file)}


def tqsl_county(fips: str, name: str) -> str | None:
    """TQSL's name for a county, given its FIPS code and Census name. None for DC.

    For Connecticut, ask about the eight counties of the 2021 Census file (09001 to 09015).
    TQSL doesn't know the planning regions in later files, and this function can't tell: it
    gives such a region's name back unchanged.
    """
    if fips == _DC_FIPS:
        return None
    return _county_exceptions().get(fips, name)
