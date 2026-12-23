"""Tests for the hamcall-db-starlink command (api/v1/satellites/starlink.*).

The rows in tests/fixtures/celestrak/ are invented. Nothing here leaves this machine: the
tests of the real fetcher talk to a throwaway server on localhost.
"""

from __future__ import annotations

import gzip
import http.client
import json
import os
import threading
import urllib.error
from collections.abc import Iterator
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from typer.testing import CliRunner

from hamcall_db import build_starlink
from hamcall_db.build_starlink import app
from hamcall_db.tle import checksum_ok, pair_catalog_number

FIXTURE = (Path(__file__).parent / "fixtures" / "celestrak" / "starlink.csv").read_bytes()
HEADER, *ROWS = FIXTURE.decode().splitlines()
TODAY = date(2026, 12, 22)


def _csv(*rows: str, header: str = HEADER) -> bytes:
    return "".join(f"{line}\r\n" for line in (header, *rows)).encode()


def _row(row: str, **changes: str) -> str:
    fields = dict(zip(HEADER.split(","), row.split(","), strict=True)) | changes
    return ",".join(fields.values())


@pytest.fixture
def source(monkeypatch: pytest.MonkeyPatch) -> dict:
    state: dict = {"reply": FIXTURE, "calls": []}

    def fetch(url: str) -> bytes:
        state["calls"].append(url)
        if isinstance(state["reply"], Exception):
            raise state["reply"]
        return state["reply"]

    monkeypatch.setattr(build_starlink, "FETCHER", fetch)
    monkeypatch.setattr(build_starlink, "MIN_SATELLITES", 2)
    return state


def _run(out: Path, today: date = TODAY):
    return CliRunner().invoke(app, ["--out", str(out), "--today", today.isoformat()])


def _files(out: Path) -> dict[str, bytes]:
    folder = out / "satellites"
    return {p.name: p.read_bytes() for p in folder.iterdir()} if folder.exists() else {}


def _entries(out: Path) -> list[tuple[str, int]]:
    lines = (out / "satellites" / "starlink.txt").read_text("ascii").splitlines()
    assert all(checksum_ok(line) for line in lines[1::3] + lines[2::3])
    return [
        (name, pair_catalog_number(one, two))
        for name, one, two in zip(lines[0::3], lines[1::3], lines[2::3], strict=True)
    ]


def test_writes_the_text_file_in_number_order_and_the_envelope(tmp_path: Path, source) -> None:
    result = _run(tmp_path)
    assert result.exit_code == 0, result.output
    assert source["calls"] == [
        "https://celestrak.org/NORAD/elements/gp.php?GROUP=starlink&FORMAT=csv"
    ]
    assert set(_files(tmp_path)) == {"starlink.txt", "starlink.json"}
    assert _entries(tmp_path) == [
        ("STARLINK-90001", 90001),
        ("STARLINK-90002", 90002),
        ("STARLINK-90003", 101391),
    ]
    assert "\nSTARLINK-90003\n1 A1391U 26001C   26356.25000000" in (
        tmp_path / "satellites" / "starlink.txt"
    ).read_text("ascii")
    doc = json.loads(_files(tmp_path)["starlink.json"])
    assert doc["count"] == 3
    assert doc["license"] == "none-stated"
    assert "CelesTrak" in doc["attribution"]
    assert doc["url"] == "satellites/starlink.txt"
    assert doc["generated"] == doc["sources"][0]["fetched"] == "2026-12-22"
    assert "satellites" not in doc


def test_the_satnogs_files_are_left_alone(tmp_path: Path, source) -> None:
    folder = tmp_path / "satellites"
    folder.mkdir()
    for name in ("satellites.json", "all.txt", "amateur.txt"):
        (folder / name).write_text("theirs")
    assert _run(tmp_path).exit_code == 0
    assert all(
        (folder / name).read_text() == "theirs"
        for name in ("satellites.json", "all.txt", "amateur.txt")
    )


def test_unchanged_data_leaves_the_files_alone(tmp_path: Path, source) -> None:
    assert _run(tmp_path).exit_code == 0
    folder = tmp_path / "satellites"
    for path in folder.iterdir():
        os.utime(path, (0, 0))
    before = _files(tmp_path)
    source["reply"] = _csv(*reversed(ROWS))
    assert _run(tmp_path, date(2026, 12, 23)).exit_code == 0
    assert _files(tmp_path) == before
    assert all(path.stat().st_mtime == 0 for path in folder.iterdir())


def test_new_elements_move_the_dates(tmp_path: Path, source) -> None:
    assert _run(tmp_path).exit_code == 0
    source["reply"] = _csv(_row(ROWS[0], MEAN_ANOMALY="1.0000"), *ROWS[1:])
    assert _run(tmp_path, date(2026, 12, 23)).exit_code == 0
    assert json.loads(_files(tmp_path)["starlink.json"])["generated"] == "2026-12-23"


def test_bad_rows_are_counted_and_skipped(tmp_path: Path, source) -> None:
    source["reply"] = _csv(
        *ROWS,
        _row(ROWS[0], NORAD_CAT_ID="90009", MEAN_MOTION="nan"),
        _row(ROWS[0], NORAD_CAT_ID="340000"),
        "STARLINK-SHORT,2026-001D",
        ROWS[1] + ",extra",
    )
    result = _run(tmp_path)
    assert result.exit_code == 0, result.output
    assert "bad_row=4" in result.output
    assert len(_entries(tmp_path)) == 3


@pytest.mark.parametrize("fresh_first", [True, False])
def test_one_entry_per_number_and_the_fresher_epoch_wins(
    tmp_path: Path, source, fresh_first: bool
) -> None:
    newer = _row(ROWS[1], OBJECT_NAME="NEWER", EPOCH="2026-12-22T12:00:00")
    pair = [newer, ROWS[1]] if fresh_first else [ROWS[1], newer]
    source["reply"] = _csv(*pair, ROWS[2])
    result = _run(tmp_path)
    assert result.exit_code == 0, result.output
    assert "duplicate_number=1" in result.output
    assert [name for name, _ in _entries(tmp_path)] == ["NEWER", "STARLINK-90002"]


def test_a_hostile_name_stays_one_short_line(tmp_path: Path, source) -> None:
    name = "1 99999U " + "x" * 100
    source["reply"] = _csv(_row(ROWS[0], OBJECT_NAME=name), ROWS[1])
    assert _run(tmp_path).exit_code == 0
    assert [len(n) <= 24 for n, _ in _entries(tmp_path)] == [True, True]


def test_email_addresses_are_removed_from_names(tmp_path: Path, source) -> None:
    source["reply"] = _csv(_row(ROWS[0], OBJECT_NAME="ME a@example.com"), ROWS[1])
    assert _run(tmp_path).exit_code == 0
    text = (tmp_path / "satellites" / "starlink.txt").read_text("ascii")
    assert "example.com" not in text
    assert "ME [email removed]" in text


@pytest.mark.parametrize(
    "reply",
    [
        urllib.error.URLError("down"),
        urllib.error.HTTPError("u", 403, "Forbidden", None, None),
        http.client.IncompleteRead(b""),
        ValueError("HTTP 204"),
        b"",
        b"GP data has not updated since your last successful download.",
        b"\xff\xfe\x00",
        _csv('"' + "x" * 200_000),
        # Cut off inside the last line, which would otherwise read as a shorter value.
        FIXTURE.rstrip(b"\r\n"),
        # A field holding a line break: a stray quote has swallowed rows.
        _csv(_row(ROWS[0], OBJECT_NAME='"a\r\nb"'), *ROWS[1:]),
        _csv(*ROWS[:2], _row(ROWS[2], BSTAR='"0\n0"')),
        _csv(ROWS[0] + ',"a\nb"', *ROWS[1:]),
        _csv(*ROWS, header=HEADER.replace("BSTAR", "DRAG")),
    ],
)
def test_a_failed_or_strange_reply_keeps_the_previous_files(tmp_path: Path, source, reply) -> None:
    assert _run(tmp_path).exit_code == 0
    before = _files(tmp_path)
    source["reply"] = reply
    source["calls"].clear()
    result = _run(tmp_path, date(2026, 12, 23))
    assert result.exit_code == 1
    assert isinstance(result.exception, SystemExit)
    assert _files(tmp_path) == before
    assert len(source["calls"]) == 1


def test_too_few_satellites_writes_nothing(tmp_path: Path, source, monkeypatch) -> None:
    monkeypatch.setattr(build_starlink, "MIN_SATELLITES", 4)
    assert _run(tmp_path).exit_code == 1
    assert not (tmp_path / "satellites").exists()


def test_a_sharp_drop_keeps_the_previous_files(tmp_path: Path, source) -> None:
    assert _run(tmp_path).exit_code == 0
    path = tmp_path / "satellites" / "starlink.json"
    path.write_text(json.dumps(json.loads(path.read_text()) | {"count": 100}))
    before = _files(tmp_path)
    result = _run(tmp_path, date(2026, 12, 23))
    assert result.exit_code == 1
    assert "shrank" in result.output
    assert _files(tmp_path) == before


def test_a_failed_rename_leaves_the_previous_pair(tmp_path: Path, source, monkeypatch) -> None:
    assert _run(tmp_path).exit_code == 0
    before = _files(tmp_path)
    source["reply"] = _csv(*ROWS[:2])
    replace, renames = os.replace, []

    def flaky(src, dst) -> None:
        if Path(src).parent.name == "new":
            renames.append(dst)
            if len(renames) == 2:
                raise OSError("disk trouble")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", flaky)
    assert _run(tmp_path, date(2026, 12, 23)).exit_code == 1
    assert len(renames) == 2
    assert _files(tmp_path) == before


# --- the real fetcher, against a server on localhost -----------------------------


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict]:
    state: dict = {"status": 200, "body": gzip.compress(FIXTURE), "headers": {}, "seen": []}
    state["headers"] = {"Content-Encoding": "gzip"}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state["seen"].append((self.path, dict(self.headers)))
            self.send_response(state["status"])
            headers = {"Content-Length": str(len(state["body"]))} | state["headers"]
            for name, value in headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(state["body"])

        def log_message(self, *args: object) -> None:
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("no_proxy", "*")
    monkeypatch.setattr(build_starlink, "FETCHER", None)
    monkeypatch.setattr(build_starlink, "MIN_SATELLITES", 2)
    monkeypatch.setattr(build_starlink, "URL", f"http://127.0.0.1:{httpd.server_port}/gp")
    yield state
    httpd.shutdown()
    httpd.server_close()


def test_the_fetcher_asks_for_gzip_and_names_only_the_project(tmp_path: Path, server) -> None:
    result = _run(tmp_path)
    assert result.exit_code == 0, result.output
    assert len(server["seen"]) == 1
    headers = server["seen"][0][1]
    assert headers["Accept-Encoding"] == "gzip"
    assert headers["User-Agent"] == "hamcall-db/0"
    assert len(_entries(tmp_path)) == 3


def test_the_fetcher_accepts_an_uncompressed_reply(tmp_path: Path, server) -> None:
    server["body"], server["headers"] = FIXTURE, {}
    assert _run(tmp_path).exit_code == 0


@pytest.mark.parametrize("status", [204, 206, 301, 302, 303, 307, 308, 403, 404, 429, 500, 503])
def test_any_other_status_exits_after_one_request(tmp_path: Path, server, status: int) -> None:
    server["status"] = status
    server["headers"] |= {"Location": "/elsewhere"}
    result = _run(tmp_path)
    assert result.exit_code == 1
    assert str(status) in result.output
    assert [path for path, _ in server["seen"]] == ["/gp"]
    assert not (tmp_path / "satellites").exists()


@pytest.mark.parametrize(
    ("body", "headers", "message"),
    [
        (gzip.compress(FIXTURE)[:-12], {"Content-Encoding": "gzip"}, "cut short"),
        (gzip.compress(FIXTURE) * 2, {"Content-Encoding": "gzip"}, "after the gzip"),
        (b"not gzip", {"Content-Encoding": "gzip"}, "decompressing"),
        (FIXTURE, {"Content-Encoding": "br"}, "encoding"),
        (FIXTURE, {"Content-Length": "999999"}, "cut short"),
        (gzip.compress(b"0" * 5000), {"Content-Encoding": "gzip"}, "unpacks to over"),
        (b"0" * 3000, {}, "is over"),
    ],
    ids=["cut-gzip", "two-streams", "not-gzip", "brotli", "short", "bomb", "big"],
)
def test_the_fetcher_refuses_a_damaged_or_oversized_reply(
    tmp_path: Path, server, monkeypatch, body: bytes, headers: dict, message: str
) -> None:
    monkeypatch.setattr(build_starlink, "MAX_BYTES", 2000)
    monkeypatch.setattr(build_starlink, "MAX_UNPACKED_BYTES", 4000)
    server["body"], server["headers"] = body, headers
    result = _run(tmp_path)
    assert result.exit_code == 1
    assert message in result.output
    assert len(server["seen"]) == 1
    assert not (tmp_path / "satellites").exists()
