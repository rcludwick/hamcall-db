"""The five networks' own talkgroup lists, merged into their published files."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

import pytest

import hamcall_db.build_reflectors as reflectors_build
from hamcall_db.reflectors import (
    MIXED_LICENSE,
    TalkgroupRecord,
    talkgroup_document,
    talkgroup_path,
)
from hamcall_db.sources.dvref import DvrefAuthError, DvrefDmrSource

DMR_FIXTURE = Path(__file__).parent / "fixtures" / "dvref" / "dmr-networks.json"
SLUG = "freedmr-network"  # a network in the DMR fixture
TODAY = date(2026, 12, 18)
KEY = "stand"
DVREF_ATTRIBUTION = "Reflector data provided by DVRef — https://dvref.com/"


def _make_source(rows: list[tuple[int, str]] | None, *, error: Exception | None = None) -> type:
    """A stand-in network source: the base's attributes, a canned list in place of HTTP."""

    class _Stand:
        key = KEY
        url = "https://stand.example/tg"
        source_name = "Stand"
        attribution = "Talkgroups from Stand."
        license = "none-stated"
        cache_name = "stand.json"
        systems = (SLUG, "other-slug")
        min_rows = 1

        def __init__(self, **_: object) -> None:
            pass

        def download(self, work_dir: Path) -> Path:
            if error is not None and not isinstance(error, ValueError):
                raise error
            return work_dir / "stand.json"

        def parse(
            self, path: Path, *, system: str, synced_at: str | None = None
        ) -> list[TalkgroupRecord]:
            if isinstance(error, ValueError):
                raise error
            return [TalkgroupRecord(system, tg, name, synced_at, KEY) for tg, name in rows or []]

    return _Stand


def _dvref(*pairs: tuple[int, str]) -> list[TalkgroupRecord]:
    return [TalkgroupRecord(SLUG, tg, name, "2026-12-01", "dvref") for tg, name in pairs]


def _published(rows: list[TalkgroupRecord]) -> dict[str, dict[str, object]]:
    document = talkgroup_document(
        SLUG,
        rows,
        source_name="DVRef",
        source_url="https://dvref.com/api/v2/dmr/networks/freedmr-network/talkgroups/",
        attribution=DVREF_ATTRIBUTION,
        generated="2026-12-01",
    )
    return {SLUG: document}


def _refresh(
    monkeypatch: pytest.MonkeyPatch,
    source: type,
    documents: dict[str, dict[str, object]],
    tmp_path: Path,
) -> tuple[list[str], list[str]]:
    monkeypatch.setattr(reflectors_build, "NETWORK_TALKGROUP_SOURCES", (source,))
    return reflectors_build._refresh_network_talkgroups(
        [SLUG], documents, tmp_path / "work", today=TODAY
    )


def _rows(document: dict[str, Any]) -> list[tuple[int, str]]:
    return [(r["tg"], r["source"]) for r in document["talkgroups"]]


def test_union_published(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    documents = _published(_dvref((1, "One"), (2, "Two")))
    fetched = {SLUG: "2026-12-10"}
    changed, failed = _refresh(
        monkeypatch, _make_source([(2, "Net two"), (3, "Three")]), documents, tmp_path
    )
    assert (changed, failed) == ([SLUG], [])
    document = documents[SLUG]
    assert _rows(document) == [(1, "dvref"), (2, "dvref"), (3, KEY)]
    assert document["license"] == MIXED_LICENSE
    assert document["generated"] == TODAY.isoformat()
    assert document["attribution"] == f"{DVREF_ATTRIBUTION} Talkgroups from Stand."
    assert document["source"] == {
        "name": "DVRef",
        "url": "https://dvref.com/api/v2/dmr/networks/freedmr-network/talkgroups/",
    }
    assert fetched == {SLUG: "2026-12-10"}  # the rotation state is not ours to move


def test_failed_fetch_keeps_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    documents = _published(_dvref((1, "One")))
    before = json.dumps(documents)
    changed, failed = _refresh(
        monkeypatch, _make_source(None, error=OSError("down")), documents, tmp_path
    )
    assert changed == []
    assert failed == [f"{KEY}/talkgroups"]
    assert json.dumps(documents) == before


def test_too_few_rows_keeps_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    documents = _published(_dvref((1, "One")))
    before = json.dumps(documents)
    changed, failed = _refresh(
        monkeypatch, _make_source(None, error=ValueError("too few rows")), documents, tmp_path
    )
    assert changed == []
    assert failed == [f"{KEY}/talkgroups"]
    assert json.dumps(documents) == before


def test_both_sides_same_night(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    published = [*_dvref((1, "One"), (2, "Two")), TalkgroupRecord(SLUG, 3, "Net", "x", KEY)]
    documents = _published(published)
    fetched = {SLUG: "2026-12-01"}
    monkeypatch.setattr(
        reflectors_build, "NETWORK_TALKGROUP_SOURCES", (_make_source([(3, "Net")]),)
    )

    class _Dvref:
        url = "https://dvref.com/api/v2/dmr/networks/freedmr-network/talkgroups/"
        attribution = DVREF_ATTRIBUTION

        def __init__(self, system: str) -> None:
            pass

        def download(self, work_dir: Path) -> Path:
            return work_dir / "dvref.json"

        def parse(self, path: Path) -> list[TalkgroupRecord]:
            return _dvref((1, "One"), (4, "Four"))

    changed, failed = reflectors_build._refresh_talkgroups(
        [SLUG], documents, fetched, tmp_path / "dvref", today=TODAY, make_source=_Dvref
    )
    assert (changed, failed) == ([SLUG], [])
    assert _rows(documents[SLUG]) == [(1, "dvref"), (3, KEY), (4, "dvref")]
    assert fetched[SLUG] == TODAY.isoformat()
    assert documents[SLUG]["license"] == MIXED_LICENSE
    assert documents[SLUG]["attribution"] == f"{DVREF_ATTRIBUTION} Talkgroups from Stand."

    # And the network's own refresh afterwards finds nothing to move.
    again = json.dumps(documents)
    changed, _ = reflectors_build._refresh_network_talkgroups(
        [SLUG], documents, tmp_path / "work", today=TODAY
    )
    assert changed == []
    assert json.dumps(documents) == again


def test_network_refresh_never_writes_fetched(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    documents = _published(_dvref((1, "One")))
    _refresh(monkeypatch, _make_source([(5, "Five")]), documents, tmp_path)
    assert documents[SLUG]["generated"] == TODAY.isoformat()
    # The function takes no `fetched` at all; the signature is the guarantee.
    params = reflectors_build._refresh_network_talkgroups.__code__.co_varnames
    assert "fetched" not in params


def test_a_slug_outside_tonights_systems_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(reflectors_build, "NETWORK_TALKGROUP_SOURCES", (_make_source([(9, "N")]),))
    documents: dict[str, dict[str, object]] = {}
    assert reflectors_build._refresh_network_talkgroups(
        ["unrelated"], documents, tmp_path, today=TODAY
    ) == ([], [])
    assert documents == {}


class _NoNetwork:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise DvrefAuthError("offline test")


class _OfflineDvrefTalkgroups:
    def __init__(self, system: str, *args: object, **kwargs: object) -> None:
        pass

    def download(self, work_dir: Path) -> Path:
        raise DvrefAuthError("offline test")


class _FixtureDmrSource(DvrefDmrSource):
    def download(self, work_dir: Path) -> Path:
        return DMR_FIXTURE


def _build(out: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: type) -> None:
    for name in ("XlxSource", "DextraHostsSource", "DStarAliasSource", "DvrefSource"):
        monkeypatch.setattr(reflectors_build, name, _NoNetwork)
    monkeypatch.setattr(reflectors_build, "DvrefDmrSource", _FixtureDmrSource)
    monkeypatch.setattr(reflectors_build, "DvrefDmrTalkgroupSource", _OfflineDvrefTalkgroups)
    monkeypatch.setattr(reflectors_build, "NETWORK_TALKGROUP_SOURCES", (source,))
    reflectors_build.build(out=out, work_dir=tmp_path / "work", skip_dvref=False, dist=None)


def test_network_only_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "api"
    _build(out, tmp_path, monkeypatch, _make_source([(7, "Seven")]))

    path = out / "reflectors" / "dmr" / SLUG / "talkgroups.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert [(r["tg"], r["name"], r["source"]) for r in document["talkgroups"]] == [
        (7, "Seven", KEY)
    ]
    assert document["license"] == MIXED_LICENSE
    dmr = json.loads((out / "reflectors" / "dmr.json").read_text(encoding="utf-8"))
    rows = [r for r in dmr["reflectors"] if r.get("system") == SLUG]
    assert rows
    assert {r["talkgroups"] for r in rows} == {talkgroup_path(SLUG)}


def test_unchanged_is_byte_identical(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    out = tmp_path / "api"
    source = _make_source([(7, "Seven"), (8, "Eight")])
    _build(out, tmp_path, monkeypatch, source)
    path = out / "reflectors" / "dmr" / SLUG / "talkgroups.json"
    first = path.read_bytes()
    _build(out, tmp_path, monkeypatch, source)
    assert path.read_bytes() == first
