"""Pure, non-mutating interactive data exploration engine for clearlytics.

Supports:
  - Combining multiple row filters (eq, neq, gt, gte, lt, lte, contains, is_null, not_null)
  - Full-text search across visible/all columns
  - Single-column sorting (ascending / descending)
  - Column selection (show / hide columns)
  - Safe custom chart aggregation data for client-side ECharts rendering
  - Clear validation & error reporting without mutating the source DataFrame
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

import polars as pl

VALID_OPERATORS = {
    "eq",
    "neq",
    "gt",
    "gte",
    "lt",
    "lte",
    "contains",
    "is_null",
    "not_null",
}

MAX_PREVIEW_ROWS = 200
MAX_CUSTOM_CHART_POINTS = 500


class ExplorationError(ValueError):
    """Safe, user-facing error raised when filter/sort/chart config is invalid."""


def _parse_numeric(value: Any, label: str = "value") -> float:
    try:
        return float(value)
    except (TypeError, ValueError) as exc:
        raise ExplorationError(f"Expected a numeric {label}, got {value!r}.") from exc


def _build_filter_expr(df: pl.DataFrame, rule: Dict[str, Any]) -> pl.Expr:
    column = str(rule.get("column") or "").strip()
    operator = str(rule.get("operator") or "").strip().lower()
    value = rule.get("value")

    if not column or column not in df.columns:
        raise ExplorationError(f"Unknown column '{column}'.")
    if operator not in VALID_OPERATORS:
        raise ExplorationError(f"Unsupported filter operator '{operator}'.")

    col = pl.col(column)
    dtype = df.schema[column]

    if operator == "is_null":
        return col.is_null()
    if operator == "not_null":
        return col.is_not_null()

    if value is None or str(value).strip() == "":
        raise ExplorationError(f"Filter value is required for operator '{operator}' on '{column}'.")

    raw_val = str(value).strip()

    if operator == "contains":
        return col.cast(pl.String).fill_null("").str.to_lowercase().str.contains(
            raw_val.lower(), literal=True
        )

    if dtype.is_numeric():
        num = _parse_numeric(raw_val, label=f"value for '{column}'")
        if operator == "eq":
            return col == num
        if operator == "neq":
            return col != num
        if operator == "gt":
            return col > num
        if operator == "gte":
            return col >= num
        if operator == "lt":
            return col < num
        if operator == "lte":
            return col <= num

    if dtype == pl.Boolean:
        lower = raw_val.lower()
        if lower in ("true", "1", "yes"):
            bval = True
        elif lower in ("false", "0", "no"):
            bval = False
        else:
            raise ExplorationError(f"Expected a boolean (true/false) for '{column}', got {value!r}.")
        return (col == bval) if operator == "eq" else (col != bval)

    # String / Date / Datetime / Categorical fallback comparison
    str_col = col.cast(pl.String)
    if operator == "eq":
        return str_col == raw_val
    if operator == "neq":
        return str_col != raw_val
    if operator == "gt":
        return str_col > raw_val
    if operator == "gte":
        return str_col >= raw_val
    if operator == "lt":
        return str_col < raw_val
    if operator == "lte":
        return str_col <= raw_val

    raise ExplorationError(f"Operator '{operator}' is not supported for column '{column}'.")


def apply_exploration(
    df: pl.DataFrame,
    *,
    filters: Optional[List[Dict[str, Any]]] = None,
    search: str = "",
    sort_by: Optional[str] = None,
    sort_dir: str = "asc",
    columns: Optional[List[str]] = None,
    preview_limit: int = 50,
) -> Tuple[pl.DataFrame, Dict[str, Any]]:
    """Apply filters, search, sorting, and column selection without mutating df.

    Returns (filtered_df_all_cols_sorted, metadata_dict).
    """
    original_rows = df.height
    original_cols = list(df.columns)
    work = df.clone()
    applied_filters: List[Dict[str, Any]] = []

    if filters:
        for rule in filters:
            if not isinstance(rule, dict):
                continue
            # Ignore completely blank UI rows
            if not str(rule.get("column") or "").strip():
                continue
            expr = _build_filter_expr(work, rule)
            work = work.filter(expr)
            applied_filters.append(
                {
                    "column": str(rule.get("column")).strip(),
                    "operator": str(rule.get("operator")).strip().lower(),
                    "value": rule.get("value", ""),
                }
            )

    search_text = (search or "").strip()
    if search_text and work.width > 0 and work.height > 0:
        needle = search_text.lower()
        match_expr = pl.any_horizontal(
            [
                pl.col(c).cast(pl.String).fill_null("").str.to_lowercase().str.contains(needle, literal=True)
                for c in work.columns
            ]
        )
        work = work.filter(match_expr)

    sort_col = (sort_by or "").strip() or None
    direction = (sort_dir or "asc").strip().lower()
    if direction not in ("asc", "desc"):
        direction = "asc"

    if sort_col:
        if sort_col not in work.columns:
            raise ExplorationError(f"Unknown sort column '{sort_col}'.")
        work = work.sort(sort_col, descending=(direction == "desc"), nulls_last=True)

    # Column selection (preserves original order; falls back to all if empty)
    if columns:
        selected = [c for c in original_cols if c in set(columns)]
        if not selected:
            raise ExplorationError("At least one valid column must be selected.")
    else:
        selected = original_cols

    limit = max(1, min(int(preview_limit or 50), MAX_PREVIEW_ROWS))
    preview_df = work.select(selected).head(limit)

    meta = {
        "original_rows": original_rows,
        "filtered_rows": work.height,
        "original_columns": original_cols,
        "selected_columns": selected,
        "column_types": {c: str(df.schema[c]) for c in original_cols},
        "numeric_columns": [c for c in original_cols if df.schema[c].is_numeric()],
        "filters": applied_filters,
        "search": search_text,
        "sort_by": sort_col,
        "sort_dir": direction,
        "preview_columns": selected,
        "preview_rows": [
            [None if v is None else str(v) for v in row]
            for row in preview_df.iter_rows()
        ],
        "preview_limit": limit,
        "is_empty": work.height == 0,
    }
    return work, meta


def build_custom_chart_data(
    df: pl.DataFrame,
    *,
    chart_type: str,
    x_col: str,
    y_col: Optional[str] = None,
    agg: str = "mean",
) -> Dict[str, Any]:
    """Compute JSON-serializable chart data for client-side Apache ECharts."""
    ctype = (chart_type or "bar").strip().lower()
    if ctype not in ("bar", "line", "scatter", "pie", "histogram"):
        raise ExplorationError(f"Unsupported chart type '{ctype}'.")

    if not x_col or x_col not in df.columns:
        raise ExplorationError(f"Unknown X column '{x_col}'.")

    if df.height == 0:
        return {"chart_type": ctype, "title": f"{ctype.title()} — No matching rows", "labels": [], "values": [], "points": [], "empty": True}

    if ctype == "histogram":
        if not df.schema[x_col].is_numeric():
            raise ExplorationError(f"Histogram requires a numeric column ('{x_col}' is {df.schema[x_col]}).")
        vals = df.get_column(x_col).drop_nulls().to_list()[:MAX_CUSTOM_CHART_POINTS * 4]
        return {
            "chart_type": "histogram",
            "title": f"Distribution of {x_col}",
            "x_col": x_col,
            "raw_values": [float(v) for v in vals],
            "empty": len(vals) == 0,
        }

    if ctype == "scatter":
        if not y_col or y_col not in df.columns:
            raise ExplorationError("Scatter plot requires both X and Y numeric columns.")
        if not (df.schema[x_col].is_numeric() and df.schema[y_col].is_numeric()):
            raise ExplorationError("Scatter plot requires numeric X and Y columns.")
        sub = df.select([x_col, y_col]).drop_nulls().head(MAX_CUSTOM_CHART_POINTS)
        points = [[float(r[0]), float(r[1])] for r in sub.iter_rows()]
        return {
            "chart_type": "scatter",
            "title": f"{y_col} vs {x_col}",
            "x_col": x_col,
            "y_col": y_col,
            "points": points,
            "empty": len(points) == 0,
        }

    agg_mode = (agg or "mean").strip().lower()
    if agg_mode not in ("mean", "sum", "count", "min", "max"):
        agg_mode = "mean"

    if y_col and y_col in df.columns and df.schema[y_col].is_numeric() and agg_mode != "count":
        expr_map = {
            "mean": pl.col(y_col).mean(),
            "sum": pl.col(y_col).sum(),
            "min": pl.col(y_col).min(),
            "max": pl.col(y_col).max(),
        }
        grouped = (
            df.group_by(x_col)
            .agg(expr_map[agg_mode].alias("val"))
            .drop_nulls(subset=["val"])
            .sort("val", descending=(ctype in ("bar", "pie")))
            .head(20)
        )
        title = f"{agg_mode.title()} {y_col} by {x_col}"
    else:
        grouped = (
            df.group_by(x_col)
            .len()
            .rename({"len": "val"})
            .sort("val", descending=(ctype in ("bar", "pie")))
            .head(20)
        )
        title = f"Count by {x_col}"

    if ctype == "line":
        grouped = grouped.sort(x_col)

    labels = [str(v) if v is not None else "(null)" for v in grouped.get_column(x_col).to_list()]
    values = [round(float(v), 4) for v in grouped.get_column("val").to_list()]
    return {
        "chart_type": ctype,
        "title": title,
        "x_col": x_col,
        "y_col": y_col,
        "agg": agg_mode,
        "labels": labels,
        "values": values,
        "empty": len(labels) == 0,
    }
