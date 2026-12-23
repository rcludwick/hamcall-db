"""Refuse to publish a broken EchoLink directory.

Run from the repo root after `hamcall-db-echolink`. A missing file is fine: the step
is optional and the reflectors publish without it. Messages give counts only, so a
user's callsign never reaches a log.
"""

import json
import pathlib
import re
import sys

PATH = pathlib.Path("docs/site/api/v1/echolink.json")
# The file holds at least the roughly 5,800 stations on at any one time.
FLOOR = 3000
# Users have a bare callsign, so none of them can match.
SHAPES = {
    "repeater": r"[A-Z0-9/]+-R",
    "link": r"[A-Z0-9/]+-L",
    "conference": r"\*[^*]+\*",
}

if not PATH.exists():
    print("no echolink.json - nothing to check")
    sys.exit(0)

doc = json.loads(PATH.read_text(encoding="utf-8"))
stations = doc.get("stations") or []

if doc.get("api_version") != "v1":
    sys.exit(f"refusing to publish: echolink api_version {doc.get('api_version')!r}")
if doc.get("count") != len(stations):
    sys.exit(f"refusing to publish: echolink count {doc.get('count')} != {len(stations)} stations")
if len(stations) < FLOOR:
    sys.exit(f"refusing to publish: only {len(stations)} echolink stations, expected >= {FLOOR}")
bad = [
    s
    for s in stations
    if s.get("type") not in SHAPES
    or not re.fullmatch(SHAPES[s["type"]], str(s.get("callsign", "")))
    or not str(s.get("node", "")).isdigit()
]
if bad:
    sys.exit(f"refusing to publish: {len(bad)} echolink rows without a published shape")

print(f"echolink: {len(stations)} stations")
