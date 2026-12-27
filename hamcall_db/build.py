"""CLI entry point for the build pipeline.

Run via ``python -m hamcall_db.build`` or the ``hamcall-db`` console script.

Pipeline: download → parse (per source) → merge/normalize/geocode → optional cty.dat
DXCC enrichment → write current-state Parquet (+ history on --all).
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db import enrich_allstar, enrich_lotw
from hamcall_db.enrich import enrich, load_cty
from hamcall_db.geocode import LookupGeocoder
from hamcall_db.history import diff_history
from hamcall_db.merge import MergeStats, merge
from hamcall_db.park_county_table import load_counties, park_county_rows
from hamcall_db.park_grid_table import load_table, park_grid_rows
from hamcall_db.sources import ad1c
from hamcall_db.sources.acma import AcmaSource, withhold_prior_history
from hamcall_db.sources.anatel import AnatelSource
from hamcall_db.sources.base import Source, retry_transient
from hamcall_db.sources.bnetza import BnetzaSource
from hamcall_db.sources.enacom import EnacomSource
from hamcall_db.sources.fcc import FccUlsSource
from hamcall_db.sources.ised import IsedSource
from hamcall_db.sources.ised import scrub_prior_history as scrub_ised_prior_history
from hamcall_db.sources.nkom import NkomSource
from hamcall_db.sources.nmhh import NmhhSource
from hamcall_db.sources.osm import OsmSource, compute_osm_park_grids
from hamcall_db.sources.padus_match import ParkMatch
from hamcall_db.sources.pota import ParkRecord, PotaSource
from hamcall_db.sources.sota import SotaSource
from hamcall_db.sources.uke import UkeSource
from hamcall_db.sources.ursec import UrsecSource
from hamcall_db.sqlite_writer import (
    write_pota_park_counties_sqlite,
    write_pota_park_grids_osm_sqlite,
    write_pota_park_grids_sqlite,
    write_pota_parks_sqlite,
    write_sota_summits_sqlite,
    write_sqlite,
)
from hamcall_db.us_locations import (
    GRID_TABLE_PATH,
    OUTLINES_PATH,
    OutlineIndex,
    load_grid_table,
    load_outlines,
)
from hamcall_db.writer import (
    read_history_parquet,
    write_history_parquet,
    write_parquet,
    write_pota_park_counties_parquet,
    write_pota_park_grids_osm_parquet,
    write_pota_park_grids_parquet,
    write_pota_parks_parquet,
    write_sota_summits_parquet,
)

# Registry of available source importers, keyed by their short tag.
SOURCES: dict[str, Source] = {
    "fcc": FccUlsSource(),
    "ised": IsedSource(),
    "acma": AcmaSource(),
    "nkom": NkomSource(),
    "bnetza": BnetzaSource(),
    "anatel": AnatelSource(),
    "enacom": EnacomSource(),
    "ursec": UrsecSource(),
    "nmhh": NmhhSource(),
    "uke": UkeSource(),
}

# Sources whose own terms forbid redistribution (NOTICE: "Opt-in builds"). They are
# skipped by --all unless --include-restricted is passed, and --source refuses them
# without it, so the published release can never contain them. NMHH's site terms:
# "Az NMHH írásos engedélye nélkül tilos jelen webhely tartalmát akár nyílt, akár zárt
# adatbázisba lementeni … vagy azt terjeszteni" (no saving into a database or
# distributing without written permission).
RESTRICTED_SOURCES: frozenset[str] = frozenset({"nmhh"})

app = typer.Typer(
    add_completion=False,
    help="Build the hamcall-db Parquet artifact from upstream amateur radio sources.",
)


def _run_source(source: Source, work_dir: Path) -> list:
    """Download + parse a single source into a list of Records.

    download() captures the upstream file date as source.synced_at (au-23bc); pass it
    through so every Record is stamped with the source's published date.

    The download is retried on transient failures (HTTP 5xx/429, timeouts, connection
    resets) per `retry_transient`; parse failures are never retried.
    """

    def _log_retry(attempt: int, exc: BaseException, delay: float) -> None:
        typer.echo(
            f"WARNING: source '{source.name}' download attempt {attempt} failed ({exc}); "
            f"retrying in {delay:g}s",
            err=True,
        )

    path = retry_transient(lambda: source.download(work_dir), on_retry=_log_retry)
    return list(source.parse(path, synced_at=source.synced_at))


def _collect_streams(
    selected: list[str],
    work_dir: Path,
    *,
    sources: dict[str, Source] = SOURCES,
) -> tuple[list[list], list[str]]:
    """Run each selected source, returning (successful streams, skipped tags).

    A single source's download/parse failure is logged and skipped rather than
    aborting the whole build (hdb-6f3b): a transient upstream outage shouldn't block
    the weekly release of the sources that did succeed. The caller decides what to do
    when nothing succeeds.
    """
    streams: list[list] = []
    skipped: list[str] = []
    for tag in selected:
        try:
            streams.append(_run_source(sources[tag], work_dir))
        except Exception as exc:  # any download/parse failure is non-fatal here
            typer.echo(f"WARNING: source '{tag}' failed ({exc}); skipping", err=True)
            skipped.append(tag)
    return streams, skipped


# Written into the output directory when any source was skipped: one source tag per line.
# release.yml reads it after publishing and fails the job with an ::error:: annotation, so
# a partial build still ships but never goes green (hdb-skipalert).
SKIPPED_SOURCES_FILENAME = "skipped-sources.txt"


def _record_skipped(skipped: list[str], out: Path) -> None:
    """Write (or clear) the skipped-sources marker next to the build's artifacts."""
    marker_dir = out if (out.is_dir() or out.suffix == "") else out.parent
    marker = marker_dir / SKIPPED_SOURCES_FILENAME
    if skipped:
        marker_dir.mkdir(parents=True, exist_ok=True)
        marker.write_text("".join(f"{tag}\n" for tag in skipped), encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)  # don't let a stale marker from a reused dir lie


@app.command()
def build(
    out: Annotated[Path, typer.Option(help="Output path or directory for the artifact.")],
    source: Annotated[
        str | None,
        typer.Option(help="Build a single source by tag (e.g. 'fcc'). Omit with --all."),
    ] = None,
    all_sources: Annotated[
        bool,
        typer.Option("--all", help="Build and merge every registered source."),
    ] = False,
    work_dir: Annotated[
        Path,
        typer.Option(help="Scratch dir for downloads/intermediates."),
    ] = Path("data/work"),
    cty: Annotated[
        Path | None,
        typer.Option(help="AD1C cty.dat path; enriches country/dxcc from callsign prefix."),
    ] = None,
    history_in: Annotated[
        Path | None,
        typer.Option(
            help="Prior history artifact to extend (--all only). Omit for the first build.",
        ),
    ] = None,
    db_in: Annotated[
        Path | None,
        typer.Option(
            help="Prior SQLite .db (e.g. last 'latest' build); supplies the stable-id "
            "ledger so ids are never reused (--all only). Omit for the first build.",
        ),
    ] = None,
    include_restricted: Annotated[
        bool,
        typer.Option(
            "--include-restricted",
            help="Include sources that may not be redistributed (LoTW enrichment: ARRL "
            "prohibits redistribution without written permission; SOTA summits: no licence, "
            "API terms forbid commercial use; NMHH Hungary: site terms forbid saving into a "
            "database or distributing). OFF by default — the published release NEVER "
            "sets this. For personal/local builds only; do not redistribute the result "
            "(see NOTICE sources 9, 10 and the NMHH entry).",
        ),
    ] = False,
) -> None:
    """Download, parse, merge, and write the Parquet artifact."""
    if source is None and not all_sources:
        raise typer.BadParameter("Pass --source <tag> or --all.")
    if source is not None and all_sources:
        raise typer.BadParameter("Pass either --source or --all, not both.")

    if all_sources:
        selected = [s for s in SOURCES if include_restricted or s not in RESTRICTED_SOURCES]
    else:
        selected = [source]
    unknown = [s for s in selected if s not in SOURCES]
    if unknown:
        raise typer.BadParameter(f"Unknown source(s): {', '.join(unknown)}")
    refused = [s for s in selected if s in RESTRICTED_SOURCES and not include_restricted]
    if refused:
        raise typer.BadParameter(
            f"{', '.join(refused)} may not be redistributed; pass --include-restricted "
            "for a local build (and do not redistribute the output)."
        )

    streams, skipped = _collect_streams(selected, work_dir)
    _record_skipped(skipped, out)
    if skipped:
        typer.echo(f"Skipped {len(skipped)} source(s): {', '.join(skipped)}", err=True)
    if not streams:
        typer.echo("ERROR: no sources succeeded; nothing to write.", err=True)
        raise typer.Exit(code=1)
    # Always route through merge(): it normalizes, dedups, and sorts deterministically,
    # which a single-source build wants too. Collision resolution is a no-op for one
    # source. The offline LookupGeocoder fills `grid` (4-char Maidenhead) only where a
    # source didn't already supply one; see hamcall_db/geocode.py and mem-e3fd. It runs
    # BEFORE cty.dat enrichment on purpose: it keys on the source's postal country (FCC ->
    # United States), never on `country`, which is the callsign's DXCC entity.
    # merge() yields lazily and geocoding fills grid; materialize so we can both write the
    # current-state artifact AND diff it into history without re-running the pipeline.
    merge_stats = MergeStats()
    records = list(merge(streams, geocode=LookupGeocoder(), stats=merge_stats))
    if merge_stats.street_addresses_scrubbed:
        by_field = ", ".join(f"{k}={v}" for k, v in merge_stats.street_addresses_by_field.items())
        typer.echo(
            f"WARNING: nulled {merge_stats.street_addresses_scrubbed} street-address-shaped "
            f"value(s) ({by_field}); no street address is published (hdb-addrguard)",
            err=True,
        )

    # cty.dat enrichment runs once over the deduped set (order-independent): resolve
    # country (DXCC entity name) + dxcc number from the callsign prefix. On --all (a
    # network-bound build that already downloads every source) we auto-fetch cty.dat;
    # single-source dev builds enrich only when --cty points at a local file.
    cty_path = cty
    if cty_path is None and all_sources:
        # with_csv also caches cty.csv (sibling), which carries the numeric ADIF DXCC
        # code for accurate `dxcc` (au-37af); cty.dat alone gives the country name.
        cty_path = ad1c.download_cty(work_dir, with_csv=True)
    if cty_path is not None:
        csv_sibling = cty_path.with_name("cty.csv")
        csv_path = csv_sibling if csv_sibling.exists() else None
        records = list(enrich(records, load_cty(cty_path, csv_path=csv_path)))

    # AllStarLink node enrichment: one callsign -> MANY node numbers (hdb-8803). An --all
    # concern (it's a network-bound build that already downloads every source); single-
    # source dev builds skip it. RESILIENT: a transient AllStarLink outage must not abort
    # the build — log a warning and continue with empty node lists.
    if all_sources:
        try:
            allstar_path = enrich_allstar.download_allstar(work_dir)
            lookup = enrich_allstar.load_allstar(allstar_path)
            records = list(enrich_allstar.enrich(records, lookup))
        except Exception as exc:  # download/parse failure is non-fatal
            typer.echo(
                f"WARNING: AllStarLink enrichment skipped ({exc}); allstar_nodes left empty",
                err=True,
            )

    # LoTW (ARRL Logbook of the World) user-activity enrichment (hdb-fccf): stamp each
    # callsign with uses_lotw + lotw_last_activity from ARRL's public list. An --all
    # concern like AllStarLink (network-bound build); single-source dev builds skip it.
    # RESTRICTED: ARRL prohibits redistribution without written permission (NOTICE source
    # 9), so this is OFF unless --include-restricted is passed; the published release
    # never sets it, so the columns ship empty there (hdb-fccf). RESILIENT: a transient
    # ARRL outage must not abort the build — log a warning and continue with
    # uses_lotw=False / lotw_last_activity=None.
    if all_sources and include_restricted:
        try:
            lotw_path = enrich_lotw.download_lotw(work_dir)
            lotw_lookup = enrich_lotw.load_lotw(lotw_path)
            records = list(enrich_lotw.enrich(records, lotw_lookup))
        except Exception as exc:  # download/parse failure is non-fatal
            typer.echo(
                f"WARNING: LoTW enrichment skipped ({exc}); "
                "uses_lotw/lotw_last_activity left empty",
                err=True,
            )

    # Treat --out as a directory when it already is one OR has no file suffix
    # (e.g. `--out dist/`); only an explicit file extension means a single file path.
    # A directory that doesn't exist yet is created, so CI need not pre-mkdir it — the
    # cause of the failed first release, where a non-existent `dist/` made out.is_dir()
    # False and the parquet landed in a file literally named `dist`.
    out_dir = out.is_dir() or out.suffix == ""
    if out_dir:
        out.mkdir(parents=True, exist_ok=True)
    out_path = out / _default_filename() if out_dir else out
    count = write_parquet(records, out_path)
    typer.echo(f"Wrote {count} records to {out_path}")

    # History is an --all concern: it tracks the union of all sources over time. The
    # current-state artifact above is byte-for-byte unchanged regardless (mem-4784).
    if all_sources:
        as_of = dt.date.today().isoformat()
        prior = read_history_parquet(history_in) if history_in is not None else []
        # ACMA licence cl. 8: history carried forward from older releases may still
        # name natural persons; null those rows before they are republished.
        prior = withhold_prior_history(prior, records)
        # ISED rows in older releases hold full Canadian postal codes; truncate them to
        # the FSA the current build publishes, before diffing, so unchanged holders
        # don't open new intervals (hdb-isedfsa).
        prior = scrub_ised_prior_history(prior)
        history = diff_history(prior, records, as_of=as_of)
        hist_path = (out.parent if not out_dir else out) / _history_filename()
        hist_count = write_history_parquet(history, hist_path)
        typer.echo(f"Wrote {hist_count} history intervals to {hist_path}")

        # Optional convenience artifact: one SQLite .db holding current + history in a
        # single multi-table file. Parquet stays the canonical, storage-neutral output.
        # The surrogate `id` is a stable, never-reused public identifier; --db-in carries
        # the prior build's ledger forward so ids persist across rebuilds (au-d824, mem).
        db_path = (out if out_dir else out.parent) / _sqlite_filename()
        db_counts = write_sqlite(records, history, db_path, prior_db=db_in)
        typer.echo(
            f"Wrote {db_counts['current']} current + {db_counts['history']} history "
            f"rows to {db_path}"
        )

        # The US grid table and county outlines are kept in the repo, so they are published
        # even on a night when POTA is down. The park counties below need the outlines.
        outlines = _copy_us_locations(out if out_dir else out.parent)

        # POTA parks: a SEPARATE additive reference dataset (places, not licensees,
        # hdb-9640). Written as its own Parquet file AND a pota_parks table appended to
        # the SAME .db — it NEVER touches the callsign current/history schema (the
        # redistribution contract). RESILIENT: a POTA outage must not abort the build —
        # log a warning and skip the parks artifacts, exactly like AllStarLink above.
        try:
            pota = PotaSource()
            parks_dir = pota.download(work_dir)
            parks = list(pota.parse(parks_dir))
            parks_dir_out = out if out_dir else out.parent
            parks_path = parks_dir_out / _pota_parks_filename()
            parks_count = write_pota_parks_parquet(parks, parks_path)
            write_pota_parks_sqlite(parks, db_path)
            typer.echo(
                f"Wrote {parks_count} POTA parks to {parks_path} (+ pota_parks table in {db_path})"
            )

            # POTA park -> Maidenhead grid SETS (hdb-f53c). A SEPARATE additive child
            # table keyed to the parks dataset by ``reference``; never touches the
            # callsign or parks schema. US parks take their grids from a table in the
            # repo, made from PAD-US, so this build downloads no boundaries and needs no
            # GIS reader. Independently guarded: a missing or damaged table degrades
            # every park to its point grid, and the build still publishes.
            try:
                grid_table = load_table()
            except Exception as exc:
                typer.echo(
                    f"WARNING: US park grid table unusable ({exc}); "
                    "park grids fall back to point grids",
                    err=True,
                )
                grid_table = {}
            grid_rows = park_grid_rows(parks, grid_table)
            grids_path = parks_dir_out / _pota_park_grids_filename()
            grids_count = write_pota_park_grids_parquet(grid_rows, grids_path)
            write_pota_park_grids_sqlite(grid_rows, db_path)
            typer.echo(
                f"Wrote {grids_count} POTA park-grid rows to {grids_path} "
                f"(+ pota_park_grids table in {db_path})"
            )

            try:
                _write_park_counties(parks, grid_table, outlines, parks_dir_out, db_path)
            except Exception as exc:
                # The Parquet file is written first, so it may exist and be released even
                # when the SQLite table failed.
                typer.echo(
                    f"WARNING: POTA park counties not fully written this build ({exc})", err=True
                )

            # OSM/international park -> Maidenhead grid SETS (hdb-438b, PHASE 2). LICENSE
            # SEGREGATION: OSM-derived grids are an ODbL DERIVATIVE database, incompatible
            # with the CC BY-NC artifact's terms — so they ship in their OWN files: a
            # SEPARATE ODbL Parquet AND a SEPARATE ODbL .db (table pota_park_grids_osm).
            # They are NEVER written into the CC-BY-NC db_path or the park-grid parquet above.
            # Independently guarded and resilient: reading OSM extracts needs the build-time
            # `osm` dependency group (GDAL via pyogrio) and large regional downloads — if
            # absent or the download fails, there are simply no OSM rows. US parks are
            # excluded (PAD-US owns them). The build never blocks on it.
            #
            # Only source='osm' rows (grids a matched OSM polygon intersects) may go in the
            # ODbL files. A park with no matched polygon gets NO row there: a grid from the
            # POTA park's own lat/lon is POTA data (no published terms, used non-commercially
            # with attribution; NOTICE source 6), not OSM data, and already ships correctly
            # in the CC BY-NC set as 'pota-point' (hdb-odbl).
            # With zero OSM rows the ODbL files are NOT written at all, so nothing
            # POTA-derived or empty can ever be published under ODbL.
            try:
                osm_features = _load_osm_features(work_dir)
            except Exception as exc:  # GDAL/group missing or download failed
                typer.echo(
                    f"WARNING: OSM boundaries unavailable ({exc}); no OSM (ODbL) park grids "
                    "this build",
                    err=True,
                )
                osm_features = []
            osm_grid_rows = compute_osm_park_grids(parks, osm_features)
            if osm_grid_rows:
                osm_grids_path = parks_dir_out / _pota_park_grids_osm_filename()
                osm_db_path = parks_dir_out / _pota_park_grids_osm_db_filename()
                osm_count = write_pota_park_grids_osm_parquet(osm_grid_rows, osm_grids_path)
                write_pota_park_grids_osm_sqlite(osm_grid_rows, osm_db_path)
                typer.echo(
                    f"Wrote {osm_count} OSM (ODbL) park-grid rows to {osm_grids_path} "
                    f"(+ pota_park_grids_osm table in {osm_db_path})"
                )
            else:
                typer.echo("No OSM (ODbL) park-grid rows this build; ODbL files not written")
        except Exception as exc:  # download/parse/write failure is non-fatal
            typer.echo(
                f"WARNING: POTA parks dataset skipped ({exc}); parks artifacts not written",
                err=True,
            )

        # SOTA summits: a SEPARATE additive reference dataset (places, not licensees,
        # hdb-ca00), a sibling of POTA parks. Written as its own Parquet file AND a
        # sota_summits table appended to the SAME CC-BY-NC .db — it NEVER touches the
        # callsign schema. RESTRICTED: SOTA publishes no licence and its API terms forbid
        # commercial use (NOTICE source 10), so this is OFF unless --include-restricted is
        # passed; the published release never sets it, so the SOTA artifacts are NOT
        # produced there. RESILIENT + INDEPENDENTLY guarded: a SOTA outage logs a warning
        # and skips, never taking down the POTA artifacts (or the build).
        if include_restricted:
            try:
                sota = SotaSource()
                summits_path_in = sota.download(work_dir)
                summits = list(sota.parse(summits_path_in))
                summits_dir_out = out if out_dir else out.parent
                summits_path = summits_dir_out / _sota_summits_filename()
                summits_count = write_sota_summits_parquet(summits, summits_path)
                write_sota_summits_sqlite(summits, db_path)
                typer.echo(
                    f"Wrote {summits_count} SOTA summits to {summits_path} "
                    f"(+ sota_summits table in {db_path})"
                )
            except Exception as exc:  # download/parse/write failure is non-fatal
                typer.echo(
                    f"WARNING: SOTA summits dataset skipped ({exc}); summits artifacts not written",
                    err=True,
                )


def _default_filename() -> str:
    """Dated artifact name: hamcall-db-YYYY-MM-DD.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-{today}.parquet"


def _sqlite_filename() -> str:
    """Dated SQLite artifact name: hamcall-db-YYYY-MM-DD.db."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-{today}.db"


def _history_filename() -> str:
    """Dated history artifact name: hamcall-db-history-YYYY-MM-DD.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-history-{today}.parquet"


def _pota_parks_filename() -> str:
    """Dated POTA parks artifact name: hamcall-db-pota-parks-YYYY-MM-DD.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-pota-parks-{today}.parquet"


def _sota_summits_filename() -> str:
    """Dated SOTA summits artifact name: hamcall-db-sota-summits-YYYY-MM-DD.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-sota-summits-{today}.parquet"


def _pota_park_grids_filename() -> str:
    """Dated park-grids artifact name: hamcall-db-pota-park-grids-YYYY-MM-DD.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-pota-park-grids-{today}.parquet"


def _pota_park_counties_filename() -> str:
    """Dated park-counties artifact name: hamcall-db-pota-park-counties-YYYY-MM-DD.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-pota-park-counties-{today}.parquet"


def _us_grid_lookup_filename() -> str:
    """Dated US grid table name: hamcall-db-us-grid-lookup-YYYY-MM-DD.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-us-grid-lookup-{today}.parquet"


def _us_county_outlines_filename() -> str:
    """Dated US county outlines name: hamcall-db-us-county-outlines-YYYY-MM-DD.geojson.gz."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-us-county-outlines-{today}.geojson.gz"


def _copy_checked[T](load: Callable[[Path], T], source: Path, target: Path) -> T | None:
    """Copy a file of the repo into the release, byte for byte, if ``load`` can read it.

    Returns what ``load`` gave. A missing or damaged file is a warning, and returns None, and
    so is a copy that fails.

    The release takes whatever file has the dated name. So the copy is made under another name
    in the same folder, and renamed only when it is complete.
    """
    part = target.with_name(f".{target.name}.part")
    try:
        loaded = load(source)
        try:
            shutil.copyfile(source, part)
            os.replace(part, target)
        finally:
            part.unlink(missing_ok=True)  # already gone when the rename worked
    except Exception as exc:
        typer.echo(f"WARNING: {source.name} unusable ({exc}); not published", err=True)
        return None
    typer.echo(f"Copied {source.name} to {target}")
    return loaded


def _copy_us_locations(out_dir: Path) -> OutlineIndex | None:
    """Publish the US grid table and the county outlines. Returns the outlines, if usable."""
    _copy_checked(load_grid_table, GRID_TABLE_PATH, out_dir / _us_grid_lookup_filename())
    outlines = _copy_checked(
        load_outlines, OUTLINES_PATH, out_dir / _us_county_outlines_filename()
    )
    return OutlineIndex(outlines) if outlines else None


def _write_park_counties(
    parks: Sequence[ParkRecord],
    grid_table: Mapping[str, ParkMatch],
    outlines: OutlineIndex | None,
    out_dir: Path,
    db_path: Path,
) -> None:
    """Write the counties of the US parks as a Parquet file and a table in the SQLite file.

    Raises when they can't be worked out. An unusable county table is only a warning: like the
    park grids, the parks then keep what POTA's own point gives.
    """
    if outlines is None:
        raise ValueError("the county outlines are unusable")
    try:
        county_table = load_counties()
    except Exception as exc:
        typer.echo(
            f"WARNING: US park county table unusable ({exc}); "
            "park counties fall back to the county of the point",
            err=True,
        )
        county_table = {}
    rows = park_county_rows(parks, grid_table, county_table, outlines)
    path = out_dir / _pota_park_counties_filename()
    count = write_pota_park_counties_parquet(rows, path)
    write_pota_park_counties_sqlite(rows, db_path)
    typer.echo(
        f"Wrote {count} POTA park-county rows to {path} (+ pota_park_counties table in {db_path})"
    )


def _pota_park_grids_osm_filename() -> str:
    """Dated OSM (ODbL) park-grids Parquet name: hamcall-db-pota-park-grids-osm-*.parquet."""
    today = dt.date.today().isoformat()
    return f"hamcall-db-pota-park-grids-osm-{today}.parquet"


def _pota_park_grids_osm_db_filename() -> str:
    """Dated OSM (ODbL) park-grids SQLite name: hamcall-db-pota-park-grids-osm-*.db.

    A SEPARATE .db from the CC-BY-NC artifact so ODbL share-alike never taints it.
    """
    today = dt.date.today().isoformat()
    return f"hamcall-db-pota-park-grids-osm-{today}.db"


def _load_osm_features(work_dir: Path) -> list:
    """Download + read OSM boundary features (build-time, GIS reader via the `osm` group).

    Isolated so the caller can guard it: any failure here (missing GIS reader, download
    error) leaves the ODbL set empty without blocking the build. Geofabrik
    publishes daily extracts; the cached files are reused within a build day. The region
    list is a pin-at-build-time decision (OsmSource defaults to a conservative non-US set).
    """
    osm = OsmSource()
    osm.require_reader()  # cheap pyogrio probe BEFORE the multi-GB Geofabrik download (hdb-66be)
    osm_paths = osm.download(work_dir)
    return osm.read_features(osm_paths)


if __name__ == "__main__":
    app()
