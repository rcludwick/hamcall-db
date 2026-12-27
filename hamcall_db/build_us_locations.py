"""Rebuild the US grid table and the US county outlines in ``hamcall_db/data``.

    uv run --group padus hamcall-db-us-locations

This is run by hand about once a year, when the Census Bureau has new county shapes, and never
by the nightly build. It downloads three Census files (about 25 MB, kept under
``<work-dir>/data/raw/census/``), works out both files with :mod:`hamcall_db.us_locations`, and
checks them. Reading the Census files needs pyogrio, from the ``padus`` dependency group.

A wrong county that looks certain is the worst these files can hold, because an app would sign
it into Logbook of The World. So when :func:`check_locations` finds anything wrong, or a
download or read fails, both old files stay as they are and the command exits with an error.
The two files describe the same shapes, so they are only ever replaced together.
"""

from __future__ import annotations

import os
import random
import shutil
import tempfile
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Annotated

import polars as pl
import typer

from hamcall_db.sources import census
from hamcall_db.sources._gis import require_pyogrio
from hamcall_db.us_locations import (
    GRID_TABLE_PATH,
    OUTLINES_PATH,
    Outline,
    OutlineIndex,
    grid_rows,
    load_outlines,
    outlines,
    save_outlines,
)
from hamcall_db.us_places import RETIRED_TQSL_COUNTIES, load_tqsl

__all__ = ["check_locations", "main", "summary"]

# DC included. The 2024 file has 3,144 in the 50 states and DC; Connecticut's 9 planning
# regions make way for its 8 counties.
COUNTY_COUNT = 3_143
MIN_CELLS = 325_000

# Places whose county is well known: name, latitude, longitude, TQSL's county.
_KNOWN_POINTS = (
    ("Boise", 43.6150, -116.2023, "Ada"),
    ("Fairfax City", 38.8462, -77.3064, "Fairfax City"),
    ("Hartford", 41.7658, -72.6734, "Hartford"),
)
# The cells just west and just east of each ITU zone line, with their state and zone.
_KNOWN_ZONES = (
    ("DN46xa", "MT", 6),  # 110 degrees west
    ("DN56aa", "MT", 7),
    ("EN44xa", "WI", 7),  # 90 degrees west
    ("EN54aa", "WI", 8),
    ("BP90lc", "AK", 1),  # 141 degrees west
    ("BP90mc", "AK", 2),
)

_SAMPLES = 3_000
_SEED = 20261226

_Facts = set[tuple[str, str, str | None, int, int]]  # state, fips, tqsl_county, itu, cq


def check_locations(table: pl.DataFrame, outlines: Sequence[Outline]) -> list[str]:
    """What is wrong with the grid table and the outlines, one line each. Empty when good."""
    us_rows = table.filter(pl.col("state").is_not_null())
    table_facts: _Facts = set(
        us_rows.select("state", "county_fips", "tqsl_county", "itu_zone", "cq_zone")
        .unique()
        .iter_rows()
    )
    outline_facts: _Facts = {
        (o.state, o.fips, o.tqsl_county, o.itu_zone, o.cq_zone) for o in outlines
    }
    problems = [
        *_check_facts("grid table", table_facts),
        *_check_facts("outlines", outline_facts),
    ]
    cells = table["grid6"].n_unique()
    if cells < MIN_CELLS:
        problems.append(f"grid table: {cells:,} cells, expected at least {MIN_CELLS:,}")

    index = OutlineIndex(outlines)
    for place, lat, lon, wanted in _KNOWN_POINTS:
        outline = index.at(lat, lon)
        found = outline.tqsl_county if outline else "nothing"
        if found != wanted:
            problems.append(f"outlines: {place} should be in {wanted}, found {found}")
    return [*problems, *_check_known_cells(table), *_check_agreement(us_rows, index)]


def _check_facts(file: str, facts: _Facts) -> Iterable[str]:
    """Compare the counties and zones in one of the files with TQSL's lists."""
    tqsl = load_tqsl()
    counties = {(state, name) for state, entry in tqsl.items() for name in entry.counties}
    # DC has no county in TQSL, and so no name here.
    names = {(state, name) for state, _, name, _, _ in facts if (state, name) != ("DC", None)}
    for state, name in sorted(names - counties, key=str):
        yield f"{file}: TQSL has no county {state} {name}"
    for state, name in sorted(counties - names - RETIRED_TQSL_COUNTIES):
        yield f"{file}: TQSL's county {state} {name} is missing"

    for state, itu, cq in sorted({(state, itu, cq) for state, _, _, itu, cq in facts}):
        if state not in tqsl or (itu, cq) not in tqsl[state].zones:
            yield f"{file}: TQSL has no ITU zone {itu} with CQ zone {cq} in {state}"

    count = len({fips for _, fips, *_ in facts})
    if count != COUNTY_COUNT:
        yield f"{file}: {count:,} counties, expected {COUNTY_COUNT:,}"


def _check_known_cells(table: pl.DataFrame) -> Iterable[str]:
    # Peace Arch State Park, a sliver of US land on the Canadian border.
    peace_arch = table.filter(grid6="CN89oa")
    if "Whatcom" not in peace_arch["county"]:
        yield "grid table: CN89oa should have Whatcom"
    if 1 not in peace_arch["dxcc"]:
        yield "grid table: CN89oa should have Canada, dxcc 1"

    # Just north of 49 degrees north, with the border just south of it. The simplified shape of
    # Okanogan County strays into the first one.
    for cell in ("DN09ba", "DN19ma"):
        canada = table.filter(grid6=cell, dxcc=1)["area_share"].to_list()
        if len(canada) != 1 or canada[0] is None or canada[0] <= 0.9:
            yield f"grid table: {cell} should be nearly all Canada"

    if table.filter(grid6="DN13vo").select("county", "area_share").rows() != [("Ada", 1.0)]:
        yield "grid table: DN13vo should be all Ada"

    for cell, state, zone in _KNOWN_ZONES:
        rows = table.filter(grid6=cell).select("state", "itu_zone").unique().sort("itu_zone").rows()
        if rows != [(state, zone)]:
            found = ", ".join(f"{found_state} {found_zone}" for found_state, found_zone in rows)
            yield (
                f"grid table: {cell} should be in {state}, ITU zone {zone}, "
                f"found {found or 'nothing'}"
            )


def _check_agreement(us_rows: pl.DataFrame, index: OutlineIndex) -> Iterable[str]:
    """Look up points inside random cells in the outlines, and compare with the cells' rows."""
    cells = us_rows["grid6"].unique().sort().to_list()
    if not cells:
        return
    chance = random.Random(_SEED)
    points = []
    for cell in chance.choices(cells, k=_SAMPLES):
        west, south = _corner(cell)
        points.append((cell, south + chance.random() / 24, west + chance.random() / 12))

    listed: dict[str, set[tuple[str, int, int]]] = {}
    sampled = us_rows.filter(pl.col("grid6").is_in(sorted({cell for cell, _, _ in points})))
    for cell, *facts in sampled.select("grid6", "county_fips", "itu_zone", "cq_zone").iter_rows():
        listed.setdefault(cell, set()).add(tuple(facts))

    wrong = []
    for cell, lat, lon in points:
        outline = index.at(lat, lon)
        if outline and (outline.fips, outline.itu_zone, outline.cq_zone) not in listed[cell]:
            wrong.append((cell, lat, lon, outline))
    if wrong:
        cell, lat, lon, outline = wrong[0]
        yield (
            f"the files disagree at {len(wrong):,} of {_SAMPLES:,} sample points: at {lat:.5f}, "
            f"{lon:.5f} the outlines have county {outline.fips} with ITU zone "
            f"{outline.itu_zone} and CQ zone {outline.cq_zone}, which {cell} lacks"
        )


def _corner(cell: str) -> tuple[float, float]:
    """The longitude and latitude of a cell's south-west corner."""
    column, row = (
        (ord(cell[i]) - ord("A")) * 240 + int(cell[i + 2]) * 24 + ord(cell[i + 4]) - ord("a")
        for i in (0, 1)
    )
    return column / 12 - 180, row / 24 - 90


def summary(table: pl.DataFrame, outlines: Sequence[Outline]) -> str:
    """The size of both files, in numbers worth comparing with the last build's."""
    us_rows = table.filter(pl.col("state").is_not_null())
    neighbours = table.filter(pl.col("state").is_null())
    per_cell = us_rows.group_by("grid6").agg(
        pl.len().alias("listed"), (pl.col("area_share") > 0).sum().alias("touching")
    )
    return "\n".join((
        f"Grid table: {table['grid6'].n_unique():,} cells, {len(table):,} rows",
        f"  {(per_cell['touching'] > 1).mean() or 0:.1%} of the cells touch several counties; "
        f"with near misses, {(per_cell['listed'] > 1).mean() or 0:.1%} list several",
        f"  {len(neighbours):,} rows for Canada or Mexico, "
        f"{neighbours['area_share'].null_count():,} of them without an area share",
        f"Outlines: {len(outlines):,} shapes of {len({o.fips for o in outlines}):,} counties",
    ))


def _replace_both(new: Sequence[tuple[Path, Path]], spare_dir: Path) -> None:
    """Move two new files over their targets, given as (new file, target). Both, or neither.

    When the second can't be moved, the first target gets its old content back, from a copy
    kept in ``spare_dir``. All the files are on one disk, so each move is a single step.
    """
    (first, first_target), (second, second_target) = new
    old = None
    if first_target.exists():
        old = spare_dir / f"old-{first_target.name}"
        shutil.copy2(first_target, old)
    os.replace(first, first_target)
    try:
        os.replace(second, second_target)
    except BaseException:  # Ctrl-C too
        if old:
            os.replace(old, first_target)
        else:
            first_target.unlink()
        raise


app = typer.Typer(
    add_completion=False, help="Rebuild the US grid table and county outlines from Census files."
)


@app.command()
def build(
    work_dir: Annotated[Path, typer.Option(help="Folder for downloads.")] = Path("data/work"),
    out_dir: Annotated[
        Path, typer.Option(help="Folder of the two files to replace.")
    ] = GRID_TABLE_PATH.parent,
) -> None:
    require_pyogrio("padus")  # before the downloads, which would be wasted without it
    counties, border = census.read(census.download(work_dir / "data" / "raw" / "census"))

    out_dir.mkdir(parents=True, exist_ok=True)
    # The new files are built next to the old ones, in a folder of their own, and moved over
    # them only when they are complete and checked.
    with tempfile.TemporaryDirectory(dir=out_dir, prefix=".us-locations-") as name:
        new_dir = Path(name)
        new_table, new_outlines = new_dir / GRID_TABLE_PATH.name, new_dir / OUTLINES_PATH.name
        grid_rows(counties, border).write_parquet(new_table)
        new_table.chmod(0o644)
        save_outlines(outlines(counties), new_outlines)

        # Check what was written, by reading it back the way an app would.
        table, shapes = pl.read_parquet(new_table), load_outlines(new_outlines)
        problems = check_locations(table, shapes)
        for problem in problems:
            typer.echo(f"PROBLEM: {problem}", err=True)
        typer.echo(summary(table, shapes))
        if problems:
            typer.echo(f"Keeping the old files in {out_dir}", err=True)
            raise typer.Exit(1)

        targets = [(new, out_dir / new.name) for new in (new_table, new_outlines)]
        _replace_both(targets, new_dir)
    for _, target in targets:
        typer.echo(f"Wrote {target} ({target.stat().st_size:,} bytes)")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
