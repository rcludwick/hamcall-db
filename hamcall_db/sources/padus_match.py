"""Match POTA parks to PAD-US boundaries, to find the 4-char grids a park covers.

POTA gives each park a single point. PAD-US, the US government's map of protected land, has
the park's outline, usually in many pieces. This module decides which pieces belong to which
park. It is pure: the caller reads PAD-US, works out each piece's grids, and says which
pieces are near (within 2 km of) each park's point.

A wrong grid is worse than a missing one, so whenever there is doubt a park gets no match.

A match is one of two strengths:

* **high**: a piece in one of the park's states has the same *full name*, meaning the same
  set of words once abbreviations are spelled out.
* **medium**: a near piece has the same *distinctive part* (the name without words such as
  "state" or "forest") and does not name a different *kind* of place.

Both strengths speak of the name, not of how complete the list is. It holds the grids of the
pieces that matched, so a park whose other pieces go by other names gets a short list.

Two kinds of far-off piece are left out:

* An easement counts only within 2 km of the park's point. PAD-US names easements after the
  office that runs them, which can be hundreds of kilometres away.
* A park without "national" in its name keeps only the grids joined to its point's grid
  through neighbouring grids. Two state areas can share a name, but national names rarely
  repeat, and national parks and refuges can truly be scattered.

Once a park's grids are settled, its counties are read off the same pieces. A park's edge often
follows a county line, and two maps never draw a line in quite the same place, so a county
counts only where a piece reaches well into it (:class:`UnitCounty`), in a grid the park kept.
"""

from __future__ import annotations

import math
import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass

from hamcall_db.geocode import latlon_to_grid
from hamcall_db.sources.pota import ParkRecord

__all__ = ["PadusUnit", "ParkMatch", "UnitCounty", "adjacent", "match_parks", "named_states"]

_ABBREVIATIONS = {
    "nf": "national forest",
    "np": "national park",
    "sp": "state park",
    "sf": "state forest",
    "wma": "wildlife management area",
    "nwr": "national wildlife refuge",
    "mt": "mount",
    "st": "saint",
    "ft": "fort",
    "wsr": "wild scenic river",
}

# Words that do not tell one place from another.
_GENERIC_WORDS = frozenset(
    """
    the of and at a in for national state county city park parks forest forests preserve
    reserve monument historic historical site sites area areas recreation recreational
    management wildlife refuge natural conservation wilderness blm usfs nps scenic wild
    river trail trails memorial public access game land lands fish hunting unit study
    habitat
    """.split()
)

_KINDS = {
    "park": "park",
    "parks": "park",
    "forest": "forest",
    "forests": "forest",
    "wildlife": "wildlife",
    "game": "wildlife",
    "hunting": "wildlife",
    "fish": "wildlife",
    "refuge": "wildlife",
    "habitat": "wildlife",
    "wilderness": "wilderness",
    "recreation": "recreation",
    "recreational": "recreation",
    "historic": "historic",
    "historical": "historic",
    "monument": "historic",
    "memorial": "historic",
    "trail": "trail",
    "trails": "trail",
    "river": "river",
    "preserve": "preserve",
    "reserve": "preserve",
    "natural": "preserve",
    "conservation": "preserve",
}

# A name with none of these words is a plain one ("Riverside Park") that many places in a
# state can share, so only nearby pieces count.
_WIDE_NAME_WORDS = frozenset({"national", "state", "blm", "wildlife"})

# A park of one of these kinds is one long strip, so a gap in its grids means a wrong match.
_CONTINUOUS_KINDS = frozenset({"trail", "river"})


@dataclass(frozen=True, slots=True)
class UnitCounty:
    """One county that a PAD-US piece lies in, at least partly."""

    fips: str  # the county's 5-digit code
    grids: frozenset[str]  # where it is deep, or everywhere in the county when it is not deep
    area: float  # square metres of the piece in this county
    deep: bool  # part of the piece here is more than 200 m from every other county


@dataclass(frozen=True, slots=True)
class PadusUnit:
    """One PAD-US piece, with its two names and the grids its shape truly touches."""

    unit_nm: str | None
    loc_nm: str | None
    state: str  # PAD-US State_Nm, e.g. "ID"
    grids: frozenset[str]  # 4-char grids
    easement: bool = False  # an agreement on someone else's land, not land the park holds
    counties: tuple[UnitCounty, ...] = ()


@dataclass(frozen=True, slots=True)
class ParkMatch:
    """What PAD-US says a park covers. POTA's own point grid is not added."""

    grids: tuple[str, ...]  # sorted
    confidence: str  # "high" | "medium"
    counties: tuple[str, ...] = ()  # 5-digit FIPS codes, sorted


def _words(name: str | None) -> frozenset[str]:
    """The full name: its words, lower case, with abbreviations spelled out."""
    text = re.sub(r"['’.]", "", (name or "").lower())
    return frozenset(
        word
        for token in re.split(r"[\W_]+", text)
        for word in _ABBREVIATIONS.get(token, token).split()
    )


def _kinds(words: frozenset[str]) -> frozenset[str]:
    return frozenset(_KINDS[word] for word in words if word in _KINDS)


def _position(grid: str) -> tuple[int, int]:
    """A 4-char grid's column and row, counted from 180° W and 90° S."""
    column = (ord(grid[0]) - ord("A")) * 10 + int(grid[2])
    row = (ord(grid[1]) - ord("A")) * 10 + int(grid[3])
    return column, row


def adjacent(a: str, b: str) -> bool:
    """True when ``b`` is ``a`` or one of its 8 neighbours, including across 180°."""
    (column_a, row_a), (column_b, row_b) = _position(a), _position(b)
    columns_apart = abs(column_a - column_b)
    # There are 180 columns of 2° each, and the last one borders the first.
    return min(columns_apart, 180 - columns_apart) <= 1 and abs(row_a - row_b) <= 1


def _joined_to(start: str, grids: set[str]) -> set[str]:
    """The ``grids`` that can be reached from ``start`` through neighbours, one by one.

    ``start`` need not be one of ``grids``, and is in the result only if it is.
    """
    left = set(grids)
    to_visit = [start]
    while to_visit:
        here = to_visit.pop()
        neighbours = {grid for grid in left if adjacent(here, grid)}
        left -= neighbours
        to_visit.extend(neighbours)
    return grids - left


def named_states(location_desc: str) -> set[str]:
    """The states in POTA's ``location_desc``: ``"US-ID,US-MT"`` -> ``{"ID", "MT"}``."""
    return {part.strip().removeprefix("US-") for part in location_desc.split(",")}


def _index_units(units: Sequence[PadusUnit]) -> dict[tuple[frozenset[str], str], set[int]]:
    """Unit indexes by (full name, state), under both of each unit's names."""
    index: dict[tuple[frozenset[str], str], set[int]] = {}
    for i, unit in enumerate(units):
        for name in (unit.unit_nm, unit.loc_nm):
            words = _words(name)
            if words:
                index.setdefault((words, unit.state), set()).add(i)
    return index


def _same_distinctive_part(
    unit: PadusUnit, distinctive: frozenset[str], kinds: frozenset[str]
) -> bool:
    """True when one of the unit's names matches on both distinctive part and kind."""
    for name in (unit.unit_nm, unit.loc_nm):
        words = _words(name)
        if words - _GENERIC_WORDS != distinctive:
            continue
        unit_kinds = _kinds(words)
        if not kinds or not unit_kinds or kinds & unit_kinds:
            return True
    return False


def _counties(units: Iterable[PadusUnit], grids: Collection[str]) -> tuple[str, ...]:
    """The counties of a park with these pieces, looking only at the grids the park kept.

    They are the counties a piece is deep in. A park along a county line may be deep in none;
    it then gets the one that holds most of it, so that it doesn't end up without a county.

    A county that the pieces are deep in only within a grid the park didn't keep is not listed.
    """
    kept = [
        county for unit in units for county in unit.counties if not county.grids.isdisjoint(grids)
    ]
    deep = {county.fips for county in kept if county.deep}
    if deep or not kept:
        return tuple(sorted(deep))
    areas: dict[str, float] = {}
    for county in kept:
        areas[county.fips] = areas.get(county.fips, 0.0) + county.area
    return (min(areas, key=lambda fips: (-areas[fips], fips)),)


def match_parks(
    parks: Iterable[ParkRecord],
    units: Sequence[PadusUnit],
    near: Mapping[str, Collection[int]],
) -> dict[str, ParkMatch]:
    """Match each park to PAD-US units, keyed by park reference.

    ``near`` maps a park reference to the indexes in ``units`` of the pieces within 2 km of
    the park's point. A park with no match, or with no name, point or state to match on, is
    absent from the result.
    """
    index = _index_units(units)
    matches: dict[str, ParkMatch] = {}

    for park in parks:
        lat, lon = park.lat, park.lon
        if lat is None or lon is None or not math.isfinite(lat) or not math.isfinite(lon):
            continue
        words = _words(park.name)
        distinctive = words - _GENERIC_WORDS
        if not distinctive or not park.location_desc:
            continue

        states = named_states(park.location_desc)
        kinds = _kinds(words)
        point_grid = latlon_to_grid(lat, lon)
        nearby = set(near.get(park.reference, ()))

        confidence = "high"
        found = set().union(*(index.get((words, state), ()) for state in states))
        if not words & _WIDE_NAME_WORDS:
            found &= nearby
        found = {i for i in found if i in nearby or not units[i].easement}
        if not found & nearby and not any(
            adjacent(point_grid, grid) for i in found for grid in units[i].grids
        ):
            found = set()

        if not found:
            confidence = "medium"
            found = {
                i
                for i in nearby
                if units[i].state in states and _same_distinctive_part(units[i], distinctive, kinds)
            }

        grids = set().union(*(units[i].grids for i in found))
        joined = _joined_to(point_grid, grids)
        if kinds & _CONTINUOUS_KINDS and joined != grids:
            continue
        if "national" not in words:
            grids = joined
        if not grids:
            continue
        matches[park.reference] = ParkMatch(
            tuple(sorted(grids)), confidence, _counties((units[i] for i in sorted(found)), grids)
        )

    return matches
