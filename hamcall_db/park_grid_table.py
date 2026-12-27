"""The US park grid table: the 4-char grids of the boundaries matched to each US park.

The table is a small CSV in the repo, made from PAD-US, the US government's map of protected
land. The nightly build only reads it: it downloads no boundaries and needs no GIS reader.

Each line is ``reference,confidence,grids``, with the grids separated by spaces::

    US-0000,high,DN13 DN14

The grids are the ones PAD-US gives the park. POTA's own point grid is added when the rows
are built, not stored here. The counties of the same parks are in a table of their own
(:mod:`hamcall_db.park_county_table`), which is read and written the same way.
"""

from __future__ import annotations

import csv
import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path

from hamcall_db.geocode import latlon_to_grid
from hamcall_db.sources.padus_grids import ParkGridRecord
from hamcall_db.sources.padus_match import ParkMatch, adjacent
from hamcall_db.sources.pota import ParkRecord

__all__ = [
    "TABLE_PATH",
    "has_point",
    "load_table",
    "park_grid_rows",
    "read_rows",
    "save_table",
    "usable_match",
    "write_rows",
]

TABLE_PATH = Path(__file__).parent / "data" / "us_park_grids.csv"

_HEADER = ["reference", "confidence", "grids"]
_CONFIDENCES = frozenset({"high", "medium"})
_GRID = re.compile(r"[A-R]{2}[0-9]{2}")  # 4 characters only, never a subsquare


def read_rows(path: Path, header: Sequence[str]) -> Iterator[tuple[str, list[str]]]:
    """The rows of a table whose first column is the park reference, below its header.

    Each comes with a text that says where it stands in the file, for an error. Raises
    ``ValueError`` on a damaged file.
    """
    with path.open(encoding="utf-8", newline="") as file:
        try:
            lines = list(csv.reader(file, strict=True))
        except csv.Error as exc:
            raise ValueError(f"{path.name}: {exc}") from exc
    if not lines or lines[0] != list(header):
        raise ValueError(f"{path.name}: the header is not {','.join(header)}")

    seen: set[str] = set()
    for number, line in enumerate(lines[1:], start=2):
        where = f"{path.name} line {number}"
        if len(line) != len(header):
            raise ValueError(f"{where}: expected {len(header)} fields, found {len(line)}")
        if line[0] in seen:
            raise ValueError(f"{where}: {line[0]} is repeated")
        seen.add(line[0])
        yield where, line


def write_rows(path: Path, header: Sequence[str], rows: Iterable[Sequence[str]]) -> None:
    """Write a table that :func:`read_rows` reads.

    It is written to a temporary file first, so a killed run never leaves half a table.
    """
    temporary = path.with_name(f".{path.name}.tmp")
    with temporary.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, lineterminator="\n")
        writer.writerow(header)
        writer.writerows(rows)
    temporary.replace(path)


def load_table(path: Path = TABLE_PATH) -> dict[str, ParkMatch]:
    """Read the table, keyed by park reference. Raises ``ValueError`` on a damaged file."""
    table: dict[str, ParkMatch] = {}
    for where, (reference, confidence, joined) in read_rows(path, _HEADER):
        grids = tuple(joined.split())
        if confidence not in _CONFIDENCES:
            raise ValueError(f"{where}: unknown confidence {confidence!r}")
        if not grids or not all(_GRID.fullmatch(grid) for grid in grids):
            raise ValueError(f"{where}: bad grid list {joined!r}")
        table[reference] = ParkMatch(grids, confidence)
    return table


def save_table(table: Mapping[str, ParkMatch], path: Path = TABLE_PATH) -> None:
    """Write the table, sorted by reference, so the same table always gives the same bytes."""
    write_rows(
        path,
        _HEADER,
        (
            [reference, match.confidence, " ".join(match.grids)]
            for reference, match in sorted(table.items())
        ),
    )


def has_point(park: ParkRecord) -> bool:
    """Whether POTA gives the park usable coordinates."""
    lat, lon = park.lat, park.lon
    return lat is not None and lon is not None and math.isfinite(lat) and math.isfinite(lon)


def _point_grid(park: ParkRecord) -> str | None:
    """The 4-char grid of POTA's point, from latitude and longitude, as the matcher uses.

    POTA's separate ``grid`` field is not used. None when there are no usable coordinates.
    """
    return latlon_to_grid(park.lat, park.lon) if has_point(park) else None


def usable_match(park: ParkRecord, table: Mapping[str, ParkMatch]) -> ParkMatch | None:
    """The park's match in the table, or None when it has none or its point contradicts it.

    That is when POTA's point grid neither belongs to nor borders the grids of the match: the
    park has moved, or the match was wrong.
    """
    point = _point_grid(park)
    match = table.get(park.reference)
    if match and point and not any(adjacent(point, grid) for grid in match.grids):
        return None
    return match


def park_grid_rows(
    parks: Iterable[ParkRecord], table: Mapping[str, ParkMatch]
) -> list[ParkGridRecord]:
    """The ``pota_park_grids`` rows for every park, sorted by grid within a park.

    A park in the table gets all its stored grids, unless :func:`usable_match` turns them down:
    then only the point is published. A point grid that only borders the list gets its own
    ``pota-point`` row.
    """
    rows: list[ParkGridRecord] = []
    for park in parks:
        point = _point_grid(park)
        match = usable_match(park, table)

        by_grid: dict[str, tuple[str, str]] = {}  # grid -> (source, confidence)
        if match:
            by_grid = dict.fromkeys(match.grids, ("padus", match.confidence))
        if point:
            by_grid.setdefault(point, ("pota-point", "low"))

        rows.extend(
            ParkGridRecord(park.reference, grid, source, confidence)
            for grid, (source, confidence) in sorted(by_grid.items())
        )
    return rows
