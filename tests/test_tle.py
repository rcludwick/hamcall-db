"""Tests for the two-line element helpers in hamcall_db.tle."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from hamcall_db.tle import (
    catalog_number,
    checksum_ok,
    epoch,
    pair_catalog_number,
    text_name,
    three_line_text,
    tle_from_omm,
)

L1 = "1 66545U 25266A   26356.76567991  .00001346  00000-0  86119-4 0  9992"
L2 = "2 66545  51.7993  15.9717 0006232 168.7667 191.3449 15.15596135 60453"
A1 = "1 A1391U 26257D   26356.62798376  .00001344  00000-0  65654-4 0  9998"


def _resum(line: str) -> str:
    body = line[:68]
    return body + str(sum(int(c) if c in "0123456789" else c == "-" for c in body) % 10)


def test_checksum_counts_digits_and_minus_signs() -> None:
    assert checksum_ok(L1) and checksum_ok(L2) and checksum_ok(A1)


@pytest.mark.parametrize(
    "line",
    [L1[:-1] + "3", L1[:-1], L1 + "0", L1[:-1] + "x", L1[:-1] + "\u0662", ""],
)
def test_checksum_refuses_a_wrong_or_missing_digit(line: str) -> None:
    assert not checksum_ok(line)


def test_epoch_is_utc_from_year_and_day_of_year() -> None:
    assert epoch(L1).replace(microsecond=0) == datetime(2026, 12, 22, 18, 22, 34, tzinfo=UTC)


def test_epoch_years_from_57_are_last_century() -> None:
    assert epoch(L1[:18] + "57001.00000000" + L1[32:]) == datetime(1957, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize("field", ["26000.50000000", "26367.00000000", "26nan.00000000", " " * 14])
def test_epoch_refuses_nonsense(field: str) -> None:
    with pytest.raises(ValueError):
        epoch(L1[:18] + field + L1[32:])


@pytest.mark.parametrize(
    ("field", "number"),
    [
        ("66545", 66545),
        ("  965", 965),
        ("00965", 965),
        ("A1391", 101391),
        ("H0000", 170000),
        ("J0000", 180000),
        ("N0000", 220000),
        ("P0000", 230000),
        ("Z9999", 339999),
    ],
)
def test_catalog_number_decodes_alpha_5(field: str, number: int) -> None:
    assert catalog_number("1 " + field + L1[7:]) == number


@pytest.mark.parametrize("field", ["I0000", "O0000", "a1391", "A139 ", "1A391", "     ", "-1234"])
def test_catalog_number_refuses_other_text(field: str) -> None:
    with pytest.raises(ValueError):
        catalog_number("1 " + field + L1[7:])


def test_pair_gives_the_shared_number() -> None:
    assert pair_catalog_number(L1, L2) == 66545


@pytest.mark.parametrize(
    ("line1", "line2"),
    [
        (L2, L1),
        (L1, _resum(L2[:2] + "66546" + L2[7:])),
        (L1[:-1] + "0", L2),
        (L1, L2[:-1] + "0"),
        (_resum(L1[:9] + "\n" + L1[10:]), L2),
        (_resum(L1[:9] + "é" + L1[10:]), L2),
        (_resum(L1[:2] + "00000" + L1[7:]), _resum(L2[:2] + "00000" + L2[7:])),
        (_resum(L1[:18] + " " * 14 + L1[32:]), L2),
        (None, L2),
        (L1, 7),
    ],
)
def test_pair_refuses_bad_lines(line1: object, line2: object) -> None:
    with pytest.raises(ValueError):
        pair_catalog_number(line1, line2)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("ISS", "ISS"),
        ("a\r\n1 99999\tb\x00c", "a 1 99999 b c"),
        ("x\u2028y\x85z", "x y z"),
        ("ProtoMéthée-1", "ProtoMethee-1"),
        ("ABCDEFGHIJKLMNOPQRSTUVW XYZ", "ABCDEFGHIJKLMNOPQRSTUVW"),
        ("衛星", ""),
    ],
)
def test_text_name_is_one_short_ascii_line(name: str, expected: str) -> None:
    assert text_name(name) == expected


def test_three_line_text_sorts_by_number_and_falls_back_to_it_for_a_name() -> None:
    text = three_line_text([(101391, "衛星", A1, L2), (66545, "SJ-30A", L1, L2)])
    assert text == f"SJ-30A\n{L1}\n{L2}\n101391\n{A1}\n{L2}\n"


def test_three_line_text_of_nothing_is_empty() -> None:
    assert three_line_text([]) == ""


# --- element lines from an OMM row ----------------------------------------------

ISS = {
    "OBJECT_NAME": "ISS (ZARYA)",
    "OBJECT_ID": "1998-067A",
    "EPOCH": "2008-09-20T12:25:40.104192",
    "MEAN_MOTION": "15.72125391",
    "ECCENTRICITY": ".0006703",
    "INCLINATION": "51.6416",
    "RA_OF_ASC_NODE": "247.4627",
    "ARG_OF_PERICENTER": "130.5360",
    "MEAN_ANOMALY": "325.0288",
    "NORAD_CAT_ID": "25544",
    "ELEMENT_SET_NO": "292",
    "REV_AT_EPOCH": "56353",
    "BSTAR": "-.11606E-4",
    "MEAN_MOTION_DOT": "-.2182E-4",
    "MEAN_MOTION_DDOT": "0",
}


def _lines(**changes: str) -> tuple[str, str]:
    line1, line2 = tle_from_omm(ISS | changes)
    assert len(line1) == len(line2) == 69
    assert checksum_ok(line1) and checksum_ok(line2)
    return line1, line2


def test_the_iss_row_gives_the_published_lines() -> None:
    assert tle_from_omm(ISS) == (
        "1 25544U 98067A   08264.51782528 -.00002182  00000-0 -11606-4 0  2927",
        "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537",
    )


def test_a_six_digit_number_is_written_in_alpha_5() -> None:
    line1, line2 = _lines(NORAD_CAT_ID="101391")
    assert line1[2:7] == line2[2:7] == "A1391"
    assert pair_catalog_number(line1, line2) == 101391


@pytest.mark.parametrize("number", [1, 965, 99999, 100000, 179999, 180000, 230000, 339999])
def test_alpha_5_round_trips(number: int) -> None:
    assert pair_catalog_number(*_lines(NORAD_CAT_ID=str(number))) == number


@pytest.mark.parametrize(
    ("value", "field"),
    [
        ("0", " 00000-0"),
        ("-0.0", " 00000-0"),
        (".11606E-3", " 11606-3"),
        ("0.5", " 50000-0"),
        ("12.5", " 12500+2"),
        # Rounding the mantissa up moves the power of ten.
        ("-.999999E-4", "-10000-3"),
        ("1E-12", " 00100-9"),
        ("1E-99", " 00000-0"),
    ],
)
def test_bstar_in_the_short_power_of_ten_form(value: str, field: str) -> None:
    assert _lines(BSTAR=value)[0][53:61] == field
    assert _lines(MEAN_MOTION_DDOT=value)[0][44:52] == field


@pytest.mark.parametrize(
    ("value", "field"),
    [("0", " .00000000"), ("-1E-12", " .00000000"), (".00001", " .00001000")],
)
def test_the_mean_motion_derivative(value: str, field: str) -> None:
    assert _lines(MEAN_MOTION_DOT=value)[0][33:43] == field


@pytest.mark.parametrize(
    ("moment", "field"),
    [
        ("2026-01-01T00:00:00.000000", "26001.00000000"),
        ("2025-12-31T12:00:00", "25365.50000000"),
        # Less than half a unit of the last place before midnight rounds into the next day.
        ("2026-12-21T23:59:59.999999", "26356.00000000"),
        ("2026-12-31T23:59:59.999999", "27001.00000000"),
        ("2024-12-31T23:59:59.999999", "25001.00000000"),
        ("2024-12-31T00:00:00.000000", "24366.00000000"),
    ],
)
def test_the_epoch_day(moment: str, field: str) -> None:
    assert _lines(EPOCH=moment)[0][18:32] == field


def test_angles_that_round_to_360_wrap_to_zero() -> None:
    line2 = _lines(MEAN_ANOMALY="359.99999", RA_OF_ASC_NODE="360.0000", ARG_OF_PERICENTER="-0.0")[1]
    assert (line2[17:25], line2[34:42], line2[43:51]) == ("  0.0000",) * 3


def test_blank_designator_and_defaults_for_the_optional_columns() -> None:
    line1 = _lines(OBJECT_ID="", CLASSIFICATION_TYPE="C", EPHEMERIS_TYPE="0")[0]
    assert line1[7:17] == "C         "


@pytest.mark.parametrize(
    "changes",
    [
        {key: value}
        for key in (
            "MEAN_MOTION",
            "ECCENTRICITY",
            "INCLINATION",
            "RA_OF_ASC_NODE",
            "ARG_OF_PERICENTER",
            "MEAN_ANOMALY",
            "NORAD_CAT_ID",
            "ELEMENT_SET_NO",
            "REV_AT_EPOCH",
            "BSTAR",
            "MEAN_MOTION_DOT",
            "MEAN_MOTION_DDOT",
        )
        for value in ("", "x", "nan", "inf", "1e999", "-1e999", "1_0", " 1", "\u0661", "1" * 40)
    ]
    + [
        {"MEAN_MOTION": "0"},
        {"MEAN_MOTION": "1E-12"},
        {"MEAN_MOTION": "-1"},
        {"MEAN_MOTION": "99.999999999"},
        {"ECCENTRICITY": "-.1"},
        {"ECCENTRICITY": "1"},
        {"ECCENTRICITY": ".99999999"},
        {"INCLINATION": "180.1"},
        {"INCLINATION": "-1"},
        {"MEAN_ANOMALY": "360.1"},
        {"RA_OF_ASC_NODE": "-0.1"},
        {"NORAD_CAT_ID": "0"},
        {"NORAD_CAT_ID": "340000"},
        {"NORAD_CAT_ID": "1.5"},
        {"ELEMENT_SET_NO": "10000"},
        {"ELEMENT_SET_NO": "-1"},
        {"REV_AT_EPOCH": "100000"},
        {"BSTAR": "1E9"},
        {"BSTAR": ".999999E9"},
        {"MEAN_MOTION_DOT": "1"},
        {"MEAN_MOTION_DOT": "-.999999999"},
        {"EPOCH": ""},
        {"EPOCH": "2026-13-01T00:00:00"},
        {"EPOCH": "2026-02-30T00:00:00"},
        {"EPOCH": "2026-01-01"},
        {"EPOCH": "1956-01-01T00:00:00"},
        {"EPOCH": "2056-12-31T23:59:59.999999"},
        {"EPOCH": "2057-01-01T00:00:00"},
        {"OBJECT_ID": "1998-067ABCD"},
        {"OBJECT_ID": "98067A"},
        {"OBJECT_ID": "1998-067A\n"},
        {"CLASSIFICATION_TYPE": "X"},
        {"EPHEMERIS_TYPE": "10"},
    ],
)
def test_a_value_that_does_not_fit_is_refused(changes: dict[str, str]) -> None:
    with pytest.raises(ValueError):
        tle_from_omm(ISS | changes)


@pytest.mark.parametrize("key", ["EPOCH", "OBJECT_ID", "BSTAR", "NORAD_CAT_ID"])
def test_a_missing_or_absent_column_is_refused(key: str) -> None:
    with pytest.raises(ValueError):
        tle_from_omm(ISS | {key: None})
    with pytest.raises(ValueError):
        tle_from_omm({k: v for k, v in ISS.items() if k != key})
