"""Hand-kept reflector rows (sources/curated.py): the TGIF DMR master."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hamcall_db import build_reflectors as reflectors_build
from hamcall_db.reflectors import ReflectorRecord, entry_json
from hamcall_db.sources.curated import CURATED_PATH, load_curated, merge_curated
from hamcall_db.sources.dvref import DvrefAuthError, DvrefDmrSource

FIXTURE = Path(__file__).parent / "fixtures" / "dvref" / "dmr-networks.json"


def _tgif() -> ReflectorRecord:
    return next(r for r in load_curated() if r.system == "tgif")


def test_the_shipped_tgif_row_is_what_astar_needs() -> None:
    entry = entry_json(_tgif())
    assert entry["id"] == "tgif-server-tgif"
    assert entry["network"] == "dmr"
    assert entry["name"] == "TGIF"
    assert entry["system"] == "tgif"
    assert entry["source"] == "curated"
    assert entry["license"] == "CC-BY-4.0"
    assert entry["dial"] == {
        "kind": "mmdvm",
        "host": "tgif.network",
        "port": 62031,
        "system": "tgif",
        "requires": ["dmr_id", "password"],
    }


def test_no_curated_row_carries_a_secret() -> None:
    text = CURATED_PATH.read_text(encoding="utf-8").lower()
    assert '"password":' not in text
    assert "passw0rd" not in text and "security_key" not in text


def test_an_unknown_key_is_an_error_not_a_silent_drop(tmp_path: Path) -> None:
    path = tmp_path / "c.json"
    path.write_text(json.dumps({"reflectors": [{"id": "x", "network": "dmr", "hots": "a"}]}))
    with pytest.raises(ValueError, match="hots"):
        load_curated(path)


def test_curated_row_joins_upstream_rows() -> None:
    upstream = [ReflectorRecord(id="a-server-a", network="dmr", system="a", source="dvref")]
    merged = merge_curated(upstream, [_tgif()])
    assert [r.id for r in merged] == ["a-server-a", "tgif-server-tgif"]


def test_an_upstream_tgif_server_wins_over_the_curated_one() -> None:
    upstream = [
        ReflectorRecord(
            id="tgif-server-tgif-us", network="dmr", system="tgif", host="x", source="dvref"
        )
    ]
    merged = merge_curated(upstream, [_tgif()])
    assert [(r.id, r.source) for r in merged] == [("tgif-server-tgif-us", "dvref")]


def test_same_id_upstream_wins() -> None:
    upstream = [ReflectorRecord(id="tgif-server-tgif", network="dmr", source="dvref")]
    assert merge_curated(upstream, [_tgif()]) == upstream


class _NoNetwork:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise DvrefAuthError("offline test")


class _FixtureDmrSource(DvrefDmrSource):
    def download(self, work_dir: Path) -> Path:
        return FIXTURE


def test_the_nightly_build_publishes_tgif_and_does_not_fetch_its_talkgroups(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("XlxSource", "DextraHostsSource", "DStarAliasSource", "DvrefSource"):
        monkeypatch.setattr(reflectors_build, name, _NoNetwork)
    monkeypatch.setattr(reflectors_build, "DvrefDmrSource", _FixtureDmrSource)
    asked: list[str] = []

    class _RecordingTalkgroups:
        def __init__(self, system: str, *args: object, **kwargs: object) -> None:
            asked.append(system)

        def download(self, work_dir: Path) -> Path:
            raise DvrefAuthError("offline test")

    monkeypatch.setattr(reflectors_build, "DvrefDmrTalkgroupSource", _RecordingTalkgroups)

    out = tmp_path / "api"
    reflectors_build.build(out=out, work_dir=tmp_path / "work", skip_dvref=False, dist=None)

    document = json.loads((out / "reflectors" / "dmr.json").read_text(encoding="utf-8"))
    rows = {row["id"]: row for row in document["reflectors"]}
    assert rows["tgif-server-tgif"]["source"] == "curated"
    assert rows["tgif-server-tgif"]["dial"]["host"] == "tgif.network"
    # The file is still all CC BY: the curated row does not make it "mixed".
    assert document["license"] == "CC BY 4.0"
    # No DVRef talkgroup list is known for TGIF, so none is requested for it.
    assert "tgif" not in asked
    # And the published file, read back as the fallback, keeps it out too.
    assert "tgif" not in reflectors_build._systems_with_servers(document)


def test_a_dvref_answer_with_no_rows_does_not_publish_tgif_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps({"results": []}))

    class _EmptyDmr(DvrefDmrSource):
        def download(self, work_dir: Path) -> Path:
            return empty

    for name in ("XlxSource", "DextraHostsSource", "DStarAliasSource", "DvrefSource"):
        monkeypatch.setattr(reflectors_build, name, _NoNetwork)
    monkeypatch.setattr(reflectors_build, "DvrefDmrSource", _EmptyDmr)
    out = tmp_path / "api"
    try:
        reflectors_build.build(out=out, work_dir=tmp_path / "work", skip_dvref=False, dist=None)
    except BaseException:  # noqa: BLE001 - typer.Exit when nothing at all was built
        pass
    assert not (out / "reflectors" / "dmr.json").exists()
