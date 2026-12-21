"""Benchmark: polars-native processing times for the Clearlytics pipeline.

Usage:
    python scripts/benchmark.py              # default sizes
    python scripts/benchmark.py 10000 500000   # custom row counts

Generates synthetic CSV / JSON files in benchmark_data/ (project root) and
times each polars-native pipeline stage: load, analysis, and chart generation.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shutil
import sys
import time
from pathlib import Path

import numpy as np
import polars as pl

from utils.analysis import basic_statistics, column_overview, generate_text_insights, preview_table
from utils.visualization import create_charts

DATA_DIR = Path(__file__).resolve().parents[1] / "benchmark_data"

CATEGORIES = [f"cat_{i}" for i in range(8)]


def _make_frame(rows: int) -> pl.DataFrame:
    rng = np.random.default_rng(42)
    return pl.DataFrame(
        {
            "id": np.arange(rows),
            "value_a": rng.normal(100, 15, rows),
            "value_b": rng.uniform(0, 1000, rows),
            "category": rng.choice(CATEGORIES, rows),
        }
    )


def _generate_files(rows_list: list[int]) -> dict[str, list[Path]]:
    DATA_DIR.mkdir(exist_ok=True)
    files: dict[str, list[Path]] = {"csv": [], "json": []}

    for rows in rows_list:
        df = _make_frame(rows)

        csv_path = DATA_DIR / f"data_{rows}.csv"
        df.write_csv(csv_path)
        files["csv"].append(csv_path)

        json_path = DATA_DIR / f"data_{rows}.json"
        df.write_json(json_path)
        files["json"].append(json_path)

    return files


def _timed(fn, *args, **kwargs):
    start = time.perf_counter()
    result = fn(*args, **kwargs)
    return (time.perf_counter() - start) * 1000, result


def _fmt(ms: float) -> str:
    if ms >= 1000:
        return f"{ms / 1000:.2f} s"
    return f"{ms:.1f} ms"


def main() -> None:
    argv_rows = [int(a) for a in sys.argv[1:] if a.isdigit()]
    rows_list = sorted(set(argv_rows)) or [10_000, 100_000, 300_000]

    print(f"Generating benchmark datasets ({rows_list} rows) in {DATA_DIR} ...")
    files = _generate_files(rows_list)

    header = f"{'format':7} {'rows':>8} | {'load':>10} | {'analysis':>10} | {'charts':>10} | {'total':>10}"
    print("\n" + header)
    print("-" * len(header))

    for fmt, paths in files.items():
        for path in sorted(paths, key=lambda p: p.stat().st_size):
            rows = int(path.stem.split("_")[1])

            load_ms, df = _timed(pl.read_csv if path.suffix == ".csv" else pl.read_json, str(path))

            analysis_ms, _ = _timed(
                lambda: (
                    preview_table(df),
                    basic_statistics(df),
                    column_overview(df),
                    generate_text_insights(df),
                )
            )
            charts_ms, _ = _timed(create_charts, df)

            print(
                f"{fmt:7} {rows:>8} | {_fmt(load_ms):>10} | {_fmt(analysis_ms):>10} | "
                f"{_fmt(charts_ms):>10} | {_fmt(load_ms + analysis_ms + charts_ms):>10}"
            )

    print(f"\nEngine: polars {pl.__version__} (native, no pandas conversion)")

    cleanup = input("\nDelete generated benchmark files? [Y/n] ").strip().lower()
    if cleanup in ("", "y", "yes"):
        shutil.rmtree(DATA_DIR, ignore_errors=True)
        print("Cleaned up benchmark_data/.")


if __name__ == "__main__":
    main()
