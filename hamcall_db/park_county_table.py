"""The US park county table: the counties of the boundaries matched to each US park.

It is a small CSV in the repo, made in the same run and from the same PAD-US boundaries as the
grid table (:mod:`hamcall_db.park_grid_table`). Each line is ``reference,counties``, with the
5-digit FIPS codes of the counties separated by spaces::

    US-0000,16001 16015

A FIPS code is the number the US government gives a county; its first two digits are the
state. A park is listed only when it has at least one county, so parks in the territories,
for which we have no county shapes, are missing here.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path

from hamcall_db.park_grid_table import read_rows, write_rows
from hamcall_db.sources.padus_match import ParkMatch

__all__ = ["COUNTY_TABLE_PATH", "load_counties", "save_counties"]

COUNTY_TABLE_PATH = Path(__file__).parent / "data" / "us_park_counties.csv"

_HEADER = ["reference", "counties"]
_FIPS = re.compile(r"[0-9]{5}")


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
