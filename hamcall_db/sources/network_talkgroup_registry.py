"""The networks whose own talkgroup lists the nightly build fetches, in build order.

Kept apart from ``network_talkgroups.py`` so the base and the subclasses can import
each other's names without a cycle.
"""

from __future__ import annotations

from hamcall_db.sources.adn import AdnTalkgroupSource
from hamcall_db.sources.cumbriacq import CumbriaCqTalkgroupSource
from hamcall_db.sources.dvsph import DvsphTalkgroupSource
from hamcall_db.sources.freedmr import FreedmrTalkgroupSource
from hamcall_db.sources.hamunited import HamUnitedTalkgroupSource
from hamcall_db.sources.network_talkgroups import NetworkTalkgroupSource

NETWORK_TALKGROUP_SOURCES: tuple[type[NetworkTalkgroupSource], ...] = (
    HamUnitedTalkgroupSource,
    AdnTalkgroupSource,
    FreedmrTalkgroupSource,
    CumbriaCqTalkgroupSource,
    DvsphTalkgroupSource,
)
