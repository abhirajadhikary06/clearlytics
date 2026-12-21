"""Tests for data quality assessment engine."""
from __future__ import annotations

import polars as pl

from utils.quality import run_data_quality_checks


def test_all_quality_checks_and_non_mutation():
    df = pl.DataFrame(
        {
            "metric": [10.0, 11.0, 12.0, 10.0, 11.0, 12.0, 10.0, 500.0],
            "constant_col": ["same"] * 8,
            "all_null": [None] * 8,
            "missing_some": ["a", None, "b", "a", None, "b", "a", "c"],
            "mixed_str": ["10", "20", "30", "40", "50", "60", "70", "N/A"],
        }
    )
    # Add an exact duplicate row
    df = pl.concat([df, df.head(1)])
    snapshot = df.clone()

    report = run_data_quality_checks(df, iqr_multiplier=1.5, high_cardinality_threshold=50)
    summary = report["summary"]

    assert summary["rows"] == 9
    assert summary["columns"] == 5
    assert summary["duplicate_rows"] == 1
    assert summary["empty_column_count"] == 1
    assert summary["constant_column_count"] == 1
    assert summary["outlier_column_count"] == 1
    assert summary["type_issue_count"] == 1
    assert 0.0 <= summary["quality_score"] <= 100.0

    # Verify bounded examples & details
    assert report["empty_columns"][0]["column"] == "all_null"
    assert report["constant_columns"][0]["column"] == "constant_col"
    assert 500.0 in report["outlier_columns"][0]["examples"]
    assert "N/A" in report["type_issue_columns"][0]["examples"]

    # Source dataset never mutated
    assert df.equals(snapshot)


def test_high_cardinality_threshold_configurable():
    df = pl.DataFrame({"code": [f"id_{i}" for i in range(10)]})
    strict = run_data_quality_checks(df, high_cardinality_threshold=5)
    relaxed = run_data_quality_checks(df, high_cardinality_threshold=50)

    assert strict["summary"]["high_cardinality_count"] == 1
    assert relaxed["summary"]["high_cardinality_count"] == 0


def test_empty_and_single_row_datasets_do_not_crash():
    empty = pl.DataFrame(schema={"a": pl.Float64, "b": pl.String})
    res_empty = run_data_quality_checks(empty)
    assert res_empty["summary"]["rows"] == 0
    assert res_empty["summary"]["empty_column_count"] == 2
    assert res_empty["summary"]["duplicate_rows"] == 0

    single = pl.DataFrame({"a": [42.0], "b": ["only"]})
    res_single = run_data_quality_checks(single)
    assert res_single["summary"]["rows"] == 1
    assert res_single["summary"]["duplicate_rows"] == 0
    assert res_single["summary"]["outlier_column_count"] == 0
