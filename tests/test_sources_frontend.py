"""Browser access to remote connectors through the authenticated Sources page."""
import polars as pl
import pytest

import app as app_module


@pytest.fixture
def client():
    app_module.app.config.update(TESTING=True)
    return app_module.app.test_client()


def login(client):
    with client.session_transaction() as session:
        session["user"] = "test-user"
        session["email"] = "test@example.invalid"


def test_sources_page_requires_login(client):
    response = client.get("/sources")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]


def test_sources_page_lists_all_connectors(client):
    login(client)
    response = client.get("/sources")

    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Remote connectors" in page
    assert "Google Sheets" in page
    assert "PostgreSQL" in page
    assert "S3" in page


def test_google_form_renders_remote_dashboard(client, monkeypatch):
    login(client)
    captured = {}

    def fake_load_source(config):
        captured.update(config)
        return pl.DataFrame({"id": [1, 2], "value": [10, 20]})

    monkeypatch.setattr(app_module, "load_source", fake_load_source)
    response = client.post(
        "/sources",
        data={
            "source_type": "google_sheets",
            "spreadsheet_id": "spreadsheet-id",
            "sheet_name": "Data",
        },
    )

    assert response.status_code == 200
    assert captured["type"] == "google_sheets"
    assert captured["spreadsheet_id"] == "spreadsheet-id"
    assert captured["sheet_name"] == "Data"
    assert "Data insights" in response.get_data(as_text=True)


@pytest.mark.parametrize(
    "form, expected_type",
    [
        (
            {
                "source_type": "postgresql",
                "dsn": "postgresql://readonly@example.invalid/db",
                "query": "SELECT * FROM items",
                "max_rows": "25",
            },
            "postgresql",
        ),
        (
            {
                "source_type": "s3",
                "bucket": "example-bucket",
                "key": "datasets/items.csv",
            },
            "s3",
        ),
    ],
)
def test_postgresql_and_s3_forms_render_dashboard(
    client, monkeypatch, form, expected_type
):
    login(client)
    captured = {}

    def fake_load_source(config):
        captured.update(config)
        return pl.DataFrame({"id": [1], "value": [10]})

    monkeypatch.setattr(app_module, "load_source", fake_load_source)
    response = client.post("/sources", data=form)

    assert response.status_code == 200
    assert captured["type"] == expected_type
    assert "Data insights" in response.get_data(as_text=True)


def test_invalid_source_returns_to_sources_with_error(client):
    login(client)
    response = client.post("/sources", data={"source_type": "unknown"})

    assert response.status_code == 302
    assert "/sources" in response.headers["Location"]
    follow_up = client.get("/sources")
    assert "Choose Google Sheets, PostgreSQL, or S3." in follow_up.get_data(as_text=True)
