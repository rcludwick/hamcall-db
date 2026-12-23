# Lookup tables

`grids.json.gz` is what `hamcall_db.geocode.LookupGeocoder` reads to give a record its
grid: the 4-character Maidenhead square, never the 6-character one (mem-e3fd). The nightly
build only reads this file. It makes no network request for it.

## Shape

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

## How shared names are settled

A postcode that covers several places takes the grid most of them fall in. A tie takes the
alphabetically first grid.

A town name shared by several towns is kept only if they all fall in one grid, or if the
largest has at least ten times the people of the next. Otherwise the name is left out, and
the record's grid stays empty. Within a state, places from the postcode file fill in names
the city list lacks, and only when all places of that name share a grid.

## Rebuilding it

Run this by hand, about once a year:

```bash
uv run python -m hamcall_db.build_grid_table
```

It downloads 14 files into `data/raw/geonames/<date>/`, skips any already there, and
rewrites `grids.json.gz`. The same input always gives the same bytes, so `git diff` shows a
change only when GeoNames changed.

## Source and license

[GeoNames](https://www.geonames.org/), CC BY 4.0: the
[postcode files](https://download.geonames.org/export/zip/) and
[`cities500`](https://download.geonames.org/export/dump/), its list of places with 500 or
more people. Attribution is required. The current table was built from the files of
2026-12-22.
