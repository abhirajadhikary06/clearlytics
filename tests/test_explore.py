"""Tests for interactive data exploration engine."""
from __future__ import annotations

import polars as pl
import pytest

from utils.explore import ExplorationError, apply_exploration, build_custom_chart_data


def _sample_df():
    return pl.DataFrame(
        {
            "region": ["North", "South", "North", "East", None],
            "product": ["Widget A", "Widget B", "Gadget C", "Widget A", "Gadget D"],
            "revenue": [100.0, 250.0, 400.0, 150.0, 50.0],
            "units": [2, 5, 8, 3, 1],
        }
    )


def test_combined_filters_sort_search_and_column_selection():
    df = _sample_df()
    snapshot = df.clone()

    filtered, meta = apply_exploration(
        df,
        filters=[
            {"column": "region", "operator": "eq", "value": "North"},
            {"column": "revenue", "operator": "gte", "value": "150"},
        ],
        search="gadget",
        sort_by="revenue",
        sort_dir="desc",
        columns=["region", "revenue"],
    )

    assert meta["original_rows"] == 5
    assert meta["filtered_rows"] == 1
    assert meta["preview_columns"] == ["region", "revenue"]
    assert filtered.height == 1
    assert filtered["revenue"][0] == 400.0
    # Source dataset unchanged
    assert df.equals(snapshot)


def test_null_filters_and_empty_result():
    df = _sample_df()

    _, meta_null = apply_exploration(df, filters=[{"column": "region", "operator": "is_null"}])
    assert meta_null["filtered_rows"] == 1

    _, meta_empty = apply_exploration(
        df,
        filters=[{"column": "revenue", "operator": "gt", "value": "99999"}],
    )
    assert meta_empty["filtered_rows"] == 0
    assert meta_empty["is_empty"] is True
    assert meta_empty["preview_rows"] == []


def test_invalid_filter_values_raise_clear_errors():
    df = _sample_df()

    with pytest.raises(ExplorationError, match="Unknown column"):
        apply_exploration(df, filters=[{"column": "nope", "operator": "eq", "value": "x"}])

    with pytest.raises(ExplorationError, match="Unsupported filter operator"):
        apply_exploration(df, filters=[{"column": "region", "operator": "regex_boom", "value": "x"}])

    with pytest.raises(ExplorationError, match="numeric"):
        apply_exploration(df, filters=[{"column": "revenue", "operator": "gt", "value": "not-a-number"}])

    with pytest.raises(ExplorationError, match="required"):
        apply_exploration(df, filters=[{"column": "revenue", "operator": "eq", "value": ""}])

    with pytest.raises(ExplorationError, match="Unknown sort column"):
        apply_exploration(df, sort_by="missing_col")


def test_custom_chart_data_builders_and_empty():
    df = _sample_df()

    bar = build_custom_chart_data(df, chart_type="bar", x_col="region", y_col="revenue", agg="sum")
    assert bar["chart_type"] == "bar"
    assert not bar["empty"]
    assert len(bar["labels"]) == len(bar["values"])

    scatter = build_custom_chart_data(df, chart_type="scatter", x_col="units", y_col="revenue")
    assert scatter["chart_type"] == "scatter"
    assert len(scatter["points"]) == 5

    hist = build_custom_chart_data(df, chart_type="histogram", x_col="revenue")
    assert hist["chart_type"] == "histogram"
    assert len(hist["raw_values"]) == 5

    empty = df.head(0)
    cc_empty = build_custom_chart_data(empty, chart_type="bar", x_col="region", y_col="revenue")
    assert cc_empty["empty"] is True

    with pytest.raises(ExplorationError, match="numeric"):
        build_custom_chart_data(df, chart_type="histogram", x_col="region")
