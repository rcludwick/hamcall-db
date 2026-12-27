"""Rebuild the grid lists and county lists of US parks, two tables in ``hamcall_db/data``.

    uv run --group padus hamcall-db-park-grids

This is run about once a month, never by the nightly build. It takes POTA's list of US
parks, downloads PAD-US (about 1.5 GB, kept under ``<work-dir>/data/raw/padus/``) and matches
the parks to its boundaries. That gives ``us_park_grids.csv``, which
:mod:`hamcall_db.park_grid_table` reads. The same boundaries, laid over the county outlines in
the repo, give ``us_park_counties.csv`` (:mod:`hamcall_db.park_county_table`). Reading the
boundaries needs pyogrio, from the ``padus`` dependency group.

A wrong grid is worse than a missing one, so the old tables are left alone, and the command
exits 1, when a new one looks wrong: a park with a well-known shape comes out wrong, too many
of an old table's parks are gone, there are too few parks in all, or too many have no county.
Use ``--accept-shrink`` when parks were meant to go; it skips only the check for lost parks. A
short POTA list, or a download or read that fails, leaves the old tables alone too. The two
tables describe the same boundaries, so they are only ever replaced together.
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db._files import replace_both
from hamcall_db.park_county_table import COUNTY_TABLE_PATH, load_counties, save_counties
from hamcall_db.park_grid_table import TABLE_PATH, load_table, save_table
from hamcall_db.sources import padus
from hamcall_db.sources._gis import require_pyogrio
from hamcall_db.sources.padus_match import ParkMatch, match_parks
from hamcall_db.sources.pota import PotaSource
from hamcall_db.us_locations import load_outlines

__all__ = ["check_counties", "check_table", "main", "summary"]

MIN_POTA_PARKS = 10_000
MIN_TABLE_PARKS = 7_000
MIN_KEPT_PERCENT = 95  # of the old table's parks
MIN_COUNTY_PERCENT = 99  # of the matched parks, leaving out those only in a territory

# Parks whose shape is well known, so a wrong grid list shows a broken match or read.
_MUST_HAVE = {
    "US-4474": ("DN13", "DN14", "DN23", "DN24"),  # Boise National Forest
    "US-0070": ("DN44", "DN45", "DN54", "DN55"),  # Yellowstone
}
_DEATH_VALLEY = "US-0021"
_DEATH_VALLEY_GRID = "DM16"
_DEATH_VALLEY_MIN_GRIDS = 3
_EAGLE_ISLAND = "US-2233"  # small: one grid and no more
_EAGLE_ISLAND_GRIDS = ("DN13",)
_MUST_HAVE_COUNTIES = {
    # Yellowstone, in three states: Park WY, Gallatin MT and Fremont ID.
    "US-0070": ("56029", "30031", "16043"),
}
_EAGLE_ISLAND_COUNTIES = ("16001",)  # Ada

# The first two letters of the grids in the territories, for which we have no county shapes:
# Puerto Rico and the Virgin Islands, Guam and the Northern Marianas, American Samoa, and the
# small Pacific islands. No state has land in any of them.
_TERRITORY_FIELDS = frozenset({"FK", "QK", "AH", "RK", "AI", "AJ", "AK"})

_LISTED = 20  # parks named in one line before "and N more"
_BIGGEST = 10


def _names(references: list[str]) -> str:
    text = ", ".join(references[:_LISTED])
    more = len(references) - _LISTED
    return f"{text} and {more:,} more" if more > 0 else text


def _lost_problem(new: Iterable[str], old: Iterable[str], table: str) -> list[str]:
    """A line when under 95% of the ``old`` parks are in ``new``. ``table`` names the old one."""
    old = set(old)
    lost = sorted(old.difference(new))
    kept = len(old) - len(lost)
    if kept * 100 >= len(old) * MIN_KEPT_PERCENT:
        return []
    return [
        f"only {kept:,} of the old {table}'s {len(old):,} parks are left (under "
        f"{MIN_KEPT_PERCENT}%); lost {_names(lost)}. Use --accept-shrink if that is meant"
    ]


def check_table(new: Mapping[str, ParkMatch], old: Mapping[str, ParkMatch]) -> list[str]:
    """What is wrong with ``new``, one line each. Empty when it may replace ``old``.

    An empty ``old`` means there is nothing to compare with, so no drop is reported.
    """

    def grids(reference: str) -> tuple[str, ...]:
        match = new.get(reference)
        return match.grids if match else ()

    def found(reference: str) -> str:
        return " ".join(grids(reference)) or "no grids"

    problems = []
    for reference, wanted in _MUST_HAVE.items():
        missing = [grid for grid in wanted if grid not in grids(reference)]
        if missing:
            problems.append(f"{reference} lacks {' '.join(missing)}: it has {found(reference)}")

    valley = grids(_DEATH_VALLEY)
    if _DEATH_VALLEY_GRID not in valley or len(valley) < _DEATH_VALLEY_MIN_GRIDS:
        problems.append(
            f"{_DEATH_VALLEY} should have {_DEATH_VALLEY_GRID} and at least "
            f"{_DEATH_VALLEY_MIN_GRIDS} grids: it has {found(_DEATH_VALLEY)}"
        )
    if grids(_EAGLE_ISLAND) != _EAGLE_ISLAND_GRIDS:
        problems.append(
            f"{_EAGLE_ISLAND} should be exactly {' '.join(_EAGLE_ISLAND_GRIDS)}: "
            f"it has {found(_EAGLE_ISLAND)}"
        )

    problems += _lost_problem(new, old, "table")
    if len(new) < MIN_TABLE_PARKS:
        problems.append(f"only {len(new):,} parks, expected at least {MIN_TABLE_PARKS:,}")
    return problems


def check_counties(
    new: Mapping[str, ParkMatch], old: Mapping[str, tuple[str, ...]]
) -> list[str]:
    """What is wrong with the counties in ``new``, one line each. Empty when they are good.

    ``old`` is the old county table. It is empty on the first run, and then no drop is reported.
    """

    def counties(reference: str) -> tuple[str, ...]:
        match = new.get(reference)
        return match.counties if match else ()

    def found(reference: str) -> str:
        return " ".join(counties(reference)) or "no counties"

    problems = []
    for reference, wanted in _MUST_HAVE_COUNTIES.items():
        missing = [fips for fips in wanted if fips not in counties(reference)]
        if missing:
            problems.append(
                f"{reference} lacks counties {' '.join(missing)}: it has {found(reference)}"
            )
    if counties(_EAGLE_ISLAND) != _EAGLE_ISLAND_COUNTIES:
        problems.append(
            f"{_EAGLE_ISLAND} should be in county {' '.join(_EAGLE_ISLAND_COUNTIES)} only: "
            f"it has {found(_EAGLE_ISLAND)}"
        )

    with_county = {reference for reference, match in new.items() if match.counties}
    problems += _lost_problem(with_county, old, "county table")

    in_states = [
        reference
        for reference, match in new.items()
        if any(grid[:2] not in _TERRITORY_FIELDS for grid in match.grids)
    ]
    without = sorted(set(in_states) - with_county)
    if len(without) * 100 > len(in_states) * (100 - MIN_COUNTY_PERCENT):
        problems.append(
            f"{len(without):,} of {len(in_states):,} parks in the states have no county (over "
            f"{100 - MIN_COUNTY_PERCENT}%): {_names(without)}"
        )
    return problems


def summary(new: Mapping[str, ParkMatch], old: Mapping[str, ParkMatch]) -> str:
    """What changed from ``old`` to ``new``, and the parks with the most grids."""
    gained = sorted(set(new) - set(old))
    lost = sorted(set(old) - set(new))
    biggest = sorted(new, key=lambda reference: (-len(new[reference].grids), reference))
    lines = [f"US park grid table: {len(new):,} parks (was {len(old):,})"]
    for label, references in (("Gained", gained), ("Lost", lost)):
        names = f": {_names(references)}" if references else ""
        lines.append(f"{label} {len(references):,}{names}")
    county_counts = [len(match.counties) for match in new.values() if match.counties]
    lines.append(
        f"{len(county_counts):,} parks have a county, and "
        f"{sum(count > 1 for count in county_counts):,} of them have several"
    )
    lines.append("Most grids:")
    lines.extend(f"  {ref}  {len(new[ref].grids)} grids" for ref in biggest[:_BIGGEST])
    return "\n".join(lines)


app = typer.Typer(add_completion=False, help="Rebuild the US park tables from PAD-US.")


@app.command()
def build(
    work_dir: Annotated[Path, typer.Option(help="Folder for downloads.")] = Path("data/work"),
    out: Annotated[
        Path, typer.Option(help="Grid table to replace. The county table is next to it.")
    ] = TABLE_PATH,
    workers: Annotated[int, typer.Option(min=1, help="Processes reading PAD-US.")] = 3,
    retry_hours: Annotated[
        float,
        typer.Option(min=0, help="Hours to keep trying the PAD-US download, even after a 404."),
    ] = 0,
    accept_shrink: Annotated[
        bool, typer.Option("--accept-shrink", help="Allow many old parks to be gone.")
    ] = False,
) -> None:
    require_pyogrio("padus")  # before the big download, which would be wasted without it
    counties_out = out.with_name(COUNTY_TABLE_PATH.name)
    old = load_table(out) if out.exists() else {}
    old_counties = load_counties(counties_out) if counties_out.exists() else {}

    pota = PotaSource(programs=["US"])
    # parse() reads every list in the day's cache, where a nightly build run here leaves other
    # programs' parks too. ``country`` is the program each park's list came from.
    parks = [park for park in pota.parse(pota.download(work_dir)) if park.country == "US"]
    if len(parks) < MIN_POTA_PARKS:
        typer.echo(
            f"POTA returned only {len(parks):,} US parks (expected at least "
            f"{MIN_POTA_PARKS:,}); keeping {out}",
            err=True,
        )
        raise typer.Exit(1)

    padus_dir = work_dir / "data" / "raw" / "padus" / padus.PADUS_EDITION
    gdb = padus.unpack(padus.download(padus_dir, retry_for=retry_hours * 3600), padus_dir)
    points = [
        (park.reference, park.lat, park.lon)
        for park in parks
        if park.lat is not None
        and park.lon is not None
        and math.isfinite(park.lat)
        and math.isfinite(park.lon)
    ]
    units, near = padus.read_units(gdb, points, counties=load_outlines(), workers=workers)
    new = match_parks(parks, units, near)

    problems = check_table(new, {} if accept_shrink else old)
    problems += check_counties(new, {} if accept_shrink else old_counties)
    for problem in problems:
        typer.echo(f"PROBLEM: {problem}", err=True)
    if problems:
        typer.echo(summary(new, old))
        typer.echo(f"Keeping the old tables in {out.parent}", err=True)
        raise typer.Exit(1)

    out.parent.mkdir(parents=True, exist_ok=True)
    # The new tables are written in a folder of their own, next to the old ones, and moved over
    # them only when both are complete.
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".park-grids-") as name:
        new_dir = Path(name)
        new_grids, new_counties = new_dir / out.name, new_dir / counties_out.name
        save_table(new, new_grids)
        save_counties(new, new_counties)
        replace_both([(new_grids, out), (new_counties, counties_out)], new_dir)
    typer.echo(summary(new, old))
    typer.echo(f"Wrote {out} and {counties_out}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
