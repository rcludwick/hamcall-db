# Published files

*Last reviewed: 2026-12-26. Counts and sizes on this page were read from the
published files on 2026-11-13, except where another date is given.*

Run this and you have the whole callsign dataset on your disk:

```bash
gh release download latest --repo rcludwick/hamcall-db
```

On 2026-11-13 that fetched five files, all from the build of that night
(`gh release view latest`):

| File | Size | What it holds |
|---|--:|---|
| `hamcall-db-2026-11-13.parquet` | 24.8 MB | One row per callsign, as of that night |
| `hamcall-db-history-2026-11-13.parquet` | 15.6 MB | Every past state of each callsign |
| `hamcall-db-2026-11-13.db` | 326 MB | The same data as a SQLite database |
| `hamcall-db-pota-parks-2026-11-13.parquet` | 0.9 MB | Parks on the Air park directory |
| `hamcall-db-pota-park-grids-2026-11-13.parquet` | 0.1 MB | Grid squares found for each park |

Later builds add three more. Their sizes are from 2026-12-26
(`hamcall_db/data/`, and a park-county file built from it):

| File | Size | What it holds |
|---|--:|---|
| `hamcall-db-pota-park-counties-YYYY-MM-DD.parquet` | 0.1 MB | Counties found for each US park |
| `hamcall-db-us-grid-lookup-YYYY-MM-DD.parquet` | 1.7 MB | Every county in each 6-character US grid cell |
| `hamcall-db-us-county-outlines-YYYY-MM-DD.geojson.gz` | 6.5 MB | The shape of every US county |

Sources are on the [sources page](sources.md) and licences on the
[licensing page](licensing.md).

## Where each file lives

The project publishes in two places. A **GitHub release** is a set of
downloadable files attached to a tag in the
[repository](https://github.com/rcludwick/hamcall-db/releases). The **static
API** is a set of JSON files served from this site under
[`api/v1/`](https://rcludwick.github.io/hamcall-db/api/v1/index.json), which
any program can fetch with no account or token.

| Files | Where | Refreshed |
|---|---|---|
| Callsign dataset: current, history, SQLite, POTA parks, park grids, park counties, US grid table, US county outlines | [`latest`](https://github.com/rcludwick/hamcall-db/releases/tag/latest) release, and a dated `hamcall-db-YYYY-MM-DD` release per build | Nightly (cron `17 0 * * *` in `.github/workflows/release.yml`) |
| Park grids derived from OpenStreetMap | [`latest-osm`](https://github.com/rcludwick/hamcall-db/releases/tag/latest-osm) release, and dated `hamcall-db-osm-YYYY-MM-DD` releases | Only when the build produces OpenStreetMap rows; newest files dated 2026-11-02 |
| Reflector directory as JSON | `api/v1/reflectors.json` and one file per network | Nightly, from a VPS (`deploy/vps/`) |
| DMR talkgroup lists | `api/v1/reflectors/dmr/<system>/talkgroups.json` | Rotating, up to 40 lists a night |
| AllStar node directory | [`api/v1/allstar.json`](https://rcludwick.github.io/hamcall-db/api/v1/allstar.json) | Nightly, from the same VPS |
| EchoLink directory | [`api/v1/echolink.json`](https://rcludwick.github.io/hamcall-db/api/v1/echolink.json) ([page](../echolink.md)) | Nightly, from the same VPS |
| Satellites and elements | `api/v1/satellites/` ([page](../satellites.md)) | Nightly, from the same VPS |
| Reflector directory as Parquet and SQLite | [`latest-reflectors`](https://github.com/rcludwick/hamcall-db/releases/tag/latest-reflectors) release | Last published 2026-08-26; not refreshed nightly |

`YYYY-MM-DD` in a file name is the date of the build that made it. The
`latest` release keeps the same tag and has its files replaced each night, so
read the build date from the file names, not from the release date. If you
need the same bytes again next month, download from the dated tag instead.

## The callsign dataset

### Current state: `hamcall-db-YYYY-MM-DD.parquet`

Parquet is a column-oriented file format that pandas, Polars, DuckDB and
most data tools read directly. This file has one row per callsign: 1,075,947
rows on 2026-11-13, each callsign appearing once, sorted by callsign. The
rows come from nine national registers, named in the `source` column.

Try it with DuckDB:

```sql
SELECT callsign, city, state, grid, source
FROM 'hamcall-db-2026-11-13.parquet'
WHERE callsign = 'W1AW';
```

The file has 23 columns, in this order (`Record` in `hamcall_db/models.py`).
The column list is the project's contract with the programs that read it:
new columns may be added, but existing ones are never removed or renamed
without a breaking-change notice (`hamcall_db/models.py`).

| # | Column | Type | Meaning | Filled by |
|--:|---|---|---|---|
| 1 | `callsign` | string | The callsign, upper case. One row each | All sources |
| 2 | `first_name` | string | Holder's first name | Sources that publish names; null for ACMA persons and UKE individuals |
| 3 | `last_name` | string | Holder's last name, or the organisation's name | As `first_name`; UKE fills it for clubs only |
| 4 | `city` | string | City, town, suburb or municipality | All sources except URSEC |
| 5 | `county` | string | US county | FCC only |
| 6 | `state` | string | State, province or region, as the source words it | Most sources |
| 7 | `postal_code` | string | Postal code. For Canada, the first 3 characters only | FCC, ISED, BNetzA, Nkom, ACMA organisations; not Anatel, ENACOM, UKE or URSEC |
| 8 | `country` | string | DXCC entity of the callsign (see below) | Every row, from `cty.dat` |
| 9 | `dxcc` | int64 | DXCC entity number | Every row, from `cty.dat` |
| 10 | `grid` | string | 4-character Maidenhead grid square, such as `DN13` | All sources except URSEC (2026-12-22) |
| 11 | `license_class` | string | Licence class, in the source's own wording | Most sources |
| 12 | `source` | string | Which register the row came from: one of nine tags | All sources |
| 13 | `synced_at` | string | Date of the upstream file the row was read from | All sources |
| 14 | `allstar_nodes` | list of int64 | AllStarLink node numbers held by this callsign, sorted; empty when none | AllStarLink |
| 15 | `grant_date` | string | Date the licence was granted | FCC, ACMA |
| 16 | `effective_date` | string | Date the licence took effect | FCC, ACMA |
| 17 | `expired_date` | string | Date the licence expires or expired | FCC, ACMA |
| 18 | `frn` | string | FCC Registration Number | FCC |
| 19 | `entity_type` | string | FCC entity-type code, such as `L` | FCC |
| 20 | `applicant_type` | string | Readable holder type, such as "Individual" or "Company" | FCC, ACMA |
| 21 | `previous_callsign` | string | The callsign the holder had before | FCC |
| 22 | `uses_lotw` | boolean | Reserved for ARRL LoTW membership | False on every row: LoTW data is excluded from published builds |
| 23 | `lotw_last_activity` | string | Reserved for the last LoTW upload date | Empty on every row: LoTW data is excluded from published builds |

All dates are ISO strings, `YYYY-MM-DD`. A value the source does not publish
is null. The "Filled by" column reflects `hamcall-db-2026-11-13.parquet`,
except `grid`, which was measured on 2026-12-22. Brazil's grid coverage was
measured on its rows from the 2026-12-09 release
([callsign dataset page](../callsigns.md#grid-squares)).

A few columns need more than a line:

- **`country` and `dxcc`** describe the callsign's prefix. DXCC is the
  ARRL's list of countries and territories ("entities") that amateurs count
  for awards. The build looks up each callsign's prefix in AD1C's `cty.dat`
  file to find its entity (`hamcall_db/sources/ad1c.py`). A KH6 callsign is
  "Hawaii" even when the holder's address is in Connecticut
  (`hamcall_db/geocode.py`).
- **`grid`** is a Maidenhead locator, the grid system amateurs use to say
  roughly where a station is. The build looks up the postal code, or the town
  when the postal code is not in its table, in a table made from GeoNames
  (NOTICE 28), and keeps 4 characters (`hamcall_db/geocode.py`). So the grid
  comes from the listed town or postcode, not from where the station is.
  Coverage by country is on the
  [callsign dataset page](../callsigns.md#grid-squares).
- **`source`** is one of `fcc`, `ised`, `acma`, `nkom`, `bnetza`, `anatel`,
  `enacom`, `ursec`, `uke`. When two registers list the same callsign, the
  row from the higher-ranked source is kept (`SOURCE_PRECEDENCE` in
  `hamcall_db/merge.py`; the ranking is on the [sources page](sources.md)).
- **`synced_at`** is the date printed on, or attached to, the upstream file.
  For Bundesnetzagentur rows it is the edition date of the list, which the
  attribution line has to quote (NOTICE 16).

### History: `hamcall-db-history-YYYY-MM-DD.parquet`

Each night the build compares the new data with the previous night's history
and records what changed (`hamcall_db/history.py`). The method is called
**SCD2**, short for "slowly changing dimension, type 2": a change does not
overwrite the old row, it closes it and opens a new one. So each row is one
state of one callsign, with the dates it held.

The file has 15 columns: `callsign`, `valid_from`, `valid_to`, then
`first_name`, `last_name`, `city`, `county`, `state`, `postal_code`,
`country`, `dxcc`, `grid`, `license_class`, `source`, `synced_at` with the same
meanings as above.

- `valid_from` is the date the state first appeared in this project's builds.
  `valid_to` is null while the state is current. On 2026-11-13 the file held
  1,078,065 rows, of which 1,075,947 were current.
- A new row opens when any of `first_name`, `last_name`, `city`, `county`,
  `state`, `postal_code`, `country`, `dxcc` or `license_class` changes.
  A new `synced_at` alone does not open one.
- A new `grid` alone does not open one either. This project works the grid out
  from the address, so a better lookup table can fill one in or correct it
  while the licensee has not moved. The current row is updated where it is and
  keeps its `valid_from`. If a build finds no grid, the current row keeps the
  one it had. A grid change never rewrites a closed row.
- Two privacy rules do change earlier rows, closed ones included. An older
  ACMA row loses its identifying fields, grid included, unless it is the
  current row of an organisation that is still published under the same name
  (`withhold_prior_history` in `hamcall_db/sources/acma.py`). Older ISED rows
  have their postal code cut to 3 characters (`scrub_prior_history` in
  `hamcall_db/sources/ised.py`).
- History runs forward only. The upstream files are snapshots with no past in
  them, so history starts from the first build and grows one night at a time.
  `valid_from` is when a change reached this dataset, not when it happened in
  the real world.
- A source that fails to download is left out of that build, and history then
  closes its open rows (`hamcall_db/build.py`, `hamcall_db/history.py`).
  Brazil's source failed from 2026-12-10, so its 46,660 open rows were closed
  with `valid_to` 2026-12-10 (the rows of the
  [2026-12-09 release](https://github.com/rcludwick/hamcall-db/releases/tag/hamcall-db-2026-12-09)).
  The first release built with the fix opens them again, with new `valid_from`
  dates.
  In the SQLite database they also get new `id`s. The gap means the source was
  missing, not that the licences were cancelled. Any source outage leaves the
  same kind of gap.

### SQLite: `hamcall-db-YYYY-MM-DD.db`

The same data as one SQLite database, for programs that would rather run SQL
than read Parquet. The Parquet files are the contract; the database is a
convenience copy (`hamcall_db/sqlite_writer.py`).

| Table | What it holds |
|---|---|
| `current` | The current-state columns, minus `allstar_nodes`, plus an integer `id` |
| `allstar_nodes` | `id`, `node`: one row per node, for current holders |
| `history` | `id` plus the 15 history columns |
| `pota_parks` | The park directory |
| `pota_park_grids` | The park grid sets |
| `pota_park_counties` | The counties of the US parks |

The `id` names one holder of one callsign, and it is stable across builds.
The same holder keeps the same `id` forever. When a callsign is reissued to
someone else, the new holder gets a new `id`, and an old `id` is never used
again. Each build reads the previous night's database and issues new ids
above the highest one it has seen (`hamcall_db/sqlite_writer.py`). That lets
you store an `id` in your own data and join on it later.

### POTA parks: `hamcall-db-pota-parks-YYYY-MM-DD.parquet`

Parks on the Air (POTA) is an award programme for operating from parks. This
file is its park directory: 38,603 parks on 2026-11-13. The columns are
`reference` (the park's ID, such as `US-0001`), `name`, `location_desc`,
`region`, `country`, `dxcc`, `grid`, `lat`, `lon`, `active`, `source` and
`synced_at` (`ParkRecord` in `hamcall_db/sources/pota.py`).

`lat`, `lon` and `grid` are one representative point per park, copied from
POTA. They are for display only. A large park spans many grid squares, so do
not join on them. Parks are places, not people, so the 4-character grid rule
below does not apply: `grid` is kept as POTA gives it, sometimes 6 characters.

### POTA park grids: `hamcall-db-pota-park-grids-YYYY-MM-DD.parquet`

A park has one row per grid square, so a large park has several rows. The
columns are `reference`, `grid` (4 characters), `source` and `confidence`
(`ParkGridRecord` in `hamcall_db/sources/padus_grids.py`). `source` says how
the square was found:

- `padus`: the park's boundary in PAD-US 4.1, the US Geological Survey's map of
  protected land, intersected with the grid.
- `pota-point`: the single point POTA gives for the park.
- `osm`: an OpenStreetMap boundary. These rows only appear in the separate
  ODbL files below.

For example, POTA puts Boise National Forest (`US-4474`) at one point in DN24.
Its boundary touches DN13, DN14, DN23 and DN24, so it has four `padus` rows
(`hamcall_db/data/us_park_grids.csv`, built 2026-12-26).

PAD-US also records proclamation boundaries: the outer line of the area in which
an agency may acquire land for a park. Much of that area can be private land, so
these rows are left out (`hamcall_db/sources/padus.py`). A park that PAD-US
draws only that way keeps its point grid.

An easement is an agreement on land that someone else owns. PAD-US often names
one after the refuge that runs it, even when the refuge is far away. An easement
therefore counts only within 2 km of the park's point. A park without "national"
in its name also keeps only the squares joined to its point's square, directly
or through other squares in its list, because two state areas can share a name
(`hamcall_db/sources/padus_match.py`).

A list holds the squares of the boundary pieces that matched, so it can be
incomplete. PAD-US draws a park in pieces, and a piece recorded under another
name is missed. Long trails and scattered wetland districts are affected most.
Devils Lake Wetland Management District (`US-0425`), for example, has a single
square in the table built 2026-12-26. This also happens at `high` confidence,
which describes how well the name matched.

That table holds a list for 8,364 of the 13,087 US parks on POTA's list of
2026-12-26. Of those, 5,691 are `high` confidence: a boundary has the park's
full name. The other 2,673 are `medium`: a boundary within 2 km of the park's
point matches the distinctive part of the name
(`hamcall_db/sources/padus_match.py`). With the point rows described below,
1,036 parks had more than one row, and US parks had 14,868 rows in all.

Every other park has one `pota-point` row with `low` confidence. This covers
parks outside the US and US parks without a match. Most trails and rivers are
in the second group. A matched park also gets a `pota-point` row when POTA's
point is in a grid that only borders its list. If the point is farther away
than that, the list is not used and the park has its point row alone
(`hamcall_db/park_grid_table.py`).

A monthly job rebuilds the table (`.github/workflows/park-grids.yml`), and the
nightly build reads it.

### POTA park counties: `hamcall-db-pota-park-counties-YYYY-MM-DD.parquet`

Boise National Forest (`US-4474`) lies in seven Idaho counties, so it has seven
rows in this file, one per county (`hamcall_db/data/us_park_counties.csv`, built
2026-12-26). The file covers US parks only.

| Column | Type | Meaning |
|---|---|---|
| `reference` | string | The park's ID, as in the park directory |
| `state` | string | Two-letter state code |
| `county_fips` | string | The Census Bureau's 5-digit code for the county. The first two digits are the state |
| `county` | string | The Census Bureau's name for the county |
| `tqsl_county` | string | The name as TQSL spells it, explained [below](#us-grid-table). Null for DC |
| `source` | string | `padus` or `pota-point`, as in the park grids |
| `confidence` | string | `high`, `medium` or `low`, as in the park grids, with one more case for `low` (below) |

The counties come from the same boundary pieces as the park grids. A park's
boundary often follows a county line, and two maps never draw a line in quite
the same place. So a county is listed only when the park reaches more than 200 m
into it, measured from every other county (`hamcall_db/sources/padus.py`). In
Alaska the map projection makes that about 165 to 240 m. A park that reaches
that far into no county gets the one that holds most of it.

A list can be incomplete, even at `high` confidence. One `high` row does not
prove that the park lies in one county. Two things leave a county out:

- A county the park reaches 200 m or less into gets no row, though the park may
  hold a long strip of it. Fairfax Stone (`US-1812`) lists Tucker County, West
  Virginia as `high`, and Grant County holds 21% of it. Roberto Clemente
  (`US-2130`) lists Bronx County as `high`, and New York County holds 14%.
  `US-7154` lists Monroe County, Arkansas as `medium`, and Phillips County holds
  24%.
- Boundary pieces that PAD-US records under another name are missed, as in the
  park grids.

In the table built 2026-12-26, 768 parks overlap at least one county that has no
row. In 69 of them such a county holds at least 1% of the park, and in 15 at
least 5% (the 200 m rule is in `hamcall_db/sources/padus.py`). Near a county
line, use the exact point and the [county outlines](#us-county-outlines).

When a matched park's list lacks the county of POTA's own point, that
county is added as a `pota-point` row with `low` confidence. This happened for 48
parks in the table built 2026-12-26. A US park without a match has that row alone
(`hamcall_db/park_county_table.py`).

In that table 13 parks list a county in a state that POTA does not name for them
(`location_desc` in the park directory). There are two cases:

- For 10 of them the boundary lies in a state POTA names and also reaches into a
  second one. Pisgah National Forest, which reaches into Tennessee, is one. These
  rows keep the confidence of the match.
- For the other three the matched boundary lies only in the neighbouring state:
  Campbell Falls State Park (`US-1655`, Connecticut by POTA, matched in
  Massachusetts), Allegheny Reservoir WMA (`US-9037`, New York, matched in
  Pennsylvania) and Walls of Jericho (`US-6275`, Tennessee, matched in Alabama).
  The match may be wrong, so its `padus` rows are `low`, like the row for POTA's
  point (`hamcall_db/park_county_table.py`).

When every row of a park is `low`, no row is a safe pick. Ask the person, or
compare `state` with the park's `location_desc`.

Two more things about the table:

- 4 matched parks have no county in it: small islands, a pier and an underwater
  preserve.
- Parks in the US territories have no rows, because the county shapes cover the
  50 states and DC. Neither has a park whose point lies outside every county.

### US grid table: `hamcall-db-us-grid-lookup-YYYY-MM-DD.parquet` { #us-grid-table }

Pick a spot on a map near Boise. Its 6-character grid square is `DN13vo`. This
table says which county that is:

```sql
SELECT grid6, state, tqsl_county, cq_zone, itu_zone, area_share, is_main
FROM 'hamcall-db-us-grid-lookup-*.parquet'
WHERE grid6 IN ('DN13vo', 'DN13wr');
```

| `grid6` | `state` | `tqsl_county` | `cq_zone` | `itu_zone` | `area_share` | `is_main` |
|---|---|---|--:|--:|--:|---|
| `DN13vo` | ID | Ada | 3 | 6 | 1.0 | true |
| `DN13wr` | ID | Boise | 3 | 6 | 0.9542 | true |
| `DN13wr` | ID | Ada | 3 | 6 | 0.0458 | false |

A **cell** here is a 6-character grid square: 5 minutes of longitude by 2.5
minutes of latitude, about 7 km by 4.6 km near Boise. The first cell is all Ada
County. The second is shared, so its grid alone cannot tell you the county. For
that you need the exact point and the [county outlines](#us-county-outlines).

The table has one row per cell and county, and one more for Canada or Mexico
when a cell reaches the border. The file built 2026-12-26 has 405,249 rows for
326,578 cells (`hamcall_db/data/us_grid_lookup.parquet`). It is not in the SQLite
database. It holds geography only, with no callsign and no person, so the
[4-character rule](#grids-stop-at-4-characters) for people's grids does not
apply.

| Column | Type | Meaning |
|---|---|---|
| `grid6` | string | The cell, written like `DN13vo` |
| `country` | string | `United States`, `Canada` or `Mexico`. Alaska and Hawaii are `United States` too; use `dxcc` to tell them apart |
| `dxcc` | int16 | DXCC entity number: 291, 6 (Alaska), 110 (Hawaii), 1 (Canada) or 50 (Mexico) |
| `state` | string | Two-letter state code. This and the next five columns are null for Canada and Mexico |
| `county_fips` | string | The Census Bureau's 5-digit county code |
| `county` | string | The Census Bureau's name for the county |
| `tqsl_county` | string | The name as TQSL spells it. Null for DC, where TQSL has no county |
| `cq_zone` | int8 | CQ zone |
| `itu_zone` | int8 | ITU zone |
| `area_share` | float32 | Roughly how much of the cell this piece covers, from 0 to 1. Null when unknown |
| `is_main` | boolean | True for the largest US piece of the cell |

Some cells have no row with `is_main` true, because every US row in them is a
near miss (`area_share` 0, explained below). The file built 2026-12-26 has 1,170
such cells, and 647 of them have no row for Canada or Mexico either. Do not fill
in a county from these rows without asking the operator.

**TQSL** is ARRL's program for signing logs. It accepts a county only in its own
spelling, which often differs from the Census Bureau's: Doña Ana County is
"Dona Ana" there (`hamcall_db/data/tqsl_county_names.csv`).

What to know before you rely on a row:

- **The county lines are slightly simplified.** A county that really clips the
  corner of a cell could be missed. So a county or country within 300 m of a cell
  is listed too, with `area_share` 0. Such a row is a near miss
  (`hamcall_db/us_locations.py`).
- **A cell that is not listed is not covered.** It is open water, or wholly
  outside the US.
- **A null `area_share` means the share is unknown.** Canada or Mexico is always
  listed in a border cell, but for 176 rows in the file built 2026-12-26 its share
  could not be settled. One is `BP99mp`, which is truly in Canada. Other cells
  wholly or nearly in Canada or Mexico have the neighbour's real share.
- **US water can count in a neighbour's share.** The county shapes hold land only.
  When a cell also has a piece with US land, a piece that is really US water
  counts as the neighbour's.
- **The zone on a share-0 row is not certain.** `itu_zone` is the zone of the cell.
  In 224 cells just east of 141° W, Alaska is only a near miss, and its row says
  zone 2. A share-0 row may also have no matching shape in the county outlines
  when you join on `county_fips` and `itu_zone`.

**Where the ITU zone changes.** An ITU zone line crosses 13 states. The line is
141° W in Alaska (zone 1 to the west, 2 to the east). It is 110° W in Montana,
Utah, Arizona and Wyoming (6 and 7). It is 90° W in Michigan, Wisconsin, Illinois,
Missouri, Arkansas, Tennessee, Mississippi and Louisiana (7 and 8). ARRL's
contest zone table puts all of Wyoming in zone 7, while TQSL allows 6 or 7. This
table splits Wyoming at 110° W, so its western strip is zone 6
(`hamcall_db/us_places.py`).

### US county outlines: `hamcall-db-us-county-outlines-YYYY-MM-DD.geojson.gz` { #us-county-outlines }

When you know the exact point, look for the shape that contains it. This file is
gzipped GeoJSON, a common format for map shapes, with coordinates as longitude
and latitude. In Python, with [Shapely](https://shapely.readthedocs.io/):

```python
import gzip, json
from shapely.geometry import Point, shape

with gzip.open("hamcall-db-us-county-outlines-YYYY-MM-DD.geojson.gz") as file:
    counties = json.load(file)["features"]

boise = Point(-116.2023, 43.6150)  # longitude first
for county in counties:
    if shape(county["geometry"]).covers(boise):
        print(county["properties"])
```

```text
{'county_fips': '16001', 'county': 'Ada', 'state': 'ID', 'tqsl_county': 'Ada', 'dxcc': 291, 'cq_zone': 3, 'itu_zone': 6}
```

Each shape has those seven properties, with the same meanings as in the grid
table. There is one shape per county, or two where an ITU zone line crosses it:
3,223 shapes of 3,143 counties in the file built 2026-12-26
(`hamcall_db/data/us_county_outlines.geojson.gz`). So `county_fips` alone does not
name a shape. `county_fips` and `itu_zone` together do.

- A point exactly on an ITU line touches two shapes. This project takes the
  eastern one (`OutlineIndex` in `hamcall_db/us_locations.py`).
- The lines are slightly simplified, so a point very close to one can come out in
  the wrong county. Treat every county within 300 m of a point as possible.
- Virginia's independent cities are holes in the counties around them, with
  shapes of their own.
- Connecticut has its eight former counties, which TQSL still uses, not the
  planning regions that replaced them.
- A point in no shape is not covered. It is in water, or outside the 50 states and
  DC.

Both files are kept in the repository and rebuilt by hand about once a year. Each
nightly build publishes them unchanged (`hamcall_db/build_us_locations.py`,
`hamcall_db/build.py`).

### OpenStreetMap park grids: the `latest-osm` release

Grid sets for non-US parks, worked out from OpenStreetMap boundaries, are
published in their own release with their own licence, ODbL
(`.github/workflows/release.yml`). On 2026-11-13 the release held files dated
2026-11-02:

- `hamcall-db-pota-park-grids-osm-YYYY-MM-DD.parquet`, same columns as above
- `hamcall-db-pota-park-grids-osm-YYYY-MM-DD.db`, a separate SQLite file with
  table `pota_park_grids_osm`
- `LICENSE-ODbL`

Why they are kept apart from the other files is on the
[licensing page](licensing.md#why-the-reflector-directory-is-kept-separate).

## The reflector directory

A **reflector** is an internet server that digital-voice radios and hotspots
link to, so that everyone connected hears each other. The directory lists
3,996 of them across seven networks (D-Star, M17, YSF, NXDN, P25, URF and
DMR), read from the live `index.json` on 2026-11-13. The
[reflector directory page](../reflectors/index.md) explains how to use it,
and the [API reference](../reflectors/api.md) and
[`openapi.json`](https://rcludwick.github.io/hamcall-db/api/v1/openapi.json)
give every field.

| File | What it holds |
|---|---|
| [`api/v1/index.json`](https://rcludwick.github.io/hamcall-db/api/v1/index.json) | The manifest: networks, row counts, dates, and where each file is |
| [`api/v1/reflectors.json`](https://rcludwick.github.io/hamcall-db/api/v1/reflectors.json) | Every reflector on every network (1.8 MB on 2026-11-13) |
| `api/v1/reflectors/<network>.json` | One network: `dmr`, `dstar`, `m17`, `nxdn`, `p25`, `urf` or `ysf` |
| `api/v1/reflectors/dmr/<system>/talkgroups.json` | One DMR network's talkgroups |
| [`api/v1/openapi.json`](https://rcludwick.github.io/hamcall-db/api/v1/openapi.json) | The machine-readable contract for all of these |

Each reflector entry has `network`, `id`, `name`, `source` and `license`, and,
where upstream supplies them, `aliases`, `description`, `country`, `sponsor`,
`dashboard` and `dial`. `dial` holds what a client needs to connect: the
protocol, host and port. `network` plus `id` identifies a reflector. A value
that is empty is left out of the entry rather than set to null
(`hamcall_db/reflectors.py`).

### DMR talkgroups

On DMR, a reflector row is one master server, and what you talk on is a
**talkgroup**: a number that means something only inside one DMR network.
Each network's list of talkgroups is mirrored as its own file, with `tg`
(the number) and `name` for each entry. DVRef, the upstream, allows 60
requests an hour, so the build refreshes the oldest lists in rotation, up to
40 a night by design (`TALKGROUP_SLICE` in `hamcall_db/sources/dvref.py`).
In practice it is slower: in the 2026-11-13 manifest about four lists a night
had been refreshed, so a list can be weeks old
([API reference](../reflectors/api.md#dmr-talkgroup-files)). On 2026-11-13 the manifest listed
130 networks with a mirror file and 1,837 talkgroups between them. The
manifest gives each file's URL under `networks.dmr.talkgroups`.

### Parquet and SQLite copies

The `latest-reflectors` release holds `hamcall-db-reflectors-2026-08-26.parquet`
(one row per network and id), `hamcall-db-reflectors-2026-08-26.db` (table
`reflectors`) and `LICENSE-CC-BY`. It was last published on 2026-08-26 and is
not refreshed by the nightly job, which updates only the JSON
(`deploy/vps/build.sh`). For current data, use the JSON.

## The AllStar directory: `allstar.json`

AllStarLink is a network of linked repeaters, hotspots and personal radio
links. Each of these is a **node**, and each node has a number that other
nodes dial to connect to it. [`api/v1/allstar.json`](https://rcludwick.github.io/hamcall-db/api/v1/allstar.json)
republishes AllStarLink's public node list: 41,616 nodes on 2026-11-13,
sorted by node number (`hamcall_db/build_allstar.py`). Its own
[page](../allstar.md) covers every field, the refresh and its guards. Each
node has four keys:

```json
{"callsign":"WB6NIL","description":"ASL Public Hub","location":"aws-east2ls-ast0","node":"2000"}
```

- `node` is a string of digits, not an integer, with leading zeros removed.
- `callsign` is upper case.
- `description` and `location` are free text, as the node's owner typed them,
  or null. On 2026-11-13, `description` was null on 19,732 nodes and
  `location` on 163.

The file also carries `generated`, `count`, `license`, `attribution`,
`rights`, `modifications` and `sources`, so its terms travel with it. The same
node numbers appear in the callsign dataset's `allstar_nodes` column, which is
built from the same upstream list (`hamcall_db/enrich_allstar.py`).

## The EchoLink directory: `echolink.json`

EchoLink repeaters, links and conferences, without users: 5,817 stations on
2026-12-22. Its [page](../echolink.md) covers every field.

## The satellite files

`satellites.json`, `amateur.txt` and `all.txt` come from SatNOGS and are
CC BY-SA 4.0. `starlink.txt` and `starlink.json` come from CelesTrak, with no
stated licence. The [satellites page](../satellites.md) covers every file and
field.

## What was removed for privacy

The national registers publish names and addresses of private people. The
published files are built so that they cannot be used to find someone's
home. The rules below are enforced in code, and each names where.

### Grids stop at 4 characters

A Maidenhead locator gets more precise with every pair of characters. The
first 4 characters name a square 2° of longitude by 1° of latitude: at 40° N
that is about 170 km by 111 km. Two more letters split the square 24 ways in
each direction, into a subsquare of about 7 km by 4.6 km.

The obvious design is to publish the 6-character subsquare, because loggers
and mapping tools accept it and it looks more useful. Put it next to the
name, the city and the postal code in the same row, though, and it narrows a
licensee to a few kilometres around their home. In a rural area that can be
a handful of houses.

So `latlon_to_grid` returns 4 characters and has no way to return 6
(`hamcall_db/geocode.py`). The point it starts from is the centre of the
postal code or the city, never a street address. On 2026-11-13 all 118,801
grids in the current Parquet were 4 characters long.

Two files can hold 6 characters, and neither says where anyone lives. The
[US grid table](#us-grid-table) is keyed by 6-character cells and lists counties,
with no callsign and no person in it. In the park directory, `pota_parks.grid` is
the park's own grid as POTA gives it, which can have 6 characters
(`hamcall_db/sources/pota.py`).

### No street addresses

The FCC, ISED and several other registers publish a street address with
every licence. The obvious design is to keep it in a `street` column: it is
in the source, and it would make geocoding precise. But a file of a million
names next to a million street addresses is a list of homes, and this one
would be downloadable by anyone.

So the `Record` dataclass that defines the published columns has no street
field, and no importer copies a street into it (`hamcall_db/models.py`).

Leaving out the column is not enough on its own, because addresses leak into
other columns. Some licensees type their street into the city field, and some
registers print it there. FCC's city column is 20 characters wide, so a
leaked address can arrive cut short. Two checks catch these:

1. The FCC, ISED, ACMA, Nkom, BNetzA and UKE importers compare the published
   fields with that row's street, and drop a field that repeats it, including a cut-off copy of at least 16
   characters (`echoes_street` in `hamcall_db/address_guard.py`). A city of
   `100 Fake Rd` on a row whose street is `100 Fake Rd` is dropped.
2. After all sources are merged, including Anatel, ENACOM and URSEC, whose
   importers have no street check, `normalize()` sets `first_name`, `last_name`
   or `city` to null if the value has the shape of a street address,
   whatever its source (`looks_like_street_address` in
   `hamcall_db/address_guard.py`, called from `hamcall_db/merge.py`). The
   shapes it knows are a house number before a street word (`100 Fake Rd`),
   a street word with a number after it (`Calle Falsa 123`), lot and flat
   numbers, and a value that is only digits.

### Rules for particular registers

Some upstreams set their own limits, and the build follows them. The
[sources page](sources.md) gives each register's terms.

- **Canada (ISED).** `postal_code` keeps only the first 3 characters, the
  forward sortation area: `K1G 0Z5` becomes `K1G` (`fsa()` in
  `hamcall_db/sources/ised.py`). The rule is
  applied to history rows too. On 2026-11-13 every ISED postal code was 3
  characters.
- **Australia (ACMA).** A person is published with callsign, class, dates
  and client type only, and an unclear type counts as a person
  (`hamcall_db/sources/acma.py`, NOTICE 3).
- **Norway (Nkom).** Holders with a foreign postal address have no town or
  postal code (NOTICE 15).
- **Germany (BNetzA).** Holders who objected under § 15(4) AFuV have callsign
  and name only, and station locations are not published (NOTICE 16).
- **All national registers.** National ID numbers, coordinates and columns
  unrelated to the licence are never published (NOTICE,
  "National registers").

### Email addresses

Reflector `name`, `sponsor` and `description`, talkgroup names, and AllStar
`description` and `location` all have any email address replaced with
`[email removed]` (`hamcall_db/reflectors.py`,
`hamcall_db/enrich_allstar.py`). The reason is on the
[licensing page](licensing.md#modifications).

### AllStar locations

AllStar locations are free text, and owners often put their street there:
`Anytown, IA, 1431 Example St`. The house number is in the third part, so
the street-address check above would miss it. `location_has_street_address`
checks the whole value and then each comma-separated part
(`hamcall_db/address_guard.py`). When it fires, the location is set to null
and the node stays in the file. The check errs towards blanking, and some
numbered place names such as `29 Palms, CA` lose their location.

AllStar descriptions do not go through this check. They are published as
typed, with email addresses removed. Adding the same check to descriptions
is an open item, `hdb-allstar-desc` in
[`docs/BACKLOG.md`](https://github.com/rcludwick/hamcall-db/blob/main/docs/BACKLOG.md).

### Excluded sources

ARRL LoTW and NMHH Hungary are excluded from every release because their
terms forbid redistribution, and the SOTA summit list is excluded too
([sources page](sources.md#excluded-from-published-builds)).

## Credits

Most files carry attribution requirements. The [licensing
page](licensing.md#what-to-credit) lists them file by file. The simplest way
to meet them all is to ship
[NOTICE](https://github.com/rcludwick/hamcall-db/blob/main/NOTICE) unmodified
with the data.
