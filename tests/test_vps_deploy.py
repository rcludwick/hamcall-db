"""Pin the my-vps nightly reflector job that lives in deploy/vps/."""

import json
import pathlib
import re
import shutil
import subprocess
import sys

import pytest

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
