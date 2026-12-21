"""Adaptive chart selection behaves per dataset shape."""
import json

import numpy as np
import polars as pl

from utils.visualization import create_charts

rng = np.random.default_rng(7)
BASE = rng.normal(50, 10, 2_000)


def _frame(**columns) -> pl.DataFrame:
    return pl.DataFrame(columns)


def _keys(df) -> set:
    charts = create_charts(df)
    assert isinstance(charts, list)
    for chart in charts:
        assert set(chart) == {"key", "title", "json"}
        payload = json.loads(chart["json"])
        assert "data" in payload and "layout" in payload
    return {c["key"] for c in charts}


def test_numeric_heavy_dataset():
    df = _frame(
        id=np.arange(2_000),
        value_a=BASE,
        value_b=BASE * 0.9 + rng.normal(0, 2, 2_000),
        value_c=rng.uniform(0, 100, 2_000),
    )
    keys = _keys(df)

    assert any(k.startswith("corr_") for k in keys)
    assert any(k.startswith("scatter_") and "3d" not in k for k in keys)
    assert any(k.startswith("hist_") for k in keys)
    assert any(k.startswith("box_") for k in keys)
    assert any(k.startswith("scatter3d") for k in keys)
    assert not any(k.startswith(("donut_", "bar_", "line_")) for k in keys)


def test_categorical_dataset():
    df = _frame(
        region=rng.choice(["north", "south", "east", "west"], 2_000),
        sales=rng.normal(100, 25, 2_000),
    )
    keys = _keys(df)

    assert any(k.startswith("donut_") for k in keys)
    assert any(k.startswith("bar_") for k in keys)
    assert any(k.startswith("hist_") for k in keys)
    assert not any(k.startswith(("corr_", "scatter3d", "line_")) for k in keys)


def test_temporal_dataset():
    dates = (np.datetime64("2025-01-01")
             + np.arange(2_000) * np.timedelta64(1, "h")).astype("datetime64[ms]")
    df = _frame(
        timestamp=dates,
        value=np.cumsum(rng.normal(0, 1, 2_000)),
    )
    keys = _keys(df)

    assert any(k.startswith("line_") for k in keys)
    assert any(k.startswith("hist_") for k in keys)
    assert not any(k.startswith(("donut_", "bar_")) for k in keys)


def test_single_text_column_yields_only_composition_donut():
    df = _frame(label=["a", "b", "c"])
    keys = _keys(df)

    assert keys == {"donut_label"}
    assert not any(k.startswith(("hist_", "box_", "scatter", "line_", "bar_", "corr_")) for k in keys)
