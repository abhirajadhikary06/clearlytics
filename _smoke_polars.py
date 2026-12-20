"""End-to-end smoke test of the polars-native pipeline (loader -> analysis -> charts)."""
import numpy as np
import polars as pl

from utils.data_loader import load_dataset
from utils.analysis import basic_statistics, column_overview, generate_text_insights, preview_table
from utils.visualization import create_charts

rng = np.random.default_rng(7)
df = pl.DataFrame({
    "id": np.arange(50_000),
    "value_a": rng.normal(50, 10, 50_000),
    "category": rng.choice([f"cat_{i}" for i in range(5)], 50_000),
})

path = "_smoke_data.csv"
df.write_csv(path)

loaded = load_dataset(file_path=path)
assert isinstance(loaded, pl.DataFrame), type(loaded)
assert loaded.height == 50_000

preview_html = preview_table(loaded)
assert preview_html.startswith("<table") and "value_a" in preview_html

stats_html = basic_statistics(loaded)
assert "column" in stats_html and "mean" in stats_html and "cat_" in stats_html

overview_html = column_overview(loaded)
assert "dtype" in overview_html and "non_null" in overview_html

insights = generate_text_insights(loaded)
assert any(i["column"] == "value_a" and i["trend"] for i in insights)
assert all(set(i) == {"column", "max", "min", "avg", "trend"} for i in insights)

charts = create_charts(loaded)
assert set(charts) == {"distribution", "trend", "categorical", "composition"}, set(charts)
for name, blob in charts.items():
    assert '"data"' in blob or "data" in blob, name

print("SMOKE OK — polars pipeline produced:")
print(f"  preview: {len(preview_html):,} chars | stats: {len(stats_html):,} chars")
print(f"  insights: {len(insights)} columns | charts: {sorted(charts)}")

import os
os.remove(path)
