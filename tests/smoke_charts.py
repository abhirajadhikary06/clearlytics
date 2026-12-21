"""Smoke test: polars pipeline + adaptive chart selection across dataset shapes."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import polars as pl

from utils.data_loader import load_dataset
from utils.analysis import basic_statistics, column_overview, generate_text_insights, preview_table
from utils.visualization import create_charts

rng = np.random.default_rng(7)
base = rng.normal(50, 10, 2_000)

# Scenario A: numeric-heavy, correlated columns, no categories
df_numeric = pl.DataFrame({
    "id": np.arange(2_000),
    "value_a": base,
    "value_b": base * 0.9 + rng.normal(0, 2, 2_000),
    "value_c": rng.uniform(0, 100, 2_000),
})

# Scenario B: categorical + a single numeric column
df_cat = pl.DataFrame({
    "region": rng.choice(["north", "south", "east", "west"], 2_000),
    "sales": rng.normal(100, 25, 2_000),
})

# Scenario C: temporal + numeric
dates = (np.datetime64("2025-01-01") + np.arange(2_000) * np.timedelta64(1, "h")).astype("datetime64[ms]")
df_time = pl.DataFrame({
    "timestamp": dates,
    "value": np.cumsum(rng.normal(0, 1, 2_000)),
})

# Loader + analysis still behave (round-trip through CSV)
df_numeric.write_csv("_smoke_adaptive.csv")
loaded = load_dataset(file_path="_smoke_adaptive.csv")
assert isinstance(loaded, pl.DataFrame) and loaded.height == 2_000
assert preview_table(loaded).startswith("<table")
assert "mean" in basic_statistics(loaded)
assert "dtype" in column_overview(loaded)
assert any(i["column"] == "value_a" for i in generate_text_insights(loaded))
import os
os.remove("_smoke_adaptive.csv")

def keys_of(df):
    charts = create_charts(df)
    assert isinstance(charts, list) and all(set(c) == {"key", "title", "json"} for c in charts)
    for c in charts:
        payload = json.loads(c["json"])
        assert "data" in payload and "layout" in payload
    return {c["key"] for c in charts}, charts

# Scenario A expectations
keys_a, charts_a = keys_of(df_numeric)
assert any(k.startswith("corr_") for k in keys_a), keys_a
assert any(k.startswith("scatter_") and "3d" not in k for k in keys_a), keys_a
assert any(k.startswith("hist_") for k in keys_a), keys_a
assert any(k.startswith("box_") for k in keys_a), keys_a
assert any(k.startswith("scatter3d") for k in keys_a), keys_a
assert not any(k.startswith(("donut_", "bar_", "line_")) for k in keys_a), keys_a

# Scenario B expectations
keys_b, charts_b = keys_of(df_cat)
assert any(k.startswith("donut_") for k in keys_b), keys_b
assert any(k.startswith("bar_") for k in keys_b), keys_b
assert any(k.startswith("hist_") for k in keys_b), keys_b
assert not any(k.startswith(("corr_", "scatter3d", "line_")) for k in keys_b), keys_b

# Scenario C expectations
keys_c, charts_c = keys_of(df_time)
assert any(k.startswith("line_") for k in keys_c), keys_c
assert any(k.startswith("hist_") for k in keys_c), keys_c
assert not any(k.startswith(("donut_", "bar_")) for k in keys_c), keys_c

print("ADAPTIVE CHART SMOKE OK")
print("  numeric-heavy dataset ->", sorted(keys_a))
print("  categorical dataset   ->", sorted(keys_b))
print("  temporal dataset      ->", sorted(keys_c))
