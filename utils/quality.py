"""Pure, non-mutating data quality assessment engine for clearlytics.

Reports:
  - Missing values & percentages (total & per-column)
  - Duplicate rows (count & percentage)
  - Empty / all-null columns
  - Constant columns (single distinct non-null value)
  - High-cardinality text columns (configurable threshold)
  - Potential numeric outliers via IQR rule (configurable multiplier)
  - Mixed / unexpected type indicators on string columns (e.g. mostly numeric strings)
"""
from __future__ import annotations

import math
from typing import Any, Dict, List

import polars as pl

MAX_EXAMPLES = 5


def _safe_pct(part: int, total: int) -> float:
    if total <= 0:
        return 0.0
    return round((part / total) * 100.0, 2)


def _is_text_dtype(dtype: pl.DataType) -> bool:
    return dtype in (pl.String, pl.Utf8, pl.Categorical, pl.Enum)


def _detect_numeric_like_ratio(series: pl.Series) -> tuple[float, List[str]]:
    """Return (ratio_of_numeric_like_values, bounded_non_numeric_examples)."""
    clean = series.drop_nulls().cast(pl.String)
    if clean.is_empty():
        return 0.0, []
    sample = clean.head(500).to_list()
    numeric_count = 0
    bad_examples: List[str] = []
    for raw in sample:
        text = str(raw).strip()
        if not text:
            continue
        try:
            float(text.replace(",", ""))
            numeric_count += 1
        except ValueError:
            if len(bad_examples) < MAX_EXAMPLES and text not in bad_examples:
                bad_examples.append(text[:40])
    total = len(sample)
    return (numeric_count / total if total else 0.0), bad_examples


def run_data_quality_checks(
    df: pl.DataFrame,
    *,
    iqr_multiplier: float = 1.5,
    high_cardinality_threshold: int = 50,
    high_cardinality_ratio: float = 0.8,
) -> Dict[str, Any]:
    """Assess dataset quality safely without modifying df."""
    rows = df.height
    cols = df.width

    if iqr_multiplier <= 0 or not math.isfinite(iqr_multiplier):
        iqr_multiplier = 1.5
    high_cardinality_threshold = max(2, int(high_cardinality_threshold))

    total_cells = rows * cols
    total_missing = 0

    missing_columns: List[Dict[str, Any]] = []
    empty_columns: List[Dict[str, Any]] = []
    constant_columns: List[Dict[str, Any]] = []
    high_cardinality_columns: List[Dict[str, Any]] = []
    outlier_columns: List[Dict[str, Any]] = []
    type_issue_columns: List[Dict[str, Any]] = []

    for name in df.columns:
        series = df.get_column(name)
        dtype = df.schema[name]
        null_count = int(series.null_count())
        total_missing += null_count

        if null_count > 0:
            missing_columns.append(
                {
                    "column": name,
                    "dtype": str(dtype),
                    "missing_count": null_count,
                    "missing_pct": _safe_pct(null_count, rows),
                }
            )

        non_null = series.drop_nulls()
        if rows == 0 or non_null.is_empty():
            empty_columns.append({"column": name, "dtype": str(dtype)})
            continue

        n_unique = int(non_null.n_unique())
        if n_unique == 1:
            sample_val = str(non_null[0])[:60]
            constant_columns.append(
                {"column": name, "dtype": str(dtype), "value": sample_val}
            )

        if _is_text_dtype(dtype):
            non_null_count = non_null.len()
            ratio = n_unique / non_null_count if non_null_count else 0.0
            if n_unique >= high_cardinality_threshold and ratio >= high_cardinality_ratio:
                examples = [str(v)[:40] for v in non_null.unique().head(MAX_EXAMPLES).to_list()]
                high_cardinality_columns.append(
                    {
                        "column": name,
                        "unique_count": n_unique,
                        "unique_pct": round(ratio * 100.0, 2),
                        "examples": examples,
                    }
                )

            # Mixed/unexpected type check: mostly numeric strings with a few non-numeric entries
            num_ratio, bad_examples = _detect_numeric_like_ratio(non_null)
            if 0.6 <= num_ratio < 1.0 and bad_examples:
                type_issue_columns.append(
                    {
                        "column": name,
                        "dtype": str(dtype),
                        "issue": f"{round(num_ratio * 100, 1)}% values look numeric but column is text",
                        "examples": bad_examples,
                    }
                )

        if dtype.is_numeric() and non_null.len() >= 4:
            q1 = non_null.quantile(0.25)
            q3 = non_null.quantile(0.75)
            if q1 is not None and q3 is not None:
                try:
                    q1_f = float(q1)
                    q3_f = float(q3)
                    iqr = q3_f - q1_f
                    if iqr > 0 and math.isfinite(iqr):
                        low = q1_f - iqr_multiplier * iqr
                        high = q3_f + iqr_multiplier * iqr
                        outliers = non_null.filter((non_null < low) | (non_null > high))
                        out_count = int(outliers.len())
                        if out_count > 0:
                            examples = [
                                round(float(v), 4)
                                for v in outliers.head(MAX_EXAMPLES).to_list()
                            ]
                            outlier_columns.append(
                                {
                                    "column": name,
                                    "outlier_count": out_count,
                                    "outlier_pct": _safe_pct(out_count, non_null.len()),
                                    "lower_bound": round(low, 4),
                                    "upper_bound": round(high, 4),
                                    "examples": examples,
                                }
                            )
                except (TypeError, ValueError):
                    pass

    # Duplicate rows
    duplicate_rows = 0
    if rows > 1 and cols > 0:
        try:
            duplicate_rows = int(rows - df.n_unique())
        except Exception:
            duplicate_rows = 0

    affected_issue_groups = sum(
        1
        for group in (
            missing_columns,
            empty_columns,
            constant_columns,
            high_cardinality_columns,
            outlier_columns,
            type_issue_columns,
        )
        if group
    ) + (1 if duplicate_rows > 0 else 0)

    # Simple interpretable quality score (0..100)
    score = 100.0
    if rows > 0 and cols > 0:
        score -= min(35.0, _safe_pct(total_missing, total_cells) * 0.8)
        score -= min(20.0, _safe_pct(duplicate_rows, rows) * 0.6)
        score -= min(15.0, len(empty_columns) * 5.0)
        score -= min(10.0, len(constant_columns) * 2.5)
        score -= min(10.0, len(type_issue_columns) * 4.0)
        score -= min(10.0, len(outlier_columns) * 2.0)
    score = max(0.0, round(score, 1))

    return {
        "summary": {
            "rows": rows,
            "columns": cols,
            "total_cells": total_cells,
            "total_missing": total_missing,
            "missing_pct": _safe_pct(total_missing, total_cells),
            "duplicate_rows": duplicate_rows,
            "duplicate_pct": _safe_pct(duplicate_rows, rows),
            "empty_column_count": len(empty_columns),
            "constant_column_count": len(constant_columns),
            "high_cardinality_count": len(high_cardinality_columns),
            "outlier_column_count": len(outlier_columns),
            "type_issue_count": len(type_issue_columns),
            "issue_groups": affected_issue_groups,
            "quality_score": score,
            "thresholds": {
                "iqr_multiplier": iqr_multiplier,
                "high_cardinality_threshold": high_cardinality_threshold,
                "high_cardinality_ratio": high_cardinality_ratio,
            },
        },
        "missing_columns": missing_columns,
        "empty_columns": empty_columns,
        "constant_columns": constant_columns,
        "high_cardinality_columns": high_cardinality_columns,
        "outlier_columns": outlier_columns,
        "type_issue_columns": type_issue_columns,
    }
