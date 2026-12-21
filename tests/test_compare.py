"""Tests for dataset comparison engine and /compare route."""
from __future__ import annotations

import polars as pl
import pytest

from utils.compare import compare_datasets


def test_matching_schemas_deltas_and_categories():
    df_a = pl.DataFrame(
        {
            "region": ["North", "North", "South", "South"],
            "revenue": [100.0, 200.0, 100.0, 200.0],
        }
    )
    df_b = pl.DataFrame(
        {
            "region": ["North", "North", "North", "South", "South", "South"],
            "revenue": [150.0, 250.0, 300.0, 150.0, 250.0, 300.0],
        }
    )

    # Snapshot to verify non-mutation
    snap_a = df_a.clone()
    snap_b = df_b.clone()

    result = compare_datasets(df_a, df_b, name_a="q1.csv", name_b="q2.csv")

    assert result["summary"]["compatibility"] == "exact"
    assert result["summary"]["rows_a"] == 4
    assert result["summary"]["rows_b"] == 6
    assert result["summary"]["row_delta"] == 2
    assert result["summary"]["row_pct_change"] == 50.0
    assert result["summary"]["col_delta"] == 0
    assert result["schema"]["added"] == []
    assert result["schema"]["removed"] == []
    assert result["schema"]["type_changes"] == []

    # Numeric metric deltas
    rev = next(m for m in result["numeric_metrics"] if m["column"] == "revenue")
    assert rev["metrics"]["mean"]["a"] == 150.0
    assert rev["metrics"]["mean"]["b"] == pytest.approx(233.3333, rel=1e-4)
    assert rev["metrics"]["sum"]["a"] == 600.0
    assert rev["metrics"]["sum"]["b"] == 1400.0
    assert rev["metrics"]["sum"]["delta"] == 800.0
    assert rev["metrics"]["sum"]["pct_change"] == pytest.approx(133.33, rel=1e-3)

    # Category distribution
    cat = next(c for c in result["category_distributions"] if c["column"] == "region")
    assert cat["unique_a"] == 2
    assert cat["unique_b"] == 2
    north = next(r for r in cat["rows"] if r["label"] == "North")
    assert north["count_a"] == 2
    assert north["count_b"] == 3
    assert north["count_delta"] == 1
    assert north["pp_delta"] == 0.0

    # Ensure source DataFrames were never mutated
    assert df_a.equals(snap_a)
    assert df_b.equals(snap_b)


def test_different_and_incompatible_schemas():
    df_a = pl.DataFrame({"id": [1, 2], "old_col": ["x", "y"], "score": [10, 20]})
    df_b = pl.DataFrame({"id": [1.0, 2.0], "new_col": ["a", "b"], "score": [15, 25]})

    res = compare_datasets(df_a, df_b)
    assert res["summary"]["compatibility"] == "partial"
    assert [c["name"] for c in res["schema"]["added"]] == ["new_col"]
    assert [c["name"] for c in res["schema"]["removed"]] == ["old_col"]
    assert [c["name"] for c in res["schema"]["type_changes"]] == ["id"]
    assert any("type changed" in w.lower() for w in res["warnings"])

    # Completely disjoint schemas
    df_c = pl.DataFrame({"alpha": [1, 2]})
    df_d = pl.DataFrame({"beta": ["a", "b"]})
    disjoint = compare_datasets(df_c, df_d)
    assert disjoint["summary"]["compatibility"] == "incompatible"
    assert disjoint["numeric_metrics"] == []
    assert disjoint["category_distributions"] == []
    assert any("disjoint" in w.lower() for w in disjoint["warnings"])


def test_empty_datasets():
    empty_a = pl.DataFrame(schema={"region": pl.String, "revenue": pl.Float64})
    empty_b = pl.DataFrame(schema={"region": pl.String, "revenue": pl.Float64})
    non_empty = pl.DataFrame({"region": ["West"], "revenue": [42.0]})

    both = compare_datasets(empty_a, empty_b)
    assert both["summary"]["both_empty"] is True
    assert both["summary"]["compatibility"] == "empty"
    assert both["summary"]["row_pct_change"] is None
    assert both["summary"]["row_status"] == "zero_baseline"

    one_empty = compare_datasets(empty_a, non_empty)
    assert one_empty["summary"]["is_empty_a"] is True
    assert one_empty["summary"]["row_delta"] == 1
    assert one_empty["summary"]["row_pct_change"] is None
    rev = next(m for m in one_empty["numeric_metrics"] if m["column"] == "revenue")
    assert rev["metrics"]["mean"]["status"] == "empty"
    assert rev["metrics"]["mean"]["pct_change"] is None


def test_zero_valued_baseline_handles_division_by_zero():
    df_a = pl.DataFrame({"metric": [0.0, 0.0, 0.0], "cat": ["A", "A", "A"]})
    df_b = pl.DataFrame({"metric": [10.0, 20.0, 30.0], "cat": ["A", "B", "B"]})

    res = compare_datasets(df_a, df_b)
    metric = next(m for m in res["numeric_metrics"] if m["column"] == "metric")

    assert metric["metrics"]["mean"]["a"] == 0.0
    assert metric["metrics"]["mean"]["b"] == 20.0
    assert metric["metrics"]["mean"]["delta"] == 20.0
    assert metric["metrics"]["mean"]["pct_change"] is None
    assert metric["metrics"]["mean"]["status"] == "zero_baseline"

    assert any("zero" in w.lower() for w in res["warnings"])

    cat = next(c for c in res["category_distributions"] if c["column"] == "cat")
    row_b = next(r for r in cat["rows"] if r["label"] == "B")
    assert row_b["count_a"] == 0
    assert row_b["count_b"] == 2
    assert row_b["pct_change"] is None
    assert row_b["status"] == "zero_baseline"
