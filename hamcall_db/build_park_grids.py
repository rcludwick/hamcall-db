"""Rebuild ``hamcall_db/data/us_park_grids.csv``, the full grid lists of US parks.

    uv run --group padus hamcall-db-park-grids

This is run about once a month, never by the nightly build. It takes POTA's list of US
parks, downloads PAD-US (about 1.5 GB, kept under ``<work-dir>/data/raw/padus/``), matches
the parks to its boundaries and writes the table :mod:`hamcall_db.park_grid_table` reads.
Reading the boundaries needs pyogrio, from the ``padus`` dependency group.

A wrong grid is worse than a missing one, so the old table is left alone, and the command
exits 1, when the new one looks wrong: a park with a well-known shape comes out wrong, too
many of the old table's parks are gone, or there are too few parks in all. Use
``--accept-shrink`` when parks were meant to go; it skips only that one check. A short
POTA list, or a download or read that fails, leaves the old table alone too.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db.park_grid_table import TABLE_PATH, load_table, save_table
from hamcall_db.sources import padus
from hamcall_db.sources._gis import require_pyogrio
from hamcall_db.sources.padus_match import ParkMatch, match_parks
from hamcall_db.sources.pota import PotaSource

__all__ = ["check_table", "main", "summary"]

MIN_POTA_PARKS = 10_000
MIN_TABLE_PARKS = 7_000
MIN_KEPT_PERCENT = 95  # of the old table's parks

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

_LISTED = 20  # parks named in one line before "and N more"
_BIGGEST = 10


def _names(references: list[str]) -> str:
    text = ", ".join(references[:_LISTED])
    more = len(references) - _LISTED
    return f"{text} and {more:,} more" if more > 0 else text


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

    lost = sorted(set(old) - set(new))
    kept = len(old) - len(lost)
    if kept * 100 < len(old) * MIN_KEPT_PERCENT:
        problems.append(
            f"only {kept:,} of the old table's {len(old):,} parks are left (under "
            f"{MIN_KEPT_PERCENT}%); lost {_names(lost)}. Use --accept-shrink if that is meant"
        )
    if len(new) < MIN_TABLE_PARKS:
        problems.append(f"only {len(new):,} parks, expected at least {MIN_TABLE_PARKS:,}")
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
    lines.append("Most grids:")
    lines.extend(f"  {ref}  {len(new[ref].grids)} grids" for ref in biggest[:_BIGGEST])
    return "\n".join(lines)


app = typer.Typer(add_completion=False, help="Rebuild the US park grid table from PAD-US.")


@app.command()
def build(
    work_dir: Annotated[Path, typer.Option(help="Folder for downloads.")] = Path("data/work"),
    out: Annotated[Path, typer.Option(help="Table to replace.")] = TABLE_PATH,
    workers: Annotated[int, typer.Option(min=1, help="Processes reading PAD-US.")] = 3,
    accept_shrink: Annotated[
        bool, typer.Option("--accept-shrink", help="Allow many old parks to be gone.")
    ] = False,
) -> None:
    require_pyogrio("padus")  # before the big download, which would be wasted without it
    old = load_table(out) if out.exists() else {}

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
    gdb = padus.unpack(padus.download(padus_dir), padus_dir)
    points = [
        (park.reference, park.lat, park.lon)
        for park in parks
        if park.lat is not None
        and park.lon is not None
        and math.isfinite(park.lat)
        and math.isfinite(park.lon)
    ]
    units, near = padus.read_units(gdb, points, workers=workers)
    new = match_parks(parks, units, near)

    problems = check_table(new, {} if accept_shrink else old)
    for problem in problems:
        typer.echo(f"PROBLEM: {problem}", err=True)
    if problems:
        typer.echo(summary(new, old))
        typer.echo(f"Keeping {out}", err=True)
        raise typer.Exit(1)

    out.parent.mkdir(parents=True, exist_ok=True)
    save_table(new, out)
    typer.echo(summary(new, old))
    typer.echo(f"Wrote {out}")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
