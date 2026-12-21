"""Pure, non-mutating dataset comparison engine for clearlytics.

Compares two Polars DataFrames (baseline A vs comparison B) and returns a
JSON-serializable summary of:
  - row-count and column-count differences
  - schema differences (added, removed, common, type-changed columns)
  - numeric metric deltas (absolute and percentage, handling zero baselines)
  - category distribution changes (counts, shares, and percentage-point deltas)
  - clear compatibility status and warnings for empty / incompatible datasets
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

import polars as pl

MAX_CATEGORY_COLUMNS = 5
MAX_CATEGORY_UNIQUE = 12
TOP_CATEGORY_VALUES = 10


def _clean_float(value: Any) -> Optional[float]:
    if value is None or isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f):
        return None
    return round(f, 4)


def _metric_delta(val_a: Optional[float], val_b: Optional[float]) -> Dict[str, Any]:
    """Compute absolute and percentage change safely (never divides by zero)."""
    a = _clean_float(val_a)
    b = _clean_float(val_b)

    if a is None or b is None:
        return {
            "a": a,
            "b": b,
            "delta": None,
            "pct_change": None,
            "status": "empty",
        }

    delta = round(b - a, 4)
    if a == 0:
        return {
            "a": a,
            "b": b,
            "delta": delta,
            "pct_change": None,
            "status": "zero_baseline",
        }

    pct = round(((b - a) / abs(a)) * 100.0, 2)
    return {
        "a": a,
        "b": b,
        "delta": delta,
        "pct_change": pct,
        "status": "ok",
    }


def _numeric_stats(series: pl.Series) -> Dict[str, Optional[float]]:
    clean = series.drop_nulls()
    if clean.is_empty():
        return {
            "mean": None,
            "median": None,
            "sum": None,
            "min": None,
            "max": None,
            "std": None,
        }
    return {
        "mean": _clean_float(clean.mean()),
        "median": _clean_float(clean.median()),
        "sum": _clean_float(clean.sum()),
        "min": _clean_float(clean.min()),
        "max": _clean_float(clean.max()),
        "std": _clean_float(clean.std()) if clean.len() > 1 else 0.0,
    }


def _is_categorical_like(dtype: pl.DataType) -> bool:
    return dtype in (pl.String, pl.Utf8, pl.Categorical, pl.Enum, pl.Boolean)


def _value_counts_map(series: pl.Series) -> Dict[str, int]:
    if series.is_empty():
        return {}
    clean = series.drop_nulls().cast(pl.String)
    if clean.is_empty():
        return {}
    vc = clean.value_counts()
    label_col = vc.columns[0]
    return {
        str(row[0]): int(row[1])
        for row in vc.select([label_col, "count"]).iter_rows()
    }


def _compare_categories(
    df_a: pl.DataFrame, df_b: pl.DataFrame, common_cols: List[str]
) -> List[Dict[str, Any]]:
    results: List[Dict[str, Any]] = []

    for col in common_cols:
        if len(results) >= MAX_CATEGORY_COLUMNS:
            break
        dtype_a = df_a.schema[col]
        dtype_b = df_b.schema[col]
        if not (_is_categorical_like(dtype_a) and _is_categorical_like(dtype_b)):
            continue

        counts_a = _value_counts_map(df_a.get_column(col))
        counts_b = _value_counts_map(df_b.get_column(col))
        all_labels = set(counts_a) | set(counts_b)
        if not all_labels or len(all_labels) > MAX_CATEGORY_UNIQUE:
            continue

        total_a = sum(counts_a.values())
        total_b = sum(counts_b.values())

        ranked = sorted(
            all_labels,
            key=lambda lbl: (-(counts_a.get(lbl, 0) + counts_b.get(lbl, 0)), lbl),
        )[:TOP_CATEGORY_VALUES]

        rows = []
        for lbl in ranked:
            ca = counts_a.get(lbl, 0)
            cb = counts_b.get(lbl, 0)
            pct_a = round((ca / total_a) * 100.0, 2) if total_a > 0 else None
            pct_b = round((cb / total_b) * 100.0, 2) if total_b > 0 else None
            pp_delta = (
                round(pct_b - pct_a, 2)
                if (pct_a is not None and pct_b is not None)
                else None
            )
            count_metric = _metric_delta(float(ca), float(cb))
            rows.append(
                {
                    "label": lbl,
                    "count_a": ca,
                    "count_b": cb,
                    "count_delta": int(cb - ca),
                    "pct_a": pct_a,
                    "pct_b": pct_b,
                    "pp_delta": pp_delta,
                    "pct_change": count_metric["pct_change"],
                    "status": count_metric["status"],
                }
            )

        results.append(
            {
                "column": col,
                "total_a": total_a,
                "total_b": total_b,
                "unique_a": len(counts_a),
                "unique_b": len(counts_b),
                "rows": rows,
                "labels": [r["label"] for r in rows],
                "series_a": [r["count_a"] for r in rows],
                "series_b": [r["count_b"] for r in rows],
            }
        )

    return results


def compare_datasets(
    df_a: pl.DataFrame,
    df_b: pl.DataFrame,
    name_a: str = "Dataset A",
    name_b: str = "Dataset B",
) -> Dict[str, Any]:
    """Compare two Polars DataFrames without mutating either input."""
    rows_a, cols_a = df_a.height, df_a.width
    rows_b, cols_b = df_b.height, df_b.width

    schema_a = dict(df_a.schema)
    schema_b = dict(df_b.schema)

    cols_set_a = set(schema_a.keys())
    cols_set_b = set(schema_b.keys())

    added_cols = [
        {"name": c, "dtype": str(schema_b[c])}
        for c in df_b.columns
        if c not in cols_set_a
    ]
    removed_cols = [
        {"name": c, "dtype": str(schema_a[c])}
        for c in df_a.columns
        if c not in cols_set_b
    ]
    common_cols = [c for c in df_a.columns if c in cols_set_b]

    common_info = []
    type_changes = []
    for c in common_cols:
        da = str(schema_a[c])
        db = str(schema_b[c])
        changed = da != db
        entry = {"name": c, "dtype_a": da, "dtype_b": db, "type_changed": changed}
        common_info.append(entry)
        if changed:
            type_changes.append(entry)

    is_empty_a = rows_a == 0
    is_empty_b = rows_b == 0
    both_empty = is_empty_a and is_empty_b

    warnings: List[str] = []
    if both_empty:
        warnings.append("Both datasets have 0 rows. Metric and category comparisons are unavailable.")
    elif is_empty_a:
        warnings.append(f"{name_a} has 0 rows. Percentage changes from an empty baseline cannot be calculated.")
    elif is_empty_b:
        warnings.append(f"{name_b} has 0 rows. Numeric and category metrics reflect an empty comparison dataset.")

    if not common_cols:
        compatibility = "incompatible"
        compatibility_message = "No matching column names exist between the two datasets."
        warnings.append("Schemas are completely disjoint — only row/column counts and schema differences are shown.")
    elif both_empty:
        compatibility = "empty"
        compatibility_message = "Both datasets are empty (schema-only comparison)."
    elif not added_cols and not removed_cols and not type_changes:
        compatibility = "exact"
        compatibility_message = "Schemas match identically across all columns and types."
    else:
        compatibility = "partial"
        compatibility_message = (
            f"{len(common_cols)} shared column(s) · "
            f"{len(added_cols)} added · {len(removed_cols)} removed"
            + (f" · {len(type_changes)} type change(s)" if type_changes else "")
        )

    if type_changes:
        names = ", ".join(tc["name"] for tc in type_changes[:5])
        warnings.append(f"Column data type changed for: {names}.")

    # Numeric metric comparison for columns numeric in BOTH datasets
    numeric_metrics: List[Dict[str, Any]] = []
    has_zero_baseline = False
    for c in common_cols:
        if schema_a[c].is_numeric() and schema_b[c].is_numeric():
            stats_a = _numeric_stats(df_a.get_column(c))
            stats_b = _numeric_stats(df_b.get_column(c))
            metrics = {}
            for m in ("mean", "median", "sum", "min", "max", "std"):
                md = _metric_delta(stats_a[m], stats_b[m])
                if md["status"] == "zero_baseline":
                    has_zero_baseline = True
                metrics[m] = md
            numeric_metrics.append({"column": c, "metrics": metrics})

    if has_zero_baseline:
        warnings.append(
            "One or more numeric baselines equal 0; percentage change is marked as N/A (zero baseline) to avoid division by zero."
        )

    category_distributions = _compare_categories(df_a, df_b, common_cols)

    row_metric = _metric_delta(float(rows_a), float(rows_b))
    col_metric = _metric_delta(float(cols_a), float(cols_b))

    return {
        "summary": {
            "name_a": name_a,
            "name_b": name_b,
            "rows_a": rows_a,
            "rows_b": rows_b,
            "row_delta": rows_b - rows_a,
            "row_pct_change": row_metric["pct_change"],
            "row_status": row_metric["status"],
            "cols_a": cols_a,
            "cols_b": cols_b,
            "col_delta": cols_b - cols_a,
            "col_pct_change": col_metric["pct_change"],
            "col_status": col_metric["status"],
            "is_empty_a": is_empty_a,
            "is_empty_b": is_empty_b,
            "both_empty": both_empty,
            "compatibility": compatibility,
            "compatibility_message": compatibility_message,
        },
        "schema": {
            "added": added_cols,
            "removed": removed_cols,
            "common": common_info,
            "type_changes": type_changes,
        },
        "numeric_metrics": numeric_metrics,
        "category_distributions": category_distributions,
        "warnings": warnings,
    }
