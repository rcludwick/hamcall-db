"""Tests for the hamcall-db-satellites command (api/v1/satellites/).

Most rows here are invented; tests/fixtures/satnogs/ holds small slices of real ones.
"""

from __future__ import annotations

import http.client
import io
import json
import os
import urllib.error
from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hamcall_db import build_satellites
from hamcall_db.build_satellites import app, select_satellites
from hamcall_db.tle import catalog_number, checksum_ok

FIXTURES = Path(__file__).parent / "fixtures" / "satnogs"
TODAY = date(2026, 12, 23)
NAMES = ("amateur.txt", "all.txt", "satellites.json")


def _line(body: str) -> str:
    return body + str(sum(int(c) if c in "0123456789" else c == "-" for c in body) % 10)


def _tle(sat_id: str, number: int = 90001, day: str = "26356.50000000") -> dict:
    return {
        "sat_id": sat_id,
        "tle1": _line(f"1 {number:05d}U 26001A   {day}  .00001000  00000-0  10000-3 0  999"),
        "tle2": _line(
            f"2 {number:05d}  51.6000  10.0000 0001000  90.0000 270.0000 15.5000000010000"
        ),
    }


def _sat(sat_id: str, **changes: object) -> dict:
    return {
        "sat_id": sat_id,
        "norad_cat_id": 90001,
        "name": f"SAT {sat_id}",
        "names": "",
        "status": "in orbit",
    } | changes


def _tx(sat_id: str, **changes: object) -> dict:
    return {
        "sat_id": sat_id,
        "description": "FM repeater",
        "service": "Amateur",
        "type": "Transceiver",
        "mode": "FM",
        "baud": None,
        "downlink_low": 437800000,
        "downlink_high": None,
        "uplink_low": 145990000,
        "uplink_high": None,
        "invert": False,
        "status": "active",
        "frequency_violation": False,
        "unconfirmed": False,
        "iaru_coordination": "N/A",
        "updated": "2026-01-02T03:04:05.000000Z",
    } | changes


def _select(sats: list, txs: list, tles: list):
    return select_satellites(sats, txs, tles, today=TODAY)


def _one(**tx_changes: object):
    return _select([_sat("A")], [_tx("A", **tx_changes)], [_tle("A")])


# --- selection ------------------------------------------------------------------


def test_a_row_has_exactly_the_published_fields() -> None:
    selected, _ = _select(
        [_sat("A", name="Alpha", names="AL-1, AMSAT AL 1\r\nOther\r X-3")],
        [_tx("A", baud=1200.0, downlink_high=437900000)],
        [_tle("A")],
    )
    assert [s.row for s in selected] == [
        {
            "norad_id": 90001,
            "name": "Alpha",
            "names": ["AL-1", "AMSAT AL 1", "Other", "X-3"],
            "amateur": True,
            "transmitters": [
                {
                    "description": "FM repeater",
                    "service": "Amateur",
                    "type": "Transceiver",
                    "mode": "FM",
                    "baud": 1200,
                    "downlink_low": 437800000,
                    "downlink_high": 437900000,
                    "uplink_low": 145990000,
                    "uplink_high": None,
                    "invert": False,
                    "frequency_violation": False,
                    "amateur": True,
                    "unconfirmed": False,
                    "updated": "2026-01-02",
                }
            ],
        }
    ]
    assert isinstance(selected[0].row["transmitters"][0]["baud"], int)


@pytest.mark.parametrize("service", ["Meteorological", "Space Research", "amateur"])
def test_uplinks_are_given_only_for_the_amateur_service(service: str) -> None:
    selected, _ = _one(service=service, uplink_high=146000000)
    row = selected[0].row
    assert row["amateur"] is False
    assert row["transmitters"][0]["uplink_low"] is None
    assert row["transmitters"][0]["uplink_high"] is None


def test_one_amateur_transmitter_makes_the_satellite_amateur() -> None:
    selected, _ = _select(
        [_sat("A")],
        [_tx("A", service="Mobile", downlink_low=100), _tx("A", downlink_low=200)],
        [_tle("A")],
    )
    assert selected[0].row["amateur"] is True
    assert [t["downlink_low"] for t in selected[0].row["transmitters"]] == [100, 200]


def test_an_inactive_amateur_transmitter_does_not_count() -> None:
    selected, _ = _select(
        [_sat("A")],
        [_tx("A", service="Mobile"), _tx("A", status="inactive")],
        [_tle("A")],
    )
    assert selected[0].row["amateur"] is False
    assert len(selected[0].row["transmitters"]) == 1


@pytest.mark.parametrize(
    ("sats", "txs", "tles", "reason"),
    [
        ([_sat("A", status="re-entered")], [_tx("A")], [_tle("A")], "not_in_orbit"),
        ([_sat("A")], [_tx("A", status="inactive")], [_tle("A")], "no_active_downlink"),
        ([_sat("A")], [_tx("A", downlink_low=None)], [_tle("A")], "no_active_downlink"),
        ([_sat("A")], [_tx("A")], [], "no_elements"),
        ([_sat("A")], [_tx("A")], [_tle("A", day="26325.99999999")], "stale_elements"),
        ([_sat("A")], [_tx("A")], [_tle("A", day="26361.00000000")], "future_elements"),
        ([_sat("A", name="\r\n")], [_tx("A")], [_tle("A")], "bad_satellite"),
    ],
)
def test_each_reason_to_leave_a_satellite_out_is_counted(sats, txs, tles, reason) -> None:
    selected, report = _select(sats, txs, tles)
    assert selected == []
    assert report[reason] == 1


def test_elements_exactly_thirty_days_old_are_kept() -> None:
    selected, _ = _select([_sat("A")], [_tx("A")], [_tle("A", day="26327.00000000")])
    assert len(selected) == 1


@pytest.mark.parametrize("key", ["tle1", "tle2"])
@pytest.mark.parametrize("damage", [lambda s: s[:-1] + "x", lambda s: s[:-1], lambda s: None])
def test_a_bad_element_line_is_skipped_and_counted(key, damage) -> None:
    bad = _tle("B", number=90002)
    bad[key] = damage(bad[key])
    selected, report = _select([_sat("A"), _sat("B")], [_tx("A"), _tx("B")], [_tle("A"), bad])
    assert [s.row["name"] for s in selected] == ["SAT A"]
    assert report["bad_elements"] == 1


def test_norad_id_is_the_number_in_the_lines_not_the_temporary_one() -> None:
    selected, report = _select(
        [_sat("A", norad_cat_id=98970)], [_tx("A")], [_tle("A", number=58463)]
    )
    assert selected[0].row["norad_id"] == 58463
    assert catalog_number(selected[0].line1) == catalog_number(selected[0].line2) == 58463
    assert report["temporary_number"] == 1


@pytest.mark.parametrize("fresh_first", [True, False])
def test_satellites_sharing_a_number_keep_the_fresher_elements(fresh_first: bool) -> None:
    tles = [_tle("A", day="26356.60000000"), _tle("B", day="26350.00000000")]
    sats = [_sat("A"), _sat("B")]
    order = 1 if fresh_first else -1
    selected, report = _select(sats[::order], [_tx("A"), _tx("B")], tles[::order])
    assert [s.row["name"] for s in selected] == ["SAT A"]
    assert report["shared_number"] == 1


@pytest.mark.parametrize("order", [1, -1])
def test_at_equal_age_the_satellite_that_owns_the_number_wins(order: int) -> None:
    sats = [_sat("A", norad_cat_id=99001), _sat("B", norad_cat_id=90001)]
    selected, _ = _select(sats[::order], [_tx("A"), _tx("B")], [_tle("A"), _tle("B")][::order])
    assert [s.row["name"] for s in selected] == ["SAT B"]


@pytest.mark.parametrize(
    "changes",
    [
        {"downlink_low": True},
        {"downlink_low": float("nan")},
        {"downlink_low": float("inf")},
        {"downlink_low": -1},
        {"downlink_low": 0},
        {"downlink_low": 10**12},
        {"downlink_low": 1.5},
        {"downlink_low": "437800000"},
        {"downlink_high": -5},
        {"uplink_low": False},
        {"uplink_high": 10**30},
        {"baud": True},
        {"baud": float("nan")},
        {"baud": -1},
        {"baud": 1e30},
        {"baud": "1200"},
        {"invert": 1},
        {"frequency_violation": None},
        {"description": 5},
        {"service": None},
        {"type": []},
        {"mode": 4},
        {"updated": "yesterday"},
        {"updated": None},
        {"unconfirmed": "no"},
        {"unconfirmed": None},
    ],
)
def test_a_bad_transmitter_is_skipped_and_counted(changes: dict) -> None:
    selected, report = _select(
        [_sat("A")], [_tx("A", **changes), _tx("A", downlink_low=200)], [_tle("A")]
    )
    assert [t["downlink_low"] for t in selected[0].row["transmitters"]] == [200]
    assert report["bad_transmitter"] == 1


@pytest.mark.parametrize("service", ["Mobile", "Unknown"])
def test_a_bad_uplink_on_a_non_amateur_transmitter_is_not_published_or_refused(service) -> None:
    selected, report = _one(service=service, uplink_low=-1)
    assert selected[0].row["transmitters"][0]["uplink_low"] is None
    assert report["bad_transmitter"] == 0


def test_free_text_is_cleaned_capped_and_stripped_of_email() -> None:
    selected, report = _select(
        [_sat("A", name="Evil\n1 00000U\x00" + "x" * 300, names="n" * 300)],
        [_tx("A", description="ask a@example.com\r\nnow " + "y" * 1000)],
        [_tle("A")],
    )
    row = selected[0].row
    assert row["name"].startswith("Evil 1 00000U x") and len(row["name"]) == 100
    assert [len(n) for n in row["names"]] == [100]
    description = row["transmitters"][0]["description"]
    assert description.startswith("ask [email removed] now y") and len(description) == 500
    assert report["truncated"] == 3


def test_rows_that_are_not_objects_are_counted() -> None:
    selected, report = _select(
        [_sat("A"), None, _sat(7), _sat("A")],
        [_tx("A"), "x", _tx(["A"])],
        [_tle("A"), 3],
    )
    assert len(selected) == 1
    assert report["bad_satellite"] == 3
    assert report["bad_transmitter"] == 2
    assert report["bad_elements"] == 1


def test_elements_for_an_unlisted_satellite_are_counted() -> None:
    _, report = _select([_sat("A")], [_tx("A")], [_tle("A"), _tle("Z", number=90002)])
    assert report["unlisted_elements"] == 1


# --- which transmitters are amateur ----------------------------------------------


def _real(name: str) -> dict:
    """The published row of one satellite in the fixtures."""
    sats, txs, tles = (
        json.loads((FIXTURES / f"{n}.json").read_text(encoding="utf-8"))
        for n in ("satellites", "transmitters", "tle")
    )
    selected, _ = _select(sats, txs, tles)
    return next(s.row for s in selected if s.row["name"] == name)


def _summary(row: dict) -> set[tuple]:
    return {
        (t["service"], t["downlink_low"], t["uplink_low"], t["amateur"])
        for t in row["transmitters"]
    }


@pytest.mark.parametrize(
    ("name", "transmitter"),
    [
        ("SAUDISAT 1C", ("Unknown", 436795000, 145850000, True)),
        ("ISS", ("Unknown", 145825000, 145825000, True)),
        ("TEVEL2-1", ("Unknown", 436400000, 145970000, True)),
        # Coordinated, with no uplink at all.
        ("TEVEL2-1", ("Unknown", 436400000, None, True)),
    ],
)
def test_real_amateur_transmitters_labelled_unknown(name: str, transmitter: tuple) -> None:
    row = _real(name)
    assert row["amateur"] is True
    assert transmitter in _summary(row)


def test_a_real_frequency_violator_stays_non_amateur() -> None:
    row = _real("KOYO")
    assert row["amateur"] is False
    assert _summary(row) == {
        ("Unknown", 145825000, None, False),
        ("Unknown", 435400000, None, False),
    }


def _unknown(**changes: object) -> tuple[bool, object, object]:
    """(amateur, uplink_low, uplink_high) for a transmitter of unknown service."""
    selected, report = _one(service="Unknown", **changes)
    assert report["bad_transmitter"] == 0
    row = selected[0].row
    transmitter = row["transmitters"][0]
    assert row["amateur"] is transmitter["amateur"]
    assert transmitter["service"] == "Unknown"
    return transmitter["amateur"], transmitter["uplink_low"], transmitter["uplink_high"]


BANDS = [
    (7_000_000, 7_100_000),
    (14_000_000, 14_250_000),
    (18_068_000, 18_168_000),
    (21_000_000, 21_450_000),
    (24_890_000, 24_990_000),
    (28_000_000, 29_700_000),
    (144_000_000, 146_000_000),
    (435_000_000, 438_000_000),
    (1_260_000_000, 1_270_000_000),
    (2_400_000_000, 2_450_000_000),
    (5_650_000_000, 5_670_000_000),
    (5_830_000_000, 5_850_000_000),
    (10_450_000_000, 10_500_000_000),
    (24_000_000_000, 24_050_000_000),
]


@pytest.mark.parametrize(("low", "high"), BANDS)
def test_band_edges_are_inside_and_one_hertz_past_them_is_not(low: int, high: int) -> None:
    for edge in (low, high):
        assert _unknown(downlink_low=edge, uplink_low=edge) == (True, edge, None)
    for outside in (low - 1, high + 1):
        assert _unknown(downlink_low=outside) == (False, None, None)
        assert _unknown(uplink_low=outside) == (False, None, None)


@pytest.mark.parametrize(
    "changes",
    [
        {"uplink_low": None},
        {"uplink_low": None, "uplink_high": 145990000},
        {"downlink_low": 467674000, "iaru_coordination": "IARU Coordinated"},
        {"uplink_low": None, "iaru_coordination": "IARU Uncoordinated"},
        {"frequency_violation": True, "iaru_coordination": "IARU Coordinated"},
        # The high end has to be in the same band as the low end.
        {"downlink_high": 438000001},
        {"downlink_high": 1_265_000_000},
        {"uplink_high": 146000001},
        {"uplink_high": 435000000},
    ],
)
def test_what_keeps_an_unknown_transmitter_non_amateur(changes: dict) -> None:
    assert _unknown(**changes) == (False, None, None)


def test_a_range_inside_one_band_is_amateur() -> None:
    assert _unknown(downlink_high=438000000, uplink_high=146000000) == (True, 145990000, 146000000)


@pytest.mark.parametrize(
    "changes",
    [
        {"uplink_low": None},
        {"uplink_low": 401250000},
        {"uplink_low": 145990000, "uplink_high": 150000000},
    ],
)
def test_coordination_makes_it_amateur_but_hides_an_out_of_band_uplink(changes: dict) -> None:
    assert _unknown(iaru_coordination="IARU Coordinated", **changes) == (True, None, None)


@pytest.mark.parametrize("service", ["Meteorological", "Earth Exploration", "Mobile"])
def test_another_service_in_a_ham_band_stays_non_amateur(service: str) -> None:
    selected, _ = _one(service=service, iaru_coordination="IARU Coordinated")
    transmitter = selected[0].row["transmitters"][0]
    assert transmitter["amateur"] is False and transmitter["uplink_low"] is None


def test_the_amateur_service_is_amateur_wherever_it_is() -> None:
    selected, _ = _one(downlink_low=467674000, uplink_low=401250000, frequency_violation=True)
    transmitter = selected[0].row["transmitters"][0]
    assert transmitter["amateur"] is True and transmitter["uplink_low"] == 401250000


# --- bad, oversized and duplicate rows ------------------------------------------


def test_a_satellite_whose_only_transmitter_is_bad_is_not_published() -> None:
    selected, report = _one(invert="no")
    assert selected == []
    assert report["bad_transmitter"] == 1
    assert report["no_active_downlink"] == 1


def test_a_download_of_only_bad_transmitters_is_refused(
    tmp_path: Path, source, monkeypatch
) -> None:
    # No amateur floor, so only the total floor can refuse it.
    monkeypatch.setattr(build_satellites, "MIN_AMATEUR", 0)
    rows = json.loads(source["transmitters"])
    source["transmitters"] = json.dumps([row | {"invert": "no"} for row in rows]).encode()
    result = _run(tmp_path)
    assert result.exit_code == 1, result.output
    assert "Only 0 total satellites" in result.output
    assert not (tmp_path / "satellites").exists()


@pytest.fixture
def bounded_redaction(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail at once if long text reaches the email pattern, which slows quadratically."""
    redact = build_satellites.redact_emails

    def checked(text: str) -> str:
        assert len(text) <= 4 * build_satellites.MAX_DESCRIPTION + 1, len(text)
        return redact(text)

    monkeypatch.setattr(build_satellites, "redact_emails", checked)


def test_a_huge_text_field_is_cut_before_it_is_searched(bounded_redaction) -> None:
    selected, report = _one(description="a " + "b" * 5_000_000)
    assert selected[0].row["transmitters"][0]["description"] == "a"
    assert report["truncated"] == 1


@pytest.mark.parametrize("kept", [4, 10, 11, 16, 21])
def test_the_cut_never_publishes_half_an_email_address(kept: int) -> None:
    # Runs of spaces shrink, so the raw cut can land well inside the published length.
    cap = 4 * build_satellites.MAX_DESCRIPTION
    description = "x" + " " * (cap - 1 - kept) + "john.smith@example.com and more"
    selected, report = _one(description=description)
    assert selected[0].row["transmitters"][0]["description"] == "x"
    assert report["truncated"] == 1


def test_a_huge_list_of_other_names_is_cut_before_it_is_split(monkeypatch) -> None:
    text, calls = build_satellites._text, []
    monkeypatch.setattr(build_satellites, "_text", lambda *a: calls.append(1) or text(*a))
    selected, report = _select([_sat("A", names="ab," * 200_000)], [_tx("A")], [_tle("A")])
    assert selected[0].row["names"] == ["ab"] * 20
    assert len(calls) < 40
    assert report["truncated"] >= 1


def test_transmitters_that_are_inactive_or_have_no_downlink_are_counted() -> None:
    _, report = _select(
        [_sat("A")],
        [_tx("A"), _tx("A", status="inactive"), _tx("A", downlink_low=None)],
        [_tle("A")],
    )
    assert report["inactive_transmitter"] == 1
    assert report["no_downlink_transmitter"] == 1


@pytest.mark.parametrize("order", [1, -1])
def test_a_second_element_row_is_counted_and_the_fresher_one_used(order: int) -> None:
    tles = [_tle("A", day="26356.60000000"), _tle("A", day="26350.00000000")]
    selected, report = _select([_sat("A")], [_tx("A")], tles[::order])
    assert selected[0].line1 == tles[0]["tle1"]
    assert report["duplicate_elements"] == 1


@pytest.mark.parametrize(("amateur", "other"), [("A", "B"), ("B", "A")])
def test_at_equal_age_and_claim_the_amateur_satellite_wins(amateur: str, other: str) -> None:
    owners = [_sat("A", norad_cat_id=99001), _sat("B", norad_cat_id=99002)]
    selected, _ = _select(
        owners,
        [_tx(amateur), _tx(other, service="Mobile")],
        [_tle("A"), _tle("B")],
    )
    assert [s.row["name"] for s in selected] == [f"SAT {amateur}"]


def test_owning_the_number_beats_being_amateur() -> None:
    selected, _ = _select(
        [_sat("A", norad_cat_id=90001), _sat("B", norad_cat_id=99001)],
        [_tx("A", service="Mobile"), _tx("B")],
        [_tle("A"), _tle("B")],
    )
    assert [s.row["name"] for s in selected] == ["SAT A"]


def test_each_satellite_dropped_for_a_shared_number_is_named(tmp_path: Path, source) -> None:
    for key, rows in (
        ("satellites", [_sat("A"), _sat("B", norad_cat_id=99001)]),
        ("transmitters", [_tx("A"), _tx("B")]),
        ("tle", [_tle("A"), _tle("B")]),
    ):
        source[key] = json.dumps(rows).encode()
    result = _run(tmp_path)
    assert result.exit_code == 0, result.output
    assert "Shared number 90001: dropped SAT B" in result.output


# --- the command ----------------------------------------------------------------


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> dict[str, bytes]:
    """The three replies, keyed by endpoint; tests change them to change the download."""
    replies = {
        n: (FIXTURES / f"{n}.json").read_bytes() for n in ("satellites", "transmitters", "tle")
    }
    calls: list[str] = []

    def fetch(url: str) -> bytes:
        calls.append(url)
        name = url.split("/api/")[1].split("/")[0]
        reply = replies[name]
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(build_satellites, "FETCHER", fetch)
    monkeypatch.setattr(build_satellites, "MIN_AMATEUR", 1)
    monkeypatch.setattr(build_satellites, "MIN_TOTAL", 1)
    replies["calls"] = calls
    return replies


def _run(out: Path, today: date = TODAY):
    return CliRunner().invoke(app, ["--out", str(out), "--today", today.isoformat()])


def _files(out: Path) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in (out / "satellites").iterdir()}


def test_build_writes_the_three_files_from_three_requests(tmp_path: Path, source) -> None:
    result = _run(tmp_path)
    assert result.exit_code == 0, result.output
    assert source["calls"] == [
        f"https://db.satnogs.org/api/{n}/?format=json"
        for n in ("satellites", "transmitters", "tle")
    ]
    files = _files(tmp_path)
    assert sorted(files) == sorted(NAMES)
    assert "not_in_orbit=1" in result.output

    document = json.loads(files["satellites.json"])
    assert document["license"] == "CC BY-SA 4.0"
    assert document["license_url"] == "https://creativecommons.org/licenses/by-sa/4.0/"
    assert "SatNOGS" in document["attribution"] and "Libre Space" in document["attribution"]
    assert document["element_files"] == ["amateur.txt", "all.txt"]
    assert document["generated"] == "2026-12-23"
    rows = document["satellites"]
    assert document["count"] == len(rows) == 8
    assert document["amateur_count"] == 4
    assert [r["norad_id"] for r in rows] == [
        *(7530, 25544, 27607, 33591),
        *(58463, 63217, 69916, 101391),
    ]
    assert "26356" not in files["satellites.json"].decode()

    for name, numbers in (
        ("all.txt", [r["norad_id"] for r in rows]),
        ("amateur.txt", [r["norad_id"] for r in rows if r["amateur"]]),
    ):
        text = files[name].decode("ascii")
        assert text.endswith("\n")
        lines = text.splitlines()
        assert len(lines) == 3 * len(numbers)
        assert all(len(n) <= 24 for n in lines[0::3])
        assert all(checksum_ok(line) for line in lines[1::3] + lines[2::3])
        assert [catalog_number(line) for line in lines[1::3]] == numbers
        assert [catalog_number(line) for line in lines[2::3]] == numbers


def test_an_unchanged_download_leaves_the_files_alone(tmp_path: Path, source) -> None:
    assert _run(tmp_path).exit_code == 0
    folder = tmp_path / "satellites"
    for path in folder.iterdir():
        os.utime(path, (0, 0))
    before = _files(tmp_path)
    assert _run(tmp_path, date(2026, 12, 24)).exit_code == 0
    assert _files(tmp_path) == before
    assert all(path.stat().st_mtime == 0 for path in folder.iterdir())


def test_new_elements_alone_leave_satellites_json_alone(tmp_path: Path, source) -> None:
    assert _run(tmp_path).exit_code == 0
    before = _files(tmp_path)
    tles = json.loads(source["tle"])
    for row in tles:
        row["tle1"] = _line(row["tle1"][:18] + "26357.10000000" + row["tle1"][32:68])
    source["tle"] = json.dumps(tles).encode()
    assert _run(tmp_path, date(2026, 12, 24)).exit_code == 0
    after = _files(tmp_path)
    assert after["satellites.json"] == before["satellites.json"]
    assert after["all.txt"] != before["all.txt"]


@pytest.mark.parametrize(
    "reply",
    [
        urllib.error.URLError("down"),
        http.client.IncompleteRead(b""),
        ValueError("HTTP 204"),
        b"<html>busy</html>",
        b'{"detail": "throttled"}',
        b"[" * 100_000,
    ],
)
@pytest.mark.parametrize("endpoint", ["satellites", "transmitters", "tle"])
def test_a_failed_download_keeps_the_previous_files(
    tmp_path: Path, source, endpoint: str, reply
) -> None:
    assert _run(tmp_path).exit_code == 0
    before = _files(tmp_path)
    source[endpoint] = reply
    source["calls"].clear()
    result = _run(tmp_path, date(2026, 12, 24))
    assert result.exit_code == 1
    assert _files(tmp_path) == before
    if isinstance(reply, Exception):
        assert source["calls"][-1].split("/api/")[1].startswith(endpoint)


@pytest.mark.parametrize("floor", ["MIN_AMATEUR", "MIN_TOTAL"])
def test_too_few_satellites_writes_nothing(tmp_path: Path, source, monkeypatch, floor) -> None:
    monkeypatch.setattr(build_satellites, floor, 50)
    result = _run(tmp_path)
    assert result.exit_code == 1
    assert not (tmp_path / "satellites").exists()


@pytest.mark.parametrize("field", ["count", "amateur_count"])
def test_a_sharp_drop_keeps_the_previous_files(tmp_path: Path, source, field: str) -> None:
    assert _run(tmp_path).exit_code == 0
    path = tmp_path / "satellites" / "satellites.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {field: 100}))
    before = _files(tmp_path)
    result = _run(tmp_path, date(2026, 12, 24))
    assert result.exit_code == 1
    assert "shrank" in result.output
    assert _files(tmp_path) == before


def _changed(source: dict) -> None:
    """A download that changes all three files."""
    sats = json.loads(source["satellites"])
    for row in sats:
        row["name"] = "NEW " + row["name"]
    source["satellites"] = json.dumps(sats).encode()


@pytest.mark.parametrize("failing", [1, 2, 3])
@pytest.mark.parametrize("existing", [True, False])
def test_a_failed_rename_leaves_the_previous_set_complete(
    tmp_path: Path, source, monkeypatch, failing: int, existing: bool
) -> None:
    if existing:
        assert _run(tmp_path).exit_code == 0
        _changed(source)
    before = _files(tmp_path) if existing else {}
    replace, renames = os.replace, []

    def flaky(src, dst) -> None:
        if Path(dst).name in NAMES and Path(src).parent.name == "new":
            renames.append(dst)
            if len(renames) == failing:
                raise OSError("disk trouble")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    result = _run(tmp_path, date(2026, 12, 24))
    assert result.exit_code == 1
    assert len(renames) == failing
    assert _files(tmp_path) == before


def test_a_failed_staging_write_leaves_the_previous_set(
    tmp_path: Path, source, monkeypatch
) -> None:
    assert _run(tmp_path).exit_code == 0
    before = _files(tmp_path)
    _changed(source)
    write, writes = Path.write_bytes, []

    def full(path: Path, data: bytes) -> int:
        writes.append(path)
        if len(writes) == 3:
            raise OSError("no space left")
        return write(path, data)

    monkeypatch.setattr(Path, "write_bytes", full)
    assert _run(tmp_path, date(2026, 12, 24)).exit_code == 1
    monkeypatch.undo()
    assert _files(tmp_path) == before


class _Reply(io.BytesIO):
    def __init__(self, body: bytes, status: int = 200) -> None:
        super().__init__(body)
        self.status = status


def test_the_fetcher_refuses_an_oversized_or_non_200_reply(monkeypatch) -> None:
    monkeypatch.setattr(build_satellites, "MAX_BYTES", 4)
    for reply in (_Reply(b"12345"), _Reply(b"[]", status=203)):
        monkeypatch.setattr(
            build_satellites.urllib.request, "urlopen", lambda *a, reply=reply, **k: reply
        )
        with pytest.raises(ValueError):
            build_satellites._urllib_fetch("https://example.invalid/")
    monkeypatch.setattr(build_satellites.urllib.request, "urlopen", lambda *a, **k: _Reply(b"1234"))
    assert build_satellites._urllib_fetch("https://example.invalid/") == b"1234"


def test_the_published_file_states_the_current_modifications() -> None:
    # NOTICE section 30 says one satellite is kept per catalogue number; so must the file.
    published = Path(__file__).parent.parent / "docs/site/api/v1/satellites/satellites.json"
    modifications = json.loads(published.read_text(encoding="utf-8"))["modifications"]
    assert "One satellite is kept per catalogue number." in modifications
    assert modifications == build_satellites.MODIFICATIONS
