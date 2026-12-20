from __future__ import annotations

import html
from typing import Dict, List

import polars as pl


def _html_table(headers: List[str], rows: List[List[object]], table_class: str) -> str:
    """Render a plain HTML table (replaces pandas' DataFrame.to_html)."""
    thead = "<thead><tr>" + "".join(f"<th>{html.escape(str(h))}</th>" for h in headers) + "</tr></thead>"
    body_rows = []
    for row in rows:
        cells = "".join(f"<td>{html.escape('' if v is None else str(v))}</td>" for v in row)
        body_rows.append(f"<tr>{cells}</tr>")
    tbody = "<tbody>" + "".join(body_rows) + "</tbody>"
    return f'<table class="{table_class}" border="0">{thead}{tbody}</table>'


def _fmt_num(value, decimals: int = 2) -> str:
    if value is None:
        return ""
    try:
        return f"{float(value):,.{decimals}f}"
    except (TypeError, ValueError):
        return str(value)


def preview_table(df: pl.DataFrame, rows: int = 20) -> str:
    """HTML preview of the first *rows* records."""
    headers = df.columns
    body = []
    for record in df.head(rows).iter_rows(named=True):
        body.append([record[c] for c in headers])
    return _html_table(headers, body, "table table-hover table-sm")


def basic_statistics(df: pl.DataFrame) -> str:
    """
    HTML table with summary statistics for every column — the polars
    equivalent of pandas' df.describe(include='all').
    """
    headers = ["column", "count", "unique", "top", "freq", "mean", "std", "min", "max"]
    rows: List[List[object]] = []

    for name, dtype in df.schema.items():
        s = df.get_column(name)
        count = s.len() - s.null_count()

        if dtype.is_numeric():
            stats = df.select(
                pl.col(name).mean().alias("mean"),
                pl.col(name).std().alias("std"),
                pl.col(name).min().alias("min"),
                pl.col(name).max().alias("max"),
            ).row(0, named=True)
            rows.append([
                name, count, "", "", "",
                _fmt_num(stats["mean"]), _fmt_num(stats["std"]),
                _fmt_num(stats["min"]), _fmt_num(stats["max"]),
            ])
        elif dtype == pl.String or dtype in (pl.Categorical, pl.Enum):
            unique = s.n_unique()
            top = freq = ""
            if count > 0:
                vc = s.value_counts(sort=True)
                top = vc.row(0)[0]
                freq = vc.row(0)[1]
            rows.append([name, count, unique, top, freq, "", "", "", ""])
        else:
            rows.append([name, count, s.n_unique(), "", "", "", "", "", ""])

    return _html_table(headers, rows, "table table-striped table-sm")


def column_overview(df: pl.DataFrame) -> str:
    """HTML table summarizing column dtypes and missing values."""
    null_counts = dict(zip(df.columns, df.null_count().row(0)))
    headers = ["column", "dtype", "missing", "non_null"]
    rows = [
        [name, str(dtype), null_counts.get(name, 0), df.height - null_counts.get(name, 0)]
        for name, dtype in df.schema.items()
    ]
    return _html_table(headers, rows, "table table-bordered table-sm")


def generate_text_insights(df: pl.DataFrame) -> List[Dict[str, str]]:
    """Structured natural-language insights for every numeric column."""
    insights: List[Dict[str, str]] = []

    numeric_cols = [name for name, dtype in df.schema.items() if dtype.is_numeric()]
    if not numeric_cols:
        return []

    for col in numeric_cols:
        s = df.get_column(col).drop_nulls()
        if s.is_empty():
            continue

        max_val = float(s.max())
        min_val = float(s.min())
        mean_val = float(s.mean())

        if s.len() > 1:
            mid = s.len() // 2
            first_half = float(s[:mid].mean())
            second_half = float(s[mid:].mean())

            if second_half > first_half:
                trend = "Showing an upward (increasing) trajectory"
            elif second_half < first_half:
                trend = "Showing a downward (decreasing) trajectory"
            else:
                trend = "Currently stable with no significant movement"
        else:
            trend = "Insufficient data to determine a trend"

        insights.append({
            "column": col,
            "max": f"{max_val:,.2f}",
            "min": f"{min_val:,.2f}",
            "avg": f"{mean_val:,.2f}",
            "trend": trend,
        })

    return insights
