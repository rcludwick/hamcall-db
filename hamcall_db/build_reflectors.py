"""Build the static reflector JSON API (hdb-refl).

Separate entry point from :mod:`hamcall_db.build`, because the reflector directory is a
separate artifact under separate terms from the project's CC BY-NC callsign dataset, and
must never be merged into it. DVRef rows and this project's contributions are CC BY 4.0;
XLX and Pi-Star rows state no upstream licence and are labelled per row
(``license``: ``CC-BY-4.0`` / ``none-stated``). See :mod:`hamcall_db.reflectors` and NOTICE
sources 11-14.

    uv run hamcall-db-reflectors --out docs/site/api/v1

Writes the versioned static API described by ``docs/site/reflectors/api.md`` — a manifest, one
file with every reflector in it, a file per network, and the generated OpenAPI contract.

Sources per network:

* ``dstar`` — the XLX registry (:mod:`hamcall_db.sources.xlx`, ~892 reflectors, no
  token), supplemented by the Pi-Star DExtra and DPlus/DCS host files.
* ``dmr`` — DVRef's DMR networks endpoint, flattened to one row per master SERVER
  (:class:`hamcall_db.sources.dvref.DvrefDmrSource`), plus a rotating slice of
  per-network TALKGROUP lists
  (:class:`hamcall_db.sources.dvref.DvrefDmrTalkgroupSource`) — see
  :func:`talkgroup_slice` for why only a slice.
* everything else — DVRef (:mod:`hamcall_db.sources.dvref`, token required).

Failure policy: **never publish an empty or sharply-shrunken list.** A network whose
fetch fails, or whose row count collapses against the copy already on disk, keeps its
previous file and the command reports it. The DMR talkgroup mirrors apply the same rule
111 times over: only tonight's slice is refetched, and every other network republishes
exactly the list it already had. DVRef is explicit that they offer no SLA, and
an outage upstream must not translate into every client's reflector picker going blank.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from functools import partial
from pathlib import Path
from typing import Annotated

import typer

from hamcall_db.reflectors import (
    ATTRIBUTION_SEPARATOR,
    NETWORK_DIR,
    ROW_LICENSE_CC_BY,
    ReflectorRecord,
    TalkgroupRecord,
    merge_by_id,
    merge_talkgroups,
    network_document,
    read_talkgroup_documents,
    read_talkgroup_fetched,
    records_from_document,
    talkgroup_document,
    talkgroup_json,
    talkgroup_path,
    talkgroups_from_document,
    write_api,
)
from hamcall_db.sources.curated import load_curated, merge_curated, wants_talkgroup_mirror
from hamcall_db.sources.dextra import (
    DextraHostsSource,
    without_known_addresses,
)
from hamcall_db.sources.dstar_aliases import DStarAliasSource, apply_aliases
from hamcall_db.sources.dvref import (
    API_ROOT,
    NETWORKS,
    TALKGROUP_MIN_AGE_DAYS,
    TALKGROUP_SLICE,
    DvrefAuthError,
    DvrefDmrSource,
    DvrefDmrTalkgroupSource,
    DvrefSource,
    DvrefThrottled,
)
from hamcall_db.sources.dvref import ATTRIBUTION as DVREF_ATTRIBUTION
from hamcall_db.sources.network_talkgroup_registry import NETWORK_TALKGROUP_SOURCES
from hamcall_db.sources.network_talkgroups import NetworkTalkgroupSource
from hamcall_db.sources.tgif import TGIF_SOURCE_NAME, TGIF_SYSTEM, TgifTalkgroupSource
from hamcall_db.sources.xlx import XLX_LIST_URL, XlxSource
from hamcall_db.sqlite_writer import write_dmr_talkgroups_sqlite, write_reflectors_sqlite
from hamcall_db.writer import write_dmr_talkgroups_parquet, write_reflectors_parquet

DEXTRA_ATTRIBUTION = (
    "Standalone XRF reflector data from the Pi-Star DExtra host file "
    "(http://www.pistar.uk/downloads/DExtra_Hosts.txt)."
)

DSTAR_ALIAS_ATTRIBUTION = (
    "REF and DCS reflector names from the Pi-Star DPlus and DCS host files "
    "(http://www.pistar.uk/downloads/), which compile them from dstargateway.org and "
    "xreflector.net DNS."
)

# What DVRef is called in a published document's `source` block. One spelling for the
# reflector lists and the talkgroup mirrors alike.
DVREF_SOURCE_NAME = "DVRef"

XLX_ATTRIBUTION = (
    "XLX reflector data from the XLX registry maintained by Luc Engelmann, LX1IQ "
    "(http://xlxapi.rlx.lu/)."
)

# A rebuild that loses more than this fraction of a network's rows is treated as an
# upstream fault rather than real churn, and the previous file is kept. Reflector
# directories do shrink, but not by a third overnight; a partial response or a silently
# changed envelope looks exactly like this and would otherwise be published.
SHRINK_GUARD = 0.66

app = typer.Typer(
    add_completion=False,
    help=(
        "Build the static reflector JSON API (CC BY 4.0 for DVRef rows, per-row licence for "
        "XLX/Pi-Star rows; separate from the callsign dataset)."
    ),
)


def _existing_count(out_dir: Path, network: str) -> int | None:
    """Row count of the network file already on disk, or None if there isn't one."""
    path = out_dir / NETWORK_DIR / f"{network}.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    count = payload.get("count") if isinstance(payload, dict) else None
    return count if isinstance(count, int) else None


def _load_existing(out_dir: Path, network: str) -> dict[str, object] | None:
    path = out_dir / NETWORK_DIR / f"{network}.json"
    if not path.exists():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def _source_counts(document: dict[str, object] | None) -> dict[str, int]:
    """How many rows each importer contributed to a published document.

    ``source`` is a published field, so this reads out of the file itself rather
    than needing the build to remember what it did.
    """
    if not document:
        return {}
    rows = document.get("reflectors")
    if not isinstance(rows, list):
        return {}
    counts: dict[str, int] = {}
    for row in rows:
        if isinstance(row, dict):
            name = row.get("source")
            if isinstance(name, str) and name:
                counts[name] = counts.get(name, 0) + 1
    return counts


# --- DMR talkgroups: a rotating slice, oldest first (hdb-refl-dmrtg) ---------------


def _as_date(stamp: object) -> date | None:
    """An ISO date string as a date, or None for anything unparsable.

    A hand-edited or truncated stamp reads as "never fetched", so the network is
    refetched rather than trusted and skipped.
    """
    if not isinstance(stamp, str):
        return None
    try:
        return date.fromisoformat(stamp)
    except ValueError:
        return None


def talkgroup_slice(
    systems: Sequence[str],
    fetched: Mapping[str, str],
    *,
    today: date,
    limit: int = TALKGROUP_SLICE,
    min_age_days: int = TALKGROUP_MIN_AGE_DAYS,
) -> list[str]:
    """Which DMR networks get their talkgroups refetched tonight.

    Oldest first, never-fetched before that, capped at ``limit`` — so 111 networks are
    covered in roughly three nights against an hourly budget of 60 requests, and a newly
    listed network gets its list on its first or second night.

    ``fetched`` is when each network was last successfully FETCHED, read out of the
    published manifest. Not when its list last CHANGED: a list that never changes would
    otherwise stay permanently "oldest" and be refetched every single night, starving
    every other network out of the rotation.

    A network fetched within ``min_age_days`` is skipped even when the slice reaches it.
    That only happens when fewer than ``limit`` networks are stale, and it is what stops
    a second build on the same day spending requests to confirm what it just confirmed.
    """
    ordered = sorted(
        (
            system
            for system in systems
            if not _fetched_recently(fetched.get(system), today=today, min_age_days=min_age_days)
        ),
        # date.min sorts a never-fetched network to the front; the name is a tiebreak so
        # the choice is deterministic rather than dict-order.
        key=lambda system: (_as_date(fetched.get(system)) or date.min, system),
    )
    return ordered[:limit]


def _fetched_recently(stamp: object, *, today: date, min_age_days: int) -> bool:
    fetched = _as_date(stamp)
    return fetched is not None and (today - fetched).days < min_age_days


def _systems_with_servers(document: dict[str, object] | None) -> list[str]:
    """The DMR networks that actually have a server row, from the published document.

    Only these are worth a talkgroup request: a network DVRef lists with no server
    behind it is not something an operator can connect to, so its talkgroups are a
    request spent on nothing — and requests are the scarce thing here.
    """
    rows = document.get("reflectors") if document else None
    if not isinstance(rows, list):
        return []
    systems: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        system = row.get("system")
        dial = row.get("dial") if isinstance(row.get("dial"), dict) else {}
        if (
            isinstance(system, str)
            and system
            and wants_talkgroup_mirror(row.get("source"), dial.get("talkgroups_url"))
        ):
            systems.add(system)
    return sorted(systems)


def _published_count(document: dict[str, object] | None) -> int:
    """How many talkgroups the published mirror holds, or 0 when there is none."""
    count = document.get("count") if document else None
    return count if isinstance(count, int) and not isinstance(count, bool) else 0


def _unchanged(document: dict[str, object] | None, rows: Sequence[TalkgroupRecord]) -> bool:
    """Whether a freshly fetched list is exactly what the published file already says.

    Compared on the published rows, not on the envelope, because the envelope carries
    dates and the whole question here is whether a date should move at all.
    """
    if not document:
        return False
    return document.get("talkgroups") == [talkgroup_json(record) for record in rows]


def _own_talkgroup_sources() -> dict[str, Callable[[], TgifTalkgroupSource]]:
    """DMR networks whose talkgroups come from the network itself, not from DVRef.

    Looked up at call time, not bound at import, so a test can substitute the source.
    These are kept out of the DVRef rotation: DVRef has no list for them, so a request
    there would only spend the hourly budget on a 404.
    """
    return {TGIF_SYSTEM: TgifTalkgroupSource}


def _refresh_own_talkgroups(
    systems: Sequence[str],
    documents: dict[str, dict[str, object]],
    fetched: dict[str, str],
    work_dir: Path,
    *,
    today: date,
) -> tuple[list[str], list[str]]:
    """Fetch each network-published talkgroup list, every night.

    One request per network, outside DVRef's budget, so there is no rotation. The same
    guards as the DVRef mirrors apply: a failed fetch, or an empty answer where a list
    was published before, keeps the previous file. The file is labelled with the
    source's own licence, which for TGIF is "none stated", so it is published as mixed.
    """
    changed: list[str] = []
    failed: list[str] = []
    sources = _own_talkgroup_sources()
    for system in systems:
        make_source = sources.get(system)
        if make_source is None:
            continue
        source = make_source()
        try:
            rows = list(source.parse(source.download(work_dir), synced_at=today.isoformat()))
        except Exception as exc:  # noqa: BLE001 - one network must not sink the build
            typer.echo(f"WARNING: {system}/talkgroups failed ({exc})", err=True)
            failed.append(f"{system}/talkgroups")
            continue
        if not rows:
            if _published_count(documents.get(system)):
                typer.echo(
                    f"WARNING: {system}/talkgroups returned no rows; keeping the previous file",
                    err=True,
                )
                failed.append(f"{system}/talkgroups:empty")
            continue
        fetched[system] = today.isoformat()
        if _unchanged(documents.get(system), rows):
            continue
        documents[system] = talkgroup_document(
            system,
            rows,
            source_name=TGIF_SOURCE_NAME,
            source_url=source.url,
            attribution=source.attribution,
            generated=fetched[system],
            row_licenses=[source.license],
        )
        changed.append(system)
    return changed, failed


def _network_sources_by_slug() -> dict[str, type[NetworkTalkgroupSource]]:
    """Each DMR slug whose list a network publishes itself, mapped to that network's source.

    Read from the module attribute at call time, so a test can substitute the sources.
    """
    return {slug: source for source in NETWORK_TALKGROUP_SOURCES for slug in source.systems}


def _labelled_talkgroup_document(
    system: str,
    rows: Sequence[TalkgroupRecord],
    *,
    published: dict[str, object] | None,
    source_url: str | None,
    dvref_attribution: str | None,
    network: type[NetworkTalkgroupSource] | None,
    generated: str,
) -> dict[str, object]:
    """A DVRef mirror file, with the network's own rows credited when it contributed some.

    A file that holds a network's own rows says so in three places: each such row's
    ``source``, the attribution (DVRef's line, then the network's), and the file
    licence, which turns "mixed" because the network states none. ``source`` and
    ``source_url`` keep naming DVRef, which is where the rest of the list came from.
    """
    mine = [r for r in rows if network is not None and r.source == network.key]
    if source_url is None:
        source = published.get("source") if published else None
        url = source.get("url") if isinstance(source, dict) else None
        source_url = (
            url if isinstance(url, str) else f"{API_ROOT}/dmr/networks/{system}/talkgroups/"
        )
    if dvref_attribution is None:
        previous = published.get("attribution") if published else None
        dvref_attribution = previous if isinstance(previous, str) else DVREF_ATTRIBUTION
    if network is None or not mine:
        return talkgroup_document(
            system,
            rows,
            source_name=DVREF_SOURCE_NAME,
            source_url=source_url,
            attribution=dvref_attribution,
            generated=generated,
        )
    # An earlier night already appended the network's credit; do not append it twice.
    dvref_attribution = dvref_attribution.removesuffix(f" {network.attribution}")
    licences = [network.license]
    if len(mine) < len(rows):
        licences.insert(0, ROW_LICENSE_CC_BY)
    return talkgroup_document(
        system,
        rows,
        source_name=DVREF_SOURCE_NAME,
        source_url=source_url,
        attribution=f"{dvref_attribution} {network.attribution}",
        generated=generated,
        row_licenses=licences,
    )


def _refresh_network_talkgroups(
    systems: Sequence[str],
    documents: dict[str, dict[str, object]],
    work_dir: Path,
    *,
    today: date,
) -> tuple[list[str], list[str]]:
    """Merge each network's own talkgroup list into its published file.

    One request per network a night, outside DVRef's budget, so there is no rotation and
    ``fetched`` (DVRef's rotation state) is never touched. A network's one list applies
    to each of its slugs. It fills in the talkgroups DVRef lacks; where both carry the
    same number, DVRef's row stays. Every row DVRef supplied (published ``source`` is
    not this network's key) is kept. A failed or
    hollow fetch changes nothing, and an unchanged result writes nothing.
    """
    changed: list[str] = []
    failed: list[str] = []
    for source_cls in NETWORK_TALKGROUP_SOURCES:
        slugs = [s for s in source_cls.systems if s in systems]
        if not slugs:
            continue
        key = source_cls.key
        source = source_cls()
        try:
            parsed = source.parse(
                source.download(work_dir), system=slugs[0], synced_at=today.isoformat()
            )
        except Exception as exc:  # noqa: BLE001 - one network must not sink the build
            typer.echo(f"WARNING: {key}/talkgroups failed ({exc})", err=True)
            failed.append(f"{key}/talkgroups")
            continue
        for slug in slugs:
            published = documents.get(slug)
            dvref_rows = [
                r
                for r in (talkgroups_from_document(published) if published else [])
                if r.source != key
            ]
            merged = merge_talkgroups(
                dvref_rows, [replace(r, system=slug) for r in parsed], own_wins=True
            )
            if _unchanged(published, merged):
                continue
            documents[slug] = _labelled_talkgroup_document(
                slug,
                merged,
                published=published,
                source_url=None,
                dvref_attribution=None,
                network=source_cls,
                generated=today.isoformat(),
            )
            changed.append(slug)
    return changed, failed


# --- DMR talkgroups: pacing against DVRef's hourly budget ---------------------------
#
# DVRef allows 60 authenticated requests an hour, but it does not let them all arrive at
# once. Sent back to back, the build was refused after about ten requests with "retry
# after 600s" — every night from about 2026-12-10, so each night refreshed four lists
# instead of forty. The fix is to spend the budget the way it is stated: one request a
# minute or so, and when upstream still says wait, wait the time it names and carry on
# rather than giving up on the night.
#
# The job runs on its own box at 05:30 UTC with nobody waiting on it, so time is cheap:
# Rob said on 2026-12-18 it may take four hours or more if that is what it needs. The
# budget is there only so a broken upstream cannot keep the job alive forever.

# Seconds before each talkgroup request, the first one included, since the six
# directory requests went just before it. 60 an hour is one a minute, but the refusals
# suggest DVRef also counts about ten per ten minutes; 75 s keeps eight in any such
# window, which leaves room. 40 lists take 50 minutes.
TALKGROUP_REQUEST_GAP_S = 75.0
# How long the whole talkgroup refresh may take, waits included.
TALKGROUP_TIME_BUDGET_S = 4 * 3600.0
# Upstream's usual wait, used when a 429 does not say how long.
DEFAULT_THROTTLE_WAIT_S = 600
# Added to every wait upstream names, so the retry lands after the window, not on it.
THROTTLE_MARGIN_S = 5
# Throttles in a row, with no answer in between, after which the night is given up. A
# wait that is followed by another refusal means the window is not what we think, and
# asking every ten minutes for four hours would only spend tomorrow's budget too.
MAX_CONSECUTIVE_THROTTLES = 3


@dataclass
class TalkgroupPacer:
    """Spaces talkgroup requests and decides whether a wait still fits tonight.

    ``clock`` and ``sleep`` are injectable so the tests run in no time.
    """

    gap_s: float = TALKGROUP_REQUEST_GAP_S
    budget_s: float = TALKGROUP_TIME_BUDGET_S
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    _started: float | None = field(default=None, init=False, repr=False)
    _skip_gap: bool = field(default=False, init=False, repr=False)

    def _elapsed(self) -> float:
        if self._started is None:
            self._started = self.clock()
        return self.clock() - self._started

    def wait(self, seconds: float) -> bool:
        """Sleep ``seconds`` if that still fits the budget; False when it does not."""
        if self._elapsed() + seconds > self.budget_s:
            return False
        self.sleep(seconds)
        return True

    def before_request(self) -> bool:
        """Wait the gap before a request; False when that no longer fits the budget."""
        if self._skip_gap:
            self._skip_gap = False
            self._elapsed()
            return True
        return self.wait(self.gap_s)

    def skip_next_gap(self) -> None:
        """The next request follows a throttle wait, which already spaced it."""
        self._skip_gap = True


def nightly_pacer() -> TalkgroupPacer:
    """The pacer the nightly build uses; tests swap it for one that never sleeps."""
    return TalkgroupPacer()


def _refresh_talkgroups(
    systems: Sequence[str],
    documents: dict[str, dict[str, object]],
    fetched: dict[str, str],
    work_dir: Path,
    *,
    today: date,
    make_source: Callable[[str], DvrefDmrTalkgroupSource] | None = None,
    network_sources: Mapping[str, type[NetworkTalkgroupSource]] | None = None,
    pacer: TalkgroupPacer | None = None,
) -> tuple[list[str], list[str]]:
    """Refetch tonight's slice of talkgroup lists, updating ``documents`` in place.

    Returns (changed, failed) — the networks whose PUBLISHED FILE moved, which is not
    the same as the networks that were fetched. A refetch that finds the same rows
    records the fetch in ``fetched`` and leaves the file untouched, so the nightly diff
    is the one manifest rather than forty mirrors saying nothing happened.

    Every network NOT in the slice keeps the document it already has, which is the whole
    point — this is keep-last-good applied 111 times.

    **A throttle is waited out, then stops the slice.** With a ``pacer`` (the nightly
    build always passes one), requests go a gap apart, and a 429 is answered by waiting
    the time upstream names and asking again for the same network. Three throttles in
    a row, or a wait that would overrun the pacer's budget, stop the slice: upstream
    counts against an account budget the reflector lists draw on too, and requests it
    refuses are still charged. Without a pacer, the first throttle stops the slice.
    Talkgroups are deliberately fetched last for the same reason. A network whose fetch
    fails keeps its old ``fetched`` date, so it is first in line again tomorrow.
    """
    changed: list[str] = []
    failed: list[str] = []
    # Resolved here rather than as a default argument so the module attribute is what
    # binds — which is what lets a test substitute the whole endpoint.
    build_source = make_source or DvrefDmrTalkgroupSource
    # Networks that also publish their own list: those rows are kept when DVRef's refresh.
    by_slug = _network_sources_by_slug() if network_sources is None else network_sources

    queue = list(talkgroup_slice(systems, fetched, today=today))
    throttles_in_a_row = 0
    while queue:
        system = queue[0]
        if pacer is not None and not pacer.before_request():
            typer.echo(
                f"WARNING: dvref talkgroups out of time before {system} — "
                f"{len(queue)} left for tomorrow; {len(changed)} changed",
                err=True,
            )
            failed.append("dvref/talkgroups:out-of-time")
            break
        source = build_source(system)
        try:
            rows = list(source.parse(source.download(work_dir)))
        except DvrefThrottled as exc:
            throttles_in_a_row += 1
            wait_s = (exc.retry_after or DEFAULT_THROTTLE_WAIT_S) + THROTTLE_MARGIN_S
            if (
                pacer is not None
                and throttles_in_a_row < MAX_CONSECUTIVE_THROTTLES
                and pacer.wait(wait_s)
            ):
                # Upstream said how long; that time has passed. Ask again for the same
                # network, with no extra gap: the wait already spaced the request.
                typer.echo(
                    f"dvref talkgroups throttled at {system}; waited {wait_s}s, retrying",
                    err=True,
                )
                pacer.skip_next_gap()
                continue
            wait = f" (retry after {exc.retry_after}s)" if exc.retry_after else ""
            typer.echo(
                f"WARNING: dvref talkgroups throttled at {system}{wait} — "
                f"stopping the slice for tonight; {len(changed)} changed",
                err=True,
            )
            failed.append("dvref/talkgroups:throttled")
            break
        except Exception as exc:  # noqa: BLE001 - one network must not sink the build
            queue.pop(0)
            throttles_in_a_row = 0
            typer.echo(f"WARNING: dvref talkgroups/{system} failed ({exc})", err=True)
            failed.append(f"dvref/talkgroups/{system}")
            continue
        queue.pop(0)
        throttles_in_a_row = 0

        if not rows and _published_count(documents.get(system)):
            # Same posture as the shrink guard: a list that HAD rows and now has none is
            # an upstream fault far more often than a network deleting every talkgroup.
            # The fetch is deliberately not recorded, so this network is first in line
            # again tomorrow rather than waiting out the rotation on a suspect answer.
            #
            # Note the guard is on the previous COUNT, not on the file existing: a
            # network whose list is genuinely empty answers with nothing every night,
            # and treating that as a fault would refetch it forever — which is the one
            # thing a 60-an-hour budget cannot afford.
            typer.echo(
                f"WARNING: dvref talkgroups/{system} returned no rows; keeping the previous file",
                err=True,
            )
            failed.append(f"dvref/talkgroups/{system}:empty")
            continue

        # The fetch happened either way, and that is what the rotation turns on. Dated
        # from the build's ``today``, not the source's cache-file mtime: the cache lives
        # under ``<work>/<today>/`` so the two agree in production, and only ``today``
        # can be pinned by a caller.
        fetched[system] = today.isoformat()
        network = by_slug.get(system)
        published = documents.get(system)
        if network is not None and published:
            kept = [r for r in talkgroups_from_document(published) if r.source == network.key]
            rows = merge_talkgroups(rows, kept, own_wins=True)
        if _unchanged(published, rows):
            continue

        documents[system] = _labelled_talkgroup_document(
            system,
            rows,
            published=published,
            source_url=source.url,
            dvref_attribution=source.attribution,
            network=network,
            # The date the CONTENT moved, which is the only thing that should ever
            # rewrite this file.
            generated=fetched[system],
        )
        changed.append(system)

    return changed, failed


@app.command()
def build(
    out: Annotated[
        Path,
        typer.Option(
            help=(
                "Output directory for the versioned API "
                "(index.json + reflectors.json + reflectors/ + openapi.json)."
            )
        ),
    ] = Path("docs/site/api/v1"),
    work_dir: Annotated[
        Path, typer.Option(help="Scratch dir for cached upstream downloads.")
    ] = Path("data/raw"),
    skip_dvref: Annotated[
        bool,
        typer.Option(
            "--skip-dvref", help="Build only the XLX-sourced D-Star list (no token needed)."
        ),
    ] = False,
    dist: Annotated[
        Path | None,
        typer.Option(
            help=(
                "Also write dated Parquet + SQLite artifacts here (SEPARATE files; CC BY 4.0 "
                "for DVRef rows, per-row licence for XLX/Pi-Star rows)."
            )
        ),
    ] = None,
) -> None:
    """Fetch every reflector source and write the static JSON API."""
    today = datetime.now(UTC).date()
    day_dir = work_dir / today.isoformat()

    documents: dict[str, dict[str, object]] = {}
    kept: list[str] = []
    failed: list[str] = []
    # Which importers this build ATTEMPTED for each network. The source guard
    # compares against this rather than against history alone: a source that is
    # no longer configured has not been "lost", it has been retired, and treating
    # the two alike would freeze a network forever protecting rows that are never
    # coming back. DVRef retiring its D-Star listings is exactly that case.
    attempted: dict[str, set[str]] = {}

    # --- D-Star: XLX registry is the source of record (coverage), DVRef supplements ---
    dstar: list[ReflectorRecord] = []
    dstar_attribution: list[str] = []
    try:
        xlx = XlxSource()
        dstar.extend(xlx.parse(xlx.download(day_dir / "xlx")))
        dstar_attribution.append(XLX_ATTRIBUTION)
        attempted.setdefault("dstar", set()).add("xlx")
        typer.echo(f"xlx: {len(dstar)} D-Star reflectors")
    except Exception as exc:  # noqa: BLE001 - one bad source must not sink the build
        typer.echo(f"WARNING: xlx failed ({exc})", err=True)
        failed.append("xlx")

    # DVRef, endpoint by endpoint. The DMR one is a different SHAPE — networks of
    # servers, flattened to one row per server — but the same token, budget, cache
    # and failure handling, so it goes through the same loop rather than a second
    # copy of it. `segment` is the log/failure name, `network` the published one.
    dvref_endpoints: list[tuple[str, str, Callable[[], DvrefSource | DvrefDmrSource]]] = []
    if not skip_dvref:
        dvref_endpoints = [
            (segment, network, partial(DvrefSource, segment))
            for segment, network in NETWORKS.items()
        ]
        dvref_endpoints.append(("dmr", DvrefDmrSource.network, DvrefDmrSource))

    dvref_records: dict[str, list[ReflectorRecord]] = {}
    dvref_credit: dict[str, str] = {}
    for segment, network, make_source in dvref_endpoints:
        try:
            source = make_source()
            rows = list(source.parse(source.download(day_dir / "dvref")))
            dvref_records[network] = rows
            # Credit exactly as upstream words it — parse() lifts this out of the
            # response's own _dvref_metadata block.
            dvref_credit[network] = source.attribution
            attempted.setdefault(network, set()).add("dvref")
            typer.echo(f"dvref/{segment}: {len(rows)} {network} rows")
            # Upstream sets this only when something has changed. An empty list
            # WITH an explanation is not an outage, and the difference is
            # invisible unless the message is printed.
            if source.notice:
                typer.echo(f"  notice from dvref/{segment}: {source.notice}", err=True)
        except DvrefThrottled as exc:
            # Distinct from a failure: upstream said to wait, and said how long.
            # The keep-last-good path below covers the data; this just makes the
            # log say something a reader can act on.
            wait = f" (retry after {exc.retry_after}s)" if exc.retry_after else ""
            typer.echo(f"WARNING: dvref/{segment} throttled{wait} — {exc}", err=True)
            failed.append(f"dvref/{segment}:throttled")
        except DvrefAuthError as exc:
            typer.echo(f"WARNING: dvref/{segment} skipped — {exc}", err=True)
            failed.append(f"dvref/{segment}")
        except Exception as exc:  # noqa: BLE001
            typer.echo(f"WARNING: dvref/{segment} failed ({exc})", err=True)
            failed.append(f"dvref/{segment}")

    # Hand-kept servers no upstream publishes (sources/curated.py), merged only into a
    # network DVRef answered for tonight: a night that could not fetch it republishes
    # yesterday's file, which already carries them. Upstream rows win on any overlap.
    curated = load_curated()
    for network in list(dvref_records):
        extra = [r for r in curated if r.network == network]
        if extra and dvref_records[network]:  # never a file of curated rows alone
            dvref_records[network] = merge_curated(dvref_records[network], extra)

    # --- DMR talkgroups: tonight's rotating slice (hdb-refl-dmrtg) -----------------
    # Last of the DVRef work on purpose. These are up to TALKGROUP_SLICE requests
    # against the same hourly account budget the reflector lists spend from, so they
    # queue behind the directories themselves: a throttle here costs a few talkgroup
    # files that keep their previous copies, never the reflector list a client needs to
    # connect at all.
    talkgroup_documents = read_talkgroup_documents(out)
    # The rotation's state, out of the published manifest. Falling back to each mirror's
    # own content date means a manifest written before this field existed resumes the
    # rotation conservatively instead of refetching all 111 networks at once.
    talkgroup_fetched = {
        system: document["generated"]
        for system, document in talkgroup_documents.items()
        if isinstance(document.get("generated"), str)
    } | read_talkgroup_fetched(out)
    dmr_rows = dvref_records.get(DvrefDmrSource.network, [])
    # Which networks are worth a request: the ones with a server. Taken from tonight's
    # rows when the DMR endpoint answered, and from the published file when it did not —
    # a night that cannot fetch the directory can still rotate the talkgroups behind it.
    dmr_systems = sorted(
        {
            r.system
            for r in dmr_rows
            if r.system and wants_talkgroup_mirror(r.source, r.talkgroups_url)
        }
    ) or _systems_with_servers(_load_existing(out, DvrefDmrSource.network))
    # Networks that publish their own list (TGIF) are fetched from it, never from DVRef.
    own_systems = [s for s in dmr_systems if s in _own_talkgroup_sources()]
    dvref_systems = [s for s in dmr_systems if s not in own_systems]
    if not skip_dvref and dvref_systems:
        changed, talkgroup_failures = _refresh_talkgroups(
            dvref_systems,
            talkgroup_documents,
            talkgroup_fetched,
            day_dir / "dvref",
            today=today,
            pacer=nightly_pacer(),
        )
        failed.extend(talkgroup_failures)
        typer.echo(
            f"dvref/talkgroups: {len(changed)} of {len(dvref_systems)} networks changed, "
            f"{len(talkgroup_documents)} mirrored in all"
        )
    if own_systems:
        changed, own_failures = _refresh_own_talkgroups(
            own_systems, talkgroup_documents, talkgroup_fetched, day_dir / "talkgroups", today=today
        )
        failed.extend(own_failures)
        typer.echo(f"own talkgroup lists: {', '.join(own_systems)}; {len(changed)} changed")
    changed, network_failures = _refresh_network_talkgroups(
        dmr_systems, talkgroup_documents, day_dir / "talkgroups", today=today
    )
    failed.extend(network_failures)
    if changed:
        typer.echo(f"network talkgroup lists: {len(changed)} files changed")

    # The mirror's path travels ON the server row, so a client follows a link instead of
    # assembling a path and hoping. Only where a mirror exists: 111 networks are covered
    # a slice at a time, and a row must never point at a file that is not there.
    for record in dmr_rows:
        if record.system in talkgroup_documents:
            record.talkgroups = talkgroup_path(record.system)

    # Standalone XRF reflectors — the ones the XLX registry does not know about.
    # DVRef used to supply these and retired the listings; xrefl.net, where they
    # registered, is now a parked domain. Pi-Star's host file is what survives.
    #
    # The file also lists every XLX reflector under its XRF alias, at the SAME
    # address, so those must be dropped or one machine is published twice under
    # two ids. Deduplication is BY ADDRESS: a standalone XRF reflector can share
    # a number with an unrelated XLX one (XRF002 is 52.36.45.107, XLX002 is a
    # host in China), so matching on name would drop the real reflectors and keep
    # the aliases — wrong in both directions at once.
    if dstar:
        try:
            dextra_source = DextraHostsSource()
            dextra_rows = list(dextra_source.parse(dextra_source.download(day_dir / "dextra")))
            known_hosts = {r.host for r in dstar if r.host}
            standalone = without_known_addresses(dextra_rows, known_hosts)
            typer.echo(
                f"dextra: {len(dextra_rows)} XRF rows, {len(standalone)} standalone "
                f"after dropping XLX aliases by address"
            )
            if standalone:
                dstar = merge_by_id(dstar, standalone)
                dstar_attribution.append(DEXTRA_ATTRIBUTION)
                attempted.setdefault("dstar", set()).add("dextra")
        except Exception as exc:  # noqa: BLE001 - one bad source must not sink the build
            typer.echo(f"WARNING: dextra failed ({exc})", err=True)
            failed.append("dextra")

    # The other names for reflectors we already publish. One XLX box answers on
    # all three D-Star linking protocols, so it is REF836 and DCS836 as well as
    # XLX836/XRF836 — and an operator who knows it by one of those should not be
    # told it does not exist. Aliases only: nothing here claims astar can speak
    # DPlus or DCS, and nothing here adds a row.
    #
    # Matched BY ADDRESS, like everything else on this network. REF001 is
    # 104.237.157.7 and XRF001 is 217.154.120.107 — unrelated machines sharing a
    # number, so matching on the digits would hand one reflector's name to
    # another.
    if dstar:
        try:
            alias_source = DStarAliasSource()
            names = alias_source.parse(alias_source.download(day_dir / "dstar-aliases"))
            dstar, added = apply_aliases(dstar, names)
            typer.echo(f"dstar-aliases: {len(names)} addresses upstream, {added} names added")
            if added:
                dstar_attribution.append(DSTAR_ALIAS_ATTRIBUTION)
        except Exception as exc:  # noqa: BLE001 - one bad source must not sink the build
            # Deliberately NOT recorded in `attempted`: aliases enrich rows that
            # already exist, so losing them costs searchability, never coverage.
            # Letting this failure feed the source-composition guard would freeze
            # a D-Star list that is otherwise perfectly current.
            typer.echo(f"WARNING: dstar-aliases failed ({exc})", err=True)
            failed.append("dstar-aliases")

    if dstar:
        documents["dstar"] = network_document(
            "dstar",
            dstar,
            # Named from the credits actually collected, not from how many
            # there are: a build where DExtra failed but the alias files
            # answered has two attributions and must not claim DExtra.
            source_name=" + ".join(
                label
                for credit, label in (
                    (XLX_ATTRIBUTION, "XLX registry (LX1IQ)"),
                    (DEXTRA_ATTRIBUTION, "Pi-Star DExtra hosts"),
                    (DSTAR_ALIAS_ATTRIBUTION, "Pi-Star DPlus/DCS names"),
                )
                if credit in dstar_attribution
            ),
            source_url=XLX_LIST_URL,
            attribution=ATTRIBUTION_SEPARATOR.join(dstar_attribution),
            generated=today,
        )

    for network, rows in dvref_records.items():
        if not rows:
            continue
        documents[network] = network_document(
            network,
            rows,
            source_name="DVRef",
            source_url=f"{API_ROOT}/",
            attribution=dvref_credit.get(network, DVREF_ATTRIBUTION),
            generated=today,
        )

    # --- Failure policy: keep last-good rather than publishing a regression ----------
    # A network assembled from MORE THAN ONE source can lose a whole source
    # without the row count falling far enough to trip the shrink guard. D-Star
    # is the live case: 892 XLX rows plus 61 from DVRef, so a DVRef outage is a
    # 6% drop — comfortably inside the guard, and it would publish an
    # XLX-only D-Star as though that were the truth. Observed happening on
    # 2026-08-26, when DVRef returned a well-formed response with zero rows.
    #
    # So compare the SOURCE COMPOSITION, not just the total: a source that the
    # published file has rows from, and this build has none from, means an
    # incomplete build regardless of how small the shortfall looks.
    for network in list(documents):
        previous_sources = _source_counts(_load_existing(out, network))
        fresh_sources = _source_counts(documents[network])
        # Only a source this build actually TRIED can be lost. One no longer in
        # the source table was retired deliberately, and the one-time drop in rows
        # is the intended outcome rather than a fault to guard against.
        tried = attempted.get(network, set())
        lost = sorted(
            name
            for name, count in previous_sources.items()
            if count > 0 and name in tried and fresh_sources.get(name, 0) == 0
        )
        if lost:
            existing = _load_existing(out, network)
            typer.echo(
                f"WARNING: {network} lost every row from {', '.join(lost)} "
                f"({previous_sources} -> {fresh_sources}); keeping the previous file",
                err=True,
            )
            if existing is not None:
                documents[network] = existing
                kept.append(network)
                failed.append(f"{network}:{'+'.join(lost)}")
                continue

        previous = _existing_count(out, network)
        fresh = documents[network]["count"]
        assert isinstance(fresh, int)
        if previous and fresh < previous * SHRINK_GUARD:
            existing = _load_existing(out, network)
            typer.echo(
                f"WARNING: {network} shrank {previous} -> {fresh} "
                f"(below {SHRINK_GUARD:.0%}); keeping the previous file",
                err=True,
            )
            if existing is not None:
                documents[network] = existing
                kept.append(network)

    # A network that failed entirely keeps whatever is already published.
    for network in (*NETWORKS.values(), DvrefDmrSource.network):
        if network in documents:
            continue
        existing = _load_existing(out, network)
        if existing is not None:
            documents[network] = existing
            kept.append(network)

    if not documents:
        typer.echo(
            "ERROR: no reflector source succeeded and nothing was already published.", err=True
        )
        raise typer.Exit(code=1)

    written = write_api(
        out,
        documents,
        talkgroups=talkgroup_documents,
        talkgroups_fetched=talkgroup_fetched,
        generated=today,
    )
    typer.echo(f"Wrote {len(written)} files to {out}")

    if dist is not None:
        # Dated reflector artifacts (CC BY 4.0 for DVRef rows and our contributions, XLX
        # and Pi-Star rows labelled per row), in their OWN files. These are never merged
        # into the CC BY-NC callsign dataset — see hamcall_db.reflectors for why that
        # would be a licence violation rather than a housekeeping preference.
        stamp = today.isoformat()
        all_records = [
            record
            for name in sorted(documents)
            for record in records_from_document(documents[name])
        ]
        parquet_path = dist / f"hamcall-db-reflectors-{stamp}.parquet"
        sqlite_path = dist / f"hamcall-db-reflectors-{stamp}.db"
        rows = write_reflectors_parquet(all_records, parquet_path)
        write_reflectors_sqlite(all_records, sqlite_path)
        typer.echo(f"Wrote {rows} reflector rows to {parquet_path.name} and {sqlite_path.name}")

        # DMR talkgroups: one row per (system, tg), built from the documents actually
        # published — so a network whose fetch failed contributes the list that is live,
        # not nothing. Talkgroups are DVRef data (CC BY 4.0) plus TGIF's own list (no
        # stated licence, used under the policy in NOTICE); they share the .db and take
        # their own .parquet (one schema per file).
        talkgroup_records: list[TalkgroupRecord] = [
            record
            for system in sorted(talkgroup_documents)
            for record in talkgroups_from_document(talkgroup_documents[system])
        ]
        talkgroups_parquet = dist / f"hamcall-db-reflectors-dmr-talkgroups-{stamp}.parquet"
        write_dmr_talkgroups_parquet(talkgroup_records, talkgroups_parquet)
        write_dmr_talkgroups_sqlite(talkgroup_records, sqlite_path)
        typer.echo(
            f"Wrote {len(talkgroup_records)} DMR talkgroup rows from "
            f"{len(talkgroup_documents)} networks to {talkgroups_parquet.name} "
            f"and {sqlite_path.name}"
        )
    if kept:
        typer.echo(f"Kept previous data for: {', '.join(sorted(set(kept)))}", err=True)
    if failed:
        typer.echo(f"Sources that failed: {', '.join(failed)}", err=True)


def main() -> None:
    app()


if __name__ == "__main__":
    main()
