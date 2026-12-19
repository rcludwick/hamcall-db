"""Shared base for the networks that publish their own DMR talkgroup list.

DVRef covers most DMR networks' talkgroups, and TGIF has its own source
(``tgif.py``). Five more networks publish a list on their own site, each in its own
shape (an HTML page, or a JSON file). Each subclass, one module per network, says
where its list lives and how to pull ``(id, name)`` pairs out of it; this base does the
rest the same way for all of them: download once a night, keep positive whole-number
ids, keep the first of a repeated id, unescape and tidy the names, and refuse a page
that has too few rows (a changed page layout) so the build keeps last night's file
instead of publishing a hollow one.
"""

from __future__ import annotations

import html
import json
import re
import urllib.request
from collections.abc import Iterable
from datetime import date
from pathlib import Path

from hamcall_db.reflectors import ROW_LICENSE_NONE_STATED, TalkgroupRecord
from hamcall_db.sources._daily_cache import Opener, fetch_cached

TIMEOUT_SECONDS = 60.0


class NetworkTalkgroupSource:
    """Download and parse one network's own talkgroup list."""

    key: str
    url: str
    source_name: str
    attribution: str
    license = ROW_LICENSE_NONE_STATED
    cache_name: str
    systems: tuple[str, ...]
    min_rows: int
    accept = "text/html"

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
            headers={"Accept": self.accept},
        )
        return dest

    def entries(self, path: Path) -> Iterable[tuple[object, object]]:
        """Raw ``(id, name)`` pairs from the downloaded file. Subclasses define this."""
        raise NotImplementedError

    def parse(
        self, path: Path, *, system: str, synced_at: str | None = None
    ) -> list[TalkgroupRecord]:
        """One record per numbered talkgroup, for the network ``system``.

        Raises ``ValueError`` when the file is not the shape this expects, or holds
        fewer than ``min_rows`` talkgroups.
        """
        stamp = synced_at or date.today().isoformat()
        seen: set[int] = set()
        records: list[TalkgroupRecord] = []
        for raw_id, raw_name in self.entries(path):
            number = _number(raw_id)
            if number is None or number in seen:
                continue
            seen.add(number)
            name = _tidy(raw_name)
            records.append(
                TalkgroupRecord(
                    system=system, tg=number, name=name or None, synced_at=stamp, source=self.key
                )
            )
        if len(records) < self.min_rows:
            raise ValueError(
                f"{self.source_name} talkgroups: {len(records)} rows, "
                f"expected at least {self.min_rows}"
            )
        return records

    def json_rows(self, path: Path, envelope_key: str) -> list[object]:
        """The list under ``envelope_key`` of a JSON file, or ``ValueError``."""
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get(envelope_key) if isinstance(payload, dict) else None
        if not isinstance(rows, list):
            raise ValueError(
                f"{self.source_name} talkgroups: expected a JSON object with a "
                f"{envelope_key!r} list"
            )
        return rows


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


def _tidy(value: object) -> str:
    if not isinstance(value, str):
        return ""
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", "", value))).strip()
