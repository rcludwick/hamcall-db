"""Refuse to publish broken satellite files.

Run from the repo root after the satellite builds:

    uv run python deploy/vps/verify_satellites.py            # both sets
    uv run python deploy/vps/verify_satellites.py satnogs    # satellites.json, *.txt
    uv run python deploy/vps/verify_satellites.py starlink   # starlink.json, starlink.txt

The two sets are built by separate optional steps. A set with no files at all is fine; a
set with only some of its files is not.
"""

import json
import pathlib
import sys

from hamcall_db.tle import NAME_LENGTH, pair_catalog_number

FOLDER = pathlib.Path("docs/site/api/v1/satellites")
# The same floors as the builds.
MIN_AMATEUR = 100
MIN_TOTAL = 800
MIN_STARLINK = 5000


def refuse(message):
    sys.exit(f"refusing to publish: {message}")


def document(name, licence):
    doc = json.loads((FOLDER / name).read_text(encoding="utf-8"))
    if not isinstance(doc, dict) or doc.get("api_version") != "v1":
        refuse(f"{name} is not a v1 document")
    if doc.get("license") != licence:
        refuse(f"{name} license is not {licence!r}")
    return doc


def numbers(name):
    """The catalogue numbers in a three-line file, in order, after checking every entry."""
    text = (FOLDER / name).read_bytes().decode("ascii")
    lines = text.split("\n")
    if lines.pop() != "" or len(lines) % 3:
        refuse(f"{name} is not made of whole three-line entries")
    found = []
    for at in range(0, len(lines), 3):
        title, line1, line2 = lines[at : at + 3]
        if not 0 < len(title) <= NAME_LENGTH or not title.isprintable():
            refuse(f"{name} line {at + 1} is not a name line")
        try:
            found.append(pair_catalog_number(line1, line2))
        except ValueError as exc:
            refuse(f"{name} entry at line {at + 1}: {exc}")
    if any(a >= b for a, b in zip(found, found[1:], strict=False)):
        refuse(f"{name} numbers are not unique and in order")
    return found


def check_satnogs():
    doc = document("satellites.json", "CC BY-SA 4.0")
    rows = doc["satellites"]
    amateurs = [row["norad_id"] for row in rows if row["amateur"]]
    if doc.get("count") != len(rows) or doc.get("amateur_count") != len(amateurs):
        refuse("satellites.json counts do not match its rows")
    if len(rows) < MIN_TOTAL:
        refuse(f"only {len(rows)} satellites, expected >= {MIN_TOTAL}")
    if len(amateurs) < MIN_AMATEUR:
        refuse(f"only {len(amateurs)} amateur satellites, expected >= {MIN_AMATEUR}")
    for row in rows:
        transmitters = row["transmitters"]
        if row["amateur"] is not any(t["amateur"] for t in transmitters):
            refuse(f"satellite {int(row['norad_id'])} has the wrong amateur flag")
        if any(
            t["amateur"] is not True
            and (t["uplink_low"] is not None or t["uplink_high"] is not None)
            for t in transmitters
        ):
            refuse(f"satellite {int(row['norad_id'])} gives a non-amateur uplink")
    if numbers("all.txt") != [row["norad_id"] for row in rows]:
        refuse("all.txt and satellites.json list different satellites")
    if numbers("amateur.txt") != amateurs:
        refuse("amateur.txt and satellites.json list different amateur satellites")
    return f"{len(rows)} satellites ({len(amateurs)} amateur)"


def check_starlink():
    doc = document("starlink.json", "none-stated")
    if not doc.get("attribution"):
        refuse("starlink.json has no attribution")
    # Satellite rows belong to the CC BY-SA satellites.json, never here.
    if "satellites" in doc:
        refuse("starlink.json holds satellite rows")
    found = len(numbers("starlink.txt"))
    if doc.get("count") != found:
        refuse(f"starlink.json count {doc.get('count')!r} != {found} entries")
    if found < MIN_STARLINK:
        refuse(f"only {found} starlink satellites, expected >= {MIN_STARLINK}")
    return f"{found} satellites"


SETS = {
    "satnogs": (("satellites.json", "all.txt", "amateur.txt"), check_satnogs),
    "starlink": (("starlink.json", "starlink.txt"), check_starlink),
}

wanted = sys.argv[1:] or list(SETS)
if unknown := [name for name in wanted if name not in SETS]:
    sys.exit(f"unknown set {unknown}; choose from {list(SETS)}")

for name in wanted:
    files, check = SETS[name]
    missing = [file for file in files if not (FOLDER / file).exists()]
    if len(missing) == len(files):
        print(f"no {name} files - nothing to check")
        continue
    if missing:
        refuse(f"{name} files missing: {', '.join(missing)}")
    try:
        summary = check()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError) as exc:
        refuse(f"{name} files are unreadable or malformed ({type(exc).__name__})")
    print(f"{name}: {summary}")
