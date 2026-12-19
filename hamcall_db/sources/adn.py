"""ADN Systems' own DMR talkgroup list.

The list is the "worldwide talkgroups" page of ADN's dashboard (plain HTTP, port 8090):

    http://2141.adn.systems:8090/index.php?p=wwtg

It is an HTML table of about 800 rows. Each row is a flag image cell, then
``<td>202</td>`` (the number), then ``<td>National Greece</td>`` (the name), with
whitespace between the cells. Names are HTML-escaped.

ADN Systems states no licence for the list (looked for one on https://adn.systems/ and in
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

_ROW = re.compile(r"<td>(\d+)</td>\s*<td>(.*?)</td>", re.DOTALL)


class AdnTalkgroupSource(NetworkTalkgroupSource):
    """ADN Systems' talkgroup list, one record per numbered talkgroup."""

    key = "adn"
    url = "http://2141.adn.systems:8090/index.php?p=wwtg"
    source_name = "ADN Systems"
    attribution = "Talkgroup list provided by ADN Systems — https://adn.systems/"
    cache_name = "talkgroups-adn.html"
    systems = (
        "adn-systems-espana",
        "adn-systems-switzerland",
        "fd_adn_22211_italy",
        "fd_adn_22212",
        "fd_adn_2221_italy",
        "adn-france-digital",
        "adn-systems-chile",
        "adn-systems-colombia",
        "adn-united-kingdom",
        "tg22267",
        "el-verdadero-radio-aficionado",
    )
    min_rows = 300

    def entries(self, path: Path) -> Iterable[tuple[object, object]]:
        text = path.read_text(encoding="utf-8", errors="replace")
        return [(m.group(1), m.group(2)) for m in _ROW.finditer(text)]
