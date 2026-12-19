"""Ham United's own DMR talkgroup list.

The list is the Talkgroups page of the network's web app:

    https://hamunited.com/?page=talkgroups

It is an HTML page of about 300 cards. Each card holds ``<div class="tg-id">TG 1</div>``
(the number follows "TG ") and then ``<div class="tg-name">HU-DMR Main</div>``, with
newlines around the text. Names are HTML-escaped.

Ham United states no licence for the list (looked for one on https://hamunited.com/ and in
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

# A tg-id, then the first tg-name before the next tg-id (a card with no name gives the
# next card's name to nobody).
_CARD = re.compile(
    r'<div class="tg-id">\s*TG\s+(\d+)\s*</div>'
    r'(?:(?!<div class="tg-id">).)*?<div class="tg-name">(.*?)</div>',
    re.DOTALL,
)


class HamUnitedTalkgroupSource(NetworkTalkgroupSource):
    """Ham United's talkgroup list, one record per numbered talkgroup."""

    key = "hamunited"
    url = "https://hamunited.com/?page=talkgroups"
    source_name = "Ham United"
    attribution = "Talkgroup list provided by Ham United — https://hamunited.com/"
    cache_name = "talkgroups-hamunited.html"
    systems = (
        "ham-united-3101",
        "ham-united-3102",
        "ham-united-3103",
        "ham-united-3104",
        "ham-united-hytera",
        "ham-united-motorola",
    )
    min_rows = 100

    def entries(self, path: Path) -> Iterable[tuple[object, object]]:
        text = path.read_text(encoding="utf-8")
        return [(m.group(1), m.group(2)) for m in _CARD.finditer(text)]
