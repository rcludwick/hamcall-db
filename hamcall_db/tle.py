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
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

LINE_LENGTH = 69
# Most tracking programs allow 24 characters for the name line.
NAME_LENGTH = 24

# A stands for 10, B for 11 and so on. I and O are skipped: they look like 1 and 0.
_ALPHA_5 = "ABCDEFGHJKLMNPQRSTUVWXYZ"
_NUMBER = re.compile(rf" *[0-9]+|[{_ALPHA_5}][0-9]{{4}}")
_EPOCH = re.compile(r"[0-9]{2}[ 0-9]{2}[0-9]\.[0-9]{8}")
# The largest number Alpha-5 can hold, Z9999.
MAX_NUMBER = 339_999

# The shapes of the text values in an OMM row. NaN and infinity match none of them.
_DECIMAL = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?")
_INTEGER = re.compile(r"[0-9]{1,9}")
_DESIGNATOR = re.compile(r"([0-9]{4})-([0-9]{3})([A-Z]{1,3})")
_MOMENT = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z?")
_MAX_VALUE = 32
_DAY_MICROSECONDS = 86_400_000_000


def checksum_ok(line: str) -> bool:
    """Whether the line is 69 characters and its last digit matches the others.

    The checksum is the sum of all digits in the first 68 columns, counting each minus
    sign as 1, modulo 10.
    """
    if len(line) != LINE_LENGTH or line[-1] not in "0123456789":
        return False
    return _checksum(line[:-1]) == int(line[-1])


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


def alpha_5(number: int) -> str:
    """The five-character catalogue number column, or ValueError."""
    if not 1 <= number <= MAX_NUMBER:
        raise ValueError("catalogue number does not fit")
    if number < 100_000:
        return f"{number:05d}"
    first, rest = divmod(number, 10_000)
    return f"{_ALPHA_5[first - 10]}{rest:04d}"


def _value(row: Mapping[str, str], key: str, shape: re.Pattern[str]) -> re.Match[str]:
    value = row.get(key)
    if not isinstance(value, str) or len(value) > _MAX_VALUE:
        raise ValueError(f"{key} is missing or too long")
    match = shape.fullmatch(value)
    if match is None:
        raise ValueError(f"{key} is not in the expected form")
    return match


def _decimal(row: Mapping[str, str], key: str) -> Decimal:
    return Decimal(_value(row, key, _DECIMAL)[0])


def _integer(row: Mapping[str, str], key: str, highest: int) -> int:
    number = int(_value(row, key, _INTEGER)[0])
    if number > highest:
        raise ValueError(f"{key} is too large")
    return number


def _angle(row: Mapping[str, str], key: str) -> str:
    """An angle of 0 to 360 degrees. One that rounds to 360 is written as 0."""
    value = _decimal(row, key)
    if not 0 <= value <= 360:
        raise ValueError(f"{key} is out of range")
    # abs() removes the sign of a negative zero.
    return f"{abs(value.quantize(Decimal('0.0001')) % 360):8.4f}"


def _power_of_ten(row: Mapping[str, str], key: str) -> str:
    """The 8-column form of ``0.ddddd`` times a power of ten: ``-11606-4``."""
    value = _decimal(row, key)
    zero = " 00000-0"
    if not value:
        return zero
    exponent = value.adjusted() + 1
    if exponent > 9:
        raise ValueError(f"{key} is too large")
    # Below the smallest exponent the mantissa takes leading zeros instead.
    exponent = max(exponent, -9)
    mantissa = int(abs(value).scaleb(5 - exponent).to_integral_value())
    if mantissa == 100_000:
        mantissa, exponent = 10_000, exponent + 1
        if exponent > 9:
            raise ValueError(f"{key} is too large")
    if not mantissa:
        return zero
    sign = "-" if value < 0 else " "
    return f"{sign}{mantissa:05d}{'+' if exponent > 0 else '-'}{abs(exponent)}"


def _epoch_field(row: Mapping[str, str]) -> str:
    moment = datetime.fromisoformat(_value(row, "EPOCH", _MOMENT)[0].removesuffix("Z"))
    year = moment.year
    elapsed = (moment - datetime(year, 1, 1)) // timedelta(microseconds=1)
    day = (Decimal(elapsed) / _DAY_MICROSECONDS + 1).quantize(Decimal("0.00000001"))
    # Rounding can carry the last moment of a year into the next one.
    if day >= 366 + calendar.isleap(year):
        year, day = year + 1, Decimal("1.00000000")
    # Two digits only stand for 1957-2056 (see `epoch`).
    if not 1957 <= year <= 2056:
        raise ValueError("EPOCH year does not fit")
    return f"{year % 100:02d}{day:012.8f}"


def _designator(row: Mapping[str, str]) -> str:
    """The launch designator column, ``98067A`` for 1998-067A. It may be blank."""
    if row.get("OBJECT_ID") == "":
        return ""
    year, launch, piece = _value(row, "OBJECT_ID", _DESIGNATOR).groups()
    if not 1957 <= int(year) <= 2056:
        raise ValueError("OBJECT_ID year does not fit")
    return year[2:] + launch + piece


def tle_from_omm(row: Mapping[str, str]) -> tuple[str, str]:
    """The two element lines for one row of an OMM CSV file, or ValueError.

    OMM is the newer format for the same orbit values, with one named column for each. The
    values are untrusted text. One that is not a number, is out of range or does not fit its
    columns refuses the whole row.
    """
    number = alpha_5(_integer(row, "NORAD_CAT_ID", MAX_NUMBER))
    classification = row.get("CLASSIFICATION_TYPE", "U")
    if classification not in ("U", "C", "S"):
        raise ValueError("bad CLASSIFICATION_TYPE")
    ephemeris = row.get("EPHEMERIS_TYPE", "0")
    if not isinstance(ephemeris, str) or len(ephemeris) != 1 or ephemeris not in "0123456789":
        raise ValueError("bad EPHEMERIS_TYPE")

    derivative = _decimal(row, "MEAN_MOTION_DOT")
    if not -1 < derivative < 1:
        raise ValueError("MEAN_MOTION_DOT is out of range")
    derivative = derivative.quantize(Decimal("0.00000001"))
    if abs(derivative) >= 1:
        raise ValueError("MEAN_MOTION_DOT is out of range")
    # The column has a sign and no digit before the point.
    derivative_field = ("-" if derivative < 0 else " ") + f"{abs(derivative):.8f}"[1:]

    eccentricity = _decimal(row, "ECCENTRICITY")
    if not 0 <= eccentricity < 1:
        raise ValueError("ECCENTRICITY is out of range")
    eccentricity = abs(eccentricity.quantize(Decimal("0.0000001")))
    if eccentricity >= 1:
        raise ValueError("ECCENTRICITY is out of range")

    inclination = _decimal(row, "INCLINATION")
    if not 0 <= inclination <= 180:
        raise ValueError("INCLINATION is out of range")

    motion = _decimal(row, "MEAN_MOTION")
    if not 0 < motion < 100:
        raise ValueError("MEAN_MOTION is out of range")
    motion = motion.quantize(Decimal("0.00000001"))
    if not 0 < motion < 100:
        raise ValueError("MEAN_MOTION is out of range")

    line1 = (
        f"1 {number}{classification} {_designator(row):<8} {_epoch_field(row)} "
        f"{derivative_field} {_power_of_ten(row, 'MEAN_MOTION_DDOT')} "
        f"{_power_of_ten(row, 'BSTAR')} {ephemeris} "
        f"{_integer(row, 'ELEMENT_SET_NO', 9999):>4}"
    )
    line2 = (
        f"2 {number} {abs(inclination.quantize(Decimal('0.0001'))):8.4f} "
        f"{_angle(row, 'RA_OF_ASC_NODE')} {int(eccentricity.scaleb(7)):07d} "
        f"{_angle(row, 'ARG_OF_PERICENTER')} {_angle(row, 'MEAN_ANOMALY')} "
        f"{motion:11.8f}{_integer(row, 'REV_AT_EPOCH', 99_999):>5}"
    )
    return _with_checksum(line1), _with_checksum(line2)


def _checksum(body: str) -> int:
    return sum(int(c) if c in "0123456789" else c == "-" for c in body) % 10


def _with_checksum(body: str) -> str:
    if len(body) != LINE_LENGTH - 1:
        raise ValueError("element line has the wrong length")
    return f"{body}{_checksum(body)}"
