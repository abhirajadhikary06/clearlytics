"""Round-trip every writable supported format through load_dataset (path + bytes)."""
import os

import numpy as np
import polars as pl

from utils.data_loader import load_dataset

rng = np.random.default_rng(3)
DF = pl.DataFrame({
    "id": np.arange(500),
    "value": rng.normal(10, 2, 500),
    "category": rng.choice(["a", "b", "c"], 500),
})

WRITERS = {
    ".csv":     ("data.csv",     lambda p: DF.write_csv(p)),
    ".tsv":     ("data.tsv",     lambda p: DF.write_csv(p, separator="\t")),
    ".json":    ("data.json",    lambda p: DF.write_json(p)),
    ".ndjson":  ("data.ndjson",  lambda p: DF.write_ndjson(p)),
    ".parquet": ("data.parquet", lambda p: DF.write_parquet(p)),
    ".avro":    ("data.avro",    lambda p: DF.write_avro(p)),
    ".ipc":     ("data.ipc",     lambda p: DF.write_ipc(p)),
}


def _write(tmp_path, filename, writer):
    path = tmp_path / filename
    writer(str(path))
    return path


def test_all_formats_round_trip_path_and_bytes(tmp_path):
    for ext, (filename, writer) in WRITERS.items():
        path = _write(tmp_path, filename, writer)

        df_path = load_dataset(file_path=str(path))
        assert isinstance(df_path, pl.DataFrame)
        assert df_path.height == 500 and "category" in df_path.columns

        with open(path, "rb") as fh:
            raw = fh.read()
        df_bytes = load_dataset(file_content=raw, filename=filename)
        assert df_bytes.height == 500

        os.remove(path)


def test_single_sheet_xlsx_loads(tmp_path):
    import xlsxwriter

    path = str(tmp_path / "single.xlsx")
    workbook = xlsxwriter.Workbook(path)
    sheet = workbook.add_worksheet("Sheet1")
    sheet.write_row("A1", ["id", "value"])
    sheet.write_row("A2", [1, 10.5])
    sheet.write_row("A3", [2, 20.5])
    workbook.close()

    df = load_dataset(file_path=path)
    assert df.height == 2
    assert "id" in df.columns and "value" in df.columns
    assert "source_sheet" not in df.columns  # single sheet stays untagged
