"""Tests for the hamcall-db-park-grids command, which rebuilds the two US park tables.

The POTA list and the PAD-US download, unpack and read are all replaced by fakes, so these
tests need no network and no pyogrio.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
import shapely
from typer.testing import CliRunner

from hamcall_db import build_park_grids
from hamcall_db.build_park_grids import app, check_counties, check_table, summary
from hamcall_db.geocode import latlon_to_grid
from hamcall_db.park_county_table import load_counties, save_counties
from hamcall_db.park_grid_table import load_table, save_table
from hamcall_db.sources import pota
from hamcall_db.sources.padus_match import PadusUnit, ParkMatch, UnitCounty
from hamcall_db.sources.pota import ParkRecord, PotaSource
from hamcall_db.us_locations import load_outlines

REAL_MIN_POTA_PARKS = build_park_grids.MIN_POTA_PARKS  # before any test lowers it

KNOWN = {
    "US-4474": ("Boise National Forest", "ID", 43.9, -115.9, ("DN13", "DN14", "DN23", "DN24")),
    "US-0070": ("Yellowstone National Park", "WY", 44.6, -110.5, ("DN44", "DN45", "DN54", "DN55")),
    "US-0021": ("Death Valley National Park", "CA", 36.5, -117.0, ("DM06", "DM15", "DM16")),
    "US-2233": ("Eagle Island State Park", "ID", 43.68, -116.4, ("DN13",)),
}
KNOWN_COUNTIES = {
    "US-4474": ("16001", "16015", "16039"),
    "US-0070": ("16043", "30031", "56029", "56039"),
    "US-0021": ("06027", "32023"),
    "US-2233": ("16001",),
}


def _match(*grids: str) -> ParkMatch:
    return ParkMatch(grids, "high")


def _table(filler: int = 7000) -> dict[str, ParkMatch]:
    table = {reference: _match(*known[4]) for reference, known in KNOWN.items()}
    table |= {f"US-{n}": _match("EM00") for n in range(10000, 10000 + filler)}
    return table


def test_check_accepts_a_good_table() -> None:
    assert check_table(_table(), _table()) == []
    assert check_table(_table(), {}) == []


@pytest.mark.parametrize(
    ("reference", "grids", "named"),
    [
        ("US-4474", ("DN13", "DN14", "DN23"), "DN24"),
        ("US-4474", None, "DN13"),
        ("US-0070", ("DN44", "DN45", "DN54"), "DN55"),
        ("US-0070", None, "DN44"),
        ("US-0021", ("DM06", "DM15", "DM25"), "DM16"),
        ("US-0021", ("DM15", "DM16"), "DM16"),
        ("US-0021", None, "DM16"),
        ("US-2233", ("DN13", "DN14"), "DN14"),
        ("US-2233", ("DN14",), "DN14"),
        ("US-2233", None, "DN13"),
    ],
)
def test_check_reports_each_wrong_known_park(
    reference: str, grids: tuple[str, ...] | None, named: str
) -> None:
    table = _table()
    if grids is None:
        del table[reference]
    else:
        table[reference] = _match(*grids)

    problems = check_table(table, {})

    assert len(problems) == 1
    assert reference in problems[0]
    assert named in problems[0]


def test_check_reports_a_drop_of_more_than_5_percent() -> None:
    old = _table(7996)  # 8,000 parks
    exactly_95 = _table(7596)  # 7,600 parks
    assert check_table(exactly_95, old) == []

    problems = check_table(_table(7595), old)

    assert len(problems) == 1
    assert "7,599 of the old table's 8,000 parks" in problems[0]
    assert "US-17595" in problems[0]


def test_check_counts_old_parks_kept_not_the_new_total() -> None:
    old = _table()
    new = _table(0) | {f"US-{n}": _match("EM00") for n in range(20000, 27000)}

    problems = check_table(new, old)

    assert len(problems) == 1
    assert "old table" in problems[0]


def test_check_reports_too_few_parks_with_no_old_table() -> None:
    assert check_table(_table(6996), {}) == []

    problems = check_table(_table(6995), {})

    assert len(problems) == 1
    assert "6,999" in problems[0]
    assert "7,000" in problems[0]


def _with_counties(filler: int = 996) -> dict[str, ParkMatch]:
    table = {
        reference: ParkMatch(known[4], "high", KNOWN_COUNTIES[reference])
        for reference, known in KNOWN.items()
    }
    return table | {
        f"US-{n}": ParkMatch(("EM00",), "high", ("48001",)) for n in range(10000, 10000 + filler)
    }


def _counties(table: dict[str, ParkMatch]) -> dict[str, tuple[str, ...]]:
    return {reference: match.counties for reference, match in table.items() if match.counties}


def test_check_counties_accepts_a_good_table() -> None:
    table = _with_counties()
    assert check_counties(table, _counties(table)) == []
    assert check_counties(table, {}) == []  # the first run has no old table


@pytest.mark.parametrize(
    ("reference", "counties", "named"),
    [
        ("US-2233", ("16001", "16027"), "16027"),
        ("US-2233", ("16027",), "16001"),
        ("US-2233", (), "16001"),
        ("US-0070", ("16043", "30031"), "56029"),
        ("US-0070", ("16043", "56029"), "30031"),
        ("US-0070", ("30031", "56029"), "16043"),
        ("US-0070", (), "56029"),
    ],
)
def test_check_counties_reports_each_wrong_known_park(
    reference: str, counties: tuple[str, ...], named: str
) -> None:
    table = _with_counties()
    table[reference] = ParkMatch(KNOWN[reference][4], "high", counties)

    problems = check_counties(table, {})

    assert len(problems) == 1
    assert reference in problems[0]
    assert named in problems[0]


def test_check_counties_reports_a_drop_of_more_than_5_percent() -> None:
    old = _counties(_with_counties(996))  # 1,000 parks
    assert check_counties(_with_counties(946), old) == []

    problems = check_counties(_with_counties(945), old)

    assert len(problems) == 1
    assert "949 of the old county table's 1,000 parks" in problems[0]
    assert "US-10945" in problems[0]
    assert "--accept-shrink" in problems[0]


def test_check_counties_reports_too_many_parks_without_a_county() -> None:
    table = _with_counties(996)  # 1,000 parks
    for n in range(10000, 10010):
        table[f"US-{n}"] = _match("EM00")
    assert check_counties(table, {}) == []

    table["US-10010"] = _match("EM00")
    problems = check_counties(table, {})

    assert len(problems) == 1
    assert "11 of 1,000" in problems[0]
    assert "US-10010" in problems[0]


def test_check_counties_leaves_out_parks_only_in_a_territory() -> None:
    table = _with_counties(96)
    # Puerto Rico, Guam and American Samoa.
    table |= {f"US-{20000 + n}": _match(g) for n, g in enumerate(["FK68", "QK23", "AH45"] * 9)}
    assert check_counties(table, {}) == []

    # One with a grid in a state too is not left out.
    table |= {f"US-{30000 + n}": _match("FK68", "EL98") for n in range(2)}
    assert len(check_counties(table, {})) == 1


def test_no_county_is_in_a_territory_grid_field() -> None:
    fields = {
        latlon_to_grid(lat, lon)[:2]
        for outline in load_outlines()
        for lon, lat in shapely.get_coordinates(outline.shape)[::20].tolist()
    }
    assert not fields & build_park_grids._TERRITORY_FIELDS


def test_summary_counts_the_parks_with_counties() -> None:
    table = _with_counties(10) | {"US-1": _match("FK68")}
    assert "14 parks have a county, and 3 of them have several" in summary(table, {})


def test_summary_names_parks_gained_lost_and_the_ten_biggest() -> None:
    grids = [f"EM{n:02d}" for n in range(20)]
    new = {f"US-{n:04d}": _match(*grids[:n]) for n in range(1, 13)}
    old = {reference: new[reference] for reference in list(new)[2:]}
    old["US-9999"] = _match("DN13")

    text = summary(new, old)

    assert "12 parks (was 11)" in text
    assert "Gained 2: US-0001, US-0002\n" in text
    assert "Lost 1: US-9999\n" in text
    biggest = text.split("Most grids:\n")[1].splitlines()
    assert len(biggest) == 10
    assert biggest[0].split() == ["US-0012", "12", "grids"]
    assert biggest[-1].split() == ["US-0003", "3", "grids"]


def test_summary_cuts_a_long_list_of_parks() -> None:
    text = summary(_table(100), {})

    assert "Gained 104: " in text
    assert "and 84 more" in text
    assert "Lost 0\n" in text


def _park(reference: str, name: str, state: str, lat: float, lon: float) -> ParkRecord:
    return ParkRecord(
        reference, name=name, location_desc=f"US-{state}", country="US", lat=lat, lon=lon
    )


def _unit_counties(reference: str) -> tuple[UnitCounty, ...]:
    grids = frozenset(KNOWN[reference][4])
    return tuple(UnitCounty(fips, grids, 1.0, True) for fips in KNOWN_COUNTIES[reference])


OUTLINES = [object()]  # stands for the county outlines, which only the reader looks into


class Fakes:
    """What the command fetches and reads, and a record of the calls it made."""

    def __init__(self) -> None:
        self.parks = [_park(ref, *known[:4]) for ref, known in KNOWN.items()]
        # no point
        self.parks.append(ParkRecord("US-9000", name="Nowhere State Park", country="US"))
        self.units = [
            PadusUnit(name, None, state, frozenset(grids), counties=_unit_counties(reference))
            for reference, (name, state, _, _, grids) in KNOWN.items()
        ]
        self.near = {reference: [i] for i, reference in enumerate(KNOWN)}
        self.calls: list[str] = []
        self.fail: str | None = None  # the step that raises
        self.points: list[tuple[str, float, float]] = []
        self.workers: int | None = None
        self.retry_for: float | None = None
        self.counties: object = None

    def step(self, name: str) -> None:
        self.calls.append(name)
        if self.fail == name:
            raise RuntimeError(f"{name} broke")


@pytest.fixture
def fakes(monkeypatch: pytest.MonkeyPatch) -> Fakes:
    state = Fakes()

    class FakePota:
        def __init__(self, *, programs) -> None:
            assert list(programs) == ["US"]

        def download(self, work_dir: Path) -> Path:
            state.step("pota")
            return work_dir

        def parse(self, path: Path) -> Iterator[ParkRecord]:
            return iter(state.parks)

    def download(dest_dir: Path, *, retry_for: float) -> Path:
        state.step("download")
        state.retry_for = retry_for
        return dest_dir / "padus.zip"

    def unpack(zip_path: Path, dest_dir: Path) -> Path:
        state.step("unpack")
        return dest_dir / "padus.gdb"

    def read_units(gdb: Path, points, *, counties, workers: int):
        state.step("read")
        state.points, state.workers, state.counties = list(points), workers, counties
        return state.units, state.near

    monkeypatch.setattr(build_park_grids, "PotaSource", FakePota)
    monkeypatch.setattr(build_park_grids, "require_pyogrio", lambda group: None)
    monkeypatch.setattr(build_park_grids, "load_outlines", lambda: OUTLINES)
    monkeypatch.setattr(build_park_grids.padus, "download", download)
    monkeypatch.setattr(build_park_grids.padus, "unpack", unpack)
    monkeypatch.setattr(build_park_grids.padus, "read_units", read_units)
    monkeypatch.setattr(build_park_grids, "MIN_POTA_PARKS", 4)
    monkeypatch.setattr(build_park_grids, "MIN_TABLE_PARKS", 4)
    return state


def _old_file(tmp_path: Path, table: dict[str, ParkMatch]) -> Path:
    out = tmp_path / "table.csv"
    save_table(table, out)
    return out


def _old_counties(tmp_path: Path, table: dict[str, tuple[str, ...]]) -> Path:
    path = tmp_path / "us_park_counties.csv"
    save_counties({ref: ParkMatch(("DN13",), "high", found) for ref, found in table.items()}, path)
    return path


def _run(tmp_path: Path, *extra: str):
    args = ["--out", str(tmp_path / "table.csv"), "--work-dir", str(tmp_path / "work"), *extra]
    return CliRunner().invoke(app, args)


@pytest.mark.parametrize(("extra", "seconds"), [([], 0), (["--retry-hours", "4"], 4 * 3600)])
def test_main_passes_the_retry_time_on(
    tmp_path: Path, fakes: Fakes, extra: list[str], seconds: float
) -> None:
    result = _run(tmp_path, *extra)

    assert result.exit_code == 0, result.output
    assert fakes.retry_for == seconds


def test_main_writes_the_table_and_prints_the_summary(tmp_path: Path, fakes: Fakes) -> None:
    _old_file(tmp_path, {})

    result = _run(tmp_path)

    assert result.exit_code == 0, result.output
    assert load_table(tmp_path / "table.csv") == {
        reference: _match(*known[4]) for reference, known in KNOWN.items()
    }
    assert load_counties(tmp_path / "us_park_counties.csv") == KNOWN_COUNTIES
    assert sorted(path.name for path in tmp_path.iterdir()) == ["table.csv", "us_park_counties.csv"]
    assert "4 parks (was 0)" in result.output
    assert fakes.calls == ["pota", "download", "unpack", "read"]
    assert [point[0] for point in fakes.points] == list(KNOWN)
    assert fakes.workers == 3
    assert fakes.counties is OUTLINES


def test_main_refuses_a_short_pota_list_and_keeps_the_file(
    tmp_path: Path, fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(build_park_grids, "MIN_POTA_PARKS", REAL_MIN_POTA_PARKS)
    fakes.parks = [_park(f"US-{n}", "A Park", "ID", 43.0, -116.0) for n in range(9999)]
    out = _old_file(tmp_path, _table(0))
    before = out.read_bytes()

    result = _run(tmp_path)

    assert result.exit_code == 1
    assert "9,999" in result.output
    assert "10,000" in result.output
    assert fakes.calls == ["pota"]
    assert out.read_bytes() == before


def test_main_writes_nothing_when_a_check_fails(tmp_path: Path, fakes: Fakes) -> None:
    fakes.units[0] = PadusUnit("Boise National Forest", None, "ID", frozenset({"DN13"}))
    out = _old_file(tmp_path, _table(0))
    before = out.read_bytes()

    result = _run(tmp_path)

    assert result.exit_code == 1
    assert "US-4474" in result.output
    assert "DN24" in result.output
    assert "Most grids:" in result.output
    assert result.output.index("US-4474") < result.output.index("Most grids:")
    assert out.read_bytes() == before
    assert list(tmp_path.iterdir()) == [out]  # no county table, and no temporary file


def test_main_writes_neither_table_when_a_county_check_fails(tmp_path: Path, fakes: Fakes) -> None:
    grids = fakes.units[3].grids
    wrong = (UnitCounty("16027", grids, 1.0, True),)
    fakes.units[3] = PadusUnit("Eagle Island State Park", None, "ID", grids, counties=wrong)
    out, counties = _old_file(tmp_path, {}), _old_counties(tmp_path, {"US-2233": ("16001",)})
    before = out.read_bytes(), counties.read_bytes()

    result = _run(tmp_path)

    assert result.exit_code == 1
    assert "US-2233" in result.output
    assert "16027" in result.output
    assert (out.read_bytes(), counties.read_bytes()) == before


@pytest.mark.parametrize("had_old_tables", [True, False])
def test_main_puts_the_first_table_back_when_the_second_cannot_be_replaced(
    tmp_path: Path, fakes: Fakes, monkeypatch: pytest.MonkeyPatch, had_old_tables: bool
) -> None:
    before = {}
    if had_old_tables:
        files = _old_file(tmp_path, {}), _old_counties(tmp_path, {"US-2233": ("16001",)})
        before = {path: path.read_bytes() for path in files}
    real_replace, targets = os.replace, []

    def replace(source, target) -> None:
        if Path(target).parent == tmp_path:
            targets.append(Path(target).name)
            if len(targets) == 2:
                raise PermissionError("no")
        real_replace(source, target)

    monkeypatch.setattr(os, "replace", replace)

    result = _run(tmp_path)

    assert isinstance(result.exception, PermissionError)
    assert set(targets[:2]) == {"table.csv", "us_park_counties.csv"}
    assert {path: path.read_bytes() for path in tmp_path.iterdir()} == before


def test_main_accept_shrink_allows_a_drop_of_county_parks(tmp_path: Path, fakes: Fakes) -> None:
    old = KNOWN_COUNTIES | {"US-5555": ("16001",)}
    counties = _old_counties(tmp_path, old)

    refused = _run(tmp_path)

    assert refused.exit_code == 1
    assert "old county table" in refused.output
    assert load_counties(counties) == old
    assert not (tmp_path / "table.csv").exists()

    accepted = _run(tmp_path, "--accept-shrink")

    assert accepted.exit_code == 0, accepted.output
    assert load_counties(counties) == KNOWN_COUNTIES


def test_main_accept_shrink_allows_a_drop_but_not_a_wrong_park(
    tmp_path: Path, fakes: Fakes
) -> None:
    out = _old_file(tmp_path, _table(10))
    before = out.read_bytes()

    refused = _run(tmp_path)

    assert refused.exit_code == 1
    assert "old table" in refused.output
    assert out.read_bytes() == before

    good_unit = fakes.units[0]
    fakes.units[0] = PadusUnit("Boise National Forest", None, "ID", frozenset({"DN13"}))
    still_refused = _run(tmp_path, "--accept-shrink")

    assert still_refused.exit_code == 1
    assert "US-4474" in still_refused.output
    assert out.read_bytes() == before

    fakes.units[0] = good_unit
    accepted = _run(tmp_path, "--accept-shrink")

    assert accepted.exit_code == 0, accepted.output
    assert "Lost 10: " in accepted.output
    assert set(load_table(out)) == set(KNOWN)


@pytest.mark.parametrize("step", ["pota", "download", "unpack", "read"])
def test_main_keeps_the_file_when_a_step_raises(tmp_path: Path, fakes: Fakes, step: str) -> None:
    fakes.fail = step
    out = _old_file(tmp_path, _table(0))
    before = out.read_bytes()

    result = _run(tmp_path)

    assert result.exit_code != 0
    assert f"{step} broke" in str(result.exception)
    assert out.read_bytes() == before


def test_main_stops_before_any_download_without_pyogrio(
    tmp_path: Path, fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    from hamcall_db.sources._gis import require_pyogrio

    monkeypatch.setattr(build_park_grids, "require_pyogrio", require_pyogrio)
    monkeypatch.setitem(sys.modules, "pyogrio", None)  # makes "import pyogrio" fail

    result = _run(tmp_path)

    assert result.exit_code != 0
    assert "uv sync --group padus" in str(result.exception)
    assert fakes.calls == []
    assert not (tmp_path / "table.csv").exists()


def test_main_passes_the_worker_count(tmp_path: Path, fakes: Fakes) -> None:
    result = _run(tmp_path, "--workers", "5")

    assert result.exit_code == 0, result.output
    assert fakes.workers == 5


def _listing(prefix: str, count: int) -> bytes:
    """A POTA program listing. Every park sits where Boise's boundary would match it."""
    return json.dumps(
        [
            {
                "reference": f"{prefix}-{n}",
                "name": "Boise National Forest",
                "locationDesc": "US-ID",
                "latitude": 43.9,
                "longitude": -115.9,
            }
            for n in range(1, count + 1)
        ]
    ).encode()


def _real_pota_with_strays(monkeypatch: pytest.MonkeyPatch, us: bytes, strays: int) -> None:
    """Use the real PotaSource, in a cache another build has left other programs' lists in."""

    class SharedCache(PotaSource):
        def download(self, work_dir: Path) -> Path:
            cache = super().download(work_dir)
            (cache / "parks_CA.json").write_bytes(_listing("CA", strays))
            (cache / "parks_GB.json").write_bytes(_listing("GB", strays))
            return cache

    monkeypatch.setattr(pota, "_urllib_fetch", lambda url, since: us)
    monkeypatch.setattr(build_park_grids, "PotaSource", SharedCache)


def test_main_does_not_count_other_programs_towards_the_us_minimum(
    tmp_path: Path, fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _real_pota_with_strays(monkeypatch, _listing("US", 3), strays=20)  # minimum is 4
    out = _old_file(tmp_path, _table(0))
    before = out.read_bytes()

    result = _run(tmp_path)

    assert result.exit_code == 1
    assert "only 3 US parks" in result.output
    assert fakes.calls == []
    assert out.read_bytes() == before


def test_main_matches_only_us_parks(
    tmp_path: Path, fakes: Fakes, monkeypatch: pytest.MonkeyPatch
) -> None:
    _real_pota_with_strays(monkeypatch, _listing("US", 4), strays=3)
    matched: list[str] = []
    real_match = build_park_grids.match_parks

    def spy(parks, units, near):
        matched.extend(park.reference for park in parks)
        return real_match(parks, units, near)

    monkeypatch.setattr(build_park_grids, "match_parks", spy)

    _run(tmp_path)  # refused by the known-park checks; only the inputs matter here

    wanted = ["US-1", "US-2", "US-3", "US-4"]
    assert [point[0] for point in fakes.points] == wanted
    assert matched == wanted


def test_main_stops_before_any_download_on_a_damaged_old_table(
    tmp_path: Path, fakes: Fakes
) -> None:
    out = tmp_path / "table.csv"
    out.write_text("not,the,header\n", encoding="utf-8")

    result = _run(tmp_path)

    assert result.exit_code != 0
    assert "header" in str(result.exception)
    assert fakes.calls == []
    assert out.read_text(encoding="utf-8") == "not,the,header\n"


def test_main_stops_before_any_download_on_a_damaged_old_county_table(
    tmp_path: Path, fakes: Fakes
) -> None:
    (tmp_path / "us_park_counties.csv").write_text("not,the,header\n", encoding="utf-8")

    result = _run(tmp_path)

    assert result.exit_code != 0
    assert "header" in str(result.exception)
    assert fakes.calls == []
