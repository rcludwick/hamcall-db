"""The US grid table and county outlines in the repo pass the checks of the command that made them.

These read the two committed files, and need no network and no pyogrio.
"""

from __future__ import annotations

import polars as pl
import pytest

from hamcall_db.build_us_locations import check_locations
from hamcall_db.us_locations import GRID_TABLE_PATH, load_outlines


@pytest.fixture(scope="module")
def table() -> pl.DataFrame:
    return pl.read_parquet(GRID_TABLE_PATH)


def test_both_files_pass_every_check(table: pl.DataFrame) -> None:
    assert check_locations(table, load_outlines()) == []


def test_the_table_has_exactly_the_promised_columns(table: pl.DataFrame) -> None:
    assert dict(table.schema) == {
        "grid6": pl.String,
        "country": pl.String,
        "dxcc": pl.Int16,
        "state": pl.String,
        "county_fips": pl.String,
        "county": pl.String,
        "tqsl_county": pl.String,
        "cq_zone": pl.Int8,
        "itu_zone": pl.Int8,
        "area_share": pl.Float32,
        "is_main": pl.Boolean,
    }


def test_every_cell_name_is_well_formed(table: pl.DataFrame) -> None:
    assert table["grid6"].null_count() == 0
    odd = table.filter(~pl.col("grid6").str.contains("^[A-R]{2}[0-9]{2}[a-x]{2}$"))
    assert odd["grid6"].to_list() == []
