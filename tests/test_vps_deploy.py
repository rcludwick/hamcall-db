"""Pin the my-vps nightly reflector job that lives in deploy/vps/."""

import copy
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time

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
    assert 'restore "$API/allstar.json"' in block.group(0)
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


# --- build.sh, run for real against a scratch repository -----------------------

API = "docs/site/api/v1"
REFLECTORS = f"{API}/index.json"
STEP_FILES = {
    "allstar": [f"{API}/allstar.json"],
    "echolink": [f"{API}/echolink.json"],
    "satellites": [
        f"{API}/satellites/{name}" for name in ("satellites.json", "amateur.txt", "all.txt")
    ],
    "starlink": [f"{API}/satellites/{name}" for name in ("starlink.txt", "starlink.json")],
}
NEW_STEPS = ["echolink", "satellites", "starlink"]

# Stands in for uv. A build command writes "new" into the files its step owns. FAIL_BUILD
# names a step that writes them, plus the temp files of a killed build, and then fails;
# FAIL_VERIFY names a step whose check fails.
UV_STUB = (
    f"""#!/usr/bin/env bash
echo "uv $*" >> "$CALLS"
[ "$1" = sync ] && exit 0
shift
if [ "$1" = python ]; then
  case "$2 ${{3:-}}" in
    *verify_allstar.py*) step=allstar ;;
    *verify_echolink.py*) step=echolink ;;
    *"verify_satellites.py satnogs") step=satellites ;;
    *"verify_satellites.py starlink") step=starlink ;;
    *verify.py*) exit 0 ;;
    *) exit 64 ;;
  esac
  [ "${{FAIL_VERIFY:-}}" != "$step" ]
  exit
fi
step=${{1#hamcall-db-}}
case $step in
  reflectors) files="{REFLECTORS}" ;;
"""
    + "".join(f'  {step}) files="{" ".join(files)}" ;;\n' for step, files in STEP_FILES.items())
    + f"""  *) exit 64 ;;
esac
for file in $files; do mkdir -p "$(dirname "$file")"; echo new > "$file"; done
if [ "${{FAIL_BUILD:-}}" = "$step" ]; then
  mkdir -p {API}/satellites/.staging-x/new
  echo junk > {API}/satellites/.staging-x/new/all.txt
  echo junk > {API}/.echolink.json.abc123
  exit 1
fi
"""
)

TIMEOUT_STUB = """#!/usr/bin/env bash
echo "timeout $*" >> "$CALLS"
[ "$1" = -k ] && shift 2
shift
exec "$@"
"""


def _git(cwd, *args):
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return result.stdout


class Nightly:
    """A scratch origin, the box's clone of it, and stand-ins for uv and timeout."""

    def __init__(self, tmp_path, committed):
        self.tmp = tmp_path
        self.origin = tmp_path / "origin.git"
        self.repo = tmp_path / "repo"
        self.stamp = tmp_path / "celestrak.stamp"
        self.calls = tmp_path / "calls"
        self.env = {
            **os.environ,
            "HDB_REPO": str(self.repo),
            "HDB_ENV": str(tmp_path / "env"),
            "HDB_CELESTRAK_STAMP": str(self.stamp),
            "HDB_BIN": str(tmp_path / "bin"),
            "HDB_HOME": str(tmp_path),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": str(tmp_path / "gitconfig"),
            "CALLS": str(self.calls),
        }
        (tmp_path / "env").write_text("", encoding="utf-8")
        (tmp_path / "gitconfig").write_text(
            "[user]\nname = test\nemail = test@example.invalid\n", encoding="utf-8"
        )
        (tmp_path / "bin").mkdir()
        for name, text in (("uv", UV_STUB), ("timeout", TIMEOUT_STUB)):
            (tmp_path / "bin" / name).write_text(text, encoding="utf-8")
            (tmp_path / "bin" / name).chmod(0o755)

        _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(self.origin))
        _git(tmp_path, "clone", "-q", str(self.origin), str(self.repo))
        _git(self.repo, "config", "user.name", "test")
        _git(self.repo, "config", "user.email", "test@example.invalid")
        shutil.copy(ROOT / ".gitignore", self.repo / ".gitignore")
        for path in [REFLECTORS, *committed]:
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_text("old\n", encoding="utf-8")
        _git(self.repo, "add", "-A")
        _git(self.repo, "commit", "-qm", "start")
        _git(self.repo, "push", "-q", "origin", "HEAD:main")

    def run(self, **env):
        return subprocess.run(
            ["bash", str(DEPLOY / "build.sh")],
            cwd=self.tmp,
            env=self.env | env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def published(self):
        """Every API file on origin's main, with its content."""
        names = _git(self.origin, "ls-tree", "-r", "--name-only", "main", "docs/site/api")
        return {n: _git(self.origin, "show", f"main:{n}").strip() for n in names.splitlines()}

    def stamp_age(self, minutes):
        self.stamp.touch()
        then = time.time() - minutes * 60
        os.utime(self.stamp, (then, then))


ALL_STEP_FILES = [f for files in STEP_FILES.values() for f in files]


def _expected(failed, *, committed):
    expected = {REFLECTORS: "new"}
    for step, files in STEP_FILES.items():
        for path in files:
            if step != failed:
                expected[path] = "new"
            elif committed:
                expected[path] = "old"
    return expected


@pytest.mark.parametrize("committed", [True, False], ids=["tracked", "untracked"])
def test_build_sh_publishes_every_step(tmp_path, committed):
    job = Nightly(tmp_path, ALL_STEP_FILES if committed else [])
    result = job.run()
    assert result.returncode == 0, result.stderr
    assert "WARNING" not in result.stderr
    assert job.published() == _expected(None, committed=committed)


@pytest.mark.parametrize("committed", [True, False], ids=["tracked", "untracked"])
@pytest.mark.parametrize("how", ["FAIL_BUILD", "FAIL_VERIFY"])
@pytest.mark.parametrize("step", list(STEP_FILES))
def test_build_sh_a_failed_step_puts_back_only_its_own_files(tmp_path, step, how, committed):
    job = Nightly(tmp_path, ALL_STEP_FILES if committed else [])
    result = job.run(**{how: step})
    assert result.returncode == 0, result.stderr
    assert f"WARNING: {'satnogs' if step == 'satellites' else step} step failed" in result.stderr
    # Exactly these: nothing else from the failed step, no temp file, no staging folder.
    assert job.published() == _expected(step, committed=committed)


def test_build_sh_restores_the_tracked_files_of_a_half_tracked_set(tmp_path):
    tracked = f"{API}/satellites/satellites.json"
    job = Nightly(tmp_path, [tracked])
    assert job.run(FAIL_BUILD="satellites").returncode == 0
    published = job.published()
    assert published[tracked] == "old"
    assert not set(STEP_FILES["satellites"][1:]) & set(published)


def test_build_sh_puts_a_time_limit_on_the_new_builds(tmp_path):
    job = Nightly(tmp_path, [])
    assert job.run().returncode == 0
    limited = [c for c in job.calls.read_text().splitlines() if c.startswith("timeout ")]
    assert limited == [
        f"timeout -k 30s 10m uv run hamcall-db-{step} --out {API}" for step in NEW_STEPS
    ]


@pytest.mark.parametrize(("age", "asked"), [(None, True), (130, True), (110, False), (0, False)])
def test_build_sh_asks_celestrak_at_most_every_two_hours(tmp_path, age, asked):
    job = Nightly(tmp_path, STEP_FILES["starlink"])
    if age is not None:
        job.stamp_age(age)
    before = job.stamp.stat().st_mtime if age is not None else None
    result = job.run()
    assert result.returncode == 0, result.stderr
    assert ("hamcall-db-starlink" in job.calls.read_text()) is asked
    assert ("less than 2 hours ago" in result.stdout) is not asked
    assert "WARNING" not in result.stderr
    published = job.published()
    assert {published[p] for p in STEP_FILES["starlink"]} == {"new" if asked else "old"}
    assert published[f"{API}/echolink.json"] == "new"
    if not asked:
        assert job.stamp.stat().st_mtime == before


def test_build_sh_stamps_before_a_request_that_fails(tmp_path):
    job = Nightly(tmp_path, [])
    assert job.run(FAIL_BUILD="starlink").returncode == 0
    job.calls.unlink()
    assert job.run().returncode == 0
    assert "hamcall-db-starlink" not in job.calls.read_text()


def test_build_sh_without_a_stamp_makes_no_request_and_goes_on(tmp_path):
    job = Nightly(tmp_path, [])
    result = job.run(HDB_CELESTRAK_STAMP=str(tmp_path / "no-such-folder" / "stamp"))
    assert result.returncode == 0, result.stderr
    assert "skipping starlink" in result.stderr
    assert "hamcall-db-starlink" not in job.calls.read_text()
    assert f"{API}/echolink.json" in job.published()


@pytest.mark.parametrize("skip", ["asked lately", "no stamp"])
def test_build_sh_a_skipped_starlink_step_puts_its_files_back(tmp_path, skip):
    job = Nightly(tmp_path, [])
    # Left by a run that was killed between the build and its check.
    for path in STEP_FILES["starlink"]:
        (job.repo / path).parent.mkdir(parents=True, exist_ok=True)
        (job.repo / path).write_text("unchecked\n", encoding="utf-8")
    if skip == "asked lately":
        job.stamp_age(0)
        result = job.run()
    else:
        result = job.run(HDB_CELESTRAK_STAMP=str(tmp_path / "no-such-folder" / "stamp"))
    assert result.returncode == 0, result.stderr
    assert "hamcall-db-starlink" not in job.calls.read_text()
    assert not set(STEP_FILES["starlink"]) & set(job.published())


@pytest.mark.parametrize(
    "path",
    [
        f"{API}/.echolink.json.k3j2_x9q",
        f"{API}/.staging-ab12/new/echolink.json",
        f"{API}/satellites/.staging-ab12/new/all.txt",
        f"{API}/satellites/.staging-ab12/old/starlink.json",
    ],
)
def test_leftovers_of_a_killed_build_are_ignored(path):
    result = subprocess.run(["git", "check-ignore", "-q", "--no-index", path], cwd=ROOT)
    assert result.returncode == 0, f"{path} would be committed"


def test_no_published_api_file_is_ignored():
    paths = [p.relative_to(ROOT).as_posix() for p in (ROOT / API).rglob("*") if p.is_file()]
    paths += [*ALL_STEP_FILES, f"{API}/reflectors/dmr/some.json.net/talkgroups.json"]
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "--stdin"],
        cwd=ROOT,
        input="\n".join(paths),
        capture_output=True,
        text=True,
    )
    assert result.stdout == ""
