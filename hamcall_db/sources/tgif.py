"""TGIF Network's own DMR talkgroup list.

DVRef, where every other DMR network's talkgroups come from, has no TGIF network at
all: asked for ``/dmr/networks/tgif/talkgroups/`` it answers 404 "Dmr matching query
does not exist" (checked 2026-12-18). TGIF publishes the list itself, as a download
linked from https://tgif.network/talkgroups.php:

    https://api.tgif.network/dmr/talkgroups/json

It is one JSON array of ``{"id", "name", "website", "description"}`` objects, about
3,350 of them, with no token. ``id`` is the talkgroup number as a string, ``name`` is
HTML-escaped (``"Anytone 578 &amp; 878"``), and ``description`` is base64 free text,
which is not published here.

TGIF states no licence for the list. Its terms (https://tgif.network/terms-conditions.php)
govern using the network and the site, and say nothing about the published data, so it
falls under this project's policy for openly published data (see NOTICE): used with
attribution and labelled as having no stated licence.

One request a night, and it does not draw on DVRef's request budget, so TGIF is kept
out of the DVRef rotation and fetched on its own.
"""

from __future__ import annotations

import html
import json
import urllib.request
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from hamcall_db.reflectors import ROW_LICENSE_NONE_STATED, TalkgroupRecord
from hamcall_db.sources._daily_cache import Opener, fetch_cached

TGIF_SYSTEM = "tgif"
TGIF_TALKGROUPS_URL = "https://api.tgif.network/dmr/talkgroups/json"
TGIF_SOURCE_NAME = "TGIF Network"
TGIF_ATTRIBUTION = "Talkgroup list provided by TGIF Network — https://tgif.network/"
TGIF_LICENSE = ROW_LICENSE_NONE_STATED
TIMEOUT_SECONDS = 60.0


class TgifTalkgroupSource:
    """Download and parse TGIF's talkgroup list. Same shape as the DVRef one."""

    system = TGIF_SYSTEM
    url = TGIF_TALKGROUPS_URL
    attribution = TGIF_ATTRIBUTION
    license = TGIF_LICENSE
    cache_name = "talkgroups-tgif.json"

    def __init__(self, *, opener: Opener = urllib.request.urlopen) -> None:
        self.opener = opener

    def download(self, work_dir: Path) -> Path:
        """Fetch the list into ``work_dir`` at most once (a rerun reuses the copy)."""
        dest = work_dir / self.cache_name
        fetch_cached(
            self.url,
            dest,
            prior=None,
            opener=self.opener,
            timeout=TIMEOUT_SECONDS,
            headers={"Accept": "application/json"},
        )
        return dest

    def parse(self, path: Path, *, synced_at: str | None = None) -> Iterable[TalkgroupRecord]:
        """One record per numbered talkgroup; names unescaped and trimmed.

        Raises ``ValueError`` when the file is not the array this expects, so a changed
        format fails the fetch (and keeps last night's file) rather than publishing
        nothing.
        """
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, list):
            raise ValueError(
                f"TGIF talkgroups: expected a JSON array, got {type(payload).__name__}"
            )
        stamp = synced_at or date.today().isoformat()
        seen: set[int] = set()
        for row in payload:
            if not isinstance(row, dict):
                continue
            number = _number(row.get("id"))
            if number is None or number in seen:
                continue
            seen.add(number)
            name = row.get("name")
            name = html.unescape(name).strip() if isinstance(name, str) else ""
            yield TalkgroupRecord(
                system=self.system, tg=number, name=name or None, synced_at=stamp, source="tgif"
            )


def _number(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    text = value.strip() if isinstance(value, str) else ""
    if text.isascii() and text.isdecimal():
        number = int(text)
        return number if number > 0 else None
    return None
