"""JSON-safe analysis responses for the programmatic API."""
from __future__ import annotations

import base64
import json
import math
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any, Mapping

import polars as pl

from utils.analysis import generate_text_insights
from utils.visualization import create_charts


def _json_value(value: Any) -> Any:
    """Convert Polars/Python values into values Flask can serialize."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value) if value.is_finite() else str(value)
    if isinstance(value, bytes):
        # Keep binary preview values JSON-safe without attempting to interpret
        # them as text. Base64 is explicit and lossless.
        return "base64:" + base64.b64encode(value).decode("ascii")
    if hasattr(value, "item"):
        try:
            return _json_value(value.item())
        except (TypeError, ValueError):
            pass
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    return str(value)


def normalize_preview_rows(value: Any) -> int:
    if isinstance(value, bool):
        raise ValueError("preview_rows must be an integer between 0 and 100.")
    try:
        rows = int(value)
    except (TypeError, ValueError) as err:
        raise ValueError("preview_rows must be an integer between 0 and 100.") from err
    if rows < 0 or rows > 100:
        raise ValueError("preview_rows must be an integer between 0 and 100.")
    return rows


def _column_metadata(df: pl.DataFrame) -> list[dict[str, Any]]:
    metadata: list[dict[str, Any]] = []
    for name, dtype in df.schema.items():
        series = df.get_column(name)
        item: dict[str, Any] = {
            "name": name,
            "dtype": str(dtype),
            "missing": series.null_count(),
            "unique": series.n_unique(),
        }
        if dtype.is_numeric():
            non_null = series.drop_nulls()
            if not non_null.is_empty():
                for key, method in (
                    ("mean", "mean"),
                    ("std", "std"),
                    ("min", "min"),
                    ("max", "max"),
                ):
                    try:
                        item[key] = _json_value(getattr(non_null, method)())
                    except (TypeError, ValueError):
                        item[key] = None
        metadata.append(item)
    return metadata


def analysis_payload(
    df: pl.DataFrame,
    filename: str | None = None,
    source: Mapping[str, Any] | None = None,
    preview_rows: int = 20,
    include_charts: bool = True,
) -> dict[str, Any]:
    """Build a machine-readable equivalent of the dashboard analysis."""
    preview_rows = normalize_preview_rows(preview_rows)
    payload: dict[str, Any] = {
        "dataset": {
            "rows": df.height,
            "columns": df.width,
            "filename": filename,
        },
        "preview": [
            _json_value(row) for row in df.head(preview_rows).to_dicts()
        ],
        "columns": _column_metadata(df),
        "insights": generate_text_insights(df),
        "charts": [],
    }
    if source is not None:
        # Callers should pass only non-sensitive metadata here. In particular,
        # never pass the source configuration containing a DSN or token.
        payload["source"] = dict(source)

    if include_charts:
        for chart in create_charts(df):
            try:
                specification = json.loads(chart["json"])
            except (TypeError, ValueError):
                specification = chart["json"]
            payload["charts"].append(
                {
                    "key": chart["key"],
                    "title": chart["title"],
                    "spec": specification,
                }
            )
    return payload
