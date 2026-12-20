import io
import os
import time
from typing import Optional

import pandas as pd

# Engine selection: "pandas" (default) or "polars".
# Polars reads the file with its own multithreaded parser, then hands the
# result to pandas (zero-copy via Arrow) so downstream analysis/charts work
# unchanged. Falls back to pandas automatically if polars or a format fails.
DATA_ENGINE = os.getenv("DATA_ENGINE", "pandas").lower().strip()


def _resolve_source(file_path: Optional[str], file_content: Optional[bytes], filename: Optional[str]):
    """Return (ext, source) where source is a path or BytesIO."""
    if file_content is not None:
        if not filename:
            raise ValueError("filename must be provided when loading from bytes.")
        _, ext = os.path.splitext(filename)
        return ext.lower(), io.BytesIO(file_content)
    if file_path is not None:
        if not os.path.exists(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")
        _, ext = os.path.splitext(file_path)
        return ext.lower(), file_path
    raise ValueError("Either file_path or file_content must be provided.")


def _load_with_pandas(ext: str, source) -> pd.DataFrame:
    if ext == ".csv":
        return pd.read_csv(source, engine="c", low_memory=False)
    if ext in (".xlsx", ".xls"):
        try:
            excel_engine = "openpyxl" if ext == ".xlsx" else "xlrd"
            return pd.read_excel(source, engine=excel_engine)
        except ImportError as import_err:
            raise ImportError(
                "Missing required Excel dependency. Install xlrd>=2.0.1 for .xls support and openpyxl for .xlsx support. "
                "Use pip install xlrd>=2.0.1 openpyxl"
            ) from import_err
    if ext == ".json":
        return pd.read_json(source)
    raise ValueError(f"Unsupported file type: {ext}")


def _load_with_polars(ext: str, source) -> pd.DataFrame:
    import polars as pl

    if ext == ".csv":
        lf = pl.read_csv(source)
    elif ext in (".xlsx", ".xls"):
        # Requires the 'fastexcel' package (calamine-based, very fast)
        lf = pl.read_excel(source)
    elif ext == ".json":
        lf = pl.read_json(source)
    else:
        raise ValueError(f"Unsupported file type: {ext}")

    # Arrow-backed conversion: downstream pandas code keeps working
    return lf.to_pandas()


def load_dataset(
    file_path: Optional[str] = None,
    file_content: Optional[bytes] = None,
    filename: Optional[str] = None,
) -> pd.DataFrame:
    """
    Load a dataset from CSV, Excel, or JSON into a pandas DataFrame.

    Reading is delegated to the engine selected via the DATA_ENGINE env var:
      - "pandas" (default): pandas' own readers
      - "polars": polars' multithreaded readers, converted to pandas afterwards
    Polars failures (e.g. missing fastexcel for Excel) fall back to pandas.
    """
    ext, source = _resolve_source(file_path, file_content, filename)

    if DATA_ENGINE == "polars":
        start = time.perf_counter()
        try:
            df = _load_with_polars(ext, source)
            print(f"TIMING | polars load ({ext}): {(time.perf_counter() - start) * 1000:.1f} ms")
            if df.empty:
                raise ValueError("The uploaded file appears to be empty.")
            return df
        except Exception as polars_err:
            print(f"DEBUG: polars load failed ({polars_err}); falling back to pandas.")

    df = _load_with_pandas(ext, source)

    if df.empty:
        raise ValueError("The uploaded file appears to be empty.")

    return df
