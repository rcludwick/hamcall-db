"""Tests for the hamcall-db-echolink command (api/v1/echolink.json).

The fixture and every row here are invented: Q prefixes are never issued.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
from datetime import date, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hamcall_db import build_echolink
from hamcall_db.build_echolink import (
    Station,
    app,
    echolink_document,
    merge_stations,
    parse_logins,
    parse_logins_report,
)

PAGE = (Path(__file__).parent / "fixtures" / "echolink" / "logins.html").read_text(encoding="utf-8")
TODAY = date(2030, 1, 1)


def _station(
    node: str = "100001",
    callsign: str = "Q0AAA-R",
    location: str | None = "Testville",
    *,
    seen: int = 0,
    first: int = 100,
    busy: bool = False,
    dated: bool = True,
) -> Station:
    kind = {"R": "repeater", "L": "link"}.get(callsign[-1], "conference")
    return Station(
        node,
        callsign,
        kind,
        location,
        first_seen=TODAY - timedelta(days=first) if dated else None,
        last_seen=TODAY - timedelta(days=seen) if dated else None,
        busy=busy,
    )


def _now(node: str = "100001", callsign: str = "Q0AAA-R", location="Testville", **kw) -> Station:
    return _station(node, callsign, location, dated=False, **kw)


# --- parsing --------------------------------------------------------------------


def test_parse_publishes_repeaters_links_and_conferences_in_node_order() -> None:
    rows = [(s.node, s.callsign, s.type, s.location, s.busy) for s in parse_logins(PAGE)]
    assert rows == [
        ("42", "*MOCK-NET*", "conference", "Mückdorf", False),
        ("9999", "*SAMPLE*", "conference", "Sample Net", False),
        ("100001", "Q0AAA-R", "repeater", "Testville & Mockham", False),
        ("200002", "Q0BBB-R", "repeater", "Sampleton, ZZ", False),
        ("300003", "Q0CCC-R", "repeater", None, False),
        ("400004", "Q0DDD-R", "repeater", None, False),
        ("600006", "Q0FFF-L", "link", "Fixture Hill", False),
        ("700007", "Q0GGG-L", "link", None, True),
        ("800008", "Q0HHH-L", "link", "mail [email removed]", False),
    ]


def test_parse_counts_what_each_guard_did() -> None:
    _, report = parse_logins_report(PAGE)
    assert report == {
        "malformed": 0,
        "callsign": 1,
        "node": 1,
        "duplicate": 0,
        "count_removed": 7,
        "status": 1,
        "address": 1,
        "email": 1,
    }


def test_users_are_never_returned() -> None:
    text = repr(parse_logins(PAGE))
    assert "Q0USR" not in text
    assert "Q0VVV" not in text
    assert "Privatetown" not in text


@pytest.mark.parametrize(
    ("raw", "cleaned"),
    [
        ("Sampleton [0/50", "Sampleton"),
        ("Sampleton [", "Sampleton"),
        ("Sampleton [0/", "Sampleton"),
        ("Sampleton [3]", "Sampleton"),
        ("Sampleton (1) [0/5]", "Sampleton"),
        ("Sampleton (13", "Sampleton"),
        ("[Svx] Sampleton", "[Svx] Sampleton"),
        ("Sampleton (ZZ)", "Sampleton (ZZ)"),
        ("Sam&#10;ple\u202eton&#0;x", "Sam ple ton x"),
    ],
)
def test_location_cleaning(raw: str, cleaned: str) -> None:
    page = PAGE.replace("Sampleton, ZZ [0/20]", raw)
    assert next(s for s in parse_logins(page) if s.node == "200002").location == cleaned


@pytest.mark.parametrize(
    "raw",
    [
        "In Conference *SAMPLE*",
        "In conference Q0USR",
        "In Conference*SAMPLE*",
        "Connected to stn1",
        "Ýn conference *X*",
    ],
)
def test_connection_status_is_not_a_location(raw: str) -> None:
    page = PAGE.replace("Sampleton, ZZ [0/20]", raw)
    station = next(s for s in parse_logins(page) if s.node == "200002")
    assert (station.location, station.busy) == (None, True)


@pytest.mark.parametrize(
    "raw",
    [
        "[Svx] 12 Example Road",
        "[Svx] 12 Example Rd, Town",
        "[Svx]12 Example Road",
        "*SAMPLE* 12 Example Road",
        "-- [Svx] (UHF) 12 Example Road",
        "Town, [Svx] 12 Example Road",
        "**X** 12 Example Road",
        "((x)) 12 Example Road",
        "[[x]] 12 Example Road",
    ],
)
def test_a_leading_tag_does_not_hide_a_street_address(raw: str) -> None:
    page = PAGE.replace("Sampleton, ZZ [0/20]", raw)
    stations, report = parse_logins_report(page)
    assert next(s for s in stations if s.node == "200002").location is None
    assert report["address"] == 2  # this row and the fixture's own
    (row,) = merge_stations([_station(location=raw)], [], today=TODAY)
    assert row.location is None


@pytest.mark.parametrize(
    "raw",
    [
        "[Svx] In Conference *SAMPLE*",
        "[Svx] Connected to stn1",
        "*SAMPLE* Connected to Q0USR",
        "** Connected to Q0USR **",
        "**Connected to Q0USR**",
        "**X** Connected to Q0USR",
        "- (UHF) In Conference Q0USR",
    ],
)
def test_a_leading_tag_does_not_hide_status(raw: str) -> None:
    page = PAGE.replace("Sampleton, ZZ [0/20]", raw)
    station = next(s for s in parse_logins(page) if s.node == "200002")
    assert (station.location, station.busy) == (None, True)
    (row,) = merge_stations([_station(location=raw)], [], today=TODAY)
    assert row.location is None


@pytest.mark.parametrize(
    "raw", ["[Svx] Sampleton", "*SAMPLE* Radio Club", "[Svx] 439.350, Mockham"]
)
def test_a_tag_stays_on_a_location_that_passes(raw: str) -> None:
    page = PAGE.replace("Sampleton, ZZ [0/20]", raw)
    assert next(s for s in parse_logins(page) if s.node == "200002").location == raw


@pytest.mark.parametrize(
    "cell", ["Sampleton, ZZ [0/20]", "Q0BBB-R", ">200002<"], ids=["location", "call", "node"]
)
def test_an_overlong_cell_makes_the_row_malformed(cell: str) -> None:
    long = f">{'1' * 101}<" if cell.startswith(">") else "a " * 5000
    stations, report = parse_logins_report(PAGE.replace(cell, long))
    assert report["malformed"] == 1
    assert "200002" not in [s.node for s in stations]


def test_a_cell_at_the_limit_is_read() -> None:
    page = PAGE.replace("Sampleton, ZZ [0/20]", "a" * 100)
    assert next(s for s in parse_logins(page) if s.node == "200002").location == "a" * 100


@pytest.mark.parametrize("tag", ["<tr>", "<table>"])
def test_a_flood_of_unclosed_tags_is_refused_quickly(tag: str) -> None:
    flood = tag * 100_000
    with pytest.raises(ValueError, match="unclosed"):
        parse_logins(PAGE.replace("<td>Q0GGG-L</td>", flood))


def test_an_overlong_location_already_in_the_file_is_not_republished(tmp_path: Path) -> None:
    path = tmp_path / "echolink.json"
    assert _run(tmp_path, _big_page(3000)).exit_code == 0
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["stations"].append(dict(doc["stations"][0], node="7", location="a " * 5000))
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert _run(tmp_path, _big_page(3000)).exit_code == 0
    rows = json.loads(path.read_text(encoding="utf-8"))["stations"]
    assert rows[0]["node"] == "7"
    assert rows[0]["location"] is None


def test_duplicate_node_gives_one_row_whatever_the_page_order() -> None:
    twice = PAGE.replace("<td>Q0FFF-L</td>", "<td>Q0ZZZ-L</td>").replace("600006", "200002")
    swapped = twice.replace("Q0BBB-R", "Q0ZZZ-R")
    for page, callsign in ((twice, "Q0BBB-R"), (swapped, "Q0ZZZ-L")):
        stations, report = parse_logins_report(page)
        assert [s.callsign for s in stations if s.node == "200002"] == [callsign]
        assert report["duplicate"] == 1


@pytest.mark.parametrize("name", ["rpt", "conf", "link", "user"])
def test_missing_or_repeated_section_marker_raises(name: str) -> None:
    marker = f'<a name="{name}">'
    with pytest.raises(ValueError, match="section"):
        parse_logins(PAGE.replace(marker, ""))
    with pytest.raises(ValueError, match="section"):
        parse_logins(PAGE.replace(marker, marker + marker))


def test_page_cut_off_anywhere_raises() -> None:
    for end in range(len(PAGE.rstrip())):
        with pytest.raises(ValueError):
            parse_logins(PAGE[:end])


@pytest.mark.parametrize("cut", ["<td>Q0GGG-L</td>", '<a name="user">', '<a name="conf">'])
def test_page_missing_a_stretch_but_keeping_its_end_raises(cut: str) -> None:
    head = PAGE[: PAGE.index(cut)]
    with pytest.raises(ValueError):
        parse_logins(head + "</body>\n</html>\n")


def test_row_count_must_match_the_heading() -> None:
    with pytest.raises(ValueError, match="heading"):
        parse_logins(PAGE.replace("Links\n  (4)", "Links\n  (5)"))


# --- merging --------------------------------------------------------------------


def test_new_station_gets_both_dates() -> None:
    (row,) = merge_stations([], [_now()], today=TODAY)
    assert (row.first_seen, row.last_seen) == (TODAY, TODAY)


@pytest.mark.parametrize(("age", "moved"), [(0, False), (6, False), (7, True), (30, True)])
def test_last_seen_moves_only_when_a_week_old(age: int, moved: bool) -> None:
    (row,) = merge_stations([_station(seen=age)], [_now()], today=TODAY)
    assert row.last_seen == TODAY - timedelta(days=0 if moved else age)
    assert row.first_seen == TODAY - timedelta(days=100)


def test_unseen_station_stays_89_days_and_goes_at_90() -> None:
    assert merge_stations([_station(seen=89)], [], today=TODAY) == [_station(seen=89)]
    assert merge_stations([_station(seen=90)], [], today=TODAY) == []


def test_node_that_changes_callsign_starts_again() -> None:
    (row,) = merge_stations([_station()], [_now(callsign="Q0ZZZ-R")], today=TODAY)
    assert (row.callsign, row.first_seen, row.last_seen) == ("Q0ZZZ-R", TODAY, TODAY)


def test_busy_station_keeps_the_location_it_had() -> None:
    busy = _now(location=None, busy=True)
    (row,) = merge_stations([_station(location="Mockham")], [busy], today=TODAY)
    assert row.location == "Mockham"
    (other,) = merge_stations(
        [_station(location="Mockham")],
        [_now(callsign="Q0ZZZ-R", location=None, busy=True)],
        today=TODAY,
    )
    assert other.location is None


def test_location_blanked_by_a_guard_is_not_restored_from_the_file() -> None:
    old = _station(location="12 Example Road")
    (row,) = merge_stations([old], [_now(location=None)], today=TODAY)
    assert row.location is None


@pytest.mark.parametrize("busy", [True, False])
def test_old_unsafe_text_is_cleaned_before_it_is_republished(busy: bool) -> None:
    old = _station(location="12 Example Road")
    current = [_now(location=None, busy=True)] if busy else []
    (row,) = merge_stations([old], current, today=TODAY)
    assert row.location is None


def test_status_text_already_in_the_file_is_not_republished() -> None:
    old = _station(location="Connected to Q0USR")
    (row,) = merge_stations([old], [_now(location=None, busy=True)], today=TODAY)
    assert row.location is None


def test_merge_is_in_node_order() -> None:
    merged = merge_stations(
        [_station("300", "Q0CCC-R")], [_now("1000"), _now("20", "Q0BBB-L")], today=TODAY
    )
    assert [s.node for s in merged] == ["20", "300", "1000"]


def test_document_envelope_and_date_carry_over() -> None:
    stations = merge_stations([], [_now()], today=TODAY)
    doc = echolink_document(stations, today=TODAY, previous=None)
    assert doc["api_version"] == "v1"
    assert doc["license"] == "none-stated"
    assert doc["count"] == 1
    assert doc["stations"] == [
        {
            "node": "100001",
            "callsign": "Q0AAA-R",
            "type": "repeater",
            "location": "Testville",
            "first_seen": "2030-01-01",
            "last_seen": "2030-01-01",
        }
    ]
    again = echolink_document(stations, today=date(2030, 1, 2), previous=doc)
    assert again == doc


# --- the command ----------------------------------------------------------------


def _big_page(n: int, *, links: int = 1000, conferences: int = 100) -> str:
    """A whole page of ``n`` publishable stations, ``n - links - conferences`` repeaters."""
    calls = {
        "rpt": [f"Q{i}AA-R" for i in range(n - links - conferences)],
        "link": [f"Q{i}AA-L" for i in range(links)],
        "user": [],
        "conf": [f"*SAMPLE{i}*" for i in range(conferences)],
    }
    page, node = "<html><body>\n", 100000
    for name, section in calls.items():
        rows = ""
        for call in section:
            node += 1
            rows += (
                f'<tr><td>{call}</td><td>Sampleton</td><td>ON</td><td align="right">01:23</td>'
                f'<td align="right">{node}</td></tr>\n'
            )
        table = f"<table><tr><th>x</th></tr>{rows}</table>"
        page += f'<a name="{name}"><h2>x ({len(section)})</h2></a>{table}\n'
    return page + "</body></html>\n"


def _run(out: Path, fetched: str | Exception, today: date = TODAY):
    def fetcher(url: str) -> bytes:
        if isinstance(fetched, Exception):
            raise fetched
        return fetched.encode()

    build_echolink.FETCHER = fetcher
    try:
        return CliRunner().invoke(app, ["--out", str(out), "--today", today.isoformat()])
    finally:
        build_echolink.FETCHER = None


def test_cli_writes_the_file_and_unchanged_input_is_byte_identical(tmp_path: Path) -> None:
    page = _big_page(3000)
    result = _run(tmp_path, page)
    assert result.exit_code == 0, result.output
    path = tmp_path / "echolink.json"
    first = path.read_bytes()
    doc = json.loads(first)
    assert doc["count"] == 3000
    assert first.decode() == json.dumps(doc, sort_keys=True, indent=2) + "\n"
    assert _run(tmp_path, page, TODAY + timedelta(days=6)).exit_code == 0
    assert path.read_bytes() == first
    assert [p.name for p in tmp_path.iterdir()] == ["echolink.json"]


@pytest.mark.parametrize(
    "fetched",
    [
        _big_page(2999),
        _big_page(3000)[:-20],
        "<html>error</html>\n",
        urllib.error.URLError("boom"),
        http.client.IncompleteRead(b""),
    ],
    ids=["too-few", "cut-off", "error-page", "url-error", "short-read"],
)
def test_cli_keeps_the_old_file_and_fails(tmp_path: Path, fetched: str | Exception) -> None:
    path = tmp_path / "echolink.json"
    assert _run(tmp_path, _big_page(3001)).exit_code == 0
    before = path.read_bytes()
    result = _run(tmp_path, fetched, TODAY + timedelta(days=10))
    assert result.exit_code == 1
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "page",
    [
        _big_page(3000, conferences=99),
        _big_page(3000, links=999),
        _big_page(3000, links=1901),
        _big_page(3000, conferences=0),
        _big_page(3000).replace("<td>*SAMPLE", "<td>+SAMPLE"),
    ],
    ids=["few-conferences", "few-links", "few-repeaters", "empty-section", "new-call-shape"],
)
def test_cli_keeps_the_old_file_when_one_type_is_short(tmp_path: Path, page: str) -> None:
    path = tmp_path / "echolink.json"
    assert _run(tmp_path, _big_page(3001)).exit_code == 0
    before = path.read_bytes()
    result = _run(tmp_path, page, TODAY + timedelta(days=10))
    assert result.exit_code == 1
    assert path.read_bytes() == before


def test_cli_will_not_overwrite_a_file_it_cannot_read(tmp_path: Path) -> None:
    path = tmp_path / "echolink.json"
    path.write_text("{ broken", encoding="utf-8")
    assert _run(tmp_path, _big_page(3000)).exit_code == 1
    assert path.read_text(encoding="utf-8") == "{ broken"
