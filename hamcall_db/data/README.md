# Lookup tables

This folder holds the tables that the nightly build reads:

- [`grids.json.gz`](#gridsjsongz), for people's grids;
- [`us_park_grids.csv` and `us_park_counties.csv`](#us_park_gridscsv), for US parks;
- [`us_grid_lookup.parquet` and `us_county_outlines.geojson.gz`](#us_grid_lookupparquet-and-us_county_outlinesgeojsongz),
  for finding the county of a place in the US.

A person's grid never has more than 4 characters. The one table here with 6-character grids,
`us_grid_lookup.parquet`, is pure geography: there is no callsign and no person in it.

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

The grid lists of US POTA parks. The [county lists](#us_park_countiescsv) of the same parks are
in a second file, made in the same run. Each line is `reference,confidence,grids`, with the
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

### us_park_counties.csv

The counties of the same boundaries. Each line is `reference,counties`, with the Census
Bureau's 5-digit county codes separated by spaces:

```
US-4474,16001 16003 16015 16037 16039 16045 16085
```

`hamcall_db/park_county_table.py` reads it. It adds the names, and the county of POTA's own map
point when the list lacks it.

A park's boundary often follows a county line, and two maps never draw a line in quite the
same place. So a county is listed only when the park reaches more than 200 m into it, measured
from every other county. In Alaska the map projection makes that about 165 to 240 m. A park that
reaches that far into no county gets the one that holds most of it.

What to know about the table built on 2026-12-26:

- 48 matched parks lack the county of POTA's point. The published rows add it, with `low`
  confidence.
- 13 parks list a county in a state that POTA doesn't name for them. For 10 of them the boundary
  lies in a state POTA names and also reaches into a second one, as Pisgah National Forest does
  into Tennessee.
- For the other three the matched boundary lies only in the neighbouring state: Campbell Falls
  State Park (US-1655: Connecticut by POTA, matched in Massachusetts), Allegheny Reservoir WMA
  (US-9037: New York, matched in Pennsylvania) and Walls of Jericho (US-6275: Tennessee, matched
  in Alabama). The match may be wrong, so all the published rows of these parks are `low`. An app
  should ask the person, or compare `state` with the park's `location_desc`.
- 4 matched parks have no county: small islands, a pier and an underwater preserve. They are
  missing from this file.
- Parks in the territories are missing too. There are no county shapes for them here.
- A list can be incomplete, so one `high` row does not prove that a park lies in one county. A
  county the park reaches 200 m or less into gets no row, though the park may hold a long strip
  of it. Fairfax Stone (US-1812) lists Tucker County as `high`, and Grant County holds 21% of it.
  Roberto Clemente (US-2130) lists Bronx County as `high`, and New York County holds 14%.
  US-7154 lists Monroe County, Arkansas as `medium`, and Phillips County holds 24%.
- 768 parks overlap at least one county that has no row. In 69 such a county holds at least 1% of
  the park, and in 15 at least 5%.
- Boundary pieces that PAD-US records under another name are missed, as for the grids.
- Near a county line, use the exact point and the county outlines.

### Rebuilding both park tables

The `Park grids` workflow (`.github/workflows/park-grids.yml`) does this on the 1st of each
month, Mountain time, and can be started by hand. To run it yourself:

```bash
uv run --group padus hamcall-db-park-grids
```

If the PAD-US server is down, the command gives up after about 8 minutes, or at once when the
server says the file isn't there (a 404). The monthly job adds `--retry-hours 4`: it keeps
trying for 4 hours, through a 404 too, because an outage can look like a missing file.

It downloads PAD-US (about 1.5 GB) into `data/work/`, or reuses a copy already there. Each
of its 3 reading processes needs about 1.75 GB of memory, and the whole run about 5.1 GB. On a
Mac with 14 cores it took 197 seconds. It leaves both old tables alone, and exits 1, when a
well-known park comes out wrong in either, when more than 5% of an old table's parks are gone,
or when there are too few parks in all. `--accept-shrink` skips the 5% check.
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

## us_grid_lookup.parquet and us_county_outlines.geojson.gz

These two answer the question "which county is this?" for the 50 states and DC. The nightly
build checks that it can read them and publishes them as they are.

Take a click on a map near Boise. Its 6-character grid square, or *cell*, is `DN13vo`: 5 minutes
of longitude by 2.5 minutes of latitude, about 7 km by 4.6 km there. The grid table has a single
row for it, Ada County. The cell `DN13wr` has two rows, 95% Boise County and 5% Ada County, so
there an app needs the exact point and the county outlines.

- `us_grid_lookup.parquet` has one row per cell and county, and one per cell and neighbouring
  country: 405,249 rows for 326,578 cells in the files built on 2026-12-26.
- `us_county_outlines.geojson.gz` has one shape per county, or two where an ITU zone line crosses
  it: 3,223 shapes of 3,143 counties. `county_fips` and `itu_zone` together name a shape.

Every column is described on the site, in `docs/site/about/datasets.md`.

### Where the facts come from

| Fact | Source |
|---|---|
| County shapes | Census Bureau, 1:500,000 county boundaries of 2024 |
| Connecticut's counties | the same file for 2021, the last with the eight counties TQSL still uses |
| The border with Canada and Mexico | Census Bureau, TIGER/Line international boundary of 2024 |
| County spellings, DXCC entity, CQ zone, allowed ITU zones | TQSL's configuration, version 11.34, in `tqsl_us_locations.json` |
| Census names that TQSL spells differently | `tqsl_county_names.csv`, checked one by one |
| The ITU zone lines | 141° W in Alaska, 110° W and 90° W in 12 more states, from the zone table for ARRL's IARU HF contest |

TQSL is the program that signs logs for ARRL's Logbook of The World, which accepts a county only
in TQSL's spelling. The Census files are in the public domain (NOTICE 32). TQSL's configuration
is under TrustedQSL's own permissive licence (NOTICE 33).

### What these files can't tell you

- **The county lines are slightly simplified.** A point very close to a line can come out in the
  wrong county. That is why the grid table also lists every county and country within 300 m of a
  cell, with `area_share` 0. Such a row is a near miss.
- **A cell that isn't listed is not covered.** It is open water, or wholly outside the US.
- **Some cells have no `is_main` row**, because every US row in them is a near miss. There are
  1,170 such cells, and 647 of them have no Canada or Mexico row either. Don't fill in a county
  from them without asking the operator.
- **An empty `area_share` means the share isn't known.** The neighbouring country is always listed
  in a border cell, but in 176 of them its share couldn't be settled. `BP99mp`, for example, is
  truly in Canada. Other cells that lie wholly or nearly in Canada or Mexico have the
  neighbour's real share.
- **US water can count in a neighbour's share.** The county shapes hold land only. Where a cell also
  has a piece with US land, another piece that is really US water counts as the neighbour's.
- **Don't take a zone from a share-0 row as certain.** A row's `itu_zone` is that of the cell. In 224
  cells just east of 141° W, Alaska is only a near miss, with ITU zone 2. Such a row can lack a
  matching shape when joined on `county_fips` and `itu_zone`, because the county itself has
  nothing on that side of the line. The same happens in 20 cells beside 110° W, in Utah and
  Arizona.
- **A point exactly on an ITU line** gets the piece to the east.
- **Wyoming is split at 110° W**, with zone 6 to the west. TQSL allows zones 6 and 7 there, while
  ARRL's contest table puts the whole state in zone 7.
- **`country` is `United States` for Alaska and Hawaii too.** Use `dxcc` to tell them apart: 6 and
  110, against 291 for the other states.
- **`tqsl_county` is empty for DC**, where TQSL has no county.

### Rebuilding them

County lines change about once a year, so this is done by hand, about once a year:

```bash
uv run --group padus hamcall-db-us-locations
```

It downloads the three Census files (about 25 MB) into `data/work/`, or reuses copies already
there, and builds both files together. Then it checks them: every county name and zone against
TQSL's list, a set of places and cells whose county is well known, and 3,000 random points
that must agree between the two files. When anything is wrong it prints the problem, exits 1
and leaves both old files alone. The same input always gives the same bytes. Each rebuild that
changes them adds about 8 MB to the repository.

To move to newer Census files:

1. Change the addresses in `hamcall_db/sources/census.py`, and those in `tests/test_census.py`.
   Keep 2021 for Connecticut for as long as TQSL has its eight counties.
2. If TQSL has a newer configuration, look at what changed in its US states and counties. Make
   `tqsl_us_locations.json` again with `read_tqsl_config` in `hamcall_db/us_places.py`, and check
   that TrustedQSL's licence is still the one in NOTICE 33.
3. Run the rebuild. A new or renamed county shows up as a name TQSL lacks. Find TQSL's name for it
   and add a line to `tqsl_county_names.csv`.
4. Rebuild the [park tables](#rebuilding-both-park-tables), which reads the new outlines, and run
   the tests (`uv run --group padus pytest -n auto`). Then commit `us_grid_lookup.parquet`,
   `us_county_outlines.geojson.gz`, `us_park_grids.csv` and `us_park_counties.csv` together. If
   the outlines drop a county code that the old park county table still lists, every nightly
   build ships no park counties until the park tables are rebuilt.
5. Compare the printed summary with the numbers above, and change the years and numbers here, in
   NOTICE 32 and on the site.
