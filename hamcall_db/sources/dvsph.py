"""DVSPh's own DMR talkgroup list.

The list is a JSON file served by the network's site:

    https://dvsph.net/api/TalkGroups.json

It is one object, ``{"TalkGroups": [...], "License": ...}``. Each entry is
``{"Slot": "1", "TalkGroup": "1", "Description": "World-Wide Calling", ...}``:
``TalkGroup`` is the number (a string) and ``Description`` is the name. The same number
can appear on both timeslots; the first is kept.

DVSPh states no licence for the list. The file carries a ``License`` block whose
``Details`` link (https://dvsph.net/api/license) answers 404, and the site says nothing
else (checked 2026-12-18), so it falls under this project's policy for openly published data
(see NOTICE): used with attribution and labelled as having no stated licence.

One request a night, and it does not draw on DVRef's request budget, so it is fetched on
its own.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from hamcall_db.sources.network_talkgroups import NetworkTalkgroupSource


class DvsphTalkgroupSource(NetworkTalkgroupSource):
    """DVSPh's talkgroup list, one record per numbered talkgroup."""

    key = "dvsph"
    url = "https://dvsph.net/api/TalkGroups.json"
    source_name = "DVSPh"
    attribution = "Talkgroup list provided by DVSPh — https://dvsph.net/"
    cache_name = "talkgroups-dvsph.json"
    accept = "application/json"
    systems = ("ipsc2-dvsph",)
    min_rows = 20

    def entries(self, path: Path) -> Iterable[tuple[object, object]]:
        return [
            (row.get("TalkGroup"), row.get("Description"))
            for row in self.json_rows(path, "TalkGroups")
            if isinstance(row, dict)
        ]
