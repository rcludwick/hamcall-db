"""Build ``satellites/starlink.txt``: elements for every active Starlink, from CelesTrak.

    uv run hamcall-db-starlink --out docs/site/api/v1

Each run makes one request and writes two files into ``<out>/satellites/``:

``starlink.txt``
    Elements as three-line text for tracking programs (see :mod:`hamcall_db.tle`).
``starlink.json``
    The date, count, attribution and terms. It has no satellite rows.

LICENSING: CelesTrak states no licence for this data. It is attributed, labelled
``none-stated``, and kept out of the CC BY-SA files that :mod:`hamcall_db.build_satellites`
writes in the same folder.

CELESTRAK'S RULES: software may ask once per update, and must stop on any answer but
HTTP 200. So there is one request, no retry and no redirect. Run it once a night, and don't
run it again just to check something.

Failure policy: the two files are replaced together or not at all. A failed, damaged or
oversized download, missing columns, fewer than ``MIN_SATELLITES`` satellites, or a drop of
more than a third all leave the previous files alone and exit 1. One bad row is skipped and
counted.
"""

from __future__ import annotations

import csv
import http.client
import io
import json
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db.build_reflectors import SHRINK_GUARD
from hamcall_db.publish import load_previous, replace_together
from hamcall_db.reflectors import API_VERSION, SCHEMA_VERSION, redact_emails
from hamcall_db.tle import epoch, pair_catalog_number, three_line_text, tle_from_omm

URL = "https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=csv"
SOURCE_URL = "https://celestrak.org/"
FOLDER = "satellites"
TEXT_FILE = "starlink.txt"
JSON_FILE = "starlink.json"

DOWNLOAD_TIMEOUT = 180
# The real list is about 2 MB unpacked.
MAX_BYTES = 10_000_000
MAX_UNPACKED_BYTES = 20_000_000
# The real list has about 11,000.
MIN_SATELLITES = 5000
MAX_RAW_NAME = 200
CLIENT_REFRESH_DAYS = 1

_USER_AGENT = "hamcall-db/0"
_COLUMNS = frozenset(
    "OBJECT_NAME OBJECT_ID EPOCH MEAN_MOTION ECCENTRICITY INCLINATION RA_OF_ASC_NODE "
    "ARG_OF_PERICENTER MEAN_ANOMALY NORAD_CAT_ID ELEMENT_SET_NO REV_AT_EPOCH BSTAR "
    "MEAN_MOTION_DOT MEAN_MOTION_DDOT".split()
)

ATTRIBUTION = "Starlink orbital elements from CelesTrak (https://celestrak.org/)."
LICENSE = "none-stated"
RIGHTS = "CelesTrak states no licence for this data. Credit CelesTrak when you use it."
MODIFICATIONS = (
    "Converted from CelesTrak's CSV to three-line element text, sorted by catalogue number, "
    "one entry per number; email addresses removed from names. Numbers from 100000 up are "
    "written in Alpha-5."
)

# Test seam: patched to avoid the network. None means urllib.
FETCHER: Callable[[str], bytes] | None = None

app = typer.Typer(add_completion=False, help="Write the Starlink files (satellites/).")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: object) -> None:
        """Following a redirect would be a second request. None makes it an HTTPError."""


def _decompress(data: bytes, encoding: str) -> bytes:
    """The reply body unpacked, never holding more than the cap, or ValueError."""
    if encoding == "identity":
        unpacked = data
    elif encoding == "gzip":
        stream = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
        unpacked = stream.decompress(data, MAX_UNPACKED_BYTES + 1)
        if len(unpacked) <= MAX_UNPACKED_BYTES and not stream.eof:
            raise ValueError("gzip reply is cut short")
        if stream.unused_data:
            raise ValueError("reply has more data after the gzip stream")
    else:
        raise ValueError("reply has an encoding we did not ask for")
    if len(unpacked) > MAX_UNPACKED_BYTES:
        raise ValueError(f"reply unpacks to over {MAX_UNPACKED_BYTES} bytes")
    return unpacked


def _urllib_fetch(url: str) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept-Encoding": "gzip"}
    )
    opener = urllib.request.build_opener(_NoRedirects)
    with opener.open(request, timeout=DOWNLOAD_TIMEOUT) as response:
        if response.status != 200:
            raise ValueError(f"HTTP {response.status}")
        data = response.read(MAX_BYTES + 1)
        length = response.headers.get("Content-Length")
        encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
    if len(data) > MAX_BYTES:
        raise ValueError(f"reply is over {MAX_BYTES} bytes")
    # read() with a size returns a short body without complaint.
    if length is not None and len(data) < int(length):
        raise ValueError("reply is cut short")
    return _decompress(data, encoding)


def parse_elements(data: bytes) -> tuple[list[tuple[int, str, str, str]], dict[str, int]]:
    """``(number, name, line1, line2)`` for each satellite in the CSV, and what was left out.

    Raises ValueError or csv.Error when the reply as a whole is not the expected CSV: the
    columns are missing, the last line has no line break (a cut reply), or a field holds a
    line break (a stray quote has swallowed rows). Where a number appears twice, the entry
    with the fresher epoch is kept. Email addresses are removed from names.
    """
    if not data.endswith(b"\n"):
        raise ValueError("reply is cut short: its last line has no line break")
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig"), newline=""), restval=None)
    if not _COLUMNS <= set(reader.fieldnames or ()):
        raise ValueError("reply does not have the expected columns")
    report = {"bad_row": 0, "duplicate_number": 0}
    chosen: dict[int, tuple[datetime, str, str, str]] = {}
    for row in reader:
        # Surplus values come as a list under None.
        values = [v for v in (*row.values(), *(row.get(None) or ())) if isinstance(v, str)]
        if any("\n" in value or "\r" in value for value in values):
            raise ValueError("reply is damaged: a field holds a line break")
        try:
            # DictReader files surplus values under None: the columns have slipped.
            if None in row or row["OBJECT_NAME"] is None:
                raise ValueError("wrong number of columns")
            line1, line2 = tle_from_omm(row)
            number = pair_catalog_number(line1, line2)
        except ValueError:
            report["bad_row"] += 1
            continue
        # Cut first: the search slows with the square of the length, and only the first
        # 24 characters of a name are published.
        name = redact_emails(row["OBJECT_NAME"][:MAX_RAW_NAME]) or ""
        entry = (epoch(line1), line1, line2, name)
        if number in chosen:
            report["duplicate_number"] += 1
            if entry < chosen[number]:
                continue
        chosen[number] = entry
    entries = [(n, name, line1, line2) for n, (_, line1, line2, name) in chosen.items()]
    return entries, report


def starlink_document(
    count: int, *, today: date, previous: Mapping[str, object] | None, unchanged: bool
) -> dict[str, object]:
    """The starlink.json envelope. Dates are carried over when the elements are unchanged."""
    generated = fetched = today.isoformat()
    if unchanged and previous is not None and previous.get("count") == count:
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
        "count": count,
        "attribution": ATTRIBUTION,
        "license": LICENSE,
        "rights": RIGHTS,
        "modifications": MODIFICATIONS,
        "url": f"{FOLDER}/{TEXT_FILE}",
        "sources": [{"name": "celestrak", "url": SOURCE_URL, "fetched": fetched}],
    }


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
        entries, report = parse_elements((FETCHER or _urllib_fetch)(URL))
    except urllib.error.HTTPError as exc:
        typer.echo(f"CelesTrak answered HTTP {exc.code}, keeping {folder}", err=True)
        raise typer.Exit(1) from exc
    # HTTPException covers a reply that stops early; zlib.error, damaged gzip.
    except (OSError, http.client.HTTPException, ValueError, csv.Error, zlib.error) as exc:
        typer.echo(f"CelesTrak failed, keeping {folder}: {type(exc).__name__}: {exc}", err=True)
        raise typer.Exit(1) from exc

    count = len(entries)
    counts = ", ".join(f"{k}={v}" for k, v in report.items())
    typer.echo(f"Starlink: {count} satellites; {counts}")
    previous = load_previous(folder / JSON_FILE)
    before = previous.get("count") if previous else None
    if count < MIN_SATELLITES:
        typer.echo(f"Only {count} satellites (< {MIN_SATELLITES}); keeping {folder}", err=True)
        raise typer.Exit(1)
    if isinstance(before, int) and count < before * SHRINK_GUARD:
        typer.echo(f"Starlink shrank from {before} to {count}; keeping {folder}", err=True)
        raise typer.Exit(1)

    text = three_line_text(entries).encode("ascii")
    try:
        old = folder / TEXT_FILE
        unchanged = old.exists() and old.read_bytes() == text
        document = starlink_document(count, today=day, previous=previous, unchanged=unchanged)
        replace_together(
            folder,
            {
                TEXT_FILE: text,
                JSON_FILE: (json.dumps(document, indent=2, sort_keys=True) + "\n").encode("ascii"),
            },
        )
    except OSError as exc:
        typer.echo(f"Writing failed, keeping {folder}: {exc}", err=True)
        raise typer.Exit(1) from exc


def main() -> None:
    app()


if __name__ == "__main__":
    main()
