"""FreeDMR's own DMR talkgroup list.

The list is the talkgroups page of FreeDMR's console:

    https://console.freedmr.uk/talkgroups/

It is an HTML list of about 740 entries. Each is
``<li class="talkgroup-entry">`` holding ``<strong>TG 31601</strong>`` (the number
follows "TG ") and ``<bdi>NC4ES Chat 1</bdi>`` (the name). Some names carry a nested
icon (``<span>`` and ``<svg>``) inside the ``<bdi>``, which is dropped. Names are
HTML-escaped.

FreeDMR states no licence for the list (looked for one on https://console.freedmr.uk/ and in
the data itself, checked 2026-12-18), so it falls under this project's policy for openly
published data (see NOTICE): used with attribution and labelled as having no stated licence.

One request a night, and it does not draw on DVRef's request budget, so it is fetched on
its own.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from hamcall_db.sources.network_talkgroups import NetworkTalkgroupSource

_ENTRY = re.compile(
    r'<li class="talkgroup-entry">(?:(?!</li>).)*?<strong>\s*TG\s+(\d+)\s*</strong>'
    r"(?:(?!</li>).)*?<bdi>(.*?)</bdi>",
    re.DOTALL,
)
_TAG = re.compile(r"<[^>]*>")


class FreedmrTalkgroupSource(NetworkTalkgroupSource):
    """FreeDMR's talkgroup list, one record per numbered talkgroup."""

    key = "freedmr"
    url = "https://console.freedmr.uk/talkgroups/"
    source_name = "FreeDMR"
    attribution = "Talkgroup list provided by FreeDMR — https://console.freedmr.uk/"
    cache_name = "talkgroups-freedmr.html"
    systems = ("freedmr-network", "freedmr-reunion")
    min_rows = 300

    def entries(self, path: Path) -> Iterable[tuple[object, object]]:
        text = path.read_text(encoding="utf-8")
        return [(m.group(1), _TAG.sub("", m.group(2))) for m in _ENTRY.finditer(text)]
