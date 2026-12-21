"""Multi-sheet Excel workbooks merge with a source_sheet identity column."""
import polars as pl

from utils.data_loader import load_dataset


def _write_two_sheet_workbook(path: str) -> None:
    import xlsxwriter

    workbook = xlsxwriter.Workbook(path)

    alpha = workbook.add_worksheet("Alpha")
    alpha.write_row("A1", ["id", "value"])
    alpha.write_row("A2", [1, 10.0])
    alpha.write_row("A3", [2, 20.0])

    # Different schema on purpose: diagonal concat must fill missing columns
    beta = workbook.add_worksheet("Beta")
    beta.write_row("A1", ["name"])
    beta.write_row("A2", ["x"])
    beta.write_row("A3", ["y"])
    beta.write_row("A4", ["z"])

    workbook.close()


def test_multi_sheet_workbook_merges_with_source_column(tmp_path):
    path = str(tmp_path / "multi.xlsx")
    _write_two_sheet_workbook(path)

    df = load_dataset(file_path=path)

    assert "source_sheet" in df.columns
    assert df.height == 5  # 2 rows from Alpha + 3 rows from Beta
    assert set(df.get_column("source_sheet").to_list()) == {"Alpha", "Beta"}

    alpha_rows = df.filter(pl.col("source_sheet") == "Alpha")
    assert alpha_rows.height == 2 and {"id", "value"} <= set(alpha_rows.columns)

    beta_rows = df.filter(pl.col("source_sheet") == "Beta")
    assert beta_rows.height == 3 and "name" in beta_rows.columns
