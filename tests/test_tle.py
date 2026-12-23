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
