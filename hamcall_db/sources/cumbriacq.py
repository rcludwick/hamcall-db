"""Cumbria CQ's own DMR talkgroup list.

The list is a JSON file served by the network's DMR master:

    https://dmr.cumbriacq.com/api/talkgroup_ids.json

It is one object, ``{"results": [...], "count": 21}``. Each result is
``{"tgid": 9, "callsign": "Local", "id": "9", "via": ""}``: ``tgid`` is the number and
``callsign`` holds the talkgroup's name (the field is misnamed upstream).

Cumbria CQ states no licence for the list (looked for one on https://dmr.cumbriacq.com/ and
in the data itself, checked 2026-12-18), so it falls under this project's policy for openly
published data (see NOTICE): used with attribution and labelled as having no stated licence.

One request a night, and it does not draw on DVRef's request budget, so it is fetched on
its own.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from hamcall_db.sources.network_talkgroups import NetworkTalkgroupSource


class CumbriaCqTalkgroupSource(NetworkTalkgroupSource):
    """Cumbria CQ's talkgroup list, one record per numbered talkgroup."""

    key = "cumbriacq"
    url = "https://dmr.cumbriacq.com/api/talkgroup_ids.json"
    source_name = "Cumbria CQ"
    attribution = "Talkgroup list provided by Cumbria CQ — https://dmr.cumbriacq.com/"
    cache_name = "talkgroups-cumbriacq.json"
    accept = "application/json"
    systems = ("cumbriacq-dmr-master",)
    min_rows = 5

    def entries(self, path: Path) -> Iterable[tuple[object, object]]:
        return [
            (row.get("tgid"), row.get("callsign"))
            for row in self.json_rows(path, "results")
            if isinstance(row, dict)
        ]
