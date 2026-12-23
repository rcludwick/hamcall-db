"""Two-line element (TLE) helpers.

A TLE describes one satellite's orbit as two lines of exactly 69 characters each. Tracking
programs usually want a third line in front, holding the satellite's name. Columns are
fixed: the catalogue number (the satellite's ID) is in columns 3-7 of both lines, the
epoch (the moment the orbit was measured) is in columns 19-32 of line 1, and the last
column of each line is a checksum.

The number column is only five characters wide. Numbers from 100000 up are written in
"Alpha-5": the first character becomes a letter, so 101391 is ``A1391``.
"""

from __future__ import annotations

import calendar
import re
import unicodedata
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

LINE_LENGTH = 69
# Most tracking programs allow 24 characters for the name line.
NAME_LENGTH = 24

# A stands for 10, B for 11 and so on. I and O are skipped: they look like 1 and 0.
_ALPHA_5 = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_NUMBER = re.compile(rf" *[0-9]+|[{_ALPHA_5}][0-9]{{4}}")
_EPOCH = re.compile(r"[0-9]{2}[ 0-9]{2}[0-9]\.[0-9]{8}")


def checksum_ok(line: str) -> bool:
    """Whether the line is 69 characters and its last digit matches the others.

    The checksum is the sum of all digits in the first 68 columns, counting each minus
    sign as 1, modulo 10.
    """
    if len(line) != LINE_LENGTH or line[-1] not in "0123456789":
        return False
    total = sum(int(c) if c in "0123456789" else c == "-" for c in line[:-1])
    return total % 10 == int(line[-1])


def epoch(line1: str) -> datetime:
    """The epoch of line 1 in UTC, or ValueError.

    It is written as a two-digit year and a day of the year with a fraction. By convention
    years 57-99 mean 1957-1999 (Sputnik flew in 1957) and the rest mean 2000 onwards.
    """
    field = line1[18:32]
    if not _EPOCH.fullmatch(field):
        raise ValueError("bad epoch field")
    year = int(field[:2])
    year += 1900 if year >= 57 else 2000
    day = float(field[2:])
    if not 1 <= day < 366 + calendar.isleap(year):
        raise ValueError("epoch day out of range")
    return datetime(year, 1, 1, tzinfo=UTC) + timedelta(days=day - 1)


def catalog_number(line: str) -> int:
    """The catalogue number of either line, decoding Alpha-5, or ValueError."""
    field = line[2:7]
    if len(field) != 5 or not _NUMBER.fullmatch(field):
        raise ValueError("bad catalogue number")
    if field[0] in _ALPHA_5:
        return (10 + _ALPHA_5.index(field[0])) * 10000 + int(field[1:])
    return int(field)


def pair_catalog_number(line1: object, line2: object) -> int:
    """Check a whole element set and return its catalogue number, or ValueError.

    The arguments are untrusted, so they may not even be strings. Only printable ASCII is
    let through, which also means neither line can hold a line break.
    """
    for first, line in (("1 ", line1), ("2 ", line2)):
        if not isinstance(line, str) or not (line.isascii() and line.isprintable()):
            raise ValueError("element line is not printable ASCII text")
        if not line.startswith(first) or not checksum_ok(line):
            raise ValueError("element line has the wrong start, length or checksum")
    epoch(line1)
    number = catalog_number(line1)
    if number < 1 or catalog_number(line2) != number:
        raise ValueError("element lines do not share a catalogue number")
    return number


def text_name(name: str) -> str:
    """``name`` as a name line: one line of at most 24 ASCII characters.

    Accented letters lose their accents. The result may be empty, for example for a name
    written entirely in another script.
    """
    text = unicodedata.normalize("NFKD", name)
    text = "".join(
        " " if c.isspace() or unicodedata.category(c) == "Cc" else c for c in text
    ).encode("ascii", errors="ignore")
    return " ".join(text.decode("ascii").split())[:NAME_LENGTH].rstrip()


def three_line_text(entries: Iterable[tuple[int, str, str, str]]) -> str:
    """The three-line text for ``(number, name, line1, line2)`` entries, sorted by number.

    The lines must already have passed `pair_catalog_number`. A name with nothing left
    after `text_name` is replaced by the number.
    """
    return "".join(
        f"{text_name(name) or number}\n{line1}\n{line2}\n"
        for number, name, line1, line2 in sorted(entries)
    )
