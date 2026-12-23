"""Build ``echolink.json``, the EchoLink directory of repeaters, links and conferences.

    uv run hamcall-db-echolink --out docs/site/api/v1

EchoLink publishes one page of the stations logged on right now. Each run merges that
page into the published file, so the file remembers stations that are off tonight and
drops one not seen for ``KEEP_DAYS``.

Privacy: the page also lists users, who are people at a computer. Their rows are only
counted (to tell a whole page from a cut one), never read into a `Station`, and the page
is held in memory so their rows are never written to disk. The connection status a busy
station shows in place of its location ("In Conference ...") is not published either.

Failure policy: a failed download, a page that is cut off or has changed shape, fewer than
``MIN_STATIONS`` parsed stations, or fewer than ``MIN_BY_TYPE`` of any one type all leave the
existing file untouched and exit 1.
"""

from __future__ import annotations

import html
import http.client
import json
import os
import re
import tempfile
import unicodedata
import urllib.request
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db.address_guard import location_has_street_address
from hamcall_db.reflectors import (
    API_VERSION,
    CLIENT_REFRESH_DAYS,
    MIXED_LICENSE_URL,
    SCHEMA_VERSION,
    redact_emails,
)

ECHOLINK_URL = "https://www.echolink.org/logins.jsp"
ECHOLINK_FILE = "echolink.json"
DOWNLOAD_TIMEOUT = 60
# The page is under 1 MB; anything far past that is not the page.
MAX_PAGE_BYTES = 4_000_000
# Real cells are a few dozen characters. A longer one is not a row, and the address guard
# slows down with the square of the length.
MAX_CELL = 100
# The page lists about 5,800 repeaters, links and conferences.
MIN_STATIONS = 3000
# About 2,700 repeaters, 2,800 links and 230 conferences are on. A type far below that
# means its section is empty or its rows have changed shape.
MIN_BY_TYPE = {"repeater": 1000, "link": 1000, "conference": 100}
# A station not seen for this many days is dropped.
KEEP_DAYS = 90
# `last_seen` moves only when this old, so the file doesn't change on every row nightly.
LAST_SEEN_DAYS = 7

_USER_AGENT = "hamcall-db/0 (+https://github.com/rcludwick/hamcall-db)"

ECHOLINK_ATTRIBUTION = "EchoLink station list from EchoLink (https://www.echolink.org/)."
ECHOLINK_RIGHTS = (
    "A factual listing of repeaters, links and conferences seen on EchoLink's public "
    "Current Logins page, whose publisher states no licence. No rights are granted beyond "
    "those the upstream provides."
)
ECHOLINK_MODIFICATIONS = (
    "Users are left out. Connection counts, connection status and online status removed; "
    "locations that look like street addresses removed; email addresses removed. Sightings "
    "are merged over time: first_seen and last_seen are added, last_seen is accurate to a "
    "week, and a station not seen for 90 days is dropped."
)

# Page section anchor -> published type. The "user" section has no entry on purpose.
_PUBLISHED = {"rpt": "repeater", "conf": "conference", "link": "link"}
_SECTIONS = (*_PUBLISHED, "user")
_CALL_SHAPES = {
    "repeater": re.compile(r"[A-Z0-9/]{1,15}-R"),
    "link": re.compile(r"[A-Z0-9/]{1,15}-L"),
    "conference": re.compile(r"\*[^*@]{1,30}\*"),
}
_NODE = re.compile(r"[0-9]{1,9}")

_ANCHOR = re.compile(r'<a name="(\w+)">')
_HEADING_COUNT = re.compile(r"<h2>[^<]*\((\d{1,7})\)\s*</h2>")
_TABLE = re.compile(r"<table\b[^>]*>(.*?)</table>", re.DOTALL)
_TABLE_ROW = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.DOTALL)
# Exactly five cells of plain text. The server escapes "<" and ">" inside a cell.
_CELLS = re.compile(r"\s*" + r"<td\b[^>]*>([^<]*)</td>\s*" * 5)

# The connection count at the end of a location: "[0/20]" or "(13)", often cut short by
# the server's field width ("[0/50", "[0/", "[").
_CONNECTION_COUNT = re.compile(r"\s*(?:\[\s*\d*\s*(?:/\s*\d*)?\s*\]?|\(\s*\d*\s*\)?)\s*$")
# A busy station's location is replaced by who it is connected to ("In Conference *X*",
# "Connected to X"). That is live status and can name a user or an IP address. The first
# letter of "In" arrives in odd forms ("Ýn"), so any letter is accepted there.
_STATUS = re.compile(r"\s*(?:\wn ?conf|connected to\b)", re.IGNORECASE)

# Tags and punctuation in front of a location ("[Svx] ", "*NET* ", "- "). They would hide a
# house number or a status from checks that expect it first.
_LEADING_TAGS = re.compile(r"(?:\[[^\[\]]*\]|\([^()]*\)|\{[^{}]*\}|<[^<>]*>|\*[^*]*\*|[\W_])*")

# Test seam: patched to avoid the network. None means urllib.
FETCHER: Callable[[str], bytes] | None = None

app = typer.Typer(add_completion=False, help="Write the EchoLink directory (echolink.json).")


@dataclass(frozen=True)
class Station:
    """One repeater, link or conference. Dates are None until merged."""

    node: str
    callsign: str
    type: str
    location: str | None
    first_seen: date | None = None
    last_seen: date | None = None
    # The page showed connection status instead of a location.
    busy: bool = False


def _plain(value: str) -> str:
    """Unescape entities; turn control, format and space runs into one space."""
    text = html.unescape(value)
    text = "".join(
        " " if c == "\ufffd" or unicodedata.category(c) in ("Cc", "Cf", "Cs") else c for c in text
    )
    return " ".join(text.split())


def _untagged(text: str) -> str:
    """``text`` without the tags at the start of it and of each comma-separated part."""
    parts = text[_LEADING_TAGS.match(text).end() :].split(",")
    return ", ".join(part[_LEADING_TAGS.match(part).end() :] for part in parts)


def _is_status(text: str) -> bool:
    return any(_STATUS.match(form) for form in (text, _untagged(text)))


def _clean_location(value: str | None, report: dict[str, int]) -> str | None:
    """Apply every location guard. Cleaning an already clean value changes nothing."""
    text = value or ""
    stripped = text
    while (shorter := _CONNECTION_COUNT.sub("", stripped)) != stripped:
        stripped = shorter
    report["count_removed"] += stripped != text
    if _is_status(stripped):
        return None
    if any(location_has_street_address(form) for form in (stripped, _untagged(stripped))):
        report["address"] += 1
        return None
    redacted = redact_emails(stripped) or None
    report["email"] += bool(redacted) and redacted != stripped
    return redacted


def _sections(page: str) -> list[tuple[str, list[str]]]:
    """The data rows of each section, or ValueError unless the whole page is there."""
    if not page.rstrip().lower().endswith("</html>"):
        raise ValueError("page is cut off: no closing </html>")
    anchors = [m for m in _ANCHOR.finditer(page) if m.group(1) in _SECTIONS]
    if sorted(m.group(1) for m in anchors) != sorted(_SECTIONS):
        raise ValueError("page does not have each section marker exactly once")
    sections = []
    ends = [m.start() for m in anchors[1:]] + [len(page)]
    for anchor, end in zip(anchors, ends, strict=True):
        name = anchor.group(1)
        chunk = page[anchor.end() : end]
        # The searches below slow down with the square of the number of unclosed tags.
        if any(chunk.count(f"<{tag}") > chunk.count(f"</{tag}>") for tag in ("table", "tr")):
            raise ValueError(f"section {name} has an unclosed table or row")
        heading = _HEADING_COUNT.search(chunk)
        table = _TABLE.search(chunk)
        if heading is None or table is None:
            raise ValueError(f"section {name} has no heading count or no complete table")
        rows = [r for r in _TABLE_ROW.findall(table.group(1)) if "<th" not in r]
        if len(rows) != int(heading.group(1)):
            raise ValueError(
                f"section {name} has {len(rows)} rows, its heading says {heading.group(1)}"
            )
        sections.append((name, rows))
    return sections


def _preference(station: Station) -> tuple[bool, bool, str, str]:
    """Which of two rows for one node wins, whatever order the page lists them in."""
    return (station.busy, station.location is None, station.callsign, station.location or "")


def parse_logins_report(page: str) -> tuple[list[Station], dict[str, int]]:
    """Publishable stations in node order, plus a count of what each guard did."""
    report = dict.fromkeys(
        (
            "malformed",
            "callsign",
            "node",
            "duplicate",
            "count_removed",
            "status",
            "address",
            "email",
        ),
        0,
    )
    stations: dict[str, Station] = {}
    for name, rows in _sections(page):
        kind = _PUBLISHED.get(name)
        if kind is None:  # users: never read
            continue
        for row in rows:
            cells = _CELLS.fullmatch(row)
            if cells is None:
                report["malformed"] += 1
                continue
            values = [_plain(cell) for cell in cells.groups()]
            if max(map(len, values)) > MAX_CELL:
                report["malformed"] += 1
                continue
            callsign, location, _status, _time, node = values
            if not _CALL_SHAPES[kind].fullmatch(callsign):
                report["callsign"] += 1
                continue
            if not _NODE.fullmatch(node):
                report["node"] += 1
                continue
            busy = _is_status(location)
            report["status"] += busy
            station = Station(
                str(int(node)),
                callsign,
                kind,
                None if busy else _clean_location(location, report),
                busy=busy,
            )
            other = stations.get(station.node)
            if other is not None:
                report["duplicate"] += 1
                station = min(other, station, key=_preference)
            stations[station.node] = station
    return sorted(stations.values(), key=lambda s: int(s.node)), report


def parse_logins(page: str) -> list[Station]:
    """Stations from `parse_logins_report`, without the report."""
    return parse_logins_report(page)[0]


def merge_stations(
    previous: Sequence[Station], current: Sequence[Station], *, today: date
) -> list[Station]:
    """Fold tonight's sightings into the published rows."""
    unused = dict.fromkeys(("count_removed", "address", "email"), 0)
    known = {s.node: s for s in previous}
    merged: dict[str, Station] = {}
    for station in current:
        old = known.get(station.node)
        if old is None or old.callsign != station.callsign or old.last_seen is None:
            merged[station.node] = replace(station, first_seen=today, last_seen=today, busy=False)
            continue
        stale = (today - old.last_seen).days >= LAST_SEEN_DAYS
        location = _clean_location(old.location, unused) if station.busy else station.location
        merged[station.node] = replace(
            station,
            location=location,
            first_seen=old.first_seen,
            last_seen=today if stale else old.last_seen,
            busy=False,
        )
    for node, old in known.items():
        if node in merged or old.last_seen is None or (today - old.last_seen).days >= KEEP_DAYS:
            continue
        # Text already in the file meets today's guards before it is published again.
        merged[node] = replace(old, location=_clean_location(old.location, unused))
    return sorted(merged.values(), key=lambda s: int(s.node))


def _rows(stations: Sequence[Station]) -> list[dict[str, str | None]]:
    return [
        {
            "node": s.node,
            "callsign": s.callsign,
            "type": s.type,
            "location": s.location,
            "first_seen": s.first_seen.isoformat() if s.first_seen else None,
            "last_seen": s.last_seen.isoformat() if s.last_seen else None,
        }
        for s in stations
    ]


def echolink_document(
    stations: Sequence[Station],
    *,
    today: date,
    previous: Mapping[str, object] | None,
) -> dict[str, object]:
    """The echolink.json envelope. Dates are carried over when the rows are unchanged."""
    rows = _rows(stations)
    generated = fetched = today.isoformat()
    if previous is not None and previous.get("stations") == rows:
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
        "attribution": ECHOLINK_ATTRIBUTION,
        "license": "none-stated",
        "license_url": MIXED_LICENSE_URL,
        "rights": ECHOLINK_RIGHTS,
        "modifications": ECHOLINK_MODIFICATIONS,
        "sources": [{"name": "echolink", "url": ECHOLINK_URL, "fetched": fetched}],
        "stations": rows,
    }


def _previous_stations(document: Mapping[str, object]) -> list[Station]:
    """The published rows as Stations. A row that isn't a valid published row is left out."""
    stations = []
    for row in document["stations"]:
        try:
            location = row["location"]
            if location is not None and not isinstance(location, str):
                continue
            if location is not None and len(location) > MAX_CELL:
                location = None
            station = Station(
                node=row["node"],
                callsign=row["callsign"],
                type=row["type"],
                location=location,  # already plain text
                first_seen=date.fromisoformat(row["first_seen"]),
                last_seen=date.fromisoformat(row["last_seen"]),
            )
            if _NODE.fullmatch(station.node) and _CALL_SHAPES[station.type].fullmatch(
                station.callsign
            ):
                stations.append(station)
        except KeyError, TypeError, ValueError:
            continue
    return stations


def _load_previous(path: Path) -> dict[str, object] | None:
    """The published file, None if there is none, ValueError if it can't be read.

    The file is the only record of `first_seen`, so a damaged one is not overwritten.
    """
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(payload, dict) or not isinstance(payload.get("stations"), list):
        raise ValueError("no stations list")
    return payload


def _write_atomically(path: Path, document: Mapping[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            handle.write(json.dumps(document, indent=2, sort_keys=True) + "\n")
            handle.close()
            temporary.chmod(0o644)
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def _urllib_fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT) as response:  # noqa: S310
        return response.read(MAX_PAGE_BYTES)


@app.command()
def build(
    out: Annotated[Path, typer.Option(help="Directory to write echolink.json into.")] = Path(
        "docs/site/api/v1"
    ),
    today: Annotated[str | None, typer.Option(help="Override today's date (YYYY-MM-DD).")] = None,
) -> None:
    day = date.fromisoformat(today) if today else date.today()
    path = out / ECHOLINK_FILE

    try:
        previous = _load_previous(path)
        # HTTPException covers a chunked reply that stops early.
        page = (FETCHER or _urllib_fetch)(ECHOLINK_URL).decode("utf-8", errors="replace")
        current, report = parse_logins_report(page)
    except (OSError, http.client.HTTPException, ValueError) as exc:
        typer.echo(f"EchoLink failed, keeping {path}: {exc}", err=True)
        raise typer.Exit(1) from exc

    counts = ", ".join(f"{k}={v}" for k, v in report.items())
    typer.echo(f"EchoLink: {len(current)} stations on now; {counts}")
    if len(current) < MIN_STATIONS:
        typer.echo(
            f"EchoLink parsed only {len(current)} stations (< {MIN_STATIONS}); keeping {path}",
            err=True,
        )
        raise typer.Exit(1)
    kinds = Counter(station.type for station in current)
    short = [f"{kinds[k]} {k} (< {floor})" for k, floor in MIN_BY_TYPE.items() if kinds[k] < floor]
    if short:
        typer.echo(f"EchoLink parsed only {', '.join(short)}; keeping {path}", err=True)
        raise typer.Exit(1)

    old = _previous_stations(previous) if previous else []
    merged = merge_stations(old, current, today=day)
    _write_atomically(path, echolink_document(merged, today=day, previous=previous))
    typer.echo(f"EchoLink: {len(merged)} stations published")


def main() -> None:
    app()


if __name__ == "__main__":
    main()
