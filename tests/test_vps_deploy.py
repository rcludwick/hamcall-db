"""Pin the my-vps nightly reflector job that lives in deploy/vps/."""

import copy
import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

from hamcall_db.tle import three_line_text, tle_from_omm

ROOT = pathlib.Path(__file__).resolve().parent.parent
DEPLOY = ROOT / "deploy" / "vps"
VERIFY = DEPLOY / "verify.py"


def test_build_sh_parses():
    result = subprocess.run(["bash", "-n", str(DEPLOY / "build.sh")], cwd=ROOT)
    assert result.returncode == 0


def test_verify_accepts_published_api():
    result = subprocess.run([sys.executable, str(VERIFY)], cwd=ROOT, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "networks" in result.stdout


def test_verify_rejects_missing_network(tmp_path):
    api = tmp_path / "docs" / "site" / "api" / "v1"
    api.mkdir(parents=True)
    shutil.copy(ROOT / "docs/site/api/v1/index.json", api / "index.json")
    manifest = json.loads((api / "index.json").read_text(encoding="utf-8"))
    del manifest["networks"]["p25"]
    (api / "index.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(VERIFY)], cwd=tmp_path, capture_output=True, text=True
    )
    assert result.returncode != 0
    assert "missing networks ['p25']" in result.stderr


VERIFY_ALLSTAR = DEPLOY / "verify_allstar.py"


def _run_verify_allstar(cwd):
    return subprocess.run(
        [sys.executable, str(VERIFY_ALLSTAR)], cwd=cwd, capture_output=True, text=True
    )


def _write_allstar(tmp_path, nodes, count=None):
    api = tmp_path / "docs" / "site" / "api" / "v1"
    api.mkdir(parents=True)
    doc = {
        "api_version": "v1",
        "count": len(nodes) if count is None else count,
        "nodes": nodes,
    }
    (api / "allstar.json").write_text(json.dumps(doc), encoding="utf-8")


def test_verify_allstar_accepts_absent(tmp_path):
    assert _run_verify_allstar(tmp_path).returncode == 0


def test_verify_allstar_rejects_small(tmp_path):
    _write_allstar(tmp_path, [{"node": str(n)} for n in range(10)])
    result = _run_verify_allstar(tmp_path)
    assert result.returncode == 1
    assert "refusing" in result.stderr


def test_verify_allstar_accepts_real_shape(tmp_path):
    _write_allstar(tmp_path, [{"node": str(n)} for n in range(1000, 31000)])
    result = _run_verify_allstar(tmp_path)
    assert result.returncode == 0, result.stderr


def test_verify_allstar_rejects_non_numeric_node(tmp_path):
    nodes = [{"node": str(n)} for n in range(1000, 31000)]
    nodes[5]["node"] = "12a"
    _write_allstar(tmp_path, nodes)
    assert _run_verify_allstar(tmp_path).returncode == 1


def test_build_sh_isolates_allstar():
    text = (DEPLOY / "build.sh").read_text(encoding="utf-8")
    assert text.index("hamcall-db-allstar") > text.index("verify.py")
    block = re.search(r"if ! \{.*?\n\s*fi\n", text, re.S)
    assert block, "allstar step must sit inside an `if !` block"
    assert "hamcall-db-allstar" in block.group(0)
    assert 'git checkout -q -- "$ALLSTAR"' in block.group(0)
    assert text.index("hamcall-db-allstar") < text.index("git status --porcelain")


def test_build_sh_commits_untracked_api_files():
    # `git diff --quiet` ignores untracked files, so a first-run allstar.json would
    # never be committed while the reflectors were unchanged.
    text = (DEPLOY / "build.sh").read_text(encoding="utf-8")
    assert '[ -z "$(git status --porcelain -- docs/site/api)" ]' in text
    assert "git diff --quiet" not in text


def test_build_sh_runs_repo_verify():
    text = (DEPLOY / "build.sh").read_text(encoding="utf-8")
    assert "deploy/vps/verify.py" in text
    assert "/opt/hamcall-db/verify.py" not in text


def test_no_secrets_in_deploy():
    pattern = re.compile(r"(?i)dvref_api_token\s*=")
    for path in DEPLOY.iterdir():
        assert not pattern.search(path.read_text(encoding="utf-8")), path.name


VERIFY_ECHOLINK = DEPLOY / "verify_echolink.py"


def _run_verify_echolink(cwd):
    return subprocess.run(
        [sys.executable, str(VERIFY_ECHOLINK)], cwd=cwd, capture_output=True, text=True
    )


def _echolink_rows(n=3000, links=1000, conferences=100):
    calls = [("conference", f"*SAMPLE{i}*") for i in range(conferences)]
    calls += [("link", f"Q{i}AA-L") for i in range(links)]
    calls += [("repeater", f"Q{i}AA-R") for i in range(n - links - conferences)]
    return [
        {"node": str(i), "callsign": call, "type": kind} for i, (kind, call) in enumerate(calls)
    ]


def _write_echolink(tmp_path, stations, count=None):
    api = tmp_path / "docs" / "site" / "api" / "v1"
    api.mkdir(parents=True)
    doc = {
        "api_version": "v1",
        "count": len(stations) if count is None else count,
        "stations": stations,
    }
    (api / "echolink.json").write_text(json.dumps(doc), encoding="utf-8")


def test_verify_echolink_accepts_absent(tmp_path):
    assert _run_verify_echolink(tmp_path).returncode == 0


def test_verify_echolink_accepts_real_shape(tmp_path):
    _write_echolink(tmp_path, _echolink_rows())
    result = _run_verify_echolink(tmp_path)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "bad",
    [
        {"node": "1", "callsign": "Q0USR", "type": "repeater"},
        {"node": "1", "callsign": "Q0USR", "type": "user"},
        {"node": "1", "callsign": "Q0AAA-L", "type": "repeater"},
        {"node": "1x", "callsign": "Q0AAA-R", "type": "repeater"},
    ],
)
def test_verify_echolink_rejects_a_bad_row(tmp_path, bad):
    rows = _echolink_rows()
    rows[5] = bad
    _write_echolink(tmp_path, rows)
    result = _run_verify_echolink(tmp_path)
    assert result.returncode == 1
    assert "refusing" in result.stderr
    assert "Q0USR" not in result.stderr


@pytest.mark.parametrize(("n", "count"), [(2999, None), (3000, 3001)])
def test_verify_echolink_rejects_too_few_or_a_wrong_count(tmp_path, n, count):
    _write_echolink(tmp_path, _echolink_rows(n), count)
    assert _run_verify_echolink(tmp_path).returncode == 1


@pytest.mark.parametrize(
    "shares", [{"conferences": 0}, {"conferences": 99}, {"links": 999}, {"links": 1901}]
)
def test_verify_echolink_requires_all_three_types(tmp_path, shares):
    _write_echolink(tmp_path, _echolink_rows(**shares))
    result = _run_verify_echolink(tmp_path)
    assert result.returncode == 1
    assert "refusing" in result.stderr


VERIFY_SATELLITES = DEPLOY / "verify_satellites.py"


def _run_verify_satellites(cwd, *args):
    return subprocess.run(
        [sys.executable, str(VERIFY_SATELLITES), *args], cwd=cwd, capture_output=True, text=True
    )


def _element_text(numbers):
    entries = []
    for number in numbers:
        line1, line2 = tle_from_omm(
            {
                "OBJECT_ID": "2026-001A",
                "EPOCH": "2026-12-22T00:00:00",
                "MEAN_MOTION": "15.5",
                "ECCENTRICITY": ".0001",
                "INCLINATION": "53",
                "RA_OF_ASC_NODE": "1",
                "ARG_OF_PERICENTER": "2",
                "MEAN_ANOMALY": "3",
                "NORAD_CAT_ID": str(number),
                "ELEMENT_SET_NO": "999",
                "REV_AT_EPOCH": "1",
                "BSTAR": "0",
                "MEAN_MOTION_DOT": "0",
                "MEAN_MOTION_DDOT": "0",
            }
        )
        entries.append((number, f"SAT {number}", line1, line2))
    return three_line_text(entries)


def _satellite_files():
    """A good set of all five files."""
    rows = [
        {
            "norad_id": n,
            "amateur": n <= 100,
            "transmitters": [
                {"amateur": n <= 100, "uplink_low": 1 if n <= 100 else None, "uplink_high": None}
            ],
        }
        for n in range(1, 801)
    ]
    return {
        "satellites.json": {
            "api_version": "v1",
            "license": "CC BY-SA 4.0",
            "count": 800,
            "amateur_count": 100,
            "satellites": rows,
        },
        "all.txt": _element_text(range(1, 801)),
        "amateur.txt": _element_text(range(1, 101)),
        "starlink.json": {
            "api_version": "v1",
            "license": "none-stated",
            "attribution": "Starlink orbital elements from CelesTrak.",
            "count": 5000,
        },
        "starlink.txt": _element_text(range(100_000, 105_000)),
    }


@pytest.fixture(scope="module")
def satellite_files():
    return _satellite_files()


def _write_satellites(tmp_path, files):
    folder = tmp_path / "docs" / "site" / "api" / "v1" / "satellites"
    folder.mkdir(parents=True)
    for name, content in files.items():
        text = content if isinstance(content, str) else json.dumps(content)
        (folder / name).write_text(text, encoding="utf-8")


def _damaged(files, name, change):
    files = copy.deepcopy(files)
    files[name] = change(files[name])
    if files[name] is None:
        del files[name]
    return files


@pytest.mark.parametrize("args", [(), ("satnogs",), ("starlink",)])
def test_verify_satellites_accepts_absent_and_good(tmp_path, satellite_files, args):
    assert _run_verify_satellites(tmp_path, *args).returncode == 0
    _write_satellites(tmp_path, satellite_files)
    result = _run_verify_satellites(tmp_path, *args)
    assert result.returncode == 0, result.stderr
    assert "satellites" in result.stdout


def _set(key, value):
    return lambda doc: doc | {key: value}


def _bad_uplink(doc):
    doc["satellites"][500]["transmitters"][0]["uplink_low"] = 145000000
    return doc


def _swap_checksum(text):
    lines = text.splitlines()
    lines[1] = lines[1][:-1] + str((int(lines[1][-1]) + 1) % 10)
    return "\n".join(lines) + "\n"


def _drop_entry(text):
    return "".join(text.splitlines(keepends=True)[3:])


SATNOGS_DAMAGE = [
    ("satellites.json", lambda doc: None),
    ("satellites.json", lambda doc: "{"),
    ("satellites.json", lambda doc: "[]"),
    ("satellites.json", _set("count", 801)),
    ("satellites.json", _set("amateur_count", 99)),
    ("satellites.json", _set("license", "none-stated")),
    ("satellites.json", _set("satellites", "x")),
    ("satellites.json", _bad_uplink),
    ("all.txt", lambda text: None),
    ("all.txt", _swap_checksum),
    ("all.txt", _drop_entry),
    ("all.txt", lambda text: text[:-20]),
    ("amateur.txt", _drop_entry),
    ("amateur.txt", lambda text: ""),
]
STARLINK_DAMAGE = [
    ("starlink.json", lambda doc: None),
    ("starlink.json", _set("count", 5001)),
    ("starlink.json", _set("license", "CC BY-SA 4.0")),
    ("starlink.json", _set("attribution", "")),
    ("starlink.json", lambda doc: {k: v for k, v in doc.items() if k != "attribution"}),
    ("starlink.json", _set("satellites", [])),
    ("starlink.txt", lambda text: None),
    ("starlink.txt", _swap_checksum),
    ("starlink.txt", _drop_entry),
    ("starlink.txt", lambda text: text + "\n".join(text.splitlines()[:3]) + "\n"),
]


@pytest.mark.parametrize(
    ("which", "other", "damage"),
    [("satnogs", "starlink", d) for d in SATNOGS_DAMAGE]
    + [("starlink", "satnogs", d) for d in STARLINK_DAMAGE],
)
def test_verify_satellites_rejects_damage_in_the_set_it_checks(
    tmp_path, satellite_files, which, other, damage
):
    _write_satellites(tmp_path, _damaged(satellite_files, *damage))
    for args in ((), (which,)):
        result = _run_verify_satellites(tmp_path, *args)
        assert result.returncode == 1
        assert "refusing" in result.stderr
        assert "Traceback" not in result.stderr
    assert _run_verify_satellites(tmp_path, other).returncode == 0


def test_verify_satellites_rejects_too_few_starlinks(tmp_path, satellite_files):
    files = satellite_files | {
        "starlink.json": satellite_files["starlink.json"] | {"count": 4999},
        "starlink.txt": _drop_entry(satellite_files["starlink.txt"]),
    }
    _write_satellites(tmp_path, files)
    result = _run_verify_satellites(tmp_path, "starlink")
    assert result.returncode == 1 and "expected >= 5000" in result.stderr


def test_verify_satellites_rejects_an_unknown_set(tmp_path):
    assert _run_verify_satellites(tmp_path, "gps").returncode != 0


def test_verify_satellites_accepts_published_api():
    result = _run_verify_satellites(ROOT)
    assert result.returncode == 0, result.stderr
