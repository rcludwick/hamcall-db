"""Guard the monthly workflow that rebuilds the US park tables and commits them to main.

No person reads the tables before they are committed, so these tests check what keeps a bad
run from publishing: the refresh command's own checks stay on, the table tests run before
the commit (a push made with ``GITHUB_TOKEN`` starts no CI), and only the tables are staged.
The commit script is also run for real against throwaway local repositories.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
import yaml

_WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
_WORKFLOW = _WORKFLOWS / "park-grids.yml"
_TABLE = "hamcall_db/data/us_park_grids.csv"
_COUNTIES = "hamcall_db/data/us_park_counties.csv"


def _text() -> str:
    return _WORKFLOW.read_text(encoding="utf-8")


def _document() -> dict:
    return yaml.safe_load(_text())


def _job() -> dict:
    (job,) = _document()["jobs"].values()
    return job


def _runs() -> list[str]:
    return [step["run"] for step in _job()["steps"] if "run" in step]


def _commit_script() -> str:
    (script,) = [run for run in _runs() if "git commit" in run]
    return script


def test_runs_monthly_and_by_hand() -> None:
    document = _document()
    triggers = document.get("on", document.get(True))  # YAML 1.1 reads `on` as true
    assert set(triggers) == {"schedule", "workflow_dispatch"}
    assert triggers["schedule"] == [{"cron": "40 3 2 * *"}]


def test_runs_only_on_main() -> None:
    # A run started by hand on another branch would commit the table to that branch.
    assert _job()["if"] == "github.ref == 'refs/heads/main'"


def test_may_only_write_contents() -> None:
    assert _document()["permissions"] == {"contents": "write"}
    assert "permissions" not in _job()


def test_runs_on_a_github_runner_with_a_time_limit() -> None:
    assert _job()["runs-on"] == "ubuntu-latest"
    assert _job()["timeout-minutes"] == 360  # the most a GitHub runner allows
    assert "concurrency" in _document()


def test_keeps_trying_the_download_for_4_hours() -> None:
    (refresh,) = [run for run in _runs() if "hamcall-db-park-grids" in run]
    assert "--retry-hours 4" in refresh


def test_installs_the_padus_group_and_keeps_the_shrink_check() -> None:
    runs = "\n".join(_runs())
    assert "uv sync --locked --group padus" in runs
    assert "uv run --group padus hamcall-db-park-grids" in runs
    assert "--accept-shrink" not in _text()


@pytest.mark.parametrize("tests", ["test_park_grid_table.py", "test_park_county_table.py"])
def test_tests_both_new_tables_before_committing_them(tests: str) -> None:
    runs = _runs()
    order = [
        next(i for i, run in enumerate(runs) if marker in run)
        for marker in ("hamcall-db-park-grids", f"tests/{tests}", "git commit")
    ]
    assert order == sorted(order)
    assert "continue-on-error" not in _text()
    assert "always()" not in _text()


def test_stages_only_the_two_tables_and_never_forces() -> None:
    adds = [line.strip() for run in _runs() for line in run.splitlines() if "git add" in line]
    assert adds == ['git add -- "$GRIDS" "$COUNTIES"']
    assert f"GRIDS={_TABLE}" in _commit_script()
    assert f"COUNTIES={_COUNTIES}" in _commit_script()
    assert "--force" not in _text()
    assert "commit -a" not in _text()


# --- the commit script, run for real --------------------------------------------------


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, env=_env(), check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _env(*path_first: Path) -> dict[str, str]:
    path = os.pathsep.join([*map(str, path_first), os.environ["PATH"]])
    return {
        **os.environ,
        "PATH": path,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": "test",
        "GIT_AUTHOR_EMAIL": "test@example.invalid",
        "GIT_COMMITTER_NAME": "test",
        "GIT_COMMITTER_EMAIL": "test@example.invalid",
    }


def _repos(tmp_path: Path) -> tuple[Path, Path]:
    """A bare "remote" holding the tables, and the job's clone of it."""
    remote, job = tmp_path / "remote.git", tmp_path / "job"
    _git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    _git(tmp_path, "clone", str(remote), str(job))
    table = job / _TABLE
    table.parent.mkdir(parents=True)
    table.write_text("old\n")
    (job / _COUNTIES).write_text("old\n")
    _git(job, "add", _TABLE, _COUNTIES)
    _git(job, "commit", "-m", "start")
    _git(job, "push", "origin", "HEAD:main")
    _git(job, "branch", "--set-upstream-to=origin/main")
    return remote, job


def _commit(tmp_path: Path, job: Path) -> subprocess.CompletedProcess[str]:
    shims = tmp_path / "bin"
    shims.mkdir(exist_ok=True)
    sleep = shims / "sleep"  # so the retries don't wait
    sleep.write_text("#!/bin/sh\nexit 0\n")
    sleep.chmod(0o755)
    return subprocess.run(
        ["bash", "-c", _commit_script()],
        cwd=job,
        env=_env(shims),
        capture_output=True,
        text=True,
    )


def test_unchanged_tables_make_no_commit(tmp_path: Path) -> None:
    remote, job = _repos(tmp_path)
    before = _git(remote, "rev-parse", "main")
    assert _commit(tmp_path, job).returncode == 0
    assert _git(remote, "rev-parse", "main") == before


@pytest.mark.parametrize("changed", [[_TABLE], [_COUNTIES], [_COUNTIES, _TABLE]])
def test_changed_tables_are_pushed_alone_on_top_of_a_newer_main(
    tmp_path: Path, changed: list[str]
) -> None:
    remote, job = _repos(tmp_path)
    other = tmp_path / "other"  # another job pushes while this one is running
    _git(tmp_path, "clone", str(remote), str(other))
    (other / "reflectors.json").write_text("{}\n")
    _git(other, "add", "reflectors.json")
    _git(other, "commit", "-m", "reflectors")
    _git(other, "push")

    for name in changed:
        (job / name).write_text("new\n")
    (job / "stray.txt").write_text("not for publishing\n")
    result = _commit(tmp_path, job)

    assert result.returncode == 0, result.stderr
    assert _git(remote, "show", "--name-only", "--format=", "main").splitlines() == changed
    assert _git(remote, "log", "--format=%s", "main").splitlines()[1] == "reflectors"
    assert _git(remote, "log", "-1", "--format=%s", "main").startswith(
        "park grids: refresh tables ("
    )
    assert _git(remote, "log", "-1", "--format=%an", "main") == "test"


def test_a_push_that_keeps_failing_ends_the_job_red(tmp_path: Path) -> None:
    remote, job = _repos(tmp_path)
    attempts = tmp_path / "attempts"
    hook = remote / "hooks" / "pre-receive"
    hook.write_text(f'#!/bin/sh\necho x >> "{attempts}"\nexit 1\n')
    hook.chmod(0o755)
    before = _git(remote, "rev-parse", "main")

    (job / _TABLE).write_text("new\n")
    result = _commit(tmp_path, job)

    assert result.returncode != 0
    assert "::error::" in result.stdout
    assert len(attempts.read_text().splitlines()) == 5
    assert _git(remote, "rev-parse", "main") == before


def test_release_notes_no_longer_promise_only_point_grids() -> None:
    text = (_WORKFLOWS / "release.yml").read_text(encoding="utf-8")
    assert "Indicative point grids" not in text
    assert "every grid the park touches" not in text
    assert "can be incomplete" in text
    assert "PAD-US 4.1" in text
