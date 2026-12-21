import io
import logging
import os
import time
from typing import Optional

import polars as pl

from utils import logconf  # noqa: F401  (installs the root logging handler)

logger = logging.getLogger("datastudio.loader")


def _resolve_source(
    file_path: Optional[str],
    file_content: Optional[bytes],
    filename: Optional[str],
):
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


def load_dataset(
    file_path: Optional[str] = None,
    file_content: Optional[bytes] = None,
    filename: Optional[str] = None,
) -> pl.DataFrame:
    """
    Load a dataset from CSV, Excel, or JSON into a polars DataFrame.

    Readers (all polars-native, multithreaded):
      - CSV, TSV/TAB          – read_csv (tab-separated via separator)
      - JSON, NDJSON/JSONL    – read_json / read_ndjson
      - Parquet                – read_parquet
      - Avro                   – read_avro
      - Arrow IPC / Feather    – read_ipc
      - XLSX / XLS / XLSB / ODS – calamine-based reader (fastexcel)
    """
    ext, source = _resolve_source(file_path, file_content, filename)

    start = time.perf_counter()

    if ext == ".csv":
        df = pl.read_csv(source)
    elif ext in (".tsv", ".tab"):
        df = pl.read_csv(source, separator="\t")
    elif ext in (".ndjson", ".jsonl"):
        df = pl.read_ndjson(source)
    elif ext == ".parquet":
        df = pl.read_parquet(source)
    elif ext == ".avro":
        df = pl.read_avro(source)
    elif ext in (".arrow", ".feather", ".ipc"):
        df = pl.read_ipc(source)
    elif ext in (".xlsx", ".xls", ".xlsb", ".ods"):
        try:
            df = pl.read_excel(source)
        except ImportError as err:
            raise ImportError(
                "Excel-family support (.xlsx/.xls/.xlsb/.ods) requires the 'fastexcel' package. "
                "Install it with: pip install fastexcel"
            ) from err
    elif ext == ".json":
        df = pl.read_json(source)
    else:
        raise ValueError(f"Unsupported file type: {ext}")

    logger.info("TIMING | polars load (%s): %.1f ms", ext, (time.perf_counter() - start) * 1000)

    if df.height == 0:
        raise ValueError("The uploaded file appears to be empty.")

    return df
