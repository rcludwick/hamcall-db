"""Hand-kept reflector rows: servers no upstream directory publishes.

DVRef lists TGIF's talkgroups but no TGIF master server, so a client that builds its
DMR server picker from this directory had no TGIF entry at all. The fix belongs here
rather than in the client, because servers move and a client should not carry
hostnames in its binary.

The rows live in ``hamcall_db/data/curated_reflectors.json``, which a person edits.
They are published with ``source: "curated"`` and are this project's own contribution
(CC BY 4.0, see NOTICE). Precedence is codified in :func:`merge_curated`: an upstream
row always wins over a curated one.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from pathlib import Path

from hamcall_db.reflectors import ReflectorRecord

CURATED_PATH = Path(__file__).resolve().parent.parent / "data" / "curated_reflectors.json"
CURATED_SOURCE = "curated"

# Keys a row may carry that are not ReflectorRecord fields: notes for the person who
# edits the file. Anything else unknown is an error, so a typo cannot silently drop
# a field from the published row.
_NOTE_KEYS = frozenset({"checked"})
_FIELDS = frozenset(
    {
        "id",
        "network",
        "name",
        "aliases",
        "callsign",
        "host",
        "port",
        "modules",
        "country",
        "sponsor",
        "description",
        "dashboard",
        "system",
        "requires",
        "talkgroups_url",
    }
)


def load_curated(path: Path = CURATED_PATH) -> list[ReflectorRecord]:
    """Read the hand-kept rows, each stamped ``source="curated"``."""
    document = json.loads(path.read_text(encoding="utf-8"))
    rows = document.get("reflectors", [])
    out: list[ReflectorRecord] = []
    for row in rows:
        unknown = set(row) - _FIELDS - _NOTE_KEYS
        if unknown:
            raise ValueError(
                f"{path.name}: row {row.get('id')!r} has unknown keys {sorted(unknown)}"
            )
        if not row.get("id") or not row.get("network"):
            raise ValueError(f"{path.name}: every row needs an id and a network")
        fields = {k: v for k, v in row.items() if k in _FIELDS}
        out.append(ReflectorRecord(**fields, source=CURATED_SOURCE))
    return out


def merge_curated(
    upstream: Sequence[ReflectorRecord], curated: Iterable[ReflectorRecord]
) -> list[ReflectorRecord]:
    """``upstream`` plus every curated row upstream does not already cover.

    A curated row is dropped when an upstream row has the same id, or (for DMR) serves
    the same ``system``: once upstream publishes a server for a network, its rows are
    the better record and ours would only be a stale duplicate.
    """
    ids = {r.id for r in upstream}
    systems = {r.system for r in upstream if r.system}
    merged = list(upstream)
    for row in curated:
        if row.id in ids or (row.system and row.system in systems):
            continue
        merged.append(row)
        ids.add(row.id)
    return merged


def wants_talkgroup_mirror(source: object, talkgroups_url: object) -> bool:
    """Whether a server row's network should join the nightly talkgroup rotation.

    A curated row only does when it names a talkgroup list: otherwise the rotation would
    request a DVRef list that may not exist, every night, from a scarce budget.
    """
    return source != CURATED_SOURCE or bool(talkgroups_url)
