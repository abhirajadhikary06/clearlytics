"""Profile the adaptive chart engine stage-by-stage for the benchmark CSV shape."""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
import polars as pl

from utils import visualization as viz

rng = np.random.default_rng(42)
df = pl.DataFrame({
    "id": np.arange(100_000),
    "value_a": rng.normal(100, 15, 100_000),
    "value_b": rng.uniform(0, 1000, 100_000),
    "category": rng.choice([f"cat_{i}" for i in range(8)], 100_000),
})

profile = viz._Profile(df)
print(f"rows={profile.rows} numeric={profile.numeric_cols} temporal={profile.temporal_cols} "
      f"strings={profile.string_cols}")

for builder in viz._BUILDERS:
    t0 = time.perf_counter()
    built = builder(profile)
    build_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    n_json = sum(fig.to_json() is not None for _, _, fig in (built or []))
    json_ms = (time.perf_counter() - t0) * 1000
    name = getattr(builder, "__name__", builder)
    print(f"{name:32} build={build_ms:8.1f} ms  json={json_ms:8.1f} ms  charts={len(built or [])}")

total0 = time.perf_counter()
viz.create_charts(df)
print(f"create_charts total: {(time.perf_counter() - total0) * 1000:.1f} ms")
