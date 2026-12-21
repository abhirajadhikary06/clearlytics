import io
import logging
import os
import time
from typing import Optional

import polars as pl

from utils import logconf  # noqa: F401  (installs the root logging handler)

logger = logging.getLogger("clearlytics.loader")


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


def _load_excel(source) -> pl.DataFrame:
    """Read an Excel-family workbook.

    Single-sheet workbooks load as-is. Multi-sheet workbooks are merged into
    one frame with a `source_sheet` column naming each row's origin sheet
    (schemas may differ; polars `diagonal` concat fills missing columns).
    """
    import fastexcel

    # Normalize to bytes: fastexcel/calamine accept raw bytes, and polars'
    # multi-sheet selection works from the same payload for paths and uploads.
    if hasattr(source, "read"):
        raw = source.read()
    else:
        from pathlib import Path
        raw = Path(source).read_bytes()

    sheet_names = fastexcel.read_excel(raw).sheet_names

    frames = pl.read_excel(raw, sheet_name=list(sheet_names))

    if isinstance(frames, pl.DataFrame):
        return frames

    tagged = [
        frames[name].with_columns(pl.lit(name).alias("source_sheet"))
        for name in frames
        if frames[name] is not None and frames[name].height > 0
    ]
    if not tagged:
        raise ValueError("The uploaded file appears to be empty.")

    if len(tagged) == 1:
        sheet_name = tagged[0].get_column("source_sheet")[0]
        merged = tagged[0].drop("source_sheet")
        logger.info("Excel workbook: single sheet '%s' loaded", sheet_name)
        return merged

    merged = pl.concat(tagged, how="diagonal")
    logger.info(
        "Excel workbook: merged %d sheets (%s)",
        len(tagged),
        ", ".join(sorted(frames)),
    )
    return merged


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
      - XLSX / XLS / XLSB / ODS – calamine-based reader (fastexcel); multi-sheet
        workbooks are merged with a source_sheet column identifying origin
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
            df = _load_excel(source)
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
