"""The NOTICE file must surface every upstream source and its required attribution.

The published dataset is distributed under the union of all upstream license
terms (see project memory mem-371f), so each source and each attribution-required
license must be present in NOTICE for redistribution to be lawful.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
NOTICE = (ROOT / "NOTICE").read_text(encoding="utf-8")
API = ROOT / "docs" / "site" / "api" / "v1"
_REPO_URL = "https://github.com/rcludwick/hamcall-db/blob/main/"
DIRECTORY_FILES = [
    "allstar.json",
    "echolink.json",
    "satellites/satellites.json",
    "satellites/starlink.json",
]


def _words(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("file", DIRECTORY_FILES)
def test_published_credit_and_licence_link_are_backed(file: str) -> None:
    document = json.loads((API / file).read_text(encoding="utf-8"))
    assert _words(document["attribution"]) in _words(NOTICE)
    url = document.get("license_url", "")
    if url.startswith(_REPO_URL):
        assert (ROOT / url.removeprefix(_REPO_URL)).is_file(), url
    if document["license"] == "CC BY-SA 4.0":
        assert url == "https://creativecommons.org/licenses/by-sa/4.0/"
        assert url in NOTICE and (ROOT / "LICENSE-CC-BY-SA").is_file()


def test_notice_credits_geonames_as_part_of_the_dataset() -> None:
    assert "28. GeoNames" in NOTICE
    assert "sources 1-7, 15-20, 28, 32 and 33" in _words(NOTICE)


def _entry(number: int) -> str:
    """The text of one numbered source."""
    text = NOTICE[NOTICE.index(f"\n{number}. ") :]
    return _words(text.split(f"\n{number + 1}. ")[0].split("\n\n\n")[0])


def test_notice_credits_the_census_files() -> None:
    entry = _entry(32)
    assert "Census Bureau" in entry
    assert "Public domain" in entry
    for name in ("us-grid-lookup", "us-county-outlines", "pota-park-counties"):
        assert f"hamcall-db-{name}-YYYY-MM-DD" in entry


def test_notice_carries_the_whole_tqsl_licence() -> None:
    # Its first condition is that copies keep the copyright notice, the conditions and the
    # disclaimer. Some of our files copy its county names.
    entry = _entry(33)
    assert "TrustedQSL" in entry
    assert "Copyright (C) 2001-2015 American Radio Relay League, Inc." in entry
    assert "Redistribution and use in source and binary forms" in entry
    for condition in ("1. Any redistribution", "2. Redistribution", "3. Products", "4. Use of"):
        assert condition in entry
    assert '5. Disclaimer: This software is provided "as-is"' in entry
    assert "has been advised of the possibility of such damages." in entry


def test_notice_exists_and_nonempty() -> None:
    assert NOTICE.strip(), "NOTICE file must not be empty"


def test_notice_names_every_source() -> None:
    for source in ("FCC ULS", "ISED", "ACMA", "cty.dat", "AD1C"):
        assert source in NOTICE, f"NOTICE must mention {source}"


def test_notice_states_each_license() -> None:
    for license_term in (
        "Public domain",
        "Open Government Licence",
        "CC BY 4.0",
        "non-commercial",
    ):
        assert license_term in NOTICE, f"NOTICE must state license: {license_term}"


def test_notice_states_combined_terms() -> None:
    # The combined dataset must be described as the union of upstream terms.
    assert "union" in NOTICE.lower()


def test_notice_separates_build_code_license() -> None:
    # Build code is MIT; dataset is the combined upstream terms.
    assert "MIT" in NOTICE


def test_notice_mentions_pota() -> None:
    # POTA park data is a published source (hdb-9640) — must be attributed.
    assert "POTA" in NOTICE or "Parks On The Air" in NOTICE
    assert "pota.app" in NOTICE


def test_notice_mentions_padus() -> None:
    # PAD-US boundaries source the pota_park_grids child table (hdb-f53c). Public domain,
    # credited as a courtesy; the OSM/WDPA exclusion rationale must be on record.
    assert "PAD-US" in NOTICE
    assert "USGS" in NOTICE
    assert "OpenStreetMap" in NOTICE or "ODbL" in NOTICE  # exclusion rationale


def test_notice_documents_osm_odbl_separate_file() -> None:
    # The international (non-US) OSM park-grids are a SEPARATE ODbL artifact (hdb-438b).
    # NOTICE must attribute OSM, name ODbL, and record the license-segregation + the
    # share-alike inheritance warning for a consumer who joins the two sets.
    assert "OpenStreetMap" in NOTICE
    assert "ODbL" in NOTICE
    assert "Open Database License" in NOTICE
    assert "pota_park_grids_osm" in NOTICE  # the dedicated, segregated table name
    assert "share-alike" in NOTICE.lower()


def test_notice_has_odbl_attribution_statement() -> None:
    # The exact "© OpenStreetMap contributors" attribution must be reproducible from NOTICE.
    assert "OpenStreetMap contributors" in NOTICE


def test_notice_mentions_sota() -> None:
    # SOTA summit data is a published source (hdb-ca00) — must be attributed, must record
    # the static-file vs. API distinction, the assumed-non-commercial posture, and the
    # explicit human-sign-off flag before first public release.
    assert "SOTA" in NOTICE or "Summits on the Air" in NOTICE
    assert "sota.org.uk" in NOTICE
    assert "sota_summits" in NOTICE  # the dedicated table name
    assert "non-commercial" in NOTICE.lower()


def test_notice_documents_reflectors_as_separate_cc_by_file() -> None:
    # The reflector directory is CC BY 4.0 while the dataset is CC BY-NC. Merging them
    # would violate CC BY 4.0's ban on adding restrictions, so NOTICE must say so.
    text = NOTICE
    assert "DVRef" in text
    assert "CC BY 4.0" in text
    assert "LICENSE-CC-BY" in text
    assert "xlxapi.rlx.lu" in text
    assert "2(a)(5)(B)" in text


def test_notice_has_reflector_attribution_statements() -> None:
    text = NOTICE
    assert "Reflector data provided by DVRef — https://dvref.com/" in text
    assert "LX1IQ" in text


def test_cc_by_license_file_exists_and_states_its_scope() -> None:
    license_file = Path(__file__).resolve().parents[1] / "LICENSE-CC-BY"
    assert license_file.exists()
    text = license_file.read_text(encoding="utf-8")
    assert "CC BY 4.0" in text
    assert "hamcall-db-reflectors-" in text
    # CC BY obliges a statement of what was changed.
    assert "MODIFICATION" in text.upper()
