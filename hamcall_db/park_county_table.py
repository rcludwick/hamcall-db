"""The US park county table: the counties of the boundaries matched to each US park.

It is a small CSV in the repo, made in the same run and from the same PAD-US boundaries as the
grid table (:mod:`hamcall_db.park_grid_table`). Each line is ``reference,counties``, with the
5-digit FIPS codes of the counties separated by spaces::

    US-0000,16001 16015

A FIPS code is the number the US government gives a county; its first two digits are the
state. A park is listed only when it has at least one county, so parks in the territories,
for which we have no county shapes, are missing here.

:func:`park_county_rows` turns the table into the rows that are published. It adds the names of
the counties, and the county of POTA's own map point.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields
from pathlib import Path

from hamcall_db.park_grid_table import has_point, read_rows, usable_match, write_rows
from hamcall_db.sources.padus_match import ParkMatch, named_states
from hamcall_db.sources.pota import ParkRecord
from hamcall_db.us_locations import OutlineIndex
from hamcall_db.us_places import STATES

__all__ = [
    "COUNTY_TABLE_PATH",
    "PARK_COUNTY_SCHEMA_COLUMNS",
    "ParkCountyRecord",
    "load_counties",
    "park_county_rows",
    "save_counties",
]

COUNTY_TABLE_PATH = Path(__file__).parent / "data" / "us_park_counties.csv"

_HEADER = ["reference", "counties"]
_FIPS = re.compile(r"[0-9]{5}")


@dataclass(slots=True)
class ParkCountyRecord:
    """One published ``pota_park_counties`` row: a US park and a county it lies in."""

    reference: str  # POTA park reference, e.g. "US-4567"
    state: str  # two letters
    county_fips: str
    county: str  # the Census Bureau's name
    tqsl_county: str | None  # TQSL's spelling; None for DC, where TQSL has no county
    source: str  # "padus" | "pota-point"
    # "high" | "medium" for a matched boundary, "low" for POTA's point. A boundary that lies
    # wholly outside the states POTA names for the park is "low" too.
    confidence: str


PARK_COUNTY_SCHEMA_COLUMNS: tuple[str, ...] = tuple(f.name for f in fields(ParkCountyRecord))
"""Ordered column names of the pota_park_counties table. The writers rely on this."""


def load_counties(path: Path = COUNTY_TABLE_PATH) -> dict[str, tuple[str, ...]]:
    """Each park's county codes, by park reference. ``ValueError`` on a damaged file."""
    table: dict[str, tuple[str, ...]] = {}
    for where, (reference, joined) in read_rows(path, _HEADER):
        counties = tuple(joined.split())
        if not counties or not all(_FIPS.fullmatch(fips) for fips in counties):
            raise ValueError(f"{where}: bad county list {joined!r}")
        if len(set(counties)) != len(counties):
            raise ValueError(f"{where}: a county is repeated in {joined!r}")
        table[reference] = counties
    return table


def save_counties(table: Mapping[str, ParkMatch], path: Path = COUNTY_TABLE_PATH) -> None:
    """Write the counties of the parks that have any, sorted by reference.

    The same table always gives the same bytes.
    """
    write_rows(
        path,
        _HEADER,
        (
            [reference, " ".join(match.counties)]
            for reference, match in sorted(table.items())
            if match.counties
        ),
    )


def park_county_rows(
    parks: Iterable[ParkRecord],
    grids: Mapping[str, ParkMatch],
    counties: Mapping[str, tuple[str, ...]],
    index: OutlineIndex,
) -> list[ParkCountyRecord]:
    """The ``pota_park_counties`` rows of the US parks, sorted by county code within a park.

    ``grids`` and ``counties`` are the two tables in the repo. A park gets its stored counties,
    unless :func:`~hamcall_db.park_grid_table.usable_match` turns its match down. The county of
    POTA's point gets a ``pota-point`` row when it isn't among them, because a stored list can
    be incomplete.

    When none of the stored counties is in a state POTA names for the park, they are ``low``
    too: the match may be wrong, and must not look surer than the point.

    ``ValueError`` when a stored county has no outline in ``index``.
    """
    rows: list[ParkCountyRecord] = []
    for park in parks:
        if not park.reference.startswith("US-"):
            continue
        match = usable_match(park, grids)
        found: dict[str, tuple[str, str]] = {}  # county code -> (source, confidence)
        if match:
            matched = counties.get(park.reference, ())
            named = named_states(park.location_desc or "") & STATES
            outlines = [index.county(fips) for fips in matched]
            outside = named and not any(o and o.state in named for o in outlines)
            found = dict.fromkeys(matched, ("padus", "low" if outside else match.confidence))
        if has_point(park) and (outline := index.at(park.lat, park.lon)):
            found.setdefault(outline.fips, ("pota-point", "low"))

        for fips, (source, confidence) in sorted(found.items()):
            county = index.county(fips)
            if county is None:
                raise ValueError(f"{park.reference}: there is no outline of county {fips}")
            rows.append(
                ParkCountyRecord(
                    park.reference,
                    county.state,
                    fips,
                    county.name,
                    county.tqsl_county,
                    source,
                    confidence,
                )
            )
    return rows
