"""TGIF's own talkgroup list (hamcall_db/sources/tgif.py) and its place in the build."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

import hamcall_db.build_reflectors as reflectors_build
from hamcall_db.reflectors import MIXED_LICENSE
from hamcall_db.sources.dvref import DvrefAuthError, DvrefDmrSource
from hamcall_db.sources.tgif import TgifTalkgroupSource

FIXTURES = Path(__file__).parent / "fixtures"
TGIF_FIXTURE = FIXTURES / "tgif" / "talkgroups.json"
DMR_FIXTURE = FIXTURES / "dvref" / "dmr-networks.json"


class _FixtureTgif(TgifTalkgroupSource):
    def download(self, work_dir: Path) -> Path:
        return TGIF_FIXTURE


class _NoNetwork:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise DvrefAuthError("offline test")


class _FixtureDmrSource(DvrefDmrSource):
    def download(self, work_dir: Path) -> Path:
        return DMR_FIXTURE


def test_parse_numbers_unescapes_and_trims() -> None:
    rows = list(_FixtureTgif().parse(TGIF_FIXTURE, synced_at="2026-12-18"))
    by_tg = {r.tg: r for r in rows}
    assert sorted(by_tg) == [101, 102, 401, 1989, 31665, 31983]
    assert by_tg[31665].name == "TGIF The Mothership"
    assert by_tg[401].name == "Anytone 578 & 878"  # published as "&amp;"
    assert by_tg[1989].name is None  # blank upstream
    assert {r.system for r in rows} == {"tgif"}
    assert {r.synced_at for r in rows} == {"2026-12-18"}


def test_parse_drops_unnumbered_and_duplicate_rows(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    path.write_text(
        json.dumps(
            [
                {"id": "91", "name": "World"},
                {"id": "91", "name": "World again"},
                {"id": "x", "name": "No number"},
                {"id": "0", "name": "Zero"},
                "junk",
            ]
        )
    )
    assert [(r.tg, r.name) for r in TgifTalkgroupSource().parse(path)] == [(91, "World")]


def test_parse_refuses_a_changed_format(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    path.write_text(json.dumps({"talkgroups": []}))
    with pytest.raises(ValueError, match="expected a JSON array"):
        list(TgifTalkgroupSource().parse(path))


def _build(out: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tgif: type) -> list[str]:
    asked: list[str] = []

    class _RecordingDvrefTalkgroups:
        def __init__(self, system: str, *args: object, **kwargs: object) -> None:
            asked.append(system)

        def download(self, work_dir: Path) -> Path:
            raise DvrefAuthError("offline test")

    for name in ("XlxSource", "DextraHostsSource", "DStarAliasSource", "DvrefSource"):
        monkeypatch.setattr(reflectors_build, name, _NoNetwork)
    monkeypatch.setattr(reflectors_build, "DvrefDmrSource", _FixtureDmrSource)
    monkeypatch.setattr(reflectors_build, "DvrefDmrTalkgroupSource", _RecordingDvrefTalkgroups)
    monkeypatch.setattr(reflectors_build, "TgifTalkgroupSource", tgif)
    reflectors_build.build(out=out, work_dir=tmp_path / "work", skip_dvref=False, dist=None)
    return asked


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_build_publishes_tgif_talkgroups_from_tgif(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "api"
    asked = _build(out, tmp_path, monkeypatch, _FixtureTgif)

    mirror = _read(out / "reflectors" / "dmr" / "tgif" / "talkgroups.json")
    assert mirror["system"] == "tgif"
    assert mirror["count"] == 6
    assert {"tg": 31665, "name": "TGIF The Mothership", "source": "tgif"} in mirror["talkgroups"]
    assert mirror["source"] == {
        "name": "TGIF Network",
        "url": "https://api.tgif.network/dmr/talkgroups/json",
    }
    assert "TGIF Network" in str(mirror["attribution"])
    # No stated licence upstream, so the file must not claim plain CC BY.
    assert mirror["license"] == MIXED_LICENSE
    assert mirror["generated"] == datetime.now(UTC).date().isoformat()

    # Never asked of DVRef, which has no TGIF network.
    assert "tgif" not in asked

    dmr = _read(out / "reflectors" / "dmr.json")
    row = next(r for r in dmr["reflectors"] if r["id"] == "tgif-server-tgif")
    assert row["talkgroups"] == "reflectors/dmr/tgif/talkgroups.json"

    manifest = _read(out / "index.json")
    entry = manifest["networks"]["dmr"]["talkgroups"]["tgif"]
    assert entry["count"] == 6
    assert entry["fetched"] == mirror["generated"]


def test_a_failed_tgif_fetch_keeps_the_published_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "api"
    _build(out, tmp_path, monkeypatch, _FixtureTgif)
    path = out / "reflectors" / "dmr" / "tgif" / "talkgroups.json"
    before = path.read_bytes()

    class _FailingTgif(TgifTalkgroupSource):
        def download(self, work_dir: Path) -> Path:
            raise OSError("offline test")

    _build(out, tmp_path, monkeypatch, _FailingTgif)
    assert path.read_bytes() == before
    dmr = _read(out / "reflectors" / "dmr.json")
    row = next(r for r in dmr["reflectors"] if r["id"] == "tgif-server-tgif")
    assert row["talkgroups"] == "reflectors/dmr/tgif/talkgroups.json"


def test_an_empty_tgif_answer_keeps_the_published_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "api"
    _build(out, tmp_path, monkeypatch, _FixtureTgif)
    path = out / "reflectors" / "dmr" / "tgif" / "talkgroups.json"
    before = path.read_bytes()

    empty = tmp_path / "empty.json"
    empty.write_text("[]")

    class _EmptyTgif(TgifTalkgroupSource):
        def download(self, work_dir: Path) -> Path:
            return empty

    _build(out, tmp_path, monkeypatch, _EmptyTgif)
    assert path.read_bytes() == before


def test_parse_skips_unicode_digit_id(tmp_path: Path) -> None:
    path = tmp_path / "t.json"
    path.write_text(json.dumps([{"id": "²", "name": "Odd"}, {"id": "91", "name": "World"}]))
    assert [(r.tg, r.name) for r in TgifTalkgroupSource().parse(path)] == [(91, "World")]
