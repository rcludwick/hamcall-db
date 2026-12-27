# Lookup tables

This folder holds two tables that the nightly build reads: `grids.json.gz` for people's
grids and [`us_park_grids.csv`](#us_park_gridscsv) for US parks.

## grids.json.gz

`grids.json.gz` is what `hamcall_db.geocode.LookupGeocoder` reads to give a record its
grid: the 4-character Maidenhead square, never the 6-character one (mem-e3fd). The nightly
build only reads this file. It makes no network request for it.

### Shape

It is one JSON object, gzipped:

```
{"postal": {country: {code: grid}},
 "town":   {country: {state: {name: grid}}}}
```

- **Countries** are in upper case (`UNITED STATES`). The US territories (PR, GU, VI, AS,
  MP) are under the United States, because they use US ZIP codes.
- **Codes** are cut to what `geocode._postal_key` looks up: 5 digits in the US, 3
  characters in Canada, and the whole code without spaces or hyphens elsewhere.
- **States** are spelled the way each regulator's records spell them (`TX`, `ON`, `NSW`,
  `SP`, `SANTA FE`). State `""` means "any state". Norway, Germany and Poland have only
  that one.
- **Names** have been through `geocode.norm_place`: no accents, upper case, single spaces.

The geocoder tries the postcode, then the town in the record's state. It uses the
any-state names only for a record with no state. A town that isn't found in its own state
gets no grid, because a town of the same name elsewhere would nearly always be wrong.

### How shared names are settled

A postcode that covers several places takes the grid most of them fall in. A tie takes the
alphabetically first grid.

A town name shared by several towns is kept only if they all fall in one grid, or if the
largest has at least ten times the people of the next. Otherwise the name is left out, and
the record's grid stays empty. Within a state, places from the postcode file fill in names
the city list lacks, and only when all places of that name share a grid.

### Rebuilding it

Run this by hand, about once a year:

```bash
uv run python -m hamcall_db.build_grid_table
```

It downloads 14 files into `data/raw/geonames/<date>/`, skips any already there, and
rewrites `grids.json.gz`. The same input always gives the same bytes, so `git diff` shows a
change only when GeoNames changed.

### Source and license

[GeoNames](https://www.geonames.org/), CC BY 4.0: the
[postcode files](https://download.geonames.org/export/zip/) and
[`cities500`](https://download.geonames.org/export/dump/), its list of places with 500 or
more people. Attribution is required. The current table was built from the files of
2026-12-22.

## us_park_grids.csv

The grid lists of US POTA parks. Each line is `reference,confidence,grids`, with the
4-character grids separated by spaces. `hamcall_db/park_grid_table.py` reads it, and adds
the grid of POTA's point when it builds the published rows.

It is made from [PAD-US](https://www.usgs.gov/programs/gap-analysis-project/science/pad-us-data-download)
4.1 (USGS, public domain; NOTICE 7) and POTA's list of US parks. A park is in the table
only when a boundary matches it safely, by the rules in `hamcall_db/sources/padus_match.py`.
The table built on 2026-12-26 held 8,364 parks.

A list holds the grids of the boundary pieces that matched, so it can be incomplete. PAD-US
draws a park in pieces, and pieces recorded under another name are missed. Long trails and
scattered wetland districts are affected most, even at `high` confidence, which describes
the name match only.

PAD-US's proclamation outlines, the areas within which an agency may acquire land, are
left out: much of such an area can be private land. Easements, which are agreements on land
someone else owns, count only within 2 km of the park's point, because PAD-US often names
them after a refuge that is far away.

### Rebuilding it

The `Park grids` workflow (`.github/workflows/park-grids.yml`) does this on the 1st of each
month, Mountain time, and can be started by hand. To run it yourself:

```bash
uv run --group padus hamcall-db-park-grids
```

It downloads PAD-US (about 1.5 GB) into `data/work/`, or reuses a copy already there. Each
of its 3 reading processes needs about 850 MB of memory. It leaves the old table alone, and
exits 1, when a well-known park comes out wrong, when more than 5% of the old table's parks
are gone, or when there are too few parks in all. `--accept-shrink` skips the 5% check.
Use it by hand only, after looking at the list of lost parks.

### Moving to a new PAD-US edition

USGS gives each edition a new address, so this is a change made by hand:

1. Find the new edition's item page, starting from the PAD-US download page above.
2. In `hamcall_db/sources/padus.py`, change `PADUS_EDITION`, `PADUS_ITEM_URL`,
   `PADUS_FILE_NAME` and `PADUS_DOWNLOAD_URL` together, and the values pinned in
   `tests/test_padus.py`.
3. Run the rebuild and read its summary. Look at any lost parks before accepting them.
4. Copy the citation from the item page into NOTICE source 7, and change the edition
   number in README, `docs/site/about/`, this file and the release notes in
   `.github/workflows/release.yml` (`tests/test_park_grids_workflow.py` checks those).
