"""The five networks' own talkgroup lists (hamcall_db/sources/network_talkgroups.py)."""

from __future__ import annotations

from pathlib import Path

import pytest

from hamcall_db.reflectors import ROW_LICENSE_NONE_STATED
from hamcall_db.sources.network_talkgroup_registry import NETWORK_TALKGROUP_SOURCES
from hamcall_db.sources.network_talkgroups import NetworkTalkgroupSource

FIXTURES = Path(__file__).parent / "fixtures"

EXPECTED: dict[str, list[tuple[int, str | None]]] = {
    "hamunited": [
        (1, "HU-DMR Main"),
        (91, "Worldwide"),
        (2359, "Kernow & Jersey"),
        (4000, None),
    ],
    "adn": [
        (91, "Worldwide"),
        (202, "National Greece"),
        (2021, "Central Greece"),
        (4001, None),
        (4007, "Hams & Friends"),
    ],
    "freedmr": [
        (950, "SW Cluster"),
        (2345, "CQ North"),
        (2359, "Kernow & Jersey"),
        (4002, None),
    ],
    "cumbriacq": [
        (9, "Local"),
        (91, "World Wide"),
        (4003, None),
        (4004, "Chat & Natter"),
    ],
    "dvsph": [
        (1, "World-Wide Calling"),
        (2, "Europe Calling"),
        (3, "North America"),
        (4005, None),
        (4006, "Chat & Natter"),
    ],
}
KEYS = list(EXPECTED)
BY_KEY = {c.key: c for c in NETWORK_TALKGROUP_SOURCES}


def _fixture(key: str) -> Path:
    (path,) = (FIXTURES / key).glob("talkgroups.*")
    return path


@pytest.mark.parametrize("key", KEYS)
def test_parse_fixture(key: str) -> None:
    src = BY_KEY[key]()
    src.min_rows = 1
    rows = src.parse(_fixture(key), system="s", synced_at="2026-12-18")
    assert [(r.tg, r.name) for r in rows] == EXPECTED[key]
    assert {r.source for r in rows} == {key}
    assert {r.system for r in rows} == {"s"}
    assert {r.synced_at for r in rows} == {"2026-12-18"}


@pytest.mark.parametrize("key", KEYS)
def test_too_few_rows(key: str) -> None:
    with pytest.raises(ValueError, match="expected at least"):
        BY_KEY[key]().parse(_fixture(key), system="s")


@pytest.mark.parametrize("key", KEYS)
def test_changed_format(key: str, tmp_path: Path) -> None:
    src = BY_KEY[key]()
    src.min_rows = 1
    path = tmp_path / src.cache_name
    path.write_text("<html><body>nothing here</body></html>", encoding="utf-8")
    with pytest.raises(ValueError):
        src.parse(path, system="s")
    if path.suffix == ".json":
        path.write_text("[]", encoding="utf-8")
        with pytest.raises(ValueError):
            src.parse(path, system="s")
        path.write_text("{}", encoding="utf-8")
        with pytest.raises(ValueError):
            src.parse(path, system="s")


def test_registry() -> None:
    assert [c.key for c in NETWORK_TALKGROUP_SOURCES] == list(EXPECTED)
    slugs = [s for c in NETWORK_TALKGROUP_SOURCES for s in c.systems]
    assert len(slugs) == len(set(slugs))
    for cls in NETWORK_TALKGROUP_SOURCES:
        assert issubclass(cls, NetworkTalkgroupSource)
        assert cls.license == ROW_LICENSE_NONE_STATED
        assert cls.cache_name.startswith(f"talkgroups-{cls.key}.")
        assert cls.source_name in cls.attribution


def test_download_fetches_once_into_work_dir(tmp_path: Path) -> None:
    calls: list[str] = []

    class _Response:
        headers: dict[str, str] = {}

        def __enter__(self) -> _Response:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def read(self, *args: object) -> bytes:
            return b"{}"

    def opener(request: object, timeout: float = 0) -> _Response:
        calls.append(request.full_url)  # type: ignore[attr-defined]
        return _Response()

    src = BY_KEY["dvsph"](opener=opener)
    first = src.download(tmp_path)
    second = src.download(tmp_path)
    assert first == second and first.name == "talkgroups-dvsph.json"
    assert calls == [src.url]


class _StubEntries(NetworkTalkgroupSource):
    key = "stub"
    source_name = "Stub"
    min_rows = 1

    def __init__(self, entries: list[tuple[object, object]]) -> None:
        super().__init__()
        self._entries = entries

    def entries(self, path: Path):  # type: ignore[override]
        return self._entries


def test_odd_unicode_digit_id_is_skipped() -> None:
    src = _StubEntries([("²", "Superscript"), ("91", "Worldwide")])
    rows = src.parse(Path("unused"), system="s")
    assert [(r.tg, r.name) for r in rows] == [(91, "Worldwide")]


def test_inner_html_tags_are_stripped_from_names() -> None:
    src = _StubEntries([("91", '<a href="x">Name</a>')])
    rows = src.parse(Path("unused"), system="s")
    assert [(r.tg, r.name) for r in rows] == [(91, "Name")]
