"""Tests for the pota_park_counties writers: a Parquet file, and a table in the SQLite file."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import polars as pl

from hamcall_db.park_county_table import ParkCountyRecord
from hamcall_db.sqlite_writer import write_pota_park_counties_sqlite
from hamcall_db.writer import write_pota_park_counties_parquet

_COLUMNS = ["reference", "state", "county_fips", "county", "tqsl_county", "source", "confidence"]
_VALUES = [
    ("US-0001", "CO", "08013", "Boulder", "Boulder", "padus", "high"),  # keeps its leading 0
    ("US-0001", "CO", "08059", "Jefferson", "Jefferson", "pota-point", "low"),
    ("US-0002", "DC", "11001", "District of Columbia", None, "padus", "medium"),
]
ROWS = [ParkCountyRecord(*values) for values in _VALUES]


def _query(db: Path, sql: str) -> list[tuple]:
    con = sqlite3.connect(db)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def test_parquet_has_the_promised_columns_and_rows(tmp_path: Path) -> None:
    out = tmp_path / "new" / "counties.parquet"
    assert write_pota_park_counties_parquet(ROWS, out) == 3
    frame = pl.read_parquet(out)
    assert dict(frame.schema) == dict.fromkeys(_COLUMNS, pl.String)
    assert list(frame.schema) == _COLUMNS
    assert frame.rows() == _VALUES


def test_parquet_without_rows_keeps_its_columns(tmp_path: Path) -> None:
    out = tmp_path / "counties.parquet"
    assert write_pota_park_counties_parquet([], out) == 0
    assert dict(pl.read_parquet(out).schema) == dict.fromkeys(_COLUMNS, pl.String)


def test_sqlite_has_the_promised_columns_and_rows(tmp_path: Path) -> None:
    db = tmp_path / "hamcall.db"
    assert write_pota_park_counties_sqlite(iter(ROWS), db) == 3
    assert [row[1:3] for row in _query(db, "PRAGMA table_info(pota_park_counties)")] == [
        (column, "TEXT") for column in _COLUMNS
    ]
    assert _query(db, "SELECT * FROM pota_park_counties ORDER BY rowid") == _VALUES
    (index,) = _query(db, "PRAGMA index_list(pota_park_counties)")
    assert _query(db, f"PRAGMA index_info({index[1]})")[0][2] == "reference"


def test_sqlite_replaces_its_own_rows_and_leaves_other_tables_alone(tmp_path: Path) -> None:
    db = tmp_path / "hamcall.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE pota_park_grids (reference TEXT)")
    con.execute("INSERT INTO pota_park_grids VALUES ('US-0001')")
    con.commit()
    con.close()

    write_pota_park_counties_sqlite(ROWS, db)
    write_pota_park_counties_sqlite(ROWS[:1], db)

    assert _query(db, "SELECT * FROM pota_park_counties") == _VALUES[:1]
    assert _query(db, "SELECT * FROM pota_park_grids") == [("US-0001",)]
