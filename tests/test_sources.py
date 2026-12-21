"""Remote source tests use fakes; no external services or credentials are needed."""
import io

import polars as pl
import pytest

from utils import sources


def test_google_sheets_loads_rows_and_headers(monkeypatch):
    calls = []

    def fake_get(url, access_token=None, api_key=None):
        calls.append((url, access_token, api_key))
        return {"values": [["id", "name"], [1, "one"], [2, "two"]]}

    monkeypatch.setattr(sources, "_google_get_json", fake_get)
    df = sources.load_google_sheets(
        "spreadsheet-id", sheet_name="Data", access_token="token"
    )

    assert isinstance(df, pl.DataFrame)
    assert df.to_dicts() == [{"id": 1, "name": "one"}, {"id": 2, "name": "two"}]
    assert len(calls) == 1
    assert calls[0][1] == "token"
    assert "Data" in calls[0][0]


def test_google_sheets_uses_first_sheet_when_not_specified(monkeypatch):
    urls = []

    def fake_get(url, access_token=None, api_key=None):
        urls.append(url)
        if "/values/" in url:
            return {"values": [["label"], ["a"]]}
        return {"sheets": [{"properties": {"title": "First sheet"}}]}

    monkeypatch.setattr(sources, "_google_get_json", fake_get)
    df = sources.load_google_sheets("spreadsheet-id", access_token="token")

    assert df.to_dicts() == [{"label": "a"}]
    assert len(urls) == 2
    assert "First%20sheet" in urls[-1]


def test_postgresql_uses_read_only_bounded_query(monkeypatch):
    import psycopg2

    class FakeCursor:
        description = [("id", None), ("name", None)]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def execute(self, statement, params):
            self.statement = statement
            self.params = params

        def fetchmany(self, limit):
            return [(1, "one"), (2, "two")][:limit]

    class FakeConnection:
        def __init__(self):
            self.readonly = None
            self.closed = False

        def set_session(self, readonly, autocommit):
            self.readonly = readonly
            self.autocommit = autocommit

        def cursor(self):
            return FakeCursor()

        def close(self):
            self.closed = True

    connection = FakeConnection()
    monkeypatch.setattr(psycopg2, "connect", lambda *args, **kwargs: connection)
    df = sources.load_postgresql(
        query="SELECT * FROM items", dsn="postgresql://example.invalid/db"
    )

    assert df.to_dicts() == [{"id": 1, "name": "one"}, {"id": 2, "name": "two"}]
    assert connection.readonly is True
    assert connection.closed is True


def test_postgresql_rejects_non_select_query():
    with pytest.raises(sources.SourceConfigurationError):
        sources.load_postgresql(
            query="DELETE FROM items", dsn="postgresql://example.invalid/db"
        )


def test_s3_loads_object_with_existing_file_reader():
    class Body:
        def __init__(self, raw):
            self.stream = io.BytesIO(raw)
            self.closed = False

        def read(self, size=-1):
            return self.stream.read(size)

        def close(self):
            self.closed = True

    class Client:
        def __init__(self):
            self.body = Body(b"id,value\n1,10\n2,20\n")

        def get_object(self, Bucket, Key):
            assert Bucket == "bucket"
            assert Key == "data.csv"
            return {"Body": self.body}

    client = Client()
    df = sources.load_s3(bucket="bucket", key="data.csv", client=client)

    assert df.to_dicts() == [{"id": 1, "value": 10}, {"id": 2, "value": 20}]
    assert client.body.closed is True


def test_s3_enforces_byte_limit():
    class Body:
        def read(self, size=-1):
            return b"x" * size

        def close(self):
            pass

    class Client:
        def get_object(self, Bucket, Key):
            return {"Body": Body()}

    with pytest.raises(sources.SourceError, match="byte limit"):
        sources.load_s3(bucket="bucket", key="large.csv", max_bytes=2, client=Client())


def test_load_source_dispatches_and_rejects_unknown_type(monkeypatch):
    expected = pl.DataFrame({"id": [1]})
    monkeypatch.setattr(sources, "load_s3", lambda **kwargs: expected)
    assert sources.load_source({"type": "s3", "bucket": "b", "key": "k.csv"}) is expected

    with pytest.raises(sources.SourceConfigurationError):
        sources.load_source({"type": "unknown"})
