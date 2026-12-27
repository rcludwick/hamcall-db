"""Tests for build-time source collection resilience (hdb-6f3b).

A single source's download/parse failure must NOT abort an --all build; it is logged
and skipped, and the build proceeds from whatever succeeded.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import urllib.error
from pathlib import Path

import polars as pl
import pytest
from shapely.geometry import Polygon
from typer.testing import CliRunner

from hamcall_db import build as build_mod
from hamcall_db import enrich_allstar
from hamcall_db.build import SKIPPED_SOURCES_FILENAME, SOURCES, _collect_streams, app
from hamcall_db.models import Record
from hamcall_db.sources import base
from hamcall_db.sources.osm_grids import OsmFeature
from hamcall_db.sources.padus_match import ParkMatch
from hamcall_db.sources.pota import ParkRecord
from hamcall_db.sources.sota import SummitRecord


class _GoodSource:
    name = "good"
    synced_at = None

    def download(self, work_dir):
        return work_dir

    def parse(self, path, *, synced_at=None):
        return [Record(callsign="W1AW", source="good")]


class _BadSource:
    name = "bad"
    synced_at = None

    def download(self, work_dir):
        raise OSError("connection timed out")

    def parse(self, path, *, synced_at=None):
        return []


def test_collect_streams_skips_a_failing_source(tmp_path):
    sources = {"good": _GoodSource(), "bad": _BadSource()}
    streams, skipped = _collect_streams(["good", "bad"], tmp_path, sources=sources)
    assert skipped == ["bad"]
    assert len(streams) == 1
    assert streams[0][0].callsign == "W1AW"


def test_collect_streams_all_succeed(tmp_path):
    sources = {"good": _GoodSource()}
    streams, skipped = _collect_streams(["good"], tmp_path, sources=sources)
    assert skipped == []
    assert len(streams) == 1


def test_collect_streams_all_failed_returns_empty(tmp_path):
    sources = {"bad": _BadSource()}
    streams, skipped = _collect_streams(["bad"], tmp_path, sources=sources)
    assert streams == []
    assert skipped == ["bad"]


# --- transient retry + skipped-source marker (hdb-skipalert) ---------------------


class _FlakySource:
    """Fails its first download with HTTP 503 (as ISED did), then succeeds."""

    name = "flaky"
    synced_at = None

    def __init__(self, failures=1, code=503):
        self.failures = failures
        self.code = code
        self.calls = 0

    def download(self, work_dir):
        self.calls += 1
        if self.calls <= self.failures:
            raise urllib.error.HTTPError("https://x.invalid", self.code, "err", None, None)
        return work_dir

    def parse(self, path, *, synced_at=None):
        return [Record(callsign="VE3XYZ", source="flaky")]


def test_collect_streams_retries_transient_download_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "RETRY_DELAYS", (0.0, 0.0))
    flaky = _FlakySource(failures=2)
    streams, skipped = _collect_streams(["flaky"], tmp_path, sources={"flaky": flaky})
    assert skipped == []
    assert flaky.calls == 3
    assert streams[0][0].callsign == "VE3XYZ"


def test_collect_streams_does_not_retry_a_404(tmp_path, monkeypatch):
    monkeypatch.setattr(base, "RETRY_DELAYS", (0.0, 0.0))
    flaky = _FlakySource(failures=1, code=404)
    streams, skipped = _collect_streams(["flaky"], tmp_path, sources={"flaky": flaky})
    assert skipped == ["flaky"]
    assert flaky.calls == 1


def test_skipped_sources_recorded_in_out_dir(tmp_path, monkeypatch):
    _stub_all_sources(monkeypatch)
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)
    monkeypatch.setattr(enrich_allstar, "download_allstar", lambda *a, **k: FIXTURE)
    monkeypatch.setitem(SOURCES, "acma", _BadSource())
    monkeypatch.setitem(SOURCES, "ised", _BadSource())

    out = tmp_path / "dist"
    args = ["--all", "--out", str(out), "--work-dir", str(tmp_path / "work")]
    result = CliRunner().invoke(app, args)
    # Still publishes (exit 0) so the healthy sources ship; the marker carries the alarm.
    assert result.exit_code == 0, result.output
    marker = out / SKIPPED_SOURCES_FILENAME
    assert marker.read_text(encoding="utf-8").splitlines() == ["ised", "acma"]
    assert list(out.glob("hamcall-db-*.parquet"))

    # A later clean build into the same dir clears the stale marker.
    _stub_all_sources(monkeypatch)
    result = CliRunner().invoke(app, args)
    assert result.exit_code == 0, result.output
    assert not marker.exists()


def test_no_successful_sources_is_a_hard_error(tmp_path, monkeypatch):
    _stub_all_sources(monkeypatch)
    for tag in list(SOURCES):
        monkeypatch.setitem(SOURCES, tag, _BadSource())
    out = tmp_path / "dist"
    result = CliRunner().invoke(
        app, ["--all", "--out", str(out), "--work-dir", str(tmp_path / "work")]
    )
    assert result.exit_code == 1
    from hamcall_db.build import RESTRICTED_SOURCES

    expected = [s for s in SOURCES if s not in RESTRICTED_SOURCES]
    assert (out / SKIPPED_SOURCES_FILENAME).read_text(encoding="utf-8").splitlines() == expected


# --- AllStarLink enrichment wiring on --all (hdb-8803) -------------------------

FIXTURE = Path(__file__).parent / "fixtures" / "allstar" / "allmondb.txt"


def _stub_all_sources(monkeypatch):
    """Make every registered source yield one fixed Record, no network."""

    class _Stub:
        def __init__(self, tag):
            self.name = tag
            self.synced_at = None

        def download(self, work_dir):
            return work_dir

        def parse(self, path, *, synced_at=None):
            return [Record(callsign="WB6NIL", source=self.name)]

    monkeypatch.setitem(SOURCES, "fcc", _Stub("fcc"))
    for tag in list(SOURCES):
        monkeypatch.setitem(SOURCES, tag, _Stub(tag))

    # The POTA park block instantiates PotaSource() directly (not via SOURCES), so the
    # loop above does NOT cover it. Without this stub an --all build hits api.pota.app
    # live (slow, fragile in CI, impolite to upstream). Default it to an offline no-op
    # that yields no parks; tests that need real parks (_stub_parks_and_boundaries)
    # re-override it afterward. The OSM boundary loader is already guarded in build.py
    # (degrades to [] on failure), but stub it too so no test depends on a placeholder
    # URL failing fast.
    class _StubPotaOffline:
        def download(self, work_dir):
            return work_dir

        def parse(self, path):
            return []

    monkeypatch.setattr("hamcall_db.build.PotaSource", _StubPotaOffline)
    monkeypatch.setattr("hamcall_db.build._load_osm_features", lambda wd: [])

    # The SOTA summits block likewise instantiates SotaSource() directly; default it to an
    # offline no-op (storage.sota.org.uk is otherwise hit live). Tests that want real
    # summits re-override it afterward.
    class _StubSotaOffline:
        def download(self, work_dir):
            return work_dir

        def parse(self, path):
            return []

    monkeypatch.setattr("hamcall_db.build.SotaSource", _StubSotaOffline)


def test_all_build_enriches_allstar_nodes(tmp_path, monkeypatch):
    _stub_all_sources(monkeypatch)
    # Skip cty download/enrichment (no network): return None so build's cty branch is a
    # no-op.
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)
    monkeypatch.setattr(enrich_allstar, "download_allstar", lambda *a, **k: FIXTURE)

    out = tmp_path / "out.parquet"
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    frame = pl.read_parquet(out)
    nodes = frame.filter(pl.col("callsign") == "WB6NIL")["allstar_nodes"].to_list()[0]
    assert nodes == [2000, 2001, 2002]


def test_all_build_treats_suffixless_out_as_directory(tmp_path, monkeypatch):
    """`--out dist` (no suffix, not yet existing) means a directory: create it and
    write all three dated artifacts inside it (regression for the CI release where
    `out.is_dir()` was False for a non-existent dir, so the parquet landed in a file
    literally named `dist` and history/sqlite scattered into the cwd)."""
    _stub_all_sources(monkeypatch)
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)
    monkeypatch.setattr(enrich_allstar, "download_allstar", lambda *a, **k: FIXTURE)

    out = tmp_path / "dist"  # does NOT exist yet, no file suffix
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert out.is_dir(), "out should have been created as a directory"
    dated = sorted(p.name for p in out.glob("hamcall-db-*"))
    # current parquet + history parquet + sqlite .db, all inside dist/
    assert any(n.endswith(".parquet") and "history" not in n for n in dated)
    assert any("history" in n and n.endswith(".parquet") for n in dated)
    assert any(n.endswith(".db") for n in dated)
    # nothing scattered into the working dir
    assert not list(tmp_path.glob("hamcall-db-*"))


def test_all_build_resilient_when_allstar_download_fails(tmp_path, monkeypatch):
    _stub_all_sources(monkeypatch)
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)

    def _boom(*a, **k):
        raise OSError("connection timed out")

    monkeypatch.setattr(enrich_allstar, "download_allstar", _boom)

    out = tmp_path / "out.parquet"
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    # Build still succeeds; allstar_nodes left empty.
    assert result.exit_code == 0, result.output
    frame = pl.read_parquet(out)
    nodes = frame.filter(pl.col("callsign") == "WB6NIL")["allstar_nodes"].to_list()[0]
    assert nodes == []


# --- OSM / PAD-US license segregation end-to-end at the CLI (hdb-438b) ---------


def _stub_parks_and_boundaries(tmp_path, monkeypatch):
    """Stub POTA, the grid table and the OSM loader so the --all park block runs offline.

    One US park (in the grid table, CC BY-NC set) and one non-US park (matched to an OSM
    boundary, ODbL set), so both grid artifacts get real rows without network or GIS reader.
    """
    _stub_all_sources(monkeypatch)
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)
    monkeypatch.setattr(enrich_allstar, "download_allstar", lambda *a, **k: FIXTURE)

    parks = [
        ParkRecord(
            reference="US-4567", name="Boise National Forest", country="US", lat=44.0, lon=-115.5
        ),
        ParkRecord(reference="DE-0001", name="Bayerischer Wald", country="DE", lat=47.5, lon=12.0),
    ]

    class _StubPota:
        def download(self, work_dir):
            return work_dir

        def parse(self, path):
            return parks

    monkeypatch.setattr("hamcall_db.build.PotaSource", _StubPota)

    baywald = Polygon([(11.0, 47.0), (13.0, 47.0), (13.0, 48.0), (11.0, 48.0)])
    table = {"US-4567": ParkMatch(("DN13", "DN14", "DN23", "DN24"), "high")}
    monkeypatch.setattr("hamcall_db.build.load_table", lambda: table)
    monkeypatch.setattr(
        "hamcall_db.build.load_counties", lambda: {"US-4567": ("16001", "16015")}
    )
    monkeypatch.setattr(
        "hamcall_db.build._load_osm_features",
        lambda wd: [OsmFeature("Bayerischer Wald", {"boundary": "protected_area"}, "r1", baywald)],
    )
    return parks


def test_all_build_writes_segregated_osm_and_ccbync_grid_artifacts(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)

    out = tmp_path / "dist"
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output

    # The OSM (ODbL) grid set ships in its OWN parquet AND its OWN .db, separate from the
    # CC-BY-NC files.
    osm_parquets = list(out.glob("hamcall-db-pota-park-grids-osm-*.parquet"))
    osm_dbs = list(out.glob("hamcall-db-pota-park-grids-osm-*.db"))
    cc_grid_parquets = [
        p for p in out.glob("hamcall-db-pota-park-grids-*.parquet") if "osm" not in p.name
    ]
    assert len(osm_parquets) == 1
    assert len(osm_dbs) == 1
    assert len(cc_grid_parquets) == 1

    # OSM parquet: only the non-US park, OSM provenance, no US rows.
    osm_frame = pl.read_parquet(osm_parquets[0])
    assert set(osm_frame["reference"].to_list()) == {"DE-0001"}
    assert set(osm_frame["source"].to_list()) == {"osm"}
    assert not [r for r in osm_frame["reference"].to_list() if r.startswith("US-")]

    # CC-BY-NC park-grid parquet (PAD-US PHASE 1): the US park is polygon-matched ('padus');
    # the non-US park rides PHASE 1's PUBLIC-DOMAIN point fallback ('pota-point') here. The
    # license-critical invariant is that NO OSM-DERIVED provenance ('osm'/'osm-point') ever
    # leaks into this CC-BY-NC file.
    cc_frame = pl.read_parquet(cc_grid_parquets[0])
    cc_sources = set(cc_frame["source"].to_list())
    assert cc_sources <= {"padus", "pota-point"}
    assert "osm" not in cc_sources
    assert "osm-point" not in cc_sources
    us_rows = cc_frame.filter(pl.col("reference") == "US-4567")
    assert set(us_rows["source"].to_list()) == {"padus"}

    # The CC-BY-NC SQLite .db (callsign + parks + pota_park_grids) must NOT carry the OSM
    # table; the OSM .db must NOT carry any CC-BY-NC table.
    cc_db = next(p for p in out.glob("hamcall-db-*.db") if "pota-park-grids-osm" not in p.name)
    con = sqlite3.connect(cc_db)
    try:
        cc_tables = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    finally:
        con.close()
    assert "pota_park_grids" in cc_tables
    assert "pota_park_grids_osm" not in cc_tables  # no ODbL taint in the CC-BY-NC file

    con = sqlite3.connect(osm_dbs[0])
    try:
        osm_tables = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
    finally:
        con.close()
    assert osm_tables == {"pota_park_grids_osm"}


def test_all_build_resilient_when_osm_reader_missing(tmp_path, monkeypatch):
    # OSM boundaries unavailable (no GIS reader / download fails) must NOT block the build,
    # and must NOT produce an ODbL file of POTA-derived point grids (hdb-odbl): with no OSM
    # rows the ODbL files are not written at all. The CC-BY-NC set keeps its point grids.
    _stub_parks_and_boundaries(tmp_path, monkeypatch)

    def _boom(wd):
        raise RuntimeError("pyogrio not installed")

    monkeypatch.setattr("hamcall_db.build._load_osm_features", _boom)

    out = tmp_path / "dist"
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert not list(out.glob("hamcall-db-pota-park-grids-osm-*"))
    cc_grid_parquets = [
        p for p in out.glob("hamcall-db-pota-park-grids-*.parquet") if "osm" not in p.name
    ]
    assert len(cc_grid_parquets) == 1
    cc_frame = pl.read_parquet(cc_grid_parquets[0])
    de_rows = cc_frame.filter(pl.col("reference") == "DE-0001")
    assert set(de_rows["source"].to_list()) == {"pota-point"}


# --- US park grids come from the table in the repo ------------------------------


def _build_park_grid_rows(tmp_path):
    """Run an --all build and return (result, the CC BY-NC park-grid frame)."""
    out = tmp_path / "dist"
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    path = next(p for p in out.glob("hamcall-db-pota-park-grids-*.parquet") if "osm" not in p.name)
    return result, pl.read_parquet(path)


def test_build_uses_the_park_grid_table(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)
    _, frame = _build_park_grid_rows(tmp_path)
    boise = frame.filter(pl.col("reference") == "US-4567")
    assert boise["grid"].to_list() == ["DN13", "DN14", "DN23", "DN24"]
    assert set(boise["source"].to_list()) == {"padus"}
    assert set(boise["confidence"].to_list()) == {"high"}


def test_build_falls_back_to_points_when_the_table_is_bad(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)

    def _damaged():
        raise ValueError("damaged table")

    monkeypatch.setattr("hamcall_db.build.load_table", _damaged)
    result, frame = _build_park_grid_rows(tmp_path)
    assert "WARNING: US park grid table unusable (damaged table)" in result.output
    assert frame["reference"].to_list() == ["US-4567", "DE-0001"]
    assert set(frame["source"].to_list()) == {"pota-point"}


# --- the US location files --------------------------------------------------------

_LOCATION_FILES = {
    "GRID_TABLE_PATH": "hamcall-db-us-grid-lookup-*.parquet",
    "OUTLINES_PATH": "hamcall-db-us-county-outlines-*.geojson.gz",
}
_COUNTIES_FAILED = "WARNING: POTA park counties not fully written this build"
_PARK_COUNTIES = "hamcall-db-pota-park-counties-*.parquet"


def _build_all(tmp_path):
    """Run an --all build and return (its output, the folder it wrote)."""
    out = tmp_path / "dist"
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    return result.output, out


def test_build_copies_the_us_location_files(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)
    _, out = _build_all(tmp_path)
    for constant, pattern in _LOCATION_FILES.items():
        (copy,) = out.glob(pattern)
        assert copy.read_bytes() == getattr(build_mod, constant).read_bytes()

    (db,) = (path for path in out.glob("hamcall-db-*.db") if "osm" not in path.name)
    con = sqlite3.connect(db)
    try:
        tables = {name for (name,) in con.execute("SELECT name FROM sqlite_master")}
        rows = con.execute("SELECT county_fips FROM pota_park_counties ORDER BY 1").fetchall()
    finally:
        con.close()
    assert "us_grid_lookup" not in tables
    assert rows == [("16001",), ("16015",)]


def test_build_writes_the_park_counties(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)
    output, out = _build_all(tmp_path)
    (path,) = out.glob(_PARK_COUNTIES)
    # US-4567 only: the other park is in Germany.
    assert pl.read_parquet(path).rows() == [
        ("US-4567", "ID", "16001", "Ada", "Ada", "padus", "high"),
        ("US-4567", "ID", "16015", "Boise", "Boise", "padus", "high"),
    ]
    assert "Wrote 2 POTA park-county rows" in output


def test_build_copies_the_us_location_files_when_pota_is_down(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)

    class _DownPota:
        def download(self, work_dir):
            raise OSError("POTA is down")

    monkeypatch.setattr("hamcall_db.build.PotaSource", _DownPota)
    output, out = _build_all(tmp_path)
    assert "POTA is down" in output
    assert [len(list(out.glob(pattern))) for pattern in _LOCATION_FILES.values()] == [1, 1]
    assert not list(out.glob(_PARK_COUNTIES))


def test_a_single_source_build_has_no_us_location_files(tmp_path, monkeypatch):
    monkeypatch.setitem(SOURCES, "fcc", _GoodSource())
    out = tmp_path / "dist"
    result = CliRunner().invoke(app, ["--source", "fcc", "--out", str(out)])
    assert result.exit_code == 0, result.output
    assert not list(out.glob("hamcall-db-us-*"))


@pytest.mark.parametrize("damage", ["missing", "cut short"])
@pytest.mark.parametrize("constant", list(_LOCATION_FILES))
def test_a_bad_us_location_file_leaves_the_rest_of_the_release(
    tmp_path, monkeypatch, constant, damage
):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)
    good = getattr(build_mod, constant)
    bad = tmp_path / good.name
    if damage == "cut short":
        bad.write_bytes(good.read_bytes()[:-1000])
    monkeypatch.setattr(build_mod, constant, bad)

    output, out = _build_all(tmp_path)

    assert f"WARNING: {good.name} unusable" in output
    for name, pattern in _LOCATION_FILES.items():
        assert len(list(out.glob(pattern))) == (name != constant)
    # The park counties need the outlines, but not the grid table.
    assert len(list(out.glob(_PARK_COUNTIES))) == (constant != "OUTLINES_PATH")
    assert (_COUNTIES_FAILED in output) == (constant == "OUTLINES_PATH")
    assert list(out.glob("hamcall-db-pota-park-grids-*.parquet"))
    assert list(out.glob("hamcall-db-pota-park-grids-osm-*.parquet"))


@pytest.mark.parametrize("constant", list(_LOCATION_FILES))
def test_a_copy_that_fails_partway_leaves_no_file_behind(tmp_path, monkeypatch, constant):
    """release.yml publishes whatever has the dated name, so half a file must never have it."""
    _stub_parks_and_boundaries(tmp_path, monkeypatch)
    good = getattr(build_mod, constant)
    real_copyfile = build_mod.shutil.copyfile

    def _disk_full(source, target):
        if Path(source) != good:
            return real_copyfile(source, target)
        Path(target).write_bytes(good.read_bytes()[:1000])
        raise OSError("No space left on device")

    monkeypatch.setattr("hamcall_db.build.shutil.copyfile", _disk_full)

    output, out = _build_all(tmp_path)

    assert f"WARNING: {good.name} unusable (No space left on device)" in output
    assert not list(out.glob(_LOCATION_FILES[constant]))
    # Nor a temporary file under another name.
    copies = [p.name for p in out.iterdir() if "us-grid" in p.name or "us-county" in p.name]
    assert len(copies) == 1


def test_a_grid_table_with_other_columns_is_not_published(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)
    other = tmp_path / "us_grid_lookup.parquet"
    pl.read_parquet(build_mod.GRID_TABLE_PATH).drop("is_main").write_parquet(other)
    monkeypatch.setattr(build_mod, "GRID_TABLE_PATH", other)
    output, out = _build_all(tmp_path)
    assert "WARNING: us_grid_lookup.parquet unusable" in output
    assert not list(out.glob(_LOCATION_FILES["GRID_TABLE_PATH"]))


def test_build_falls_back_to_points_when_the_county_table_is_bad(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)

    def _damaged():
        raise ValueError("damaged table")

    monkeypatch.setattr("hamcall_db.build.load_counties", _damaged)
    output, out = _build_all(tmp_path)
    assert "WARNING: US park county table unusable (damaged table)" in output
    (path,) = out.glob(_PARK_COUNTIES)
    (row,) = pl.read_parquet(path).rows()
    assert (row[0], *row[-2:]) == ("US-4567", "pota-point", "low")


def test_a_failure_in_the_park_counties_leaves_the_other_park_files(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)
    monkeypatch.setattr("hamcall_db.build.load_counties", lambda: {"US-4567": ("99999",)})
    output, out = _build_all(tmp_path)
    assert _COUNTIES_FAILED in output
    assert "99999" in output
    assert not list(out.glob(_PARK_COUNTIES))
    assert list(out.glob("hamcall-db-pota-park-grids-osm-*.parquet"))


def test_a_failed_sqlite_write_of_the_park_counties_warns_truthfully(tmp_path, monkeypatch):
    _stub_parks_and_boundaries(tmp_path, monkeypatch)

    def _locked(rows, path):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("hamcall_db.build.write_pota_park_counties_sqlite", _locked)
    output, out = _build_all(tmp_path)

    # The Parquet file was written before the failure, and release.yml publishes it.
    assert list(out.glob(_PARK_COUNTIES))
    assert f"{_COUNTIES_FAILED} (database is locked)" in output
    assert "no POTA park counties" not in output


def test_build_never_loads_the_padus_reader():
    # A fresh interpreter: other tests in this process import the reader themselves.
    code = (
        "import sys, hamcall_db.build\n"
        "loaded = {'hamcall_db.sources.padus', 'pyogrio'} & set(sys.modules)\n"
        "assert not loaded, loaded\n"
    )
    subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).parents[1], check=True)


# --- hdb-66be: boundary readers must probe pyogrio BEFORE the large download ----
#
# Regression: a release build (uv sync, no `osm`/`padus` group) hung ~13 min pulling the
# multi-GB Geofabrik OSM extracts (Germany+GB+Canada ≈ 10 GB read into memory) before the
# read failed on the missing GIS reader. The cheap reader probe must run FIRST so the build
# skips the download entirely and degrades to point grids.

def test_load_osm_features_probes_reader_before_downloading(tmp_path, monkeypatch):
    def _no_reader(self):
        raise RuntimeError("requires the GIS reader 'pyogrio'; `uv sync --group osm`")

    def _must_not_download(self, *a, **k):
        raise AssertionError("download must NOT be attempted without the GIS reader")

    monkeypatch.setattr(
        "hamcall_db.sources.osm.OsmSource.require_reader", _no_reader, raising=False
    )
    monkeypatch.setattr("hamcall_db.sources.osm.OsmSource.download", _must_not_download)
    with pytest.raises(RuntimeError, match="pyogrio"):
        build_mod._load_osm_features(tmp_path)


def test_load_osm_features_downloads_when_reader_present(tmp_path, monkeypatch):
    # When the reader probe passes, the normal download -> read path runs.
    calls = {"download": False, "read": False}

    def _ok_reader(self):
        return None

    def _download(self, work_dir, **k):
        calls["download"] = True
        return [tmp_path / "europe_germany-latest.osm.pbf"]

    def _read(self, paths):
        calls["read"] = True
        return []

    monkeypatch.setattr(
        "hamcall_db.sources.osm.OsmSource.require_reader", _ok_reader, raising=False
    )
    monkeypatch.setattr("hamcall_db.sources.osm.OsmSource.download", _download)
    monkeypatch.setattr("hamcall_db.sources.osm.OsmSource.read_features", _read)
    assert build_mod._load_osm_features(tmp_path) == []
    assert calls == {"download": True, "read": True}


# --- SOTA summits additive sibling dataset end-to-end at the CLI (hdb-ca00) -----


def _stub_summits(tmp_path, monkeypatch):
    """Stub the SOTA source so the --all build's summits block runs offline."""
    _stub_all_sources(monkeypatch)
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)
    monkeypatch.setattr(enrich_allstar, "download_allstar", lambda *a, **k: FIXTURE)

    summits = [
        SummitRecord(
            reference="G/LD-001",
            name="Scafell Pike",
            association="England (Lake District)",
            region="Lake District",
            alt_m=978,
            grid="IO84jk",
            lat=54.4542,
            lon=-3.2117,
            points=8,
            active=True,
            source="sota",
            synced_at="2026-06-18",
        ),
    ]

    class _StubSota:
        def download(self, work_dir):
            return work_dir

        def parse(self, path):
            return summits

    monkeypatch.setattr("hamcall_db.build.SotaSource", _StubSota)


def test_all_build_writes_sota_summits_artifacts(tmp_path, monkeypatch):
    _stub_summits(tmp_path, monkeypatch)

    out = tmp_path / "dist"
    # SOTA is a RESTRICTED source (license unconfirmed) — only produced with the opt-in flag.
    result = CliRunner().invoke(
        app,
        ["--all", "--include-restricted", "--out", str(out), "--work-dir", str(tmp_path)],
    )
    assert result.exit_code == 0, result.output

    # A dedicated SOTA summits Parquet sibling, separate from the callsign/parks files.
    summits_parquets = list(out.glob("hamcall-db-sota-summits-*.parquet"))
    assert len(summits_parquets) == 1
    frame = pl.read_parquet(summits_parquets[0])
    row = frame.filter(pl.col("reference") == "G/LD-001").to_dicts()[0]
    assert row["name"] == "Scafell Pike"
    assert row["grid"] == "IO84jk"  # 6-char verbatim, not truncated

    # A sota_summits table in the SAME CC-BY-NC .db, alongside (not replacing) the
    # callsign tables — never touches the callsign schema.
    cc_dbs = [p for p in out.glob("hamcall-db-*.db") if "park-grids-osm" not in p.name]
    assert len(cc_dbs) == 1
    con = sqlite3.connect(cc_dbs[0])
    try:
        tables = {
            r[0]
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        assert "sota_summits" in tables
        assert "current" in tables  # callsign table still present
        ref = con.execute(
            "SELECT reference FROM sota_summits WHERE reference='G/LD-001'"
        ).fetchone()
        assert ref == ("G/LD-001",)
    finally:
        con.close()


def test_all_build_resilient_when_sota_fails(tmp_path, monkeypatch):
    _stub_all_sources(monkeypatch)
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)
    monkeypatch.setattr(enrich_allstar, "download_allstar", lambda *a, **k: FIXTURE)

    class _BoomSota:
        def download(self, work_dir):
            raise OSError("connection timed out")

        def parse(self, path):
            return []

    monkeypatch.setattr("hamcall_db.build.SotaSource", _BoomSota)

    out = tmp_path / "dist"
    result = CliRunner().invoke(
        app,
        ["--all", "--include-restricted", "--out", str(out), "--work-dir", str(tmp_path)],
    )
    # Build still succeeds; the summits artifacts are simply not written.
    assert result.exit_code == 0, result.output
    assert not list(out.glob("hamcall-db-sota-summits-*.parquet"))


def test_all_build_omits_restricted_sources_by_default(tmp_path, monkeypatch):
    """The published build (no --include-restricted) must NOT produce the SOTA artifact and
    must leave LoTW columns empty — those sources have unconfirmed redistribution licenses
    (hdb-fccf / hdb-ca00). A SotaSource/enrich_lotw that raises if called proves they are
    never even invoked by default."""
    _stub_all_sources(monkeypatch)
    monkeypatch.setattr("hamcall_db.build.ad1c.download_cty", lambda *a, **k: None)
    monkeypatch.setattr(enrich_allstar, "download_allstar", lambda *a, **k: FIXTURE)

    def _must_not_run(*a, **k):
        raise AssertionError("restricted source ran without --include-restricted")

    monkeypatch.setattr("hamcall_db.build.enrich_lotw.download_lotw", _must_not_run)

    class _BoomSota:
        def download(self, work_dir):
            raise AssertionError("SOTA ran without --include-restricted")

        def parse(self, path):
            return []

    monkeypatch.setattr("hamcall_db.build.SotaSource", _BoomSota)

    out = tmp_path / "dist"
    result = CliRunner().invoke(app, ["--all", "--out", str(out), "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output
    assert not list(out.glob("hamcall-db-sota-summits-*.parquet"))
    current = next(
        p
        for p in out.glob("hamcall-db-*.parquet")
        if not any(tag in p.name for tag in ("history", "pota", "sota"))
    )
    frame = pl.read_parquet(current)
    assert not frame["uses_lotw"].any()  # LoTW never populated by default


def test_restricted_source_refused_without_flag(tmp_path):
    # NMHH's site terms forbid saving into a database or distributing without written
    # permission, so a build must opt in explicitly (never the published release).
    import re

    out = tmp_path / "out.parquet"
    runner = CliRunner(env={"COLUMNS": "200", "NO_COLOR": "1", "TERM": "dumb"})
    result = runner.invoke(app, ["--source", "nmhh", "--out", str(out)])
    assert result.exit_code != 0
    # CI terminals render Typer's error box with ANSI colour codes and may wrap it.
    plain = re.sub(r"\x1b\[[0-9;]*m|[│╭╮╰╯─\s]", "", result.output)
    assert "--include-restricted" in plain


def test_all_build_skips_restricted_sources_by_default(tmp_path, monkeypatch):
    import hamcall_db.build as build

    seen: list[list[str]] = []

    def _capture(selected, work_dir, *a, **k):
        seen.append(list(selected))
        raise SystemExit(0)  # stop before any network or writing

    monkeypatch.setattr(build, "_collect_streams", _capture)
    CliRunner().invoke(app, ["--all", "--out", str(tmp_path / "o.parquet")])
    CliRunner().invoke(app, ["--all", "--include-restricted", "--out", str(tmp_path / "o.parquet")])
    assert seen[0] and "nmhh" not in seen[0] and "uke" in seen[0]
    assert "nmhh" in seen[1]
    assert build.RESTRICTED_SOURCES == {"nmhh"}
