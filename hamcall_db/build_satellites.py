"""Build ``satellites/``: amateur and other satellites with their frequencies and elements.

    uv run hamcall-db-satellites --out docs/site/api/v1

The source is the SatNOGS database. Each run makes three requests (satellites,
transmitters, elements) and writes three files into ``<out>/satellites/``:

``satellites.json``
    One entry per satellite with its transmitters. It holds no element epoch, so it only
    changes when the facts do.
``amateur.txt``, ``all.txt``
    Elements as three-line text for tracking programs (see :mod:`hamcall_db.tle`).
    ``all.txt`` includes the amateur ones.

A satellite is included when SatNOGS says it is in orbit, has at least one transmitter
marked active with a downlink frequency, and has elements at most ``MAX_AGE_DAYS`` old.
Every transmitter listed for it is one of those active ones.

SatNOGS labels many amateur transmitters' service ``Unknown`` (SO-50's and the ISS APRS
digipeater's, for example). Each transmitter therefore gets its own ``amateur`` flag, worked
out by `_amateur_uplink` and `_is_amateur`; ``service`` is published as SatNOGS wrote it.

LICENSING: SatNOGS data is CC BY-SA 4.0 (see ``LICENSE-CC-BY-SA``). Share-alike means these
files carry that licence and stay in their own folder; nothing else is merged into them.
The text files may hold only element text, so ``satellites.json`` states it for all three.

Failure policy: the three files are replaced together or not at all. A failed or oversized
download, fewer than ``MIN_AMATEUR`` amateur or ``MIN_TOTAL`` total satellites, or a drop
of more than a third in either count all leave the previous set alone and exit 1. One bad
row in a download is skipped and counted.
"""

from __future__ import annotations

import http.client
import json
import math
import os
import re
import tempfile
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db.build_reflectors import SHRINK_GUARD
from hamcall_db.reflectors import API_VERSION, SCHEMA_VERSION, redact_emails
from hamcall_db.tle import epoch, pair_catalog_number, three_line_text

API_URL = "https://db.satnogs.org/api/{}/?format=json"
SOURCE_URL = "https://db.satnogs.org/"
FOLDER = "satellites"
JSON_FILE = "satellites.json"
AMATEUR_FILE = "amateur.txt"
ALL_FILE = "all.txt"

DOWNLOAD_TIMEOUT = 180
# The largest reply (transmitters) is about 4 MB.
MAX_BYTES = 20_000_000
# The real lists have about 170 amateur and 1,400 total satellites.
MIN_AMATEUR = 100
MIN_TOTAL = 800
MAX_AGE_DAYS = 30
# An epoch this far ahead of today is wrong, and would otherwise never go stale.
MAX_AHEAD_DAYS = 2
# 300 GHz is the top of the radio spectrum.
MAX_HZ = 300_000_000_000
MAX_BAUD = 10_000_000_000
# Caps on upstream text, comfortably above the longest real values.
MAX_NAME = 100
MAX_NAMES = 20
MAX_WORD = 50  # service, type, mode
MAX_DESCRIPTION = 500
# Raw text is cut to this many times its limit before it is cleaned, because searching it
# for email addresses slows with the square of its length.
RAW_TEXT_FACTOR = 4
# The amateur-satellite allocations in hertz, both ends included. A transmitter of unknown
# service can only be counted as amateur if its frequencies fall inside these. Left out on
# purpose: 3400-3410 MHz, which is not allocated in every region, and 47 GHz and up.
AMATEUR_SATELLITE_BANDS = (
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
)
# Elements change daily, unlike the directories elsewhere in the API.
CLIENT_REFRESH_DAYS = 1

_USER_AGENT = "hamcall-db/0 (+https://github.com/rcludwick/hamcall-db)"

ATTRIBUTION = (
    "Satellite data from the SatNOGS database (https://db.satnogs.org/), Libre Space Foundation."
)
LICENSE = "CC BY-SA 4.0"
LICENSE_URL = "https://creativecommons.org/licenses/by-sa/4.0/"
RIGHTS = (
    "satellites.json, amateur.txt and all.txt are licensed CC BY-SA 4.0. Share adaptations "
    "under the same licence and credit the SatNOGS database (Libre Space Foundation)."
)
MODIFICATIONS = (
    "Only satellites in orbit with an active downlink and elements at most 30 days old, and "
    "only their active transmitters. Each transmitter has an added amateur flag: the amateur "
    "service, or an unknown service with no frequency violation, a downlink in an "
    "amateur-satellite band and either an uplink in one or IARU coordination. Uplinks "
    "removed unless the transmitter is amateur and, for an unknown service, the uplink is in "
    "such a band; fields reformatted; email addresses removed. Elements are unchanged."
)

_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_REPORT_KEYS = (
    "bad_satellite",
    "not_in_orbit",
    "no_active_downlink",
    "no_elements",
    "stale_elements",
    "future_elements",
    "shared_number",
    "bad_transmitter",
    "inactive_transmitter",
    "no_downlink_transmitter",
    "unlisted_transmitters",
    "bad_elements",
    "duplicate_elements",
    "unlisted_elements",
    "truncated",
    "temporary_number",
)

# Test seam: patched to avoid the network. None means urllib.
FETCHER: Callable[[str], bytes] | None = None

app = typer.Typer(add_completion=False, help="Write the satellite files (satellites/).")


@dataclass(frozen=True)
class Satellite:
    """One selected satellite: its ``satellites.json`` row and its two element lines."""

    row: dict[str, object]
    line1: str
    line2: str


@dataclass(frozen=True)
class _Elements:
    number: int
    epoch: datetime
    line1: str
    line2: str


def _cut(value: str, limit: int) -> str:
    """``value`` cut to about ``limit`` characters, without leaving part of a word.

    The word the cut lands in is dropped whole, so half an email address can't be left
    behind where the pattern would no longer recognise it.
    """
    if len(value) <= limit:
        return value
    end = limit + 1
    while end and value[end - 1] not in " ," and value[end - 1].isprintable():
        end -= 1
    return value[:end]


def _text(value: object, limit: int, report: dict[str, int]) -> str:
    """Untrusted text as one clean line of at most ``limit`` characters, or ValueError."""
    if not isinstance(value, str):
        raise ValueError("not text")
    head = _cut(value, limit * RAW_TEXT_FACTOR)
    # Control, format and other unprintable characters (line breaks included) become spaces.
    text = " ".join("".join(c if c.isprintable() else " " for c in head).split())
    text = redact_emails(text) or ""
    report["truncated"] += len(head) < len(value) or len(text) > limit
    return text[:limit].rstrip()


def _hertz(value: object) -> int | None:
    """A frequency in whole hertz, None if absent, or ValueError."""
    if value is None:
        return None
    # `type` rather than isinstance, so that True and False are refused.
    if type(value) not in (int, float) or not 0 < value <= MAX_HZ or value != int(value):
        raise ValueError("bad frequency")
    return int(value)


def _baud(value: object) -> int | float | None:
    if value is None:
        return None
    # NaN fails every comparison, so the range check refuses it.
    if type(value) not in (int, float) or not 0 <= value <= MAX_BAUD:
        raise ValueError("bad baud")
    return int(value) if value == math.floor(value) else value


def _flag(value: object) -> bool:
    if type(value) is not bool:
        raise ValueError("not a flag")
    return value


def _updated(value: object) -> str:
    if not isinstance(value, str) or not _DATE.fullmatch(value[:10]):
        raise ValueError("bad date")
    return date.fromisoformat(value[:10]).isoformat()


def _in_amateur_band(low: int | None, high: int | None) -> bool:
    """Whether ``low``, and ``high`` if there is one, are inside one amateur allocation."""
    return low is not None and any(
        start <= low <= end and (high is None or start <= high <= end)
        for start, end in AMATEUR_SATELLITE_BANDS
    )


def _amateur_uplink(raw: Mapping[str, object]) -> tuple[int | None, int | None]:
    """The uplink of an unknown-service transmitter if it is in an amateur band, else nulls.

    An unusable value is treated like one outside the bands: it isn't published either way,
    so it is no reason to drop the transmitter.
    """
    try:
        low, high = _hertz(raw.get("uplink_low")), _hertz(raw.get("uplink_high"))
    except ValueError:
        return None, None
    return (low, high) if _in_amateur_band(low, high) else (None, None)


def _is_amateur(raw: Mapping[str, object], downlink: tuple[int | None, int | None]) -> bool:
    """Whether a transmitter of unknown service is an amateur one all the same."""
    return (
        not raw.get("frequency_violation")
        and _in_amateur_band(*downlink)
        and (
            _amateur_uplink(raw)[0] is not None
            or raw.get("iaru_coordination") == "IARU Coordinated"
        )
    )


def _transmitter(raw: Mapping[str, object], report: dict[str, int]) -> dict[str, object]:
    """The published form of one transmitter, or ValueError."""
    service = _text(raw.get("service"), MAX_WORD, report)
    downlink = _hertz(raw.get("downlink_low")), _hertz(raw.get("downlink_high"))
    violation = _flag(raw.get("frequency_violation"))
    if service == "Amateur":
        amateur = True
        uplink = _hertz(raw.get("uplink_low")), _hertz(raw.get("uplink_high"))
    elif service == "Unknown" and _is_amateur(raw, downlink):
        amateur, uplink = True, _amateur_uplink(raw)
    else:
        amateur, uplink = False, (None, None)
    mode = raw.get("mode")
    return {
        "description": _text(raw.get("description"), MAX_DESCRIPTION, report),
        "service": service,
        "type": _text(raw.get("type"), MAX_WORD, report),
        "mode": None if mode is None else _text(mode, MAX_WORD, report),
        "baud": _baud(raw.get("baud")),
        "downlink_low": downlink[0],
        "downlink_high": downlink[1],
        # Uplinks are published for amateur transmitters only.
        "uplink_low": uplink[0],
        "uplink_high": uplink[1],
        "invert": _flag(raw.get("invert")),
        "frequency_violation": violation,
        "amateur": amateur,
        "unconfirmed": _flag(raw.get("unconfirmed")),
        "updated": _updated(raw.get("updated")),
    }


def _sat_id(raw: object) -> str | None:
    value = raw.get("sat_id") if isinstance(raw, Mapping) else None
    return value if isinstance(value, str) and value else None


def _elements_by_id(rows: Sequence[object], report: dict[str, int]) -> tuple[dict, set[str]]:
    """Valid elements by satellite, and the satellites that had a bad row."""
    found: dict[str, _Elements] = {}
    bad: set[str] = set()
    for raw in rows:
        sat_id = _sat_id(raw)
        try:
            if sat_id is None:
                raise ValueError("no satellite")
            line1, line2 = raw.get("tle1"), raw.get("tle2")
            number = pair_catalog_number(line1, line2)
            elements = _Elements(number, epoch(line1), line1, line2)
        except ValueError:
            report["bad_elements"] += 1
            bad.add(sat_id)
            continue
        report["duplicate_elements"] += sat_id in found
        if sat_id not in found or elements.epoch > found[sat_id].epoch:
            found[sat_id] = elements
    return found, bad


def select_satellites(
    satellites: Sequence[object],
    transmitters: Sequence[object],
    elements: Sequence[object],
    *,
    today: date,
    dropped: list[tuple[int, str]] | None = None,
) -> tuple[list[Satellite], dict[str, int]]:
    """Join the three downloads on ``sat_id``.

    Returns the satellites in catalogue number order and a count of everything left out.
    The number is the one in the element lines. SatNOGS gives some satellites a temporary
    number that differs from it, and using the lines' number keeps the files joinable.

    Where two satellites have one number only one is kept. The number and name of each
    other one is added to ``dropped``.
    """
    report = dict.fromkeys(_REPORT_KEYS, 0)
    listed = {sat_id for raw in satellites if (sat_id := _sat_id(raw))}

    downlinks: dict[str, list[dict[str, object]]] = {}
    for raw in transmitters:
        sat_id = _sat_id(raw)
        if sat_id is None or not isinstance(raw.get("status"), str):
            report["bad_transmitter"] += 1
            continue
        if raw["status"] != "active":
            report["inactive_transmitter"] += 1
            continue
        if raw.get("downlink_low") is None:
            report["no_downlink_transmitter"] += 1
            continue
        if sat_id not in listed:
            report["unlisted_transmitters"] += 1
            continue
        try:
            transmitter = _transmitter(raw, report)
        except ValueError:
            report["bad_transmitter"] += 1
            continue
        downlinks.setdefault(sat_id, []).append(transmitter)

    orbits, bad_orbits = _elements_by_id(elements, report)
    report["unlisted_elements"] = len(orbits.keys() - listed)

    # Catalogue number -> (how good a claim it has, satellite).
    chosen: dict[int, tuple[tuple[datetime, bool, bool, str], Satellite]] = {}
    seen: set[str] = set()
    for raw in satellites:
        sat_id = _sat_id(raw)
        if sat_id is None or sat_id in seen:
            report["bad_satellite"] += 1
            continue
        seen.add(sat_id)
        if raw.get("status") != "in orbit":
            report["not_in_orbit"] += 1
            continue
        if sat_id not in downlinks:
            report["no_active_downlink"] += 1
            continue
        orbit = orbits.get(sat_id)
        if orbit is None:
            # A bad row has been counted already.
            report["no_elements"] += sat_id not in bad_orbits
            continue
        age = (today - orbit.epoch.date()).days
        if age > MAX_AGE_DAYS:
            report["stale_elements"] += 1
            continue
        if age < -MAX_AHEAD_DAYS:
            report["future_elements"] += 1
            continue
        try:
            name = _text(raw.get("name"), MAX_NAME, report)
            if not name:
                raise ValueError("no name")
        except ValueError:
            report["bad_satellite"] += 1
            continue
        other = raw.get("names")
        other = other if isinstance(other, str) else ""
        head = _cut(other, MAX_NAMES * MAX_NAME)
        parts = [part for part in re.split(r"[\r\n,]+", head) if part.strip()]
        report["truncated"] += len(head) < len(other) or len(parts) > MAX_NAMES
        names = [_text(part, MAX_NAME, report) for part in parts[:MAX_NAMES]]
        rows = sorted(
            downlinks[sat_id],
            key=lambda t: (t["downlink_low"], json.dumps(t, sort_keys=True)),
        )
        satellite = Satellite(
            {
                "norad_id": orbit.number,
                "name": name,
                "names": [n for n in names if n],
                "amateur": any(t["amateur"] for t in rows),
                "transmitters": rows,
            },
            orbit.line1,
            orbit.line2,
        )
        # Fresher elements win, then the satellite whose own number this is, then an
        # amateur one. The sat_id only makes the choice repeatable.
        owns = raw.get("norad_cat_id") == orbit.number
        claim = (orbit.epoch, owns, satellite.row["amateur"], sat_id)
        rival = chosen.get(orbit.number)
        if rival is not None:
            report["shared_number"] += 1
            loser = satellite if claim < rival[0] else rival[1]
            if dropped is not None:
                dropped.append((orbit.number, loser.row["name"]))
            if loser is satellite:
                continue
        chosen[orbit.number] = (claim, satellite)

    report["temporary_number"] = sum(not claim[1] for claim, _ in chosen.values())
    return [chosen[number][1] for number in sorted(chosen)], report


def satellites_document(
    rows: Sequence[Mapping[str, object]],
    *,
    today: date,
    previous: Mapping[str, object] | None,
) -> dict[str, object]:
    """The satellites.json envelope. Dates are carried over when the rows are unchanged."""
    generated = fetched = today.isoformat()
    if previous is not None and previous.get("satellites") == rows:
        prev_gen = previous.get("generated")
        prev_sources = previous.get("sources")
        if isinstance(prev_gen, str):
            generated = prev_gen
        if isinstance(prev_sources, list) and prev_sources and isinstance(prev_sources[0], dict):
            prev_fetched = prev_sources[0].get("fetched")
            if isinstance(prev_fetched, str):
                fetched = prev_fetched
    return {
        "api_version": API_VERSION,
        "schema_version": SCHEMA_VERSION,
        "generated": generated,
        "client_refresh_days": CLIENT_REFRESH_DAYS,
        "count": len(rows),
        "amateur_count": sum(bool(row["amateur"]) for row in rows),
        "attribution": ATTRIBUTION,
        "license": LICENSE,
        "license_url": LICENSE_URL,
        "rights": RIGHTS,
        "modifications": MODIFICATIONS,
        "element_files": [AMATEUR_FILE, ALL_FILE],
        "sources": [{"name": "satnogs", "url": SOURCE_URL, "fetched": fetched}],
        "satellites": list(rows),
    }


def _load_previous(path: Path) -> dict[str, object] | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return None
    return payload if isinstance(payload, dict) else None


def _read(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _replace_together(folder: Path, contents: Mapping[str, bytes]) -> None:
    """Replace the files that differ, all of them or none.

    Everything is first written to a staging folder, so a full disk is found before any
    published file is touched. The files being replaced are kept there too, and put back
    if a later rename fails. (A power cut between two renames is the one gap left.)
    """
    changed = [name for name, data in contents.items() if _read(folder / name) != data]
    if not changed:
        return
    folder.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix=".staging-") as staging:
        new, old = Path(staging, "new"), Path(staging, "old")
        new.mkdir()
        old.mkdir()
        for name in changed:
            (new / name).write_bytes(contents[name])
            (new / name).chmod(0o644)
            if (folder / name).exists():
                os.link(folder / name, old / name)
        done: list[str] = []
        try:
            for name in changed:
                os.replace(new / name, folder / name)
                done.append(name)
        except BaseException:
            for name in done:
                if (old / name).exists():
                    os.replace(old / name, folder / name)
                else:
                    (folder / name).unlink()
            raise


def _urllib_fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:  # noqa: S310
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError(f"reply is over {MAX_BYTES} bytes")
    return data


def _download(name: str) -> list[object]:
    rows = json.loads((FETCHER or _urllib_fetch)(API_URL.format(name)))
    if not isinstance(rows, list):
        raise ValueError(f"{name}: reply is not a list")
    return rows


@app.command()
def build(
    out: Annotated[
        Path, typer.Option(help="API directory; the files go in its satellites/ folder.")
    ] = Path("docs/site/api/v1"),
    today: Annotated[str | None, typer.Option(help="Override today's date (YYYY-MM-DD).")] = None,
) -> None:
    day = date.fromisoformat(today) if today else datetime.now(UTC).date()
    folder = out / FOLDER

    try:
        # One after the other, stopping at the first failure.
        downloads = [_download(name) for name in ("satellites", "transmitters", "tle")]
    # HTTPException covers a reply that stops early; RecursionError, absurdly nested JSON.
    except (OSError, http.client.HTTPException, ValueError, RecursionError) as exc:
        typer.echo(f"SatNOGS failed, keeping {folder}: {exc}", err=True)
        raise typer.Exit(1) from exc

    dropped: list[tuple[int, str]] = []
    selected, report = select_satellites(*downloads, today=day, dropped=dropped)
    rows = [s.row for s in selected]
    previous = _load_previous(folder / JSON_FILE)
    document = satellites_document(rows, today=day, previous=previous)
    total, amateur = document["count"], document["amateur_count"]
    counts = ", ".join(f"{k}={v}" for k, v in report.items())
    transmitters = sum(len(row["transmitters"]) for row in rows)
    typer.echo(f"Satellites: {total} ({amateur} amateur), {transmitters} transmitters; {counts}")
    for number, name in sorted(dropped):
        typer.echo(f"Shared number {number}: dropped {name}")

    for label, count, floor, key in (
        ("amateur", amateur, MIN_AMATEUR, "amateur_count"),
        ("total", total, MIN_TOTAL, "count"),
    ):
        if count < floor:
            typer.echo(f"Only {count} {label} satellites (< {floor}); keeping {folder}", err=True)
            raise typer.Exit(1)
        before = previous.get(key) if previous else None
        if isinstance(before, int) and count < before * SHRINK_GUARD:
            typer.echo(
                f"{label} satellites shrank from {before} to {count}; keeping {folder}", err=True
            )
            raise typer.Exit(1)

    entries = [(s.row["norad_id"], s.row["name"], s.line1, s.line2) for s in selected]
    amateurs = [e for e, s in zip(entries, selected, strict=True) if s.row["amateur"]]
    try:
        _replace_together(
            folder,
            {
                AMATEUR_FILE: three_line_text(amateurs).encode("ascii"),
                ALL_FILE: three_line_text(entries).encode("ascii"),
                JSON_FILE: (
                    json.dumps(document, indent=2, sort_keys=True, allow_nan=False) + "\n"
                ).encode("ascii"),
            },
        )
    except OSError as exc:
        typer.echo(f"Writing failed, keeping {folder}: {exc}", err=True)
        raise typer.Exit(1) from exc


def main() -> None:
    app()


if __name__ == "__main__":
    main()
