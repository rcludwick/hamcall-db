# hamcall-db

A nightly-rebuilt, publicly-licensed amateur radio callsign database, published as Parquet and SQLite files.

## What it is

A Python build pipeline that aggregates free, openly-licensed amateur radio licensee data from multiple national regulators and DXCC reference files into one normalized Parquet artifact. The artifact is published as a GitHub Release on a nightly cadence so other ham-radio tools can pull a pre-built dataset instead of running their own importers.

## Sources

| Source | Coverage | License | Format upstream |
|---|---|---|---|
| FCC ULS | US (822,153 rows in the 2026-11-13 release) | Public domain | Bulk ZIP, weekly |
| ISED Canada | Canada (92,229 rows in the 2026-11-13 release). Postal codes are published as the 3-character FSA only (e.g. `K1G`) | ISED's non-commercial reproduction terms, attribution required; **not** the Open Government Licence, which excludes personal information (see NOTICE) | Fixed-width TXT in ZIP |
| ACMA RRL | Australia (~770 amateur licences, mostly repeaters and beacons: since 2024 most Australian amateurs operate under a class licence and are not in the register). Natural persons' records carry the callsign and licence fields only; name and location are withheld | ACMA's *Licence to use the Register of Radiocommunications Licences*, attribution required (see NOTICE) | Daily extract |
| Nkom (Norway) | ~7.3k licences: name, postal town, 4-digit postcode; no street addresses | No licence stated; project policy for openly published data; attribution required (see NOTICE 15) | CSV (cp865) |
| BNetzA (Germany) | ~70k callsigns: name as printed, class A/E/N, town, 5-digit postcode; opted-out holders callsign + name only | Official work, no copyright (§ 5 UrhG); cite the source, don't alter entries (see NOTICE 16) | 684-page PDF |
| Anatel (Brazil) | ~46.7k callsigns: name, class, station municipality + state | Open data, attribution ("Fonte: Anatel") (see NOTICE 17) | CSV inside a daily ZIP (fetched by HTTP Range) |
| ENACOM (Argentina) | ~16.3k licences incl. clubs: name, category, city, province | No licence stated; project policy (see NOTICE 18) | HTML table |
| URSEC (Uruguay) | ~1.3k permits: names, category, expiry (no location) | Portal content "de carácter público" (see NOTICE 19) | ODS |
| UKE (Poland) | ~19k permits: callsign, station town, category (no names for individuals) | No licence stated; project policy (see NOTICE 20) | CSV exports |
| NMHH (Hungary) | Hungarian licences | **Redistribution prohibited** by NMHH's site terms; opt-in local builds only, never published (see NOTICE 21) | Excel XML |
| AD1C cty.dat | Worldwide DXCC prefix → entity mapping | MIT License (Jim Reisert, AD1C); keep the copyright notice (see NOTICE) | cty.dat |
| AllStarLink | Node numbers per callsign (one-to-many) | Node data is User Content under the AllStarLink Terms of Use (not CC BY-SA); used as "reasonable use of published directories", which the terms permit (see NOTICE) | Pipe-delimited node directory |
| ARRL LoTW | LoTW user activity per callsign (`uses_lotw`, last upload date) | **Redistribution prohibited** without written permission (ARRL Terms of Use); off by default, never published (see NOTICE) | Public CSV `lotw-user-activity.csv` |
| POTA | Parks On The Air park directory (places, not licensees) | No licence or terms published; used non-commercially with attribution under the project policy for openly published, unlicensed data (see NOTICE) | Per-program JSON from `api.pota.app` |
| SOTA | Summits on the Air summit directory (places, not licensees) | No licence published; off by default, never published (see NOTICE) | Static `summitslist.csv` from `storage.sota.org.uk` |
| PAD-US | US protected-area boundaries → grid and county lists for US POTA parks (PAD-US 4.1, read by a monthly job; the nightly build reads the resulting table) | Public domain (USGS); cited in NOTICE | National File Geodatabase |
| US Census Bureau | US county shapes and the national border → the US grid table, county outlines and park counties | Public domain (see NOTICE 32) | Shapefiles in ZIP, read about once a year |
| TrustedQSL (ARRL) | County names as TQSL spells them, and each state's zones | TrustedQSL's permissive licence; its notice must be kept (see NOTICE 33) | `config.xml` in its source code |
| OpenStreetMap | Non-US protected-area/park boundaries → **separate ODbL** POTA park grid sets (build-time only) | ODbL — shipped in its own file when there are OSM-derived rows, never mixed into the CC BY-NC dataset (see NOTICE / LICENSE-ODbL) | Geofabrik regional extracts |
| DVRef | M17 / YSF / NXDN / P25 / URF / DMR reflector directory (places, not licensees) | **CC BY 4.0** — shipped in its own file, never mixed into the CC BY-NC dataset (see NOTICE / LICENSE-CC-BY) | REST API, token required |
| GeoNames | Postcode and town coordinates → the 4-character `grid` column | CC BY 4.0 (see NOTICE 28) | Tab-separated files in ZIP |
| EchoLink | EchoLink repeaters, links and conferences, never users (separate file) | No licence stated; attribution (see NOTICE 29) | HTML page |
| SatNOGS DB | Satellites, frequencies and orbital elements (separate files) | **CC BY-SA 4.0** (see NOTICE 30 / LICENSE-CC-BY-SA) | JSON API |
| CelesTrak | Starlink orbital elements (separate files) | No licence stated for republishing; credited (see NOTICE 31) | CSV |
| XLX registry (LX1IQ) | XLX / D-Star reflector directory (~890 reflectors) | No licence published; redistributed as factual listings with attribution, rows labelled per row (see NOTICE) | XML over HTTP |
| Pi-Star host files (MW0MWZ) | Standalone XRF reflectors (DExtra, ~53) plus REF/DCS names for listed D-Star reflectors (DPlus, DCS) | No licence published; redistributed as factual listings with attribution, rows labelled per row (see NOTICE) | Plain-text host files from `pistar.uk` |

The on-demand long tail (UK, EU, JA, etc.) is intentionally out of scope here — consumer tools should fall through to per-callsign APIs like QRZ or HamQTH for those.

### Reflector directory — a SEPARATE dataset (CC BY 4.0 plus labelled factual listings)

Digital-voice reflectors for D-Star, M17, YSF, NXDN, P25, URF and DMR, published three ways:
`hamcall-db-reflectors-YYYY-MM-DD.parquet`, a matching `.db` (table `reflectors`), and —
unlike everything else here — as a **versioned static JSON API served from GitHub Pages**,
because a reflector picker in a client app needs a URL it can fetch without a token:

```
https://rcludwick.github.io/hamcall-db/api/v1/index.json               service manifest
https://rcludwick.github.io/hamcall-db/api/v1/reflectors.json          every reflector
https://rcludwick.github.io/hamcall-db/api/v1/reflectors/<network>.json  one network
https://rcludwick.github.io/hamcall-db/api/v1/allstar.json             AllStarLink node directory
https://rcludwick.github.io/hamcall-db/api/v1/openapi.json             the contract
```

`allstar.json` is a separate file from the reflectors: one row per AllStarLink node
(`node`, `callsign`, `description`, `location`), with its own `generated` date. It is
refreshed nightly. The data is AllStarLink User Content, so its `license` is
`none-stated` and the attribution is required: *AllStarLink node data courtesy of
AllStarLink, Inc. (https://www.allstarlink.org/).* A location that looks like a street
address is blanked to `null` (the node stays), and email addresses in free text are
replaced with `[email removed]`. Descriptions are otherwise published as typed; they are
not address-checked (`hdb-allstar-desc` in `docs/BACKLOG.md`). Details:
<https://rcludwick.github.io/hamcall-db/allstar/>.

`reflectors.json` is the endpoint most clients want; the per-network files exist for
failure isolation, since upstreams fail independently. **[`openapi.json`](docs/site/api/v1/openapi.json),
generated by `openapi_document()` in `hamcall_db/reflectors.py`, is the authoritative
contract**; [`docs/site/reflectors/api.md`](docs/site/reflectors/api.md) is the
hand-written field reference and design notes.
`openapi.json` is generated by the build from the same tables the emitter uses, so it
cannot drift from the data.

Every entry is a common **envelope** — `network`, `id`, `name`, `aliases`, `description`,
`country`, `sponsor`, `dashboard`, `source` — plus a discriminated `dial` object carrying
`kind`, `host`, `port` and whatever else that protocol needs:

```json
{
  "network": "dstar", "id": "XLX836", "name": "XLX836", "aliases": ["XRF836"],
  "description": "Welcome", "country": "USA", "dashboard": "http://xlx.n7mky.com",
  "source": "xlx",
  "dial": { "kind": "dextra", "host": "45.56.69.219", "port": 30001, "callsign": "XRF836" }
}
```

`dial.kind` is `dextra` (D-Star), `m17`, `ysf`, `nxdn`, `p25`, `urf` or `mmdvm` (DMR).
A client switches on it and must **ignore a kind it does not know** rather than guessing —
that is how a new network ships without breaking older clients. An **absent `dial` means listed but not
dialable** from this data; no default address is ever invented. `dial.callsign` is the name
a reflector answers to **on the air**, which is not always its directory name — an XLX
reflector is listed as `XLX836` but a DExtra client must send `XRF836` in RPT1/RPT2.
`dial.port` for D-Star is the DExtra constant 30001, which the registry does not publish;
URF entries carry no port because upstream publishes none and a urfd speaks several
protocols at once.

**A DMR row is one master server, not one network.** `system` names the DMR network it
belongs to — a talkgroup number is only defined within one network, so the server alone is
not enough. It is on the envelope of every `dmr` row (and repeated in `dial.system`), so a
server whose address upstream never published still says where it belongs.
`dial.talkgroups_url` links that network's talkgroup list rather than mirroring it. `dial.talkgroup` / `dial.timeslot` are in the contract and unset on every row
today. Upstream's `dns` column sometimes holds a dashboard URL instead of a host; those
rows fall back to the numeric address, or publish no `dial` at all.

The Parquet/SQLite columns are the flat form of the same data: `id` (PK with `network`),
`network`, `name`, `aliases`, `callsign`, `host`, `port`, `modules`, `country`, `sponsor`,
`description`, `dashboard`, `source`, `synced_at`, and the DMR-only `system`, `requires`,
`talkgroups_url`, `talkgroup`, `timeslot`.

**`XRF###` and `XLX###` are different reflectors.** They share a numbering scheme and
nothing else: measured 2026-08-26, 13 of 14 sampled pairs resolved to entirely different
servers. They are never deduplicated against each other — `XLX836` carries `XRF836` as an
*alias* because that is the same box under its wire name, and that alias is searchable but
never a merge key.

**Email addresses are stripped from the free-text fields** (`name`, `sponsor`,
`description`) and replaced with `[email removed]`. These files are bulk-downloadable JSON
on a CDN, which turns a sysop's address in a reflector blurb into a harvestable list — the
same reason person grids are truncated to 4 characters and street addresses never ship. The
removal is declared in every emitted file and in `LICENSE-CC-BY`, as CC BY 4.0 requires.

Rebuilt nightly on a VPS (`deploy/vps/`: a systemd timer at 05:30 UTC plus up to 20
minutes of random delay; `.github/workflows/reflectors.yml` is manual-only), but the files ask
clients to cache for **7 days** — reflector hosts move on a scale of weeks. Output is
content-derived, so a night with no upstream change produces byte-identical files and no
commit. A network whose fetch fails, or whose row count collapses, keeps its previous
file rather than publishing a regression.

Building it needs a DVRef API token (free, from <https://dvref.com/accounts/token/>) in
`DVREF_API_TOKEN`; without one the D-Star half still builds, since the XLX registry needs
no authentication:

```bash
uv run hamcall-db-reflectors --out docs/site/api/v1 --dist dist/
uv run hamcall-db-reflectors --out docs/site/api/v1 --skip-dvref   # no token needed
```

**This dataset is never merged into the CC BY-NC artifacts.** hamcall-db's own
contributions (schema, selection, derived fields) and all DVRef-sourced rows are CC BY 4.0.
Rows from the XLX registry and Pi-Star host files are factual listings whose publishers
state no licence; they are redistributed as facts and no rights are granted beyond those
the upstream provides. Each row carries a per-row `license` field. Keeping the directory
apart is a licence requirement, not tidiness: CC BY 4.0 §2(a)(5)(B) forbids adding
restrictions the licence grants away, so folding DVRef rows into the non-commercial dataset
would violate it. Same discipline as the ODbL park grids, opposite direction — see
`LICENSE-CC-BY`.

### EchoLink directory and satellite files

Two more sets of static files, each refreshed by its own nightly step and never merged
into the callsign dataset:

```
https://rcludwick.github.io/hamcall-db/api/v1/echolink.json                EchoLink repeaters, links, conferences
https://rcludwick.github.io/hamcall-db/api/v1/satellites/satellites.json   satellites and frequencies (CC BY-SA 4.0)
https://rcludwick.github.io/hamcall-db/api/v1/satellites/amateur.txt       elements, amateur satellites (CC BY-SA 4.0)
https://rcludwick.github.io/hamcall-db/api/v1/satellites/all.txt           elements, all listed satellites (CC BY-SA 4.0)
https://rcludwick.github.io/hamcall-db/api/v1/satellites/starlink.txt      elements, Starlink (no stated licence)
```

See <https://rcludwick.github.io/hamcall-db/echolink/> and
<https://rcludwick.github.io/hamcall-db/satellites/>.

### POTA parks reference dataset

POTA park data is published as a SEPARATE, additive reference dataset (parks are places, not licensees, so it does not touch the callsign schema above): `hamcall-db-pota-parks-YYYY-MM-DD.parquet` plus a `pota_parks` table in the SQLite `.db`. Columns: `reference` (PK, e.g. `US-0001`), `name`, `location_desc`, `region`, `country`, `dxcc`, `grid`, `lat`, `lon`, `active`, `source`, `synced_at`. The single representative `grid`/`lat`/`lon` per park is **indicative only** (large parks span many grid squares), is display-only and never a join key, and is stored **verbatim** from POTA — the 4-char person-grid privacy truncation does not apply to public landmarks.

### SOTA summits reference dataset

SOTA summit data is produced, only by opt-in `--include-restricted` builds (see [Optional / restricted sources](#optional--restricted-sources)), as a SEPARATE, additive reference dataset — a sibling of the POTA parks set (summits are places, not licensees, so it does not touch the callsign schema): `hamcall-db-sota-summits-YYYY-MM-DD.parquet` plus a `sota_summits` table in the SQLite `.db`. Columns: `reference` (PK, SOTA SummitCode e.g. `G/LD-001`), `name`, `association`, `region`, `alt_m`, `alt_ft`, `grid`, `lat`, `lon`, `points`, `bonus_points`, `valid_from`, `valid_to`, `active`, `source`, `synced_at`. The `grid`/`lat`/`lon` per summit is **indicative only**, is display-only and never a join key, and is stored **verbatim** at 6-char precision — the 4-char person-grid privacy truncation does not apply to public landmarks (mountain summits). The `grid` is derived from the summit's `Longitude`/`Latitude` (SOTA's own OSGB grid columns are not used). `active` is `False` when `valid_to` is in the past (retired summit).

Data comes from SOTA's **static** bulk [`summitslist.csv`](https://storage.sota.org.uk/summitslist.csv) — deliberately *not* the gated `api2.sota.org.uk` JSON API, whose terms of service are explicitly non-commercial, registration-gated, and prohibit AI-generated software from connecting. The static file carries no explicit machine-readable license and no share-alike term was found, so SOTA would ride under the CC BY-NC umbrella (assumed non-commercial + attributed + droppable) — **but this is not a confirmed license, so the SOTA set is off by default and never in the published release; NOTICE flags it for sign-off with the SOTA Management Team.** WWFF and IOTA references are deliberately out of scope for this dataset (future follow-ups).

### POTA park grid sets (PAD-US)

A large park spans several grid squares, so a child table lists the 4-char Maidenhead grids of each park: `hamcall-db-pota-park-grids-YYYY-MM-DD.parquet` plus a `pota_park_grids` table in the SQLite `.db`. Columns: `reference` (FK to `pota_parks`), `grid` (4-char, e.g. `DN13`), `source`, `confidence`. **A park can have several rows**, one per grid, so don't assume one row per park.

**US parks matched to a boundary** have the grids of the boundary pieces that matched. A list can be incomplete, even at `high` confidence: PAD-US draws a park in pieces, and pieces recorded under another name are missed. Long trails and scattered wetland districts are affected most. About 8,400 of the 13,000 US parks on POTA's list have such a match, and about 1,000 of them have more than one grid. The boundaries come from [PAD-US](https://www.usgs.gov/programs/gap-analysis-project/science/pad-us-data-download) 4.1 (USGS, public domain). Holes such as inholdings are honored. PAD-US's proclamation outlines (the area within which an agency may acquire land) are left out, because much of that area can be private land. An easement (an agreement on land someone else owns) counts only within 2 km of the park's point. These rows have `source` = `padus` and `confidence` `high` (a boundary has the park's full name) or `medium` (a nearby boundary matches the distinctive part of the name and is not a different kind of place).

**Every other park** keeps the grid of POTA's single point: `source` = `pota-point`, `confidence` `low`. That covers all non-US parks in this file and US parks with no safe match, including most trails and rivers. A matched park also gets a `pota-point` row when POTA's point is in a grid that only borders its list.

The lists are kept in [`hamcall_db/data/us_park_grids.csv`](hamcall_db/data/README.md#us_park_gridscsv), which a monthly job rebuilds. The matching rules are in [`hamcall_db/sources/padus_match.py`](hamcall_db/sources/padus_match.py). PAD-US polygons are **never** redistributed.

### POTA park counties

The counties of each US park are in `hamcall-db-pota-park-counties-YYYY-MM-DD.parquet` and a `pota_park_counties` table in the SQLite `.db`. Columns: `reference` (FK to `pota_parks`), `state`, `county_fips` (the Census Bureau's 5-digit code), `county`, `tqsl_county` (the name as ARRL's TQSL program spells it), `source`, `confidence`. **A park can have several rows**, one per county. Boise National Forest (`US-4474`) has seven.

`source` and `confidence` mean the same as in the park grids. A county is listed for a matched park when the park reaches more than 200 m into it. The county of POTA's own point is added as a `pota-point` row with `low` confidence when the list lacks it, and is the only row of a park without a match. When a matched boundary lies only in states POTA doesn't name for the park (three parks on 2026-12-26), its `padus` rows are `low` too: ask the person, or compare `state` with the park's `location_desc`. Parks in the territories, and points outside every county, have no rows. The details are in [`hamcall_db/data/README.md`](hamcall_db/data/README.md#us_park_countiescsv).

A list can be incomplete, so one `high` row does not prove that a park lies in one county. A county the park reaches 200 m or less into gets no row, though the park may hold a long strip of it: Fairfax Stone (`US-1812`) lists Tucker County as `high`, and Grant County holds 21% of it. Boundary pieces that PAD-US records under another name are missed too. On 2026-12-26, 768 parks overlapped at least one county that has no row; in 69 such a county held at least 1% of the park, and in 15 at least 5%. Near a county line, use the exact point and the county outlines.

### US grid table and county outlines

Two files find the county of a place in the 50 states and DC, with its DXCC entity, CQ zone and ITU zone. They hold geography only: no callsign and no person.

- `hamcall-db-us-grid-lookup-YYYY-MM-DD.parquet` lists every county in each 6-character grid cell. `DN13vo`, near Boise, is all Ada County. `DN13wr` is 95% Boise County and 5% Ada County. Columns: `grid6`, `country`, `dxcc`, `state`, `county_fips`, `county`, `tqsl_county`, `cq_zone`, `itu_zone`, `area_share` (0 to 1), `is_main` (true for the largest US piece).
- `hamcall-db-us-county-outlines-YYYY-MM-DD.geojson.gz` has the shape of each county, for finding the county of an exact point. A county that an ITU zone line crosses has two shapes. Properties: `county_fips`, `county`, `state`, `tqsl_county`, `dxcc`, `cq_zone`, `itu_zone`.

Five things to know before you use them:

- Some cells have no row with `is_main` true, because every US row in them is a near miss: 1,170 cells on 2026-12-26, 647 of them with no row for Canada or Mexico either. Don't fill in a county from these rows without asking the operator.
- The county lines are slightly simplified. A county or country within 300 m of a cell is listed too, with `area_share` 0. Don't treat such a row's zone as certain.
- An empty `area_share` means the share isn't known. It occurs only on rows for Canada and Mexico.
- A cell that isn't listed is not covered.
- `country` is `United States` for Alaska and Hawaii too. Use `dxcc` to tell them apart.

The grid table is not in the SQLite `.db`. Both files are kept in this repo and rebuilt by hand about once a year; [`hamcall_db/data/README.md`](hamcall_db/data/README.md#us_grid_lookupparquet-and-us_county_outlinesgeojsongz) has their sources, all their limits and the rebuild steps.

### POTA park grid sets — international (OpenStreetMap, ODbL — SEPARATE file)

Non-US POTA parks get the same 4-char grid-set treatment from OpenStreetMap boundaries, but because OSM is **ODbL share-alike** (incompatible with this project's CC BY-NC terms) the OSM-derived grids are a **separate, ODbL-licensed dataset** that is **never** mixed into the CC BY-NC artifacts: `hamcall-db-pota-park-grids-osm-YYYY-MM-DD.parquet` plus a **separate** SQLite `hamcall-db-pota-park-grids-osm-YYYY-MM-DD.db` whose table is named `pota_park_grids_osm`. Schema mirrors the PAD-US set exactly: `reference` (FK to `pota_parks`), `grid` (4-char), `source` (always `osm`: only boundary matches are OSM-derived, so only those rows are written here), `confidence` (`high` when the park's point is inside a boundary with a matching name, `medium` when the point is inside a single boundary whose name doesn't match). `reference` is a POTA park identifier included solely as a join key. The file is published only when there are OSM-derived rows. Earlier ODbL releases held only POTA-derived single-point fallbacks mislabelled `osm-point` and never contained OSM data; they are kept as published. Boundaries come from [OpenStreetMap](https://www.openstreetmap.org/copyright) (© OpenStreetMap contributors, ODbL) via Geofabrik regional extracts; matching uses true geometric intersection with interior rings/inholdings honored (never filled), exactly like the PAD-US path — only the matching heuristic (OSM tags + `name`) differs. US parks are covered by the public-domain CC BY-NC set above and are **excluded** here, so the two sets never overlap. The OSM polygons themselves are used only at build time and are never redistributed.

This file is governed by [`LICENSE-ODbL`](LICENSE-ODbL), not the CC BY-NC terms. **Consumer warning:** combining (joining) the ODbL grid set with the CC BY-NC artifacts and redistributing the result as a database makes the combined database **inherit ODbL share-alike**. "Combine them later in one database" is a consumer concern; keep them separate to keep the CC BY-NC dataset free of share-alike.

### The documentation site

The site at <https://rcludwick.github.io/hamcall-db/> is built with
[Zensical](https://github.com/squidfunk/zensical) from `docs/site/`:

```bash
uvx zensical serve                      # http://localhost:8000, live reload
uvx zensical build --clean --strict     # -> docs/.site
```

The JSON API lives at `docs/site/api/v1/` and is **copied through verbatim** —
Zensical passes non-Markdown files in `docs_dir` straight to the output, so one
directory and one deploy serve both the prose and the data. Only `docs/site/` is
published; `docs/BACKLOG.md` and the rest of `docs/` stay internal.

The nightly data refresh (`deploy/vps/build.sh`) and the docs build
(`.github/workflows/pages.yml`) are separate jobs on purpose:
`--strict` fails on a broken link, which is right for prose and must never be
able to block a reflector data refresh.

## Output schema

```
callsign       TEXT  PRIMARY KEY
first_name     TEXT
last_name      TEXT
city           TEXT
county         TEXT     -- US-style county; NULL where not applicable
state          TEXT     -- state / province / region (source-specific)
postal_code    TEXT
country        TEXT     -- DXCC entity name (resolved via cty.dat at build time)
dxcc           INTEGER  -- DXCC entity number
grid           TEXT     -- 4-char Maidenhead (field+square, e.g. "DN13"); see notes
license_class  TEXT     -- source-specific; nullable
source         TEXT     -- 'fcc' | 'ised' | 'acma'
synced_at      TEXT     -- ISO date of the upstream source file
allstar_nodes  LIST<INT> -- AllStarLink node numbers held by the callsign (may be empty)
grant_date     TEXT     -- ISO date the license was granted; FCC-only, nullable
effective_date TEXT     -- ISO date the license became effective; FCC-only, nullable
expired_date   TEXT     -- ISO date the license expires; FCC-only, nullable
frn            TEXT     -- FCC Registration Number; FCC-only, nullable
entity_type    TEXT     -- raw FCC entity-type code (e.g. "L"); FCC-only, nullable
applicant_type TEXT     -- readable applicant type (e.g. "Individual", "Amateur Club"); FCC-only
previous_callsign TEXT  -- prior call sign held; FCC-only, nullable
uses_lotw      BOOLEAN  -- LoTW user? OFF by default (opt-in local builds only); see note
lotw_last_activity TEXT -- ISO date of last LoTW upload; OFF by default (opt-in only); see note
```

**Notes**
- Street address (line 1/2) is intentionally NOT included in the published artifact. City/county/state/postal_code is sufficient for the planned consumer use cases (QSO enrichment, grid inference, QSL routing hints).
- `grid` is the 4-character Maidenhead **field+square** only (e.g. `DN13`), never the 6-character subsquare. (The US grid table has 6-character cells, but no callsign and no person in it.) The build works it out from the listed postal code or town, never from a street address, and keeps 4 characters. A 4-char grid is ~140 km × 70 km — coarse enough that it doesn't identify an individual, but precise enough for DXCC/zone inference and POTA/SOTA neighborhood hints.
- Derivation priority at build time: postal code → town → NULL. Always truncated to 4 chars regardless of source.
- `first_name` / `last_name` are best-effort splits of the licensee/trustee field. Club/trustee/business holders may put the entity name in `last_name` and leave `first_name` NULL.
- `allstar_nodes` is a list of [AllStarLink](https://www.allstarlink.org/) node numbers registered to the callsign (one callsign may hold many nodes; sorted ascending, empty when none). In the SQLite convenience copy it is normalized into a child table `allstar_nodes(id, node)` keyed by the stable `id` (SQLite has no list type), not a column on `current`. It does not participate in history (a node change is not a holder/location change, so it never opens a new SCD2 interval).
- `grant_date` / `effective_date` / `expired_date` / `frn` / `entity_type` / `applicant_type` / `previous_callsign` are sourced from the FCC ULS amateur bulk extract (HD/EN/AM `.dat` files) and are NULL for non-FCC sources. Dates are normalized to ISO `YYYY-MM-DD` from the source `mm/dd/yyyy`. `entity_type` is the raw FCC entity-type code; `applicant_type` maps the FCC `applicant_type_code` to a readable value (e.g. `I` → `Individual`, `B` → `Amateur Club`, `M` → `Military Recreation`, `R` → `RACES`), passing unmapped codes through verbatim. `previous_callsign` comes from the amateur-specific AM record. These fields are exposed for downstream use only; the published artifact does **not** derive active/expired status from them (that is a separate concern). They are NOT holder/location identity, so they do not participate in SCD2 history.
- `uses_lotw` / `lotw_last_activity` flag whether the callsign appears in [ARRL](https://www.arrl.org/)'s public [Logbook of the World](https://lotw.arrl.org/) user-activity list and, if so, the ISO date (`YYYY-MM-DD`) of that user's last LoTW upload. **This enrichment is OFF by default and is NEVER part of the published release:** ARRL's Terms of Use allow personal, non-commercial use only, "not for further reproduction, publication, or distribution", so the columns ship empty in the official artifact. You can populate them in a *personal/local* build by passing `--include-restricted` (see [Optional / restricted sources](#optional--restricted-sources)). The data is activity metadata, not holder identity, so it never opens a history interval; in SQLite `uses_lotw` is a `0`/`1` INTEGER. See [`NOTICE`](NOTICE).

Each nightly build publishes two releases, each with a rolling alias that always points at the most recent build. Dated releases are kept indefinitely; pin to a specific `hamcall-db-YYYY-MM-DD` (or `hamcall-db-osm-YYYY-MM-DD`) release when reproducibility matters, or pull `latest` (`latest-osm`) for the newest build.

**CC BY-NC release** — tag `hamcall-db-YYYY-MM-DD`, alias `latest`:
- `hamcall-db-YYYY-MM-DD.parquet` — current-state dataset (the schema above; the redistribution contract).
- `hamcall-db-history-YYYY-MM-DD.parquet` — SCD2 change history (callsign holder/location changes over time).
- `hamcall-db-YYYY-MM-DD.db` — SQLite convenience copy with the callsign tables plus the `pota_parks` / `pota_park_grids` / `pota_park_counties` tables in one file (see [Exploring the data with Datasette](#exploring-the-data-with-datasette)).
- `hamcall-db-pota-parks-YYYY-MM-DD.parquet` — POTA park directory ([above](#pota-parks-reference-dataset)).
- `hamcall-db-pota-park-grids-YYYY-MM-DD.parquet` — POTA park → 4-char grid sets, several rows for some parks (PAD-US/point, [above](#pota-park-grid-sets-pad-us)).
- `hamcall-db-pota-park-counties-YYYY-MM-DD.parquet` — US POTA park → counties, several rows for some parks ([above](#pota-park-counties)).
- `hamcall-db-us-grid-lookup-YYYY-MM-DD.parquet` — the counties in each 6-character US grid cell ([above](#us-grid-table-and-county-outlines)).
- `hamcall-db-us-county-outlines-YYYY-MM-DD.geojson.gz` — the shapes of the US counties ([above](#us-grid-table-and-county-outlines)).

**ODbL release** (OpenStreetMap-derived grids, published when available — kept separate so its share-alike terms never touch the CC BY-NC set) — tag `hamcall-db-osm-YYYY-MM-DD`, alias `latest-osm`:
- `hamcall-db-pota-park-grids-osm-YYYY-MM-DD.parquet` + `…-osm-YYYY-MM-DD.db` — OSM-derived park grid sets ([above](#pota-park-grid-sets--international-openstreetmap-odbl--separate-file)).
- `LICENSE-ODbL` — the governing license + © OpenStreetMap contributors attribution.

**When a source is missing from a night's build.** The build downloads each regulator's extract (FCC, ISED, ACMA) separately. If a download fails with a temporary error (an HTTP 5xx such as `503 Service Unavailable`, an HTTP 429 rate limit, a timeout, or a reset connection), the build waits and tries again: 3 attempts in all, 30 s and then 90 s apart. Errors that won't fix themselves, such as a 404 or a DNS lookup failure, are not retried. A source that still fails is left out, and the release is published anyway from the sources that worked, so one regulator's outage doesn't cost everyone the other countries' fresh data. The build writes the missing sources' tags, one per line, to `skipped-sources.txt` in the output directory, and the release workflow's last step reads that file and fails the run with an error annotation naming them. A red nightly run therefore can mean "published, but incomplete": check the annotation before assuming nothing shipped. If every source fails, the build exits non-zero and nothing is published.

### Optional / restricted sources

Some sources are implemented but **disabled by default** because their redistribution terms are not confirmed. The published release **never** includes them; their importers run only when you pass `--include-restricted`, for **personal/local builds**:

| Source | What it adds | Why gated |
|---|---|---|
| ARRL LoTW | `uses_lotw` / `lotw_last_activity` columns on the callsign artifact | ARRL's Terms of Use prohibit redistribution without written permission (see [`NOTICE`](NOTICE) source 9). |
| SOTA summits | `hamcall-db-sota-summits-*.parquet` + a `sota_summits` table | SOTA's API terms are non-commercial and bar non-approved automated access; the static bulk file has no explicit license (see [`NOTICE`](NOTICE) source 10). |

```bash
# Personal build INCLUDING the restricted sources — do not redistribute the result
# without confirming each source's terms:
uv run python -m hamcall_db.build --all --include-restricted --out dist/
```

In the official release the LoTW columns are present but empty, and the SOTA artifact is not produced at all. If a source's terms get confirmed, flipping it into the default build is a one-line change. Do **not** redistribute a `--include-restricted` build's output without satisfying those sources' terms.

## Consumers

The Parquet files have no opinion about your storage — download and load them into whatever your tool prefers: DuckDB for analytics, pandas/Polars for one-off scripts, or SQLite + FTS5 if you want prefix autocomplete. Each nightly release also ships a ready-to-use SQLite `.db` (see below) for zero-setup browsing.

## Exploring the data with Datasette

The SQLite artifact (`hamcall-db-YYYY-MM-DD.db`) is the quickest way to browse and query the data interactively. It bundles both tables in one file, and [Datasette](https://datasette.io/) reads SQLite natively — no conversion needed.

```bash
# install Datasette (pick one)
uv tool install datasette        # or: pipx install datasette  /  pip install datasette

# download the latest .db asset from the Releases page, then serve it:
datasette hamcall-db-2026-06-16.db
# open http://localhost:8001 — browse tables, facet by state/country/license_class, run SQL
```

If you built the data locally, there's a shortcut that finds the newest `hamcall-db-*.db` and serves it (Datasette ships in the optional `serve` dependency group):

```bash
uv run --group serve hamcall-db-serve dist/      # serves the latest .db in dist/
# pass through datasette args after the dir, e.g.:  uv run --group serve hamcall-db-serve dist/ -p 9000
```

The `.db` holds two tables:

- **`current`** — one row per callsign (surrogate `id` PRIMARY KEY that is stable and never reused; `callsign` is UNIQUE). The current licensee snapshot.
- **`history`** — SCD2 change intervals (`callsign`, `valid_from`, `valid_to`, NULL = still open), so you can see how a callsign's holder changed over time. Each row carries the `id`, so you can join back to `current`.

Example query (paste into Datasette's SQL view):

```sql
-- every holder a callsign has had, oldest first
select callsign, valid_from, valid_to, first_name, last_name, state, grid
from history
where callsign = 'W1AW'
order by valid_from;
```

Prefer Parquet? Those stay the canonical, storage-neutral output. Datasette itself only reads SQLite directly; for the Parquet files use the [`datasette-parquet`](https://github.com/simonw/datasette-parquet) plugin (DuckDB-backed) or convert first.

## License

**Build code:** MIT — see [`LICENSE`](LICENSE).

**Published dataset** (the Parquet files, the SQLite `.db` and the US county outlines `.geojson.gz`): [Creative Commons Attribution-NonCommercial 4.0 International (CC BY-NC 4.0)](https://creativecommons.org/licenses/by-nc/4.0/). When you redistribute the data you must also satisfy the upstream source attribution terms in [`NOTICE`](NOTICE), including the ACMA's required statement: "Based on Australian Communications and Media Authority information", and ISED's: "Canadian Amateur Call Sign List, Innovation, Science and Economic Development Canada. Adapted from the version available at https://apc-cap.ic.gc.ca/datafiles/amateur.zip. Not an official version and not endorsed by ISED." The non-commercial term is required by ISED's non-commercial reproduction terms. Commercial use requires separate arrangements with the upstream rights holders: ISED (non-commercial terms; prior written permission needed), and POTA, which publishes no terms and is used here non-commercially. The CC BY-NC licence covers this project's compilation only and grants nothing beyond what each upstream licence allows: FCC-derived facts stay public domain, and ACMA-derived rows carry only the rights the ACMA licence gives.

**OSM park grids:** ODbL, in a separate release when available — see [`LICENSE-ODbL`](LICENSE-ODbL).

**Reflector directory:** CC BY 4.0 for this project's contributions and DVRef rows; XLX and Pi-Star rows are factual listings with no upstream licence, labelled per row — see [`LICENSE-CC-BY`](LICENSE-CC-BY).

**Takedown:** rights holders or licensees can request removal of their data by opening a [GitHub issue](https://github.com/rcludwick/hamcall-db/issues).

## Status

Pre-alpha. Task tracking via [au](https://github.com/anthropics/au); run `au ready` to see what's next.
