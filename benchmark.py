"""Benchmark: pandas vs polars processing times for the Data Studio pipeline.

Usage:
    python benchmark.py            # default sizes
    python benchmark.py 10000 500000   # custom row counts (CSV/JSON only)

Generates synthetic CSV / XLSX / JSON files in benchmark_data/, then times:
  1. Load stage  – pandas reader vs polars reader (converted to pandas)
  2. Analysis    – describe / column overview / narrative insights (pandas)
  3. Charts      – Plotly JSON generation (pandas)
  4. Reference   – polars-native equivalents (describe/group_by/null counts)
"""
from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from utils.analysis import basic_statistics, column_overview, generate_text_insights
from utils.visualization import create_charts

DATA_DIR = Path(__file__).resolve().parent / "benchmark_data"

CATEGORIES = [f"cat_{i}" for i in range(8)]


def _make_frame(rows: int) -> pd.DataFrame:
    rng = np.random.default_rng(42)
    return pd.DataFrame(
        {
            "id": np.arange(rows),
            "value_a": rng.normal(100, 15, rows),
            "value_b": rng.uniform(0, 1000, rows),
            "category": rng.choice(CATEGORIES, rows),
        }
    )


def _generate_files(rows_list: list[int]) -> dict[str, list[Path]]:
    DATA_DIR.mkdir(exist_ok=True)
    files: dict[str, list[Path]] = {"csv": [], "xlsx": [], "json": []}

    for rows in rows_list:
        df = _make_frame(rows)

        csv_path = DATA_DIR / f"data_{rows}.csv"
        df.to_csv(csv_path, index=False)
        files["csv"].append(csv_path)

        json_path = DATA_DIR / f"data_{rows}.json"
        df.to_json(json_path, orient="records")
        files["json"].append(json_path)

        # Excel writing itself is slow — cap the sizes used for XLSX
        if rows <= 50_000:
            xlsx_path = DATA_DIR / f"data_{rows}.xlsx"
            df.to_excel(xlsx_path, index=False)
            files["xlsx"].append(xlsx_path)

    return files


def _timed(fn, *args, **kwargs):
    start = time.perf_counter()
    result = fn(*args, **kwargs)
    return (time.perf_counter() - start) * 1000, result


def _pandas_load(path: Path) -> pd.DataFrame:
    ext = path.suffix.lower()
    if ext == ".csv":
        return pd.read_csv(path, engine="c", low_memory=False)
    if ext == ".xlsx":
        return pd.read_excel(path, engine="openpyxl")
    if ext == ".json":
        return pd.read_json(path)
    raise ValueError(ext)


def _polars_load(path: Path) -> pd.DataFrame:
    import polars as pl

    ext = path.suffix.lower()
    if ext == ".csv":
        lf = pl.read_csv(str(path))
    elif ext == ".xlsx":
        lf = pl.read_excel(str(path))
    elif ext == ".json":
        lf = pl.read_json(str(path))
    else:
        raise ValueError(ext)
    return lf.to_pandas()


def _polars_native(path: Path) -> None:
    import polars as pl

    ext = path.suffix.lower()
    lf = pl.read_csv(str(path)) if ext == ".csv" else (
        pl.read_excel(str(path)) if ext == ".xlsx" else pl.read_json(str(path))
    )
    lf.describe()
    lf.group_by("category").agg(pl.col("value_a").mean())
    lf.null_count()


def _fmt(ms: float) -> str:
    if ms >= 1000:
        return f"{ms / 1000:.2f} s"
    return f"{ms:.1f} ms"


def main() -> None:
    argv_rows = [int(a) for a in sys.argv[1:] if a.isdigit()]
    rows_list = sorted(set(argv_rows)) or [10_000, 100_000, 300_000]

    print(f"Generating benchmark datasets ({rows_list} rows) in {DATA_DIR} ...")
    files = _generate_files(rows_list)

    try:
        import polars  # noqa: F401
        polars_version = polars.__version__
        polars_available = True
    except ImportError:
        polars_version = "-"
        polars_available = False
        print("WARNING: polars is not installed — only pandas timings will run.")

    header = f"{'format':7} {'rows':>8} | {'pandas load':>12} | {'polars load':>12} | {'analysis':>10} | {'charts':>10} | {'polars native':>14}"
    print("\n" + header)
    print("-" * len(header))

    for fmt, paths in files.items():
        for path in sorted(paths, key=lambda p: p.stat().st_size):
            rows = int(path.stem.split("_")[1])

            pd_ms, df = _timed(_pandas_load, path)

            analysis_ms, _ = _timed(
                lambda: (
                    basic_statistics(df),
                    column_overview(df),
                    generate_text_insights(df),
                )
            )
            charts_ms, _ = _timed(create_charts, df)

            if polars_available:
                try:
                    pl_ms, _ = _timed(_polars_load, path)
                    native_ms, _ = _timed(_polars_native, path)
                except Exception as err:
                    pl_ms = float("nan")
                    native_ms = float("nan")
                    print(f"  (polars failed for {path.name}: {err})")
            else:
                pl_ms = native_ms = float("nan")

            pl_txt = _fmt(pl_ms) if pl_ms == pl_ms else "n/a"
            native_txt = _fmt(native_ms) if native_ms == native_ms else "n/a"

            print(
                f"{fmt:7} {rows:>8} | {_fmt(pd_ms):>12} | {pl_txt:>12} | "
                f"{_fmt(analysis_ms):>10} | {_fmt(charts_ms):>10} | {native_txt:>14}"
            )

    print(
        "\nNotes:"
        "\n  - 'polars load' includes the Arrow conversion to pandas (what the app would pay)."
        "\n  - 'analysis' and 'charts' run on the pandas DataFrame the app uses downstream."
        "\n  - 'polars native' is describe + group_by + null_count staying inside polars."
        f"\n  - pandas {pd.__version__} | polars {polars_version}"
    )

    cleanup = input("\nDelete generated benchmark files? [Y/n] ").strip().lower()
    if cleanup in ("", "y", "yes"):
        shutil.rmtree(DATA_DIR, ignore_errors=True)
        print("Cleaned up benchmark_data/.")


if __name__ == "__main__":
    main()
