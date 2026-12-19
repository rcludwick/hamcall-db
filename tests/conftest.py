"""Shared test setup."""

from __future__ import annotations

from pathlib import Path

import pytest

import hamcall_db.build_reflectors as reflectors_build


class OfflineTgif:
    """TGIF's talkgroup source with no network: every fetch fails, as if offline."""

    url = "https://api.tgif.network/dmr/talkgroups/json"
    attribution = "offline test"
    license = "none-stated"

    def download(self, work_dir: Path) -> Path:
        raise OSError("offline test")


@pytest.fixture(autouse=True)
def _no_tgif_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep every reflector build test off api.tgif.network.

    The nightly build fetches TGIF's list whenever a TGIF server row is published, which
    the hand-kept row makes true in every build test. A test that wants the list patches
    ``TgifTalkgroupSource`` again with its own stand-in.
    """
    monkeypatch.setattr(reflectors_build, "TgifTalkgroupSource", OfflineTgif)
    # Likewise the five networks' own lists; a test that wants one patches a stand-in in.
    monkeypatch.setattr(reflectors_build, "NETWORK_TALKGROUP_SOURCES", ())


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch: pytest.MonkeyPatch) -> None:
    """A build test must not sleep a minute between DVRef talkgroup requests."""
    monkeypatch.setattr(
        reflectors_build,
        "nightly_pacer",
        lambda: reflectors_build.TalkgroupPacer(sleep=lambda seconds: None),
    )
